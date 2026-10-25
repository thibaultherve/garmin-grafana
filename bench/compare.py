"""Compare what two versions of the fetcher wrote, measurement by measurement.

    python -m bench.compare --influx localhost:8086 --old bench_old --new bench_new

A point is identified the way InfluxDB identifies it: measurement, tag set and timestamp. For each
measurement the comparison lists the points only one side wrote and, for the points both wrote,
the fields only one side has and the fields whose values differ.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import requests

#: Written at startup with the current time: it says the connection works, not what was fetched.
IGNORED = {"DemoPoint"}
#: Each side writes its own database's name into this tag.
IGNORED_TAGS = {"Database_Name"}

Key = tuple[str, tuple[tuple[str, str], ...], int]


@dataclass
class Difference:
    only_old: int = 0
    only_new: int = 0
    fields_only_old: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    fields_only_new: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    fields_changed: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    examples: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.only_old or self.only_new or self.fields_only_old or self.fields_only_new
                    or self.fields_changed)

    def as_dict(self) -> dict[str, Any]:
        return {
            "only_old": self.only_old, "only_new": self.only_new,
            "fields_only_old": dict(self.fields_only_old), "fields_only_new": dict(self.fields_only_new),
            "fields_changed": dict(self.fields_changed),
        }


def _query(influx: str, db: str, q: str) -> list[dict[str, Any]]:
    response = requests.get(f"http://{influx}/query", params={"db": db, "q": q, "epoch": "ns"}, timeout=120)
    response.raise_for_status()
    return response.json()["results"][0].get("series", [])


def measurements(influx: str, db: str) -> set[str]:
    return {row[0] for series in _query(influx, db, "SHOW MEASUREMENTS") for row in series["values"]}


def points(influx: str, db: str, measurement: str) -> dict[Key, dict[str, Any]]:
    out: dict[Key, dict[str, Any]] = {}
    for series in _query(influx, db, f'SELECT * FROM "{measurement}" GROUP BY *'):
        tags = tuple(sorted((k, v) for k, v in (series.get("tags") or {}).items()
                            if v != "" and k not in IGNORED_TAGS))
        columns = series["columns"]
        for row in series["values"]:
            values = dict(zip(columns, row))
            time = values.pop("time")
            out[(measurement, tags, time)] = {k: v for k, v in values.items() if v is not None}
    return out


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return a == b


def compare(influx: str, old: str, new: str) -> dict[str, Difference]:
    report: dict[str, Difference] = {}
    for measurement in sorted((measurements(influx, old) | measurements(influx, new)) - IGNORED):
        before, after = points(influx, old, measurement), points(influx, new, measurement)
        diff = Difference()
        for key in before.keys() - after.keys():
            diff.only_old += 1
            if len(diff.examples) < 3:
                diff.examples.append(f"only old: {key[1]} @ {key[2]}")
        for key in after.keys() - before.keys():
            diff.only_new += 1
            if len(diff.examples) < 3:
                diff.examples.append(f"only new: {key[1]} @ {key[2]}")
        for key in before.keys() & after.keys():
            a, b = before[key], after[key]
            for name in a.keys() - b.keys():
                diff.fields_only_old[name] += 1
            for name in b.keys() - a.keys():
                diff.fields_only_new[name] += 1
            for name in a.keys() & b.keys():
                if not _same(a[name], b[name]):
                    diff.fields_changed[name] += 1
                    if len(diff.examples) < 6:
                        diff.examples.append(f"{name}: {a[name]!r} -> {b[name]!r}")
        if not diff.empty:
            report[measurement] = diff
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--influx", required=True)
    parser.add_argument("--old", required=True)
    parser.add_argument("--new", required=True)
    args = parser.parse_args(argv)
    report = compare(args.influx, args.old, args.new)
    for measurement, diff in report.items():
        print(f"{measurement}: {json.dumps(diff.as_dict())}")
        for example in diff.examples:
            print(f"    {example}")
    if not report:
        print("no difference")
    return 0


if __name__ == "__main__":
    sys.exit(main())
