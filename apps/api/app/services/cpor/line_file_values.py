"""SRP and margin of a case line, or None when the imported file did not give them.

``cpor_case_line.srp`` and ``dealer_margin_pct`` cannot be empty, so a historical import stores 0
and names the column in ``source_snapshot_json.not_in_file``. A reader that shows, compares or
averages these figures must use these functions: that 0 is not a price.
"""

from __future__ import annotations

from typing import Any

SRP = "srp"
MARGIN = "dealer_margin_pct"


def not_in_file(line: Any) -> frozenset[str]:
    # The snapshot when it is already loaded (it may have just changed), else the light column.
    snap = getattr(line, "__dict__", {}).get("source_snapshot_json")
    raw = snap.get("not_in_file") if isinstance(snap, dict) else getattr(line, "not_in_file", None)
    return frozenset(raw) if isinstance(raw, (list, tuple)) else frozenset()


def _value(line: Any, name: str) -> float | None:
    raw = getattr(line, name, None)
    return None if raw is None or name in not_in_file(line) else float(raw)


def line_srp(line: Any) -> float | None:
    return _value(line, SRP)


def line_margin(line: Any) -> float | None:
    return _value(line, MARGIN)


def not_in_file_flags(line: Any) -> list[str]:
    missing = not_in_file(line)
    return [flag for name, flag in ((SRP, "srp_not_in_file"), (MARGIN, "margin_not_in_file")) if name in missing]


def mark_given(line: Any, names: set[str]) -> None:
    """A person entered these values: they are real now, whatever the file said."""
    missing = not_in_file(line)
    if missing & names:
        line.source_snapshot_json = {
            **(line.source_snapshot_json or {}),
            "not_in_file": sorted(missing - names),
        }


def line_rate(line: Any, case_rate: Any) -> Any:
    """The case rate. A case whose rows differ has none: then the rate of the line's own rows."""
    if case_rate is not None:
        return case_rate
    snap = getattr(line, "source_snapshot_json", None)
    return snap.get("file_rate") if isinstance(snap, dict) else None


def split_file_marks(line: Any) -> dict[str, Any] | None:
    """The marks a copy of this line needs, or None when the file gave both figures."""
    missing = sorted(not_in_file(line))
    if not missing:
        return None
    snap = line.source_snapshot_json or {}
    return {"not_in_file": missing, "file_rate": snap.get("file_rate")}
