"""Write `schema.json`, the fields the fork writes and their types, from a bench database.

    python -m bench.schema --influx localhost:8086 --db bench_new

The replayed fixtures exercise the paths this athlete's selection runs on recent outings. What
they do not reach is declared here: the additions' fields with the type their code casts to, and
upstream fields that only older or rarer outings fill, with the type production holds for them.
"""

from __future__ import annotations

import argparse
import json
import sys

import requests

from garmin_grafana.tools.typeguard import SCHEMA

#: Fields the additions can write that the recorded outings never reach.
DECLARED = {
    "WorkoutStep": {"TargetLowRPM": "integer", "TargetHighRPM": "integer", "TargetLowBPM": "integer",
                    "TargetHighBPM": "integer", "TargetHRZone": "integer", "Notes": "string"},
    "WorkoutTarget": {"TargetLowBPM": "integer", "TargetHighBPM": "integer",
                      "TargetLowW": "integer", "TargetHighW": "integer", "TargetLowRPM": "integer",
                      "TargetHighRPM": "integer", "StepAvgPower": "float"},
    "EnrichmentStatus": {"status": "string", "attempts": "integer", "detail": "string", "last_attempt_s": "integer"},
    "HeatAltitudeAcclimation": {"altitudeTrend": "string"},
    # Upstream, filled by older or rarer outings: the TCX fallback, swims, a cycling VO2max.
    "ActivityGPS": {"lap": "integer"},
    "ActivityLap": {"Avg_Speed": "float", "Cycles": "integer", "Moving_Duration": "float"},
    "ActivitySummary": {"description": "string"},
    "VO2_Max": {"VO2_max_value_cycling": "float"},
}


def fields(influx: str, db: str) -> dict[str, dict[str, str]]:
    response = requests.get(f"http://{influx}/query", params={"db": db, "q": "SHOW FIELD KEYS"}, timeout=30)
    response.raise_for_status()
    out: dict[str, dict[str, str]] = {}
    for series in response.json()["results"][0].get("series", []):
        if series["name"] == "DemoPoint":
            continue
        out[series["name"]] = {key: kind for key, kind in series["values"]}
    for measurement, declared in DECLARED.items():
        out.setdefault(measurement, {}).update({k: v for k, v in declared.items() if k not in out[measurement]})
    return {m: dict(sorted(f.items())) for m, f in sorted(out.items())}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--influx", required=True)
    parser.add_argument("--db", required=True)
    args = parser.parse_args(argv)
    SCHEMA.write_text(json.dumps(fields(args.influx, args.db), indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
