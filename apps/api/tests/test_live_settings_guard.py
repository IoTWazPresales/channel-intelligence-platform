"""Tests and test servers never change the live settings, and every save keeps the version before it.

On 30 Dec 2026 a test copy replaced the live settings file. No test here comes near the live folder:
each uses a folder of the same shape under ``tmp_path``.
"""

from __future__ import annotations

import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.core import config
from app.services import commercial_tenant_profile as profile

#: What the conftest beside this file raises. Not imported: ``import conftest`` can give the one of ``tests/unit``.
Refused = pytest.fail.Exception
REFUSED = "Refusing a test change to the settings folder .* that is live data"


@pytest.fixture
def live(tmp_path: Path) -> Path:
    """A checkout's settings folder. The conftest refuses to write in it, so it is filled before it gets its name."""
    building = tmp_path / "building"
    building.mkdir()
    (building / "default.json").write_text('{"currency_code": "ZAR"}', encoding="utf-8")
    folder = tmp_path / "main/apps/api/storage/uploads"
    folder.mkdir(parents=True)
    # The rename itself is what the guard refuses, so the folder above it is moved into place.
    shutil.move(building, folder.with_name("filling") / "tenant_profiles")
    folder.rmdir()
    os.rename(folder.with_name("filling"), folder)
    return folder / "tenant_profiles"


def _own(tmp_path: Path) -> Path:
    path = tmp_path / "own.json"
    path.write_text("{}", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "change",
    [
        lambda f, own: f.write_text("{}", encoding="utf-8"),
        lambda f, own: open(f, "a", encoding="utf-8"),
        lambda f, own: os.open(f, os.O_WRONLY),
        lambda f, own: (f.parent / "other.json").write_bytes(b"{}"),
        lambda f, own: shutil.copyfile(own, f),
        lambda f, own: shutil.copy(own, f.parent),
        lambda f, own: shutil.copy2(own, f),
        lambda f, own: os.replace(own, f),
        lambda f, own: shutil.move(str(own), str(f)),
        lambda f, own: f.unlink(),
        lambda f, own: shutil.rmtree(f.parent),
        lambda f, own: shutil.rmtree(f.parent.parent),
        lambda f, own: os.rename(f.parent.parent, own.parent / "aside"),
        lambda f, own: shutil.move(f.parent.parent.parent, own.parent / "aside"),
        lambda f, own: shutil.rmtree(f.parents[5]),
        lambda f, own: os.link(f, own.with_name("second name")),
        lambda f, own: os.utime(f, (1, 1)),
        lambda f, own: os.chmod(f, 0o444),
    ],
    ids="write append os.open new copyfile copy copy2 replace move delete rmtree rmtree-above rename-above "
    "move-above rmtree-checkout link utime chmod".split(),
)
def test_a_test_cannot_change_the_live_settings(live: Path, tmp_path: Path, change) -> None:
    with pytest.raises(Refused, match=REFUSED):
        change(live / "default.json", _own(tmp_path))
    assert json.loads((live / "default.json").read_text(encoding="utf-8")) == {"currency_code": "ZAR"}
    assert [p.name for p in live.iterdir()] == ["default.json"]


def test_copying_a_whole_storage_folder_over_it_is_refused(live: Path, tmp_path: Path) -> None:
    """What happened on 30 Dec 2026."""
    copy = tmp_path / "cip_test_store/tenant_profiles"
    copy.mkdir(parents=True)
    (copy / "default.json").write_text("{}", encoding="utf-8")
    with pytest.raises(Refused, match=REFUSED):
        shutil.copytree(copy, live, dirs_exist_ok=True)
    assert json.loads((live / "default.json").read_text(encoding="utf-8")) == {"currency_code": "ZAR"}


def _server(monkeypatch: pytest.MonkeyPatch, live: Path, database: str, *, checkout: Path | None = None) -> None:
    url = f"postgresql+psycopg://u:p@127.0.0.1:1/{database}"
    settings = SimpleNamespace(database_url=url, database_url_sync=url, local_storage_path=str(live.parent))
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    code = (checkout or live.parents[4]) / "apps/api/app/services/commercial_tenant_profile.py"
    monkeypatch.setattr(profile, "__file__", str(code))


@pytest.mark.parametrize("database", ["cip_test", "cip_bulk_smoke", "cip_restore_smoke", "cip_clone_dup066"])
def test_a_server_on_a_test_database_does_not_save_the_live_settings(live: Path, monkeypatch, database: str) -> None:
    _server(monkeypatch, live, database)
    with pytest.raises(ValueError, match=f"runs on the database {database}, "):
        profile.save_tenant_profile_overrides("default", {"currency_code": "USD"})
    assert [p.name for p in live.iterdir()] == ["default.json"]


def test_code_of_another_checkout_does_not_save_the_live_settings(live: Path, monkeypatch, tmp_path: Path) -> None:
    _server(monkeypatch, live, "cip", checkout=tmp_path / "main/.worktrees/other")
    with pytest.raises(ValueError, match="another copy of the code"):
        profile.save_tenant_profile_overrides("default", {"currency_code": "USD"})


def test_the_live_server_saves(live: Path, monkeypatch) -> None:
    """Neither rule stands in its way; only the guard of the tests does, at the first write."""
    _server(monkeypatch, live, "cip")
    with pytest.raises(Refused, match=REFUSED):
        profile.save_tenant_profile_overrides("default", {"currency_code": "USD"})


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(profile, "_tenant_profiles_dir", lambda: tmp_path)
    return tmp_path


