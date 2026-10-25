"""`ActivityWeather`: the weather an outdoor activity ran in, from the Open-Meteo archive.

One point per activity, at its start, with the weather at the start position sampled three times:
at the start (fields unprefixed), halfway (`mid_`) and at the end (`end_`). Each sample carries a
WBGT estimate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import requests

from garmin_grafana.additions.points import point

OPEN_METEO_URL = "https://archive-api.open-meteo.com/v1/archive"
HOURLY = {
    "temperature_c": "temperature_2m",
    "humidity_pct": "relative_humidity_2m",
    "dew_point_c": "dew_point_2m",
    "apparent_temp_c": "apparent_temperature",
    "wind_speed_kmh": "wind_speed_10m",
    "wind_gust_kmh": "wind_gusts_10m",
    "wind_direction_deg": "wind_direction_10m",
    "precipitation_mm": "precipitation",
    "cloud_cover_pct": "cloud_cover",
    "pressure_hpa": "pressure_msl",
    "solar_radiation_wm2": "shortwave_radiation",
}
#: When Garmin gives no duration, the samples still span a plausible outing.
DEFAULT_DURATION_S = 3600


class WeatherUnavailable(Exception):
    """Open-Meteo did not answer, or answered without data: worth trying again later."""


@dataclass(frozen=True)
class Outing:
    selector: str
    start: datetime
    lat: float
    lon: float
    duration_s: float
    tags: dict[str, Any]


def wbgt(temp_c: float, humidity_pct: float, solar_wm2: float | None = None, wind_kmh: float | None = None) -> float:
    """Outdoor WBGT estimate: Stull's (2011) wet-bulb, then a bounded sun term.

    The shade part (0.7 × wet-bulb + 0.3 × air) is never above the air temperature; the sun adds
    up to 4 °C in strong radiation, damped by wind. Without radiation it is a shade WBGT.
    """
    rh = max(1.0, min(100.0, humidity_pct))
    tw = (temp_c * math.atan(0.151977 * math.sqrt(rh + 8.313659))
          + math.atan(temp_c + rh) - math.atan(rh - 1.676331)
          + 0.00391838 * rh ** 1.5 * math.atan(0.023101 * rh) - 4.686035)
    sun = min(4.0, 0.0045 * (solar_wm2 if solar_wm2 is not None else 0.0)) / (1.0 + 0.30 * ((wind_kmh or 0.0) / 3.6))
    return round(0.7 * tw + 0.3 * temp_c + sun, 1)


def _sample(hourly: dict[str, Any], hour: str, prefix: str) -> dict[str, float]:
    """The fields of one hourly slot, or of the first one after it when it is missing."""
    times = hourly.get("time", [])
    if not times:
        return {}
    index = times.index(hour) if hour in times else next((i for i, t in enumerate(times) if t >= hour), len(times) - 1)

    def value(key: str) -> float | None:
        column = hourly.get(key, [])
        return float(column[index]) if index < len(column) and column[index] is not None else None

    fields = {prefix + name: value(key) for name, key in HOURLY.items()}
    fields = {name: v for name, v in fields.items() if v is not None}
    temp, humidity = value("temperature_2m"), value("relative_humidity_2m")
    if temp is not None and humidity is not None:
        fields[prefix + "wbgt_estimated"] = float(wbgt(temp, humidity, value("shortwave_radiation"), value("wind_speed_10m")))
    return fields


def weather_point(outing: Outing) -> dict[str, Any]:
    duration = outing.duration_s or DEFAULT_DURATION_S
    middle = outing.start + timedelta(seconds=duration / 2)
    end = outing.start + timedelta(seconds=duration)
    try:
        response = requests.get(OPEN_METEO_URL, params={
            "latitude": round(outing.lat, 4),
            "longitude": round(outing.lon, 4),
            "start_date": outing.start.strftime("%Y-%m-%d"),
            "end_date": end.strftime("%Y-%m-%d"),
            "hourly": ",".join(HOURLY.values()),
            "timezone": "UTC",
        }, timeout=30)
        response.raise_for_status()
        hourly = response.json().get("hourly", {})
    except (requests.RequestException, ValueError) as err:
        raise WeatherUnavailable(str(err)) from err
    fields: dict[str, Any] = {}
    for moment, prefix in ((outing.start, ""), (middle, "mid_"), (end, "end_")):
        fields.update(_sample(hourly, moment.strftime("%Y-%m-%dT%H:00"), prefix))
    if not fields:
        raise WeatherUnavailable("no hourly data")
    fields["duration_min"] = round(duration / 60.0, 1)
    return point("ActivityWeather", outing.start, {**outing.tags, "ActivitySelector": outing.selector}, fields)
