"""Measure how clean the database is: duplicates, gaps and orphans, counted, never assumed.

    python -m garmin_grafana.tools.cleanliness [--host … --db …] [--json]

- **Duplicates**: an activity whose series exist twice in one measurement, under two `Device`
  tags. The tag follows the watch last synced, so a refetch after a change of device (or a manual
  activity, which Garmin files under `Default`) writes the activity a second time.
- **Gaps**: an activity with a GPS trace but no weather or no surface, or a summary with no
  evaluation, unless an `EnrichmentStatus` marker says why; an outdoor activity with a distance but
  no GPS trace.
- **Orphans**: data no code of this fork writes: Garmin's negative "no measurement" codes stored
  as stress, fields and measurements outside `schema.json`, series tagged by an earlier companion.
  Keys left in the index without any data are listed apart, as empty.

It only reads, and always exits 0: it is a measure, not a gate.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any

from garmin_grafana.additions import evaluation, terrain
from garmin_grafana.tools.readonly import ReadOnly, arguments, connect
from garmin_grafana.tools.typeguard import stored, written

#: Per-activity measurements, and one field every point of each carries.
ACTIVITY_PROBES = {
    "ActivityGPS": "DurationSeconds", "ActivityLap": "Index", "ActivitySession": "Index",
    "ActivitySummary": "activityType", "ActivitySurface": "length_m", "ActivityGrade": "avg_slope_pct",
    "ActivityTrack": "distance_m", "ActivityWeather": "duration_min", "WorkoutStep": "StepIndex",
    "WorkoutTarget": "RowMarker", "StrengthExerciseSet": "SetOrder", "StrengthHRZones": "ZoneNumber",
    "CyclingDynamics": "Activity_ID",
}
#: Written by upstream's code on paths the test bench does not replay, so absent from `schema.json`.
UPSTREAM_UNREPLAYED = {"BodyComposition", "ActivityLength", "LifestyleJournal", "BloodPressure", "Hydration",
                       "SolarIntensity", "DemoPoint"}
#: An earlier companion tagged its points with this key; nothing writes it any more.
COMPANION_TAG = "source"
INDOOR = ("indoor", "treadmill", "virtual")
EXAMPLES = 10


@dataclass
class Report:
    duplicates: dict[str, int] = field(default_factory=dict)
    duplicate_examples: list[str] = field(default_factory=list)
    gaps: dict[str, int] = field(default_factory=dict)
    gap_examples: list[str] = field(default_factory=list)
    marked: dict[str, int] = field(default_factory=dict)
    orphans: dict[str, int] = field(default_factory=dict)
    orphan_examples: list[str] = field(default_factory=list)
    #: Keys InfluxDB 1.x keeps in its index after their last point is gone. They hold no data and
    #: mislead no reader; only rewriting the measurement would remove them.
    empty: list[str] = field(default_factory=list)

    @property
    def totals(self) -> dict[str, int]:
        return {"duplicates": sum(self.duplicates.values()), "gaps": sum(self.gaps.values()),
                "orphans": sum(self.orphans.values())}


def _grouped(db: ReadOnly, q: str) -> list[tuple[dict[str, str], dict[str, Any]]]:
    out = []
    for (_, tags), rows in db.query(q).items():
        for row in rows:
            out.append((tags or {}, row))
    return out


def _selectors_with(db: ReadOnly, measurement: str, probe: str) -> set[str]:
    rows = _grouped(db, f'SELECT count("{probe}") FROM "{measurement}" GROUP BY "ActivitySelector"')
    return {tags["ActivitySelector"] for tags, row in rows if tags.get("ActivitySelector") and row.get("count")}


def duplicates(db: ReadOnly, report: Report) -> None:
    for measurement, probe in ACTIVITY_PROBES.items():
        devices: dict[str, set[str]] = defaultdict(set)
        for tags, row in _grouped(db, f'SELECT count("{probe}") FROM "{measurement}" GROUP BY "ActivitySelector", "Device"'):
            if row.get("count") and tags.get("ActivitySelector"):
                devices[tags["ActivitySelector"]].add(tags.get("Device", ""))
        doubled = sorted(s for s, d in devices.items() if len(d) > 1)
        if doubled:
            report.duplicates[measurement] = len(doubled)
            report.duplicate_examples += [f"{measurement} {s}: {sorted(devices[s])}" for s in doubled[:EXAMPLES]]


def gaps(db: ReadOnly, report: Report) -> None:
    markers: dict[str, dict[str, str]] = defaultdict(dict)
    for tags, row in _grouped(db, 'SELECT last("status") FROM "EnrichmentStatus" GROUP BY "ActivitySelector", "Enrichment"'):
        markers[tags.get("Enrichment", "")][tags.get("ActivitySelector", "")] = row.get("last")
    traced_ids = {tags.get("ActivityID") for tags, row in
                  _grouped(db, 'SELECT count("Latitude") FROM "ActivityGPS" GROUP BY "ActivityID"') if row.get("count")}
    summaries = {tags.get("ActivitySelector"): tags.get("ActivityID") for tags, _ in
                 _grouped(db, 'SELECT count("activityType") FROM "ActivitySummary" GROUP BY "ActivitySelector", "ActivityID"')}
    outings = {tags.get("ActivitySelector") for tags, _ in _grouped(
        db, "SELECT count(\"activityType\") FROM \"ActivitySummary\" WHERE \"activityType\" != 'No Activity' "
            "GROUP BY \"ActivitySelector\"")}
    evaluated = set().union(*(_selectors_with(db, "ActivitySummary", f) for f in evaluation.FIELDS))
    # The weather is filed under the summary's selector, the terrain under the trace's own.
    expected = {
        "weather": ({s for s, id_ in summaries.items() if id_ in traced_ids},
                    _selectors_with(db, "ActivityWeather", "duration_min")),
        "surface": (_selectors_with(db, "ActivityGPS", "Latitude"), _selectors_with(db, "ActivitySurface", "length_m")),
        "evaluation": (outings, evaluated),
    }
    for kind, (wanted, done) in expected.items():
        missing = wanted - done
        for status in (markers[kind].get(s) for s in missing if s in markers[kind]):
            report.marked[f"{kind}:{status}"] = report.marked.get(f"{kind}:{status}", 0) + 1
        unmarked = sorted(s for s in missing if s not in markers[kind])
        if unmarked:
            report.gaps[f"no {kind}"] = len(unmarked)
            report.gap_examples += [f"no {kind}: {s}" for s in unmarked[:EXAMPLES]]
    # Matched by activity id: the GPS selector starts at the first record, which can come a few
    # seconds after the summary's start.
    outdoor_without_gps = []
    for tags, row in _grouped(db, 'SELECT "distance", "activityType" FROM "ActivitySummary" WHERE '
                                  '"activityType" != \'No Activity\' AND "distance" > 0 GROUP BY "ActivitySelector", "ActivityID"'):
        sport = row.get("activityType") or ""
        if terrain.wanted(sport) and not any(word in sport for word in INDOOR) and tags.get("ActivityID") not in traced_ids:
            outdoor_without_gps.append(tags.get("ActivitySelector", ""))
    if outdoor_without_gps:
        report.gaps["no GPS"] = len(outdoor_without_gps)
        report.gap_examples += [f"no GPS: {s}" for s in sorted(outdoor_without_gps)[:EXAMPLES]]


def orphans(db: ReadOnly, report: Report) -> None:
    rows = db.rows('SELECT count("stressLevel") FROM "StressIntraday" WHERE "stressLevel" < 0')
    if rows and rows[0].get("count"):
        report.orphans["negative stress"] = int(rows[0]["count"])
    schema, target = written(), stored(db)
    for measurement, fields in sorted(target.items()):
        if measurement not in schema:
            if measurement not in UPSTREAM_UNREPLAYED:
                report.orphans["unwritten measurements"] = report.orphans.get("unwritten measurements", 0) + 1
                report.orphan_examples.append(f"measurement {measurement}")
            continue
        for name in sorted(set(fields) - set(schema[measurement])):
            count = db.rows(f'SELECT count("{name}") FROM "{measurement}"')
            points = int(count[0]["count"]) if count else 0
            if points:
                report.orphans["unwritten fields"] = report.orphans.get("unwritten fields", 0) + 1
                report.orphan_examples.append(f"field {measurement}.{name} ({points} points)")
            else:
                report.empty.append(f"field {measurement}.{name}")
    for (measurement, _), rows in db.query(f'SHOW TAG VALUES WITH KEY = "{COMPANION_TAG}"').items():
        for row in rows:
            value = row["value"]
            data = db.rows(f"SELECT count(*) FROM \"{measurement}\" WHERE \"{COMPANION_TAG}\" = '{value}'")
            if data and any(v for k, v in data[0].items() if k != "time"):
                report.orphans["companion series"] = report.orphans.get("companion series", 0) + 1
                report.orphan_examples.append(f"series {measurement},{COMPANION_TAG}={row['value']}")
            else:
                report.empty.append(f"tag {measurement}.{COMPANION_TAG}={row['value']}")


def check(db: ReadOnly) -> Report:
    report = Report()
    duplicates(db, report)
    gaps(db, report)
    orphans(db, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    arguments(parser)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = check(connect(args))
    if args.json:
        print(json.dumps({**asdict(report), "totals": report.totals}, indent=2))
        return 0
    for title, counts, examples in (("Duplicates", report.duplicates, report.duplicate_examples),
                                    ("Gaps", report.gaps, report.gap_examples),
                                    ("Orphans", report.orphans, report.orphan_examples)):
        print(f"{title}: {sum(counts.values())} {json.dumps(counts)}")
        for example in examples:
            print(f"    {example}")
    print(f"Marked, not gaps: {json.dumps(report.marked)}")
    print(f"Empty keys, no data: {len(report.empty)}")
    for key in report.empty:
        print(f"    {key}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
