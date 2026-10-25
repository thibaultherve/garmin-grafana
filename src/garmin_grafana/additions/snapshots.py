"""Daily snapshots, and the fields this fork adds to upstream's measurements.

- `HRZones` and `PowerZones`: the zones Garmin uses today. Garmin keeps no history of them, so
  one snapshot is written per fetch cycle, dated the last day the cycle fetched.
- `HRVStatus`: the summary of the HRV response upstream already fetches, and drops.
- `HeatAltitudeAcclimation`: from the training-status response upstream already fetches.
- Extra fields on upstream's own points: `ActivitySummary.trainingEffectLabel`, and the monthly
  load balance on `TrainingStatus`. They go on the same series and timestamp as upstream's point,
  so InfluxDB merges them into it.

⚠️ The types are the ones already stored in production (`schema.json`): the loads and the zones
are floats even when Garmin sends an integer, the HRV and acclimation figures are integers. A
write with another type is dropped by InfluxDB, and only logged.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from garmin_grafana.additions.points import measured, point

POWER_ZONE_SPORTS = ("RUNNING",)
HR_ZONE_FIELDS = (
    ("restingHeartRateUsed", "restingHeartRate"),
    ("lactateThresholdHeartRateUsed", "lactateThresholdHeartRate"),
    ("maxHeartRateUsed", "maxHeartRate"),
    ("zone1Floor", "zone1Floor"),
    ("zone2Floor", "zone2Floor"),
    ("zone3Floor", "zone3Floor"),
    ("zone4Floor", "zone4Floor"),
    ("zone5Floor", "zone5Floor"),
)
POWER_ZONE_FIELDS = ("functionalThresholdPower", "zone1Floor", "zone2Floor", "zone3Floor", "zone4Floor", "zone5Floor")
MONTHLY_LOADS = (
    "monthlyLoadAerobicLow", "monthlyLoadAerobicHigh", "monthlyLoadAnaerobic",
    "monthlyLoadAerobicLowTargetMin", "monthlyLoadAerobicLowTargetMax",
    "monthlyLoadAerobicHighTargetMin", "monthlyLoadAerobicHighTargetMax",
    "monthlyLoadAnaerobicTargetMin", "monthlyLoadAnaerobicTargetMax",
)


def _midnight(day: str) -> datetime:
    return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def zones(garmin: Any, day: str, tags: dict[str, Any]) -> list[dict[str, Any]]:
    """Today's heart-rate zones per sport profile, and running power zones, dated `day`."""
    points = []
    try:
        for entry in garmin.get_heart_rate_zones() or []:
            fields = {dst: measured(entry.get(src)) for src, dst in HR_ZONE_FIELDS}
            if entry.get("trainingMethod") is not None:
                fields["trainingMethod"] = str(entry["trainingMethod"])
            if any(v is not None for v in fields.values()):
                points.append(point("HRZones", _midnight(day), {**tags, "sport": entry.get("sport", "DEFAULT")}, fields))
    except Exception as err:  # a snapshot that fails must not stop the cycle
        logging.warning(f"Failed to fetch HR zones: {err}")
    for sport in POWER_ZONE_SPORTS:
        try:
            data = garmin.get_power_zones_for_sport(sport) or {}
            fields = {name: measured(data.get(name)) for name in POWER_ZONE_FIELDS}
            if any(v is not None for v in fields.values()):
                points.append(point("PowerZones", _midnight(day), {**tags, "sport": sport}, fields))
        except Exception as err:
            logging.warning(f"Failed to fetch Power zones for sport {sport}: {err}")
    return points


def hrv_status(hrv_response: dict[str, Any] | None, tags: dict[str, Any]) -> list[dict[str, Any]]:
    summary = (hrv_response or {}).get("hrvSummary") or {}
    if not summary.get("calendarDate"):
        return []
    baseline = summary.get("baseline") or {}
    fields = {
        "weeklyAvg": measured(summary.get("weeklyAvg"), int),
        "lastNightAvg": measured(summary.get("lastNightAvg"), int),
        "lastNight5MinHigh": measured(summary.get("lastNight5MinHigh"), int),
        "baselineLowUpper": measured(baseline.get("lowUpper"), int),
        "baselineBalancedLow": measured(baseline.get("balancedLow"), int),
        "baselineBalancedUpper": measured(baseline.get("balancedUpper"), int),
        "status": summary.get("status"),
    }
    if not any(v is not None for v in fields.values()):
        return []
    return [point("HRVStatus", _midnight(summary["calendarDate"]), tags, fields)]


def heat_altitude(training_status: dict[str, Any] | None, tags: dict[str, Any]) -> list[dict[str, Any]]:
    data = ((training_status or {}).get("mostRecentVO2Max") or {}).get("heatAltitudeAcclimation") or {}
    if not data.get("calendarDate"):
        return []
    altitude = data.get("currentAltitude")
    fields = {
        "heatAcclimationPercentage": measured(data.get("heatAcclimationPercentage"), int),
        "previousHeatAcclimationPercentage": measured(data.get("previousHeatAcclimationPercentage"), int),
        "heatTrend": data.get("heatTrend"),
        "altitudeAcclimation": measured(data.get("altitudeAcclimation"), int),
        "previousAltitudeAcclimation": measured(data.get("previousAltitudeAcclimation"), int),
        "altitudeTrend": data.get("altitudeTrend"),
        # An altitude can be below sea level: only a missing value is dropped.
        "currentAltitude": int(altitude) if isinstance(altitude, (int, float)) else None,
        "acclimationPercentage": measured(data.get("acclimationPercentage"), int),
    }
    if not any(v is not None for v in fields.values()):
        return []
    return [point("HeatAltitudeAcclimation", _midnight(data["calendarDate"]), tags, fields)]


def training_status_fields(training_status: dict[str, Any] | None, device_id: Any) -> dict[str, Any]:
    """The monthly load balance of one device, to merge into upstream's `TrainingStatus` point."""
    balance = ((training_status or {}).get("mostRecentTrainingLoadBalance") or {}).get(
        "metricsTrainingLoadBalanceDTOMap") or {}
    device = balance.get(str(device_id)) or {}
    fields: dict[str, Any] = {name: measured(device.get(name)) for name in MONTHLY_LOADS}
    fields["trainingBalanceFeedbackPhrase"] = device.get("trainingBalanceFeedbackPhrase")
    return fields


def activity_summary_fields(activity: dict[str, Any]) -> dict[str, Any]:
    """Garmin's training-effect label, to merge into upstream's `ActivitySummary` point."""
    return {"trainingEffectLabel": activity.get("trainingEffectLabel")}
