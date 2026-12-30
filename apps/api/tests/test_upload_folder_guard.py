"""Test uploads go to a temporary folder; a test that writes in a checkout's upload folder fails.

Until 30 Dec 2026 every run left its files ("week.csv", "file.csv") in apps/api/storage/uploads/imports.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest
from app.core.config import get_settings
from app.storage.local import LocalStorageBackend, get_storage_backend

CHECKOUT_UPLOADS = Path(__file__).resolve().parents[1] / "storage/uploads"
REFUSED = "Refusing a test change to the upload folder of a checkout"


def test_an_upload_goes_to_the_temporary_folder() -> None:
    key = get_storage_backend().save("imports/guard/week.csv", b"a")
    root = Path(get_settings().local_storage_path).resolve()
    assert (root / key).read_bytes() == b"a"
    assert root.is_relative_to(Path(tempfile.gettempdir()).resolve())
    assert not root.is_relative_to(CHECKOUT_UPLOADS)


@pytest.mark.parametrize("folder", ["imports", "exports"])
def test_an_upload_in_the_folder_of_this_checkout_is_refused(folder: str) -> None:
    with pytest.raises(pytest.fail.Exception, match=REFUSED):
        LocalStorageBackend(str(CHECKOUT_UPLOADS)).save(f"{folder}/guard-refused/week.csv", b"a")
    assert not (CHECKOUT_UPLOADS / folder / "guard-refused").exists()


@pytest.mark.parametrize(
    "change",
    [
        lambda f, own: f.write_bytes(b"{}"),
        lambda f, own: f.unlink(),
        lambda f, own: shutil.copyfile(own, f),
        lambda f, own: shutil.rmtree(f.parents[1]),
        lambda f, own: shutil.rmtree(f.parents[2]),
        lambda f, own: (f.parent / "new").mkdir(),
    ],
    ids="write delete copy rmtree rmtree-above mkdir".split(),
)
def test_a_stored_upload_cannot_be_changed(tmp_path: Path, change) -> None:
    """On a folder of the same shape, so the live files are never at stake."""
    building = tmp_path / "building"
    (building / "imports/abc").mkdir(parents=True)
    (building / "imports/abc/week.csv").write_bytes(b"live")
    own = tmp_path / "own.csv"
    own.write_bytes(b"own")
    storage = tmp_path / "main/apps/api/storage"
    storage.mkdir(parents=True)
    shutil.move(building, storage / "uploads")
    stored = storage / "uploads/imports/abc/week.csv"
    with pytest.raises(pytest.fail.Exception, match=REFUSED):
        change(stored, own)
    assert stored.read_bytes() == b"live"
    assert [p.name for p in stored.parent.iterdir()] == ["week.csv"]
