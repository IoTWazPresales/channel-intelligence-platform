"""Read sell-through file headers in a child process, off the API's interpreter (job 1702).

Parsing a workbook is pure Python: in a thread it still holds the API's GIL, and /health stalled
past 1 s while the column-mapping preview read an 11 MB file. The API writes the upload to a
temporary file and a child process reads it; only the headers, the examples and the grouping
signature come back. The DB work (layout match, detected mapping) stays in the API.
"""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
import shutil
import tempfile
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Two children: an upload and a preview (or two previews) at once. Each holds pandas in memory.
PREVIEW_PROCESSES = 2
# One file read never takes this long (the 50,000-row cap reads an 11 MB workbook in seconds).
PREVIEW_TIMEOUT_S = 600.0

_pool: ProcessPoolExecutor | None = None
_pool_lock = threading.Lock()


# --- child process side (module-level functions: picklable under spawn) -------------------------


def worksheet_names(path: str, filename: str, _expected: dict[str, Any]) -> dict[str, list[str]]:
    import pandas as pd
    from app.services.imports.parsers.customer_sell_through_flat import _excel_engine_for_filename

    if filename.lower().endswith(".csv"):
        return {"sheets": ["Sheet1"]}
    engine = _excel_engine_for_filename(filename)
    if engine is None:
        raise ValueError("Choose a CSV or Excel workbook.")
    with pd.ExcelFile(path, engine=engine) as book:
        return {"sheets": list(book.sheet_names)}


def preview_file(path: str, filename: str, expected_columns: dict[str, Any], sheet_name: str | None = None) -> dict[str, Any]:
    """Column-mapping preview of one stored file: headers + examples, and its grouping signature."""
    from app.services.imports.cst_batch import normalized_cst_header_signature
    from app.services.imports.cst_layouts import sniff_preview

    raw = Path(path).read_bytes()
    return {
        "signature": list(normalized_cst_header_signature(filename, raw, sheet_name=sheet_name)),
        "sniff": sniff_preview(filename, raw, expected_columns, sheet_name=sheet_name),
    }


def upload_columns(
    path: str, filename: str, expected_columns: dict[str, Any], sheet_name: str | None = None
) -> dict[str, Any] | None:
    """Upload layout match of one stored file: the columns from the top of the file."""
    from app.services.imports.cst_layouts import SNIFF_MAX_ROWS, sniff_columns

    raw = Path(path).read_bytes()
    return sniff_columns(filename, raw, expected_columns, max_rows=SNIFF_MAX_ROWS, sheet_name=sheet_name)


# --- API side -----------------------------------------------------------------------------------


def _get_pool() -> ProcessPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            # spawn on every OS: a fork of the API would copy its threads, sockets and DB pools.
            _pool = ProcessPoolExecutor(
                max_workers=PREVIEW_PROCESSES, mp_context=multiprocessing.get_context("spawn")
            )
        return _pool


def _drop_pool(broken: ProcessPoolExecutor) -> None:
    global _pool
    with _pool_lock:
        if _pool is broken:
            _pool = None
    broken.shutdown(wait=False, cancel_futures=True)


async def run_in_child(fn: Any, *args: Any) -> Any:
    """Run ``fn(*args)`` in the preview process pool without blocking the event loop."""
    pool = _get_pool()
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(loop.run_in_executor(pool, fn, *args), PREVIEW_TIMEOUT_S)
    except BrokenProcessPool:
        logger.exception("cst_file_preview: child process died; the pool is recreated on next use")
        _drop_pool(pool)
        raise


def write_temp_files(files: list[tuple[str, bytes]]) -> tuple[str, list[str]]:
    """Write the uploaded files to a new temporary folder; returns (folder, path per file)."""
    folder = tempfile.mkdtemp(prefix="cip-cst-read-")
    paths: list[str] = []
    for i, (filename, raw) in enumerate(files):
        p = Path(folder) / f"{i}{Path(filename).suffix.lower()}"
        p.write_bytes(raw)
        paths.append(str(p))
    return folder, paths


def remove_temp_folder(folder: str) -> None:
    shutil.rmtree(folder, ignore_errors=True)


def read_error(exc: BaseException) -> str:
    """Why a file's read failed, in words for the upload dialog (no file content)."""
    if isinstance(exc, TimeoutError):
        return f"reading it took longer than {int(PREVIEW_TIMEOUT_S)} s"
    if isinstance(exc, BrokenProcessPool):
        return "the process reading it stopped (the file may be too large)"
    return f"the reader failed ({type(exc).__name__})"


async def read_in_child(
    fn: Any, files: list[tuple[str, bytes]], expected_columns: dict[str, Any], *args: Any
) -> list[dict[str, Any] | None]:
    """``fn(path, filename, expected_columns)`` for every file in child processes.

    One result per file, in the order of ``files`` (two files may share a name). A file whose read
    fails, times out or kills its process gets ``{"error": reason}``; the other files keep theirs.
    """
    folder, paths = await asyncio.to_thread(write_temp_files, files)
    try:
        results = await asyncio.gather(
            *(
                run_in_child(fn, path, name, expected_columns, *args)
                for path, (name, _raw) in zip(paths, files, strict=True)
            ),
            return_exceptions=True,
        )
    finally:
        await asyncio.to_thread(remove_temp_folder, folder)
    out: list[dict[str, Any] | None] = []
    for (name, _raw), result in zip(files, results, strict=True):
        if isinstance(result, BaseException):
            if not isinstance(result, Exception):
                raise result  # cancellation and interpreter exit are not a file's fault
            logger.warning("cst_file_preview: reading %r failed: %r", name, result)
            out.append({"error": read_error(result)})
        else:
            out.append(result)
    return out
