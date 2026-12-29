"""Run a migration's row-security changes on a private copy of the tables, not on the shared ones.

A test that alters a table holds an exclusive lock on it until its transaction ends: every other
test waits for it, or deadlocks with it. ``use_private_schema`` creates a schema inside the test's own
rolled-back transaction, copies the structure of the named tables into it (columns, defaults, keys,
triggers, row-security flags and policies), the ``cip_*`` functions and the views over those tables,
and sends the real SQL of the migrations and the test there: on this connection ``public`` in a
statement is replaced by the private schema. Rows are not copied, except ``alembic_version``.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Iterable

from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

_LOCK_WAIT_SECONDS = 240


def _to_schema(statement: str, schema: str) -> str:
    out = re.sub(r"\bpublic\.", f"{schema}.", statement)
    out = out.replace("'public'", f"'{schema}'")
    return re.sub(r"(search_path\s*=\s*(?:pg_catalog,\s*)?)public\b", rf"\g<1>{schema}", out)


def _lock_shared(conn, tables: list[str]) -> None:
    """Hold every source table for reading, or none of them: never wait while holding one."""
    names = ", ".join(f'public."{t}"' for t in tables)
    until = time.monotonic() + _LOCK_WAIT_SECONDS
    while True:
        attempt = conn.begin_nested()
        try:
            conn.exec_driver_sql(f"LOCK TABLE {names} IN ACCESS SHARE MODE NOWAIT")
            attempt.commit()
            return
        except OperationalError as exc:
            attempt.rollback()
            if getattr(exc.orig, "sqlstate", None) != "55P03" or time.monotonic() > until:
                raise
            time.sleep(0.2)


def _definitions(conn, tables: list[str]) -> tuple[list[str], list[str]]:
    """SQL that recreates the functions, then the triggers, row security, policies and views."""
    conn.exec_driver_sql("SET LOCAL search_path = pg_catalog")  # so every name comes back qualified
    p = {"t": tables}

    def rows(sql: str):
        return conn.execute(text(sql), p).all()

    functions = [
        r[0]
        for r in conn.execute(
            text(
                "select pg_get_functiondef(p.oid) from pg_proc p where p.pronamespace = 'public'::regnamespace "
                "and not exists (select 1 from pg_depend d where d.objid = p.oid and d.deptype = 'e')"
            )
        )
    ]
    rest = [
        r[0]
        for r in rows(
            "select pg_get_triggerdef(g.oid) from pg_trigger g join pg_class c on c.oid = g.tgrelid "
            "where c.relnamespace = 'public'::regnamespace and c.relname = any(:t) and not g.tgisinternal"
        )
    ]
    for table, enabled, forced in rows(
        "select relname, relrowsecurity, relforcerowsecurity from pg_class "
        "where relnamespace = 'public'::regnamespace and relname = any(:t)"
    ):
        if enabled:
            rest.append(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY')
        if forced:
            rest.append(f'ALTER TABLE public."{table}" FORCE ROW LEVEL SECURITY')
    for table, name, permissive, roles, cmd, using, check in rows(
        "select tablename, policyname, permissive, array_to_string(roles, ', '), cmd, qual, with_check "
        "from pg_policies where schemaname = 'public' and tablename = any(:t)"
    ):
        rest.append(
            f'CREATE POLICY "{name}" ON public."{table}" AS {permissive} FOR {cmd} '
            f"TO {'PUBLIC' if roles == 'public' else roles}"
            + (f" USING ({using})" if using is not None else "")
            + (f" WITH CHECK ({check})" if check is not None else "")
        )
    for view, options, body in rows(
        "select c.relname, array_to_string(c.reloptions, ', '), pg_get_viewdef(c.oid) from pg_class c "
        "where c.relnamespace = 'public'::regnamespace and c.relkind = 'v' and not exists ("
        "  select 1 from pg_rewrite r join pg_depend d on d.objid = r.oid "
        "  join pg_class s on s.oid = d.refobjid and s.relkind = 'r' "
        "  where r.ev_class = c.oid and not s.relname = any(:t))"
    ):
        rest.append(f'CREATE VIEW public."{view}"' + (f" WITH ({options})" if options else "") + f" AS {body}")
    return functions, rest


def _keep_index_names(conn, schema: str, tables: list[str]) -> None:
    """LIKE gives every copied index a new name. Give each the name of the index it was copied from."""

    def by_definition(namespace: str) -> dict[tuple[str, str], list[str]]:
        out: dict[tuple[str, str], list[str]] = {}
        for table, name, definition in conn.execute(
            text("select tablename, indexname, indexdef from pg_indexes where schemaname = :s and tablename = any(:t) "
                 "order by indexname"),
            {"s": namespace, "t": tables},
        ):
            out.setdefault((table, definition.split(" USING ", 1)[1]), []).append(name)
        return out

    shared, private = by_definition("public"), by_definition(schema)
    pairs = [(old, new) for key, names in private.items() for old, new in zip(names, shared[key], strict=True)]
    for i, (old, _new) in enumerate(pairs):  # two steps: a new name may still be in use by another copy
        conn.exec_driver_sql(f'ALTER INDEX {schema}."{old}" RENAME TO "tmp_{i}"')
    for i, (_old, new) in enumerate(pairs):
        conn.exec_driver_sql(f'ALTER INDEX {schema}."tmp_{i}" RENAME TO "{new}"')


def use_private_schema(conn, tables: Iterable[str]) -> str:
    """Send the rest of this connection's SQL to a private copy of ``tables``. Returns its name.

    Call it at the start of the open transaction. The caller's rollback removes the schema, and the
    connection must be closed afterwards. End the test with ``assert_shared_tables_unlocked``.
    """
    database = conn.execute(text("select current_database()")).scalar_one()
    print("current_database:", database)
    assert database == "cip_test", f"tests write to cip_test only, not {database}"
    wanted = sorted({*tables, "alembic_version"})
    schema = f"private_{uuid.uuid4().hex[:12]}"
    _lock_shared(conn, wanted)
    functions, rest = _definitions(conn, wanted)
    conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    # The test may switch to another role to be subject to row security. Without these rights that role would
    # not see the schema, and its SQL would reach the shared tables. The rows are the test's own.
    conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA {schema} TO PUBLIC")
    for table in wanted:
        conn.exec_driver_sql(f'CREATE TABLE {schema}."{table}" (LIKE public."{table}" INCLUDING ALL)')
    _keep_index_names(conn, schema, wanted)
    conn.exec_driver_sql(f"INSERT INTO {schema}.alembic_version SELECT * FROM public.alembic_version")
    conn.exec_driver_sql(f"SET LOCAL search_path = {schema}, public")

    @event.listens_for(conn, "before_cursor_execute", retval=True)
    def _redirect(_conn, _cursor, statement, parameters, _context, _many):  # noqa: ANN001
        return _to_schema(statement, schema), parameters

    conn.exec_driver_sql("SET LOCAL check_function_bodies = off")
    for statement in functions + rest:
        conn.exec_driver_sql(statement)
    conn.exec_driver_sql("SET LOCAL check_function_bodies = on")
    # Only what was copied. A table that a migration creates again has the rights that migration gives.
    for kind in ("TABLES", "SEQUENCES"):
        conn.exec_driver_sql(f"GRANT ALL ON ALL {kind} IN SCHEMA {schema} TO PUBLIC")
    return schema


def assert_shared_tables_unlocked(conn) -> None:
    """This transaction worked on its private tables and holds nothing on a shared one that others wait for."""
    hidden = conn.execute(
        text(
            "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = (current_schemas(false))[1] and c.relkind = 'r' and not pg_table_is_visible(c.oid)"
        )
    ).scalars().all()
    first = conn.execute(text("select (current_schemas(false))[1]")).scalar_one()
    assert first.startswith("private_") and hidden == [], f"names do not reach the private tables: {first} {hidden}"
    strong = conn.execute(
        text(
            "select c.relname, l.mode from pg_locks l join pg_class c on c.oid = l.relation "
            "join pg_namespace n on n.oid = c.relnamespace "
            "where l.pid = pg_backend_pid() and n.nspname = :shared and c.relkind = 'r' "
            "and l.mode not in ('AccessShareLock', 'RowShareLock')"
        ),
        {"shared": "public"},
    ).all()
    assert strong == [], f"a shared table was locked: {strong}"
