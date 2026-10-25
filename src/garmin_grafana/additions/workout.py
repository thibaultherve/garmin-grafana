"""The structured workout, read from the activity's FIT file.

- `ActivityLap` gets three fields from the FIT lap: `Intensity`, `LapTrigger` and `WktStepIndex`,
  the step of the workout the lap ran under.
- `WorkoutStep`: one point per executed step, with what the step prescribed. A step repeated by
  the workout (3 × 12 min) is executed three times and gets three points, each at its own start.
- `WorkoutTarget`: one point per recorded second inside a step, with the step's target band and
  the step's averages, for the prescribed-versus-actual overlay of the dashboards.

An occurrence of a step is a run of consecutive laps under the same step: an auto-lap that cuts a
20-minute warm-up in two is still one warm-up. A step no lap ran under (a repeat's controller) is
never written: it has no time of its own, and would land on another step's point.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from garmin_grafana.additions.points import point, purge

MEASUREMENTS = ("WorkoutStep", "WorkoutTarget")
#: Below this speed a second is a pause, and would pull the step's average pace toward zero.
MOVING_SPEED = 0.5


def _number(value: Any) -> int | float | None:
    """A FIT value as a number, or `None`: fitparse turns some raw values into words
    (`'bpm_offset'` for a heart-rate target of 100, `'mask'` for an index of 4095)."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _step_index(lap: dict[str, Any]) -> int | None:
    value = _number(lap.get("wkt_step_index"))
    return int(value) if value is not None else None


def lap_fields(lap: dict[str, Any]) -> dict[str, Any]:
    """The workout linkage of one FIT lap, to merge into upstream's `ActivityLap` point."""
    return {
        "Intensity": str(lap["intensity"]) if lap.get("intensity") is not None else None,
        "LapTrigger": str(lap["lap_trigger"]) if lap.get("lap_trigger") is not None else None,
        "WktStepIndex": _step_index(lap),
    }


def refresh(client: Any, start: datetime, activity_type: str, activity_id: Any, laps: list[dict[str, Any]],
            records: list[dict[str, Any]], steps: list[dict[str, Any]], tags: dict[str, Any]) -> list[dict[str, Any]]:
    """The activity's workout points, its previous ones deleted; nothing if anything fails.

    Never raises: the activity's GPS, laps and summary must be written even when its workout
    cannot be read. `client` is `None` when the database cannot delete (InfluxDB 3).
    """
    try:
        out = points(start, activity_type, activity_id, laps, records, steps, tags)
        if client is not None:
            purge(client, MEASUREMENTS, tags["ActivitySelector"])
        return out
    except Exception as err:
        logging.warning(f"Workout of activity {activity_id} skipped: {err}")
        return []


@dataclass
class Occurrence:
    step: int
    start: datetime
    end: datetime


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc)


def occurrences(laps: list[dict[str, Any]]) -> list[Occurrence]:
    out: list[Occurrence] = []
    ordered = sorted((lap for lap in laps if lap.get("start_time") is not None and _step_index(lap) is not None),
                     key=lambda lap: lap["start_time"])
    for lap in ordered:
        step = _step_index(lap)
        start = _utc(lap["start_time"])
        end = start + timedelta(seconds=lap.get("total_elapsed_time") or 0)
        if out and out[-1].step == step:
            out[-1].end = max(out[-1].end, end)
            continue
        out.append(Occurrence(step, start, end))
    return out


def _bounds(step: dict[str, Any], kind: str) -> tuple[int | None, int | None]:
    """A step's target band for one metric, or nothing when the step targets another one.

    Garmin re-encodes the workout before the download: the bounds sit either in the metric's own
    field or in the generic `custom_target_value_*`, and a power is offset by 1000 only when it is
    at least 1000.
    """
    target = str(step.get("target_type") or "")
    if (kind == "hr" and target != "heart_rate") or (kind == "cadence" and target != "cadence") \
            or (kind == "power" and "power" not in target):
        return None, None
    own = {"hr": "custom_target_heart_rate", "cadence": "custom_target_cadence", "power": "custom_target_power"}[kind]
    out = []
    for side in ("low", "high"):
        value = _number(step.get(f"{own}_{side}"))
        if value is None:
            value = _number(step.get(f"custom_target_value_{side}"))
        if value is None or value <= 0:
            out.append(None)
        elif kind == "power" and value >= 1000:
            out.append(int(value - 1000))
        else:
            out.append(int(value))
    return out[0], out[1]


