"""Compare two run_cst_timing.py hash files: staged rows and candidates. Usage: compare_hashes.py <a> <b>"""
import json
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[3] / ".tmp" / "import_speed"


def load(label):
    return json.loads((OUT / f"cst_{label}_hashes.json").read_text())


a, b = load(sys.argv[1]), load(sys.argv[2])
total = 0
for part in sorted(set(a) | set(b)):
    x, y = a.get(part, {}), b.get(part, {})
    if not isinstance(x, dict):
        print(f"{part}: {x!r} vs {y!r}")
        continue
    only_a = sorted(set(x) - set(y))
    only_b = sorted(set(y) - set(x))
    changed = sorted(k for k in set(x) & set(y) if x[k] != y[k])
    n = len(only_a) + len(only_b) + len(changed)
    total += n
    print(f"{part}: {len(x)} vs {len(y)} keys; only in {sys.argv[1]}={len(only_a)} only in {sys.argv[2]}={len(only_b)} differing={len(changed)}")
    for k in (only_a + only_b + changed)[:5]:
        print("   e.g.", k)
print("DIFFERENCES", total)


def _canon(v):
    """Lists sorted by their JSON text: order-free comparison."""
    if isinstance(v, dict):
        return {k: _canon(x) for k, x in v.items()}
    if isinstance(v, list):
        return sorted((_canon(x) for x in v), key=lambda x: json.dumps(x, sort_keys=True, default=str))
    return v


ca, cb = a.get("candidate_json", {}), b.get("candidate_json", {})
order_only = [k for k in set(ca) & set(cb) if ca[k] != cb[k]
              and _canon(json.loads(ca[k])) == _canon(json.loads(cb[k]))]
content = [k for k in set(ca) & set(cb) if ca[k] != cb[k] and k not in order_only]
print(f"candidates differing only in list order: {len(order_only)}; differing in content: {len(content)}")
for k in content[:5]:
    print("   content diff:", k)
