"""Summarise db_call log lines (see db_timing.py), slowest total event-loop time first.

    ssh whiz 'journalctl -t whizvoice --since "24 hours ago" --no-pager' | venv/bin/python scripts/db_timing_summary.py
"""
import math
import re
import sys
from typing import Dict, Iterable, List

_LINE = re.compile(r"db_call method=(\S+) target=(\S+) ms=(\d+) on_loop=(True|False)")


def _p50(values: List[int]) -> int:
    middle = len(values) // 2
    if len(values) % 2:
        return values[middle]
    return (values[middle - 1] + values[middle]) // 2


def _p95(values: List[int]) -> int:
    return values[math.ceil(0.95 * len(values)) - 1]


def summarize(lines: Iterable[str]) -> Dict[str, Dict[str, int]]:
    """Per "METHOD target": count, p50, p95 and max in ms, and the ms spent blocking the event loop."""
    durations: Dict[str, List[int]] = {}
    loop_ms: Dict[str, int] = {}
    for line in lines:
        match = _LINE.search(line)
        if not match:
            continue
        method, target, ms, on_loop = match.groups()
        key = f"{method} {target}"
        durations.setdefault(key, []).append(int(ms))
        loop_ms[key] = loop_ms.get(key, 0) + (int(ms) if on_loop == "True" else 0)
    rows = {}
    for key, values in durations.items():
        values.sort()
        rows[key] = {"count": len(values), "p50": _p50(values), "p95": _p95(values), "max": values[-1], "loop_ms": loop_ms[key]}
    return rows


def main() -> None:
    rows = summarize(sys.stdin)
    if not rows:
        print("No db_call lines found.")
        return
    width = max(len(key) for key in rows)
    print(f"{'call'.ljust(width)}  {'count':>6}  {'p50':>6}  {'p95':>6}  {'max':>6}  {'on loop, ms':>12}")
    for key, row in sorted(rows.items(), key=lambda item: -item[1]["loop_ms"]):
        print(f"{key.ljust(width)}  {row['count']:>6}  {row['p50']:>6}  {row['p95']:>6}  {row['max']:>6}  {row['loop_ms']:>12}")
    total_calls = sum(row["count"] for row in rows.values())
    total_loop_ms = sum(row["loop_ms"] for row in rows.values())
    print(f"{'total'.ljust(width)}  {total_calls:>6}  {'':>6}  {'':>6}  {'':>6}  {total_loop_ms:>12}")


if __name__ == "__main__":
    main()
