"""Import-boundary guard (D-069 amendment (c); IMPORT_SYSTEM_MAP.md §6).

Fails when production code (``apps/api/app``) newly imports a retired implementation. It starts
with the D-068 matcher rule: product matching goes through
``product_resolution_standard.resolve_product_by_identifiers``; the older product matchers below
are retired. Add one rule per stage as that stage's swap lands.

Each existing import site of a retired symbol is an allowed exception, counted per (caller file,
module, symbol). The check fails when a caller gains a site (a new caller, or another import in an
existing one), and also when a caller has fewer sites than allowed: when a swap lands, delete its
exception here so the list only shrinks. Line moves and unrelated edits never fail it.

Static only: the Python AST of each file, no imports of the app, no database, no services.
Resolved forms: ``from M import S [as x]``, ``import M [as x]`` / ``from P import m [as x]`` then
``x.S``, relative imports, imports inside functions, re-exports (the re-exporting module imports
the symbol, so it is caught there). Not resolved: computed dynamic imports and an algorithm copied
into a new file (that has no import; duplicate detection stays a review concern).
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"

# rule -> (module, symbol) pairs that are retired, and the approved replacement.
RULES: dict[str, dict] = {
    "D-068 product matcher": {
        "approved": "app.services.imports.product_resolution_standard.resolve_product_by_identifiers",
        "retired": {
            ("app.services.imports.distributor_sales_inventory", "_resolve_product"),
            ("app.services.imports.distributor_sales_inventory", "_shipment_disambiguate_product_id"),
            ("app.services.imports.product_resolution_standard", "resolve_product_id_single_match"),
            ("app.services.imports.shipment_evidence_import", "resolve_product_for_evidence"),
            ("app.services.cpor.claim_evidence", "resolve_claim_product_id"),
            ("app.services.cpor.historical_import.resolve", "suggest_product_token"),
            ("app.services.commercial_planner.sku_economics_import", "resolve_product_id"),
            ("app.services.commercial_planner.lineup_bulk_backfill_preview", "_resolve_rows_products"),
        },
    },
}

# (caller path relative to app/, module, symbol) -> allowed import sites. 13 Dec 2026.
# Retire an entry when its swap lands (IMPORT_SYSTEM_MAP.md §5 "Ordered call-site swaps").
ALLOWED: dict[tuple[str, str, str], int] = {
    ("services/commercial_planner/lineup_business_unit_resolution.py",
     "app.services.imports.product_resolution_standard", "resolve_product_id_single_match"): 1,
    ("services/cpor/claim_evidence_apply.py", "app.services.cpor.claim_evidence", "resolve_claim_product_id"): 1,
    ("services/cpor/historical_import/resolve.py", "app.services.cpor.claim_evidence", "resolve_claim_product_id"): 1,
    ("services/imports/cst_alias_era_derive.py",
     "app.services.imports.product_resolution_standard", "resolve_product_id_single_match"): 1,
    ("services/imports/cst_article_alias_import.py",
     "app.services.imports.product_resolution_standard", "resolve_product_id_single_match"): 1,
    ("services/imports/dsi_distributor_receipt_disambiguation.py",
     "app.services.imports.distributor_sales_inventory", "_resolve_product"): 2,
    ("services/imports/dsi_product_shipment_tiebreak.py",
     "app.services.imports.distributor_sales_inventory", "_shipment_disambiguate_product_id"): 1,
    ("services/imports/dsi_resolution_plan.py", "app.services.imports.distributor_sales_inventory", "_resolve_product"): 1,
    ("services/imports/product_master_gap_resolve.py",
     "app.services.imports.product_resolution_standard", "resolve_product_id_single_match"): 1,
    ("services/imports/shipment_evidence_import.py",
     "app.services.imports.distributor_sales_inventory", "_resolve_product"): 1,
}


def _module_name(path: Path, root: Path) -> str:
    rel = path.relative_to(root.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _absolute(module: str | None, level: int, current: str, is_package: bool) -> str:
    if not level:
        return module or ""
    base = current.split(".")
    if not is_package:
        base = base[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join(base + ([module] if module else []))


def retired_imports(source: str, module: str, *, is_package: bool = False) -> list[tuple[str, str, str, int]]:
    """(rule, module, symbol, line) for every retired symbol this source imports or reaches
    through an imported module name."""
    retired = {pair: rule for rule, spec in RULES.items() for pair in spec["retired"]}
    retired_modules = {m for m, _ in retired}
    tree = ast.parse(source)
    found: list[tuple[str, str, str, int]] = []
    aliases: dict[str, str] = {}  # local name -> retired-bearing module
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            src = _absolute(node.module, node.level, module, is_package)
            for a in node.names:
                if (src, a.name) in retired:
                    found.append((retired[(src, a.name)], src, a.name, node.lineno))
                if a.name == "*":
                    # A star import binds the module's public names, retired ones included.
                    found.extend(
                        (rule, m, s, node.lineno)
                        for (m, s), rule in sorted(retired.items())
                        if m == src and not s.startswith("_")
                    )
                    continue
                full = f"{src}.{a.name}" if src else a.name
                if any(m == full or m.startswith(full + ".") for m in retired_modules):
                    aliases[a.asname or a.name] = full
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.asname and any(m == a.name or m.startswith(a.name + ".") for m in retired_modules):
                    aliases[a.asname] = a.name
                elif a.asname is None and any(m == a.name or m.startswith(a.name + ".") for m in retired_modules):
                    aliases.setdefault(a.name.split(".")[0], "")  # binds the top package only
    if not aliases:
        return found
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        chain = []
        cur: ast.AST = node
        while isinstance(cur, ast.Attribute):
            chain.append(cur.attr)
            cur = cur.value
        if not isinstance(cur, ast.Name) or cur.id not in aliases:
            continue
        chain.reverse()
        base = aliases[cur.id] or cur.id
        dotted = [base] + chain if aliases[cur.id] else [cur.id] + chain
        mod, sym = ".".join(dotted[:-1]), dotted[-1]
        if (mod, sym) in retired and node.attr == sym:
            found.append((retired[(mod, sym)], mod, sym, node.lineno))
    return found


def scan(root: Path = APP) -> Counter:
    sites: Counter = Counter()
    for path in sorted(root.rglob("*.py")):
        mod = _module_name(path, root)
        for _rule, m, s, _line in retired_imports(
            path.read_text(encoding="utf-8-sig"), mod, is_package=path.name == "__init__.py"
        ):
            if m == mod:
                continue  # the defining module's own use
            sites[(path.relative_to(root).as_posix(), m, s)] += 1
    return sites


def test_no_new_imports_of_retired_implementations() -> None:
    sites = scan()
    problems = []
    for key, n in sorted(sites.items()):
        allowed = ALLOWED.get(key, 0)
        if n > allowed:
            caller, m, s = key
            rule = next(r for r, spec in RULES.items() if (m, s) in spec["retired"])
            problems.append(
                f"{caller}: {n - allowed} new import site(s) of retired {m}.{s} ({rule}); "
                f"use {RULES[rule]['approved']}"
            )
    for key, allowed in sorted(ALLOWED.items()):
        if sites.get(key, 0) < allowed:
            problems.append(
                f"{key[0]}: {key[1]}.{key[2]} allowed {allowed} site(s), found {sites.get(key, 0)}; "
                "the swap landed: lower or delete its ALLOWED entry"
            )
    assert not problems, "\n".join(problems)


DSI = "app.services.imports.distributor_sales_inventory"


def _hits(src: str, module: str = "app.services.cpor.historical_import.parser") -> list[tuple[str, str]]:
    return [(m, s) for _r, m, s, _l in retired_imports(src, module)]


def test_guard_catches_every_import_form() -> None:
    assert _hits(f"from {DSI} import _resolve_product") == [(DSI, "_resolve_product")]
    assert _hits(f"from {DSI} import _resolve_product as rp") == [(DSI, "_resolve_product")]
    assert _hits(f"import {DSI} as dsi\nx = dsi._resolve_product") == [(DSI, "_resolve_product")]
    assert _hits(f"import {DSI}\nx = {DSI}._resolve_product") == [(DSI, "_resolve_product")]
    assert _hits("from app.services.imports import distributor_sales_inventory as d\nd._resolve_product()") == [
        (DSI, "_resolve_product")
    ]
    assert _hits(f"def f():\n    from {DSI} import _shipment_disambiguate_product_id\n") == [
        (DSI, "_shipment_disambiguate_product_id")
    ]
    # Relative, from a sibling package module.
    assert _hits("from ..distributor_sales_inventory import _resolve_product", "app.services.imports.x.y") == [
        (DSI, "_resolve_product")
    ]
    assert _hits("from .claim_evidence import resolve_claim_product_id", "app.services.cpor.something") == [
        ("app.services.cpor.claim_evidence", "resolve_claim_product_id")
    ]


def test_guard_catches_package_aliases_and_star_imports() -> None:
    assert _hits("import app.services.imports as i\ni.distributor_sales_inventory._resolve_product()") == [
        (DSI, "_resolve_product")
    ]
    assert _hits("from app.services import imports\nimports.distributor_sales_inventory._resolve_product") == [
        (DSI, "_resolve_product")
    ]
    assert _hits("from app.services.imports.product_resolution_standard import *") == [
        ("app.services.imports.product_resolution_standard", "resolve_product_id_single_match")
    ]


def test_guard_allows_the_approved_matcher_and_unrelated_names() -> None:
    assert _hits(
        "from app.services.imports.product_resolution_standard import resolve_product_by_identifiers"
    ) == []
    assert _hits(f"from {DSI} import DSIResolutionCache, _load_product_resolution_index") == []
    assert _hits(f"import {DSI} as dsi\nx = dsi.DSIResolutionCache") == []


def test_guard_counts_sites_per_caller(tmp_path: Path) -> None:
    pkg = tmp_path / "app" / "services" / "cpor"
    pkg.mkdir(parents=True)
    (pkg / "new_parser.py").write_text(
        f"from {DSI} import _resolve_product\n\ndef f():\n    from {DSI} import _resolve_product\n",
        encoding="utf-8",
    )
    assert scan(tmp_path / "app") == Counter({("services/cpor/new_parser.py", DSI, "_resolve_product"): 2})