def points(start: datetime, activity_type: str, activity_id: Any, laps: list[dict[str, Any]],
           records: list[dict[str, Any]], steps: list[dict[str, Any]], tags: dict[str, Any]) -> list[dict[str, Any]]:
    if not steps:
        return []
    by_index = {step["message_index"]: step for step in steps if step.get("message_index") is not None}
    runs = occurrences(laps)
    out = []
    for run in runs:
        step = by_index.get(run.step)
        if step is None:
            continue
        low, high = _bounds(step, "hr")
        duration = step.get("duration_time")
        if duration is None:
            duration = step.get("duration_value")
        out.append(point("WorkoutStep", run.start, tags, {
            "ActivityName": activity_type,
            "Activity_ID": activity_id,
            "StepIndex": int(run.step),
            "IntensityType": str(step["intensity"]) if step.get("intensity") is not None else None,
            "DurationType": str(step["duration_type"]) if step.get("duration_type") is not None else None,
            "DurationValueS": float(duration) if duration is not None else None,
            "TargetType": str(step["target_type"]) if step.get("target_type") is not None else None,
            "TargetHRZone": int(step["target_hr_zone"]) if step.get("target_hr_zone") is not None else None,
            "TargetLowBPM": low,
            "TargetHighBPM": high,
            "TargetLowRPM": _bounds(step, "cadence")[0],
            "TargetHighRPM": _bounds(step, "cadence")[1],
            "StepStartOffsetS": (run.start - start).total_seconds(),
            "StepActualDurationS": (run.end - run.start).total_seconds(),
            "Notes": str(step["notes"])[:500] if step.get("notes") else None,
        }))
    # A zero-length lap holds no second: the target band is built without it.
    lasting = occurrences([lap for lap in laps if (lap.get("total_elapsed_time") or 0) > 0])
    out += _targets(start, lasting, by_index, records, tags)
    return out


def _value(record: dict[str, Any], *names: str) -> Any:
    for name in names:
        if record.get(name) is not None:
            return record[name]
    return None


def _targets(start: datetime, runs: list[Occurrence], by_index: dict[int, dict[str, Any]], records: list[dict[str, Any]],
             tags: dict[str, Any]) -> list[dict[str, Any]]:
    if not runs:
        return []
    spans = [((run.start - start).total_seconds(), (run.end - start).total_seconds()) for run in runs]
    timed = [(record, (_utc(record["timestamp"]) - start).total_seconds())
             for record in records if record.get("timestamp") is not None]

    def run_of(offset: float) -> int | None:
        return next((k for k, (lo, hi) in enumerate(spans) if lo <= offset < hi), None)

    sums = [{name: [0.0, 0] for name in ("hr", "pwr", "cad", "stride", "vr", "alt", "spd")} for _ in runs]
    for record, offset in timed:
        k = run_of(offset)
        if k is None:
            continue
        values = {
            "hr": record.get("heart_rate"), "pwr": record.get("power"), "cad": record.get("cadence"),
            "stride": record.get("step_length"), "vr": record.get("vertical_ratio"),
            "alt": _value(record, "enhanced_altitude", "altitude"), "spd": _value(record, "enhanced_speed", "speed"),
        }
        for name, value in values.items():
            floor = MOVING_SPEED if name == "spd" else 0
            if value is not None and (name == "alt" or value > floor):
                sums[k][name][0] += float(value)
                sums[k][name][1] += 1
    means = [{name: (total / count if count else None) for name, (total, count) in acc.items()} for acc in sums]

    out = []
    for record, offset in timed:
        k = run_of(offset)
        if k is None:
            continue
        step = by_index.get(runs[k].step) or {}
        hr, pwr, cad = _bounds(step, "hr"), _bounds(step, "power"), _bounds(step, "cadence")
        mean = means[k]
        out.append(point("WorkoutTarget", _utc(record["timestamp"]), tags, {
            "TargetLowBPM": hr[0], "TargetHighBPM": hr[1],
            "TargetLowW": pwr[0], "TargetHighW": pwr[1],
            "TargetLowRPM": cad[0], "TargetHighRPM": cad[1],
            "DurationSeconds": offset,
            "StepIndex": runs[k].step,
            "StepAvgHR": mean["hr"], "StepAvgPower": mean["pwr"], "StepAvgCadence": mean["cad"],
            "StepAvgStride": mean["stride"], "StepAvgVR": mean["vr"],
            "StepAvgAltitude": mean["alt"], "StepAvgSpeed": mean["spd"],
            # InfluxDB 1.x drops a row whose selected fields are all null: this one never is,
            # so a dashboard sees the null target and breaks its band there.
            "RowMarker": 1,
        }))
    return out