def test_every_save_keeps_the_version_before_it(store: Path) -> None:
    profile.save_tenant_profile_overrides("default", {"currency_code": "ZAR", "cpor_channels": ["reseller", "disti"]})
    first = (store / "default.json").read_bytes()
    assert list(store.glob("*.previous_*")) == []
    profile.save_tenant_profile_overrides("default", {"cpor_channels": ["reseller"]})
    [before] = store.glob("default.json.previous_*")
    assert before.read_bytes() == first
    # Pressing Save without a change does not push an older version out.
    profile.save_tenant_profile_overrides("default", {"cpor_channels": ["reseller"]})
    assert list(store.glob("*.previous_*")) == [before]


def test_the_last_twenty_versions_stay_and_only_of_the_same_tenant(store: Path) -> None:
    profile.save_tenant_profile_overrides("default2", {"woc_min_velocity_days": 30})
    profile.save_tenant_profile_overrides("default2", {"woc_min_velocity_days": 31})
    for days in range(30, 55):
        profile.save_tenant_profile_overrides("default", {"woc_min_velocity_days": days})
    kept = [json.loads(p.read_text(encoding="utf-8"))["woc_min_velocity_days"] for p in sorted(store.glob("default.json.previous_*"))]
    assert kept == list(range(34, 54))
    assert len(list(store.glob("default2.json.previous_*"))) == 1


def test_a_kept_version_is_not_read_as_a_tenant(store: Path) -> None:
    profile.save_tenant_profile_overrides("default", {"claim_back_negative_support": "on"})
    profile.save_tenant_profile_overrides("default", {"claim_back_negative_support": "off"})
    assert profile.tenants_claiming_back_negative_support() == []


def test_no_save_when_the_version_before_it_cannot_be_kept(store: Path, monkeypatch) -> None:
    profile.save_tenant_profile_overrides("default", {"currency_code": "ZAR"})

    def full(self, data):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", full)
    with pytest.raises(OSError, match="disk full"):
        profile.save_tenant_profile_overrides("default", {"currency_code": "USD"})
    assert profile.tenant_currency_code() == "ZAR"


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_save_that_stops_halfway_leaves_the_old_settings(store: Path, monkeypatch, step: str) -> None:
    profile.save_tenant_profile_overrides("default", {"currency_code": "ZAR"})
    before = (store / "default.json").read_bytes()

    def broken(*args):
        raise PermissionError("in use")

    monkeypatch.setattr(profile.os, step, broken)
    monkeypatch.setattr(profile.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError, match="in use"):
        profile.save_tenant_profile_overrides("default", {"currency_code": "USD"})
    monkeypatch.undo()
    assert (store / "default.json").read_bytes() == before
    assert list(store.glob("*.new")) == []


def test_a_save_waits_for_a_request_that_reads_the_file(store: Path, monkeypatch) -> None:
    profile.save_tenant_profile_overrides("default", {"currency_code": "ZAR"})
    real, tries = os.replace, []

    def busy_once(src, dst):
        tries.append(src)
        if len(tries) == 1:
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(profile.os, "replace", busy_once)
    profile.save_tenant_profile_overrides("default", {"currency_code": "USD"})
    assert len(tries) == 2 and profile.tenant_currency_code() == "USD"


def test_pytest_can_clean_up_after_these_tests(tmp_path: Path) -> None:
    garbage = tmp_path / "pytest-of-someone/garbage-bcefbf52-00cd-44f2-876c-4e797ee16356"
    settings = garbage / "a_test0/main/apps/api/storage/uploads/tenant_profiles"
    settings.mkdir(parents=True)
    (settings / "default.json").write_text("{}", encoding="utf-8")
    shutil.rmtree(garbage)
    assert not garbage.exists()


def test_failed_saves_do_not_push_older_versions_out(store: Path, monkeypatch) -> None:
    for days in range(30, 52):
        profile.save_tenant_profile_overrides("default", {"woc_min_velocity_days": days})
    before = {p.read_bytes() for p in store.glob("*.previous_*")}

    def broken(*args):
        raise PermissionError("in use")

    monkeypatch.setattr(profile.os, "replace", broken)
    monkeypatch.setattr(profile.time, "sleep", lambda s: None)
    for _ in range(5):
        with pytest.raises(PermissionError):
            profile.save_tenant_profile_overrides("default", {"woc_min_velocity_days": 80})
    assert before <= {p.read_bytes() for p in store.glob("*.previous_*")}
    assert len(list(store.glob("*.previous_*"))) == 21  # the live version once; the next good save removes one


def test_two_saves_at_the_same_time_keep_both_changes(store: Path, monkeypatch) -> None:
    profile.save_tenant_profile_overrides("default", {"currency_code": "ZAR"})
    real = profile.load_tenant_profile_overrides

    def slow(tenant_id="default"):
        found = real(tenant_id)
        profile.time.sleep(0.05)
        return found

    monkeypatch.setattr(profile, "load_tenant_profile_overrides", slow)
    changes = [{"woc_min_velocity_days": 45}, {"lineup_export_draft_sheet": "Draft"}, {"below_srp_tolerance": 2}]
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda c: profile.save_tenant_profile_overrides("default", c), changes))
    saved = json.loads((store / "default.json").read_text(encoding="utf-8"))
    assert {key: str(value) for key, value in saved.items()} == {
        "currency_code": "ZAR", "woc_min_velocity_days": "45", "lineup_export_draft_sheet": "Draft", "below_srp_tolerance": "2.0",
    }
