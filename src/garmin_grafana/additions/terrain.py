"""The terrain of an outing: the grade from the watch, the surfaces from Valhalla.

- `ActivityGrade`: the mean grade of every 100 m, from the barometric altitude and the GPS
  distance. It needs no map, so it is written even when Valhalla fails.
- `ActivitySurface`: the trace map-matched by Valhalla `trace_attributes`, one point per run of
  edges with the same surface and way type.
- `ActivityTrack`: the trace downsampled, each point with its surface, for the coloured map.

The three timestamps are the activity start plus a distance read as seconds: it is what keeps
the points of one activity apart, and what the dashboards already read.

⚠️ Valhalla's matched length is compared with the GPS length: outside 0.6-1.4 the match took a
detour through the road network, and its surfaces would be wrong everywhere. The grade is kept,
the surfaces are not written.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import requests

from garmin_grafana.additions.points import point

MEASUREMENTS = ("ActivitySurface", "ActivityGrade", "ActivityTrack")
#: Sports whose ground matters, matched as part of the type key (`trail_running`, `road_biking`).
SPORTS = ("running", "trail", "walking", "hiking", "cycling", "biking")
GRADE_BIN_M = 100.0
MIN_POINTS = 20
MIN_LENGTH_M = 200.0
PLAUSIBLE_SCALE = (0.6, 1.4)
#: Surface → the id the map's colour scale reads.
SURFACE_ID = {"paved_smooth": 0, "paved": 0, "paved_rough": 1, "compacted": 2,
              "gravel": 3, "fine_gravel": 3, "dirt": 4, "ground": 4, "path": 5}
OTHER_SURFACE_ID = 6
#: Metropolitan France and Corsica, the map the NAS's Valhalla holds: west, south, east, north.
DEFAULT_MAP_BBOX = "-5.5,41.2,9.8,51.2"


class OutOfMap(Exception):
    """The trace lies outside the routing map: sending it again would never help."""


class Unmatched(Exception):
    """Valhalla read the trace and could not match it: sending it again would never help."""


class ValhallaUnavailable(Exception):
    """Valhalla did not answer: worth trying again later."""


@dataclass(frozen=True)
class Trace:
    selector: str
    start: datetime
    activity_id: Any
    activity_type: str
    #: (latitude, longitude, altitude or None), in recording order, positioned samples only.
    samples: list[tuple[float, float, float | None]]
    tags: dict[str, Any]


def wanted(activity_type: str) -> bool:
    return any(sport in (activity_type or "").lower() for sport in SPORTS)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dlam = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlam / 2) ** 2
    return 2 * 6371000.0 * math.asin(math.sqrt(a))


def _steepness(slope: float) -> str:
    for limit, label in ((-8, "<-8%"), (-5, "-8_-5%"), (-2, "-5_-2%"), (2, "-2_2%"), (5, "2_5%"), (8, "5_8%"), (12, "8_12%")):
        if slope < limit:
            return label
    return ">12%"


def _map_bbox() -> tuple[float, float, float, float]:
    west, south, east, north = (float(v) for v in os.getenv("VALHALLA_MAP_BBOX", DEFAULT_MAP_BBOX).split(","))
    return west, south, east, north


def in_map(trace: Trace) -> bool:
    """Whether most of the trace lies inside the routing map's bounding box."""
    west, south, east, north = _map_bbox()
    inside = sum(1 for lat, lon, _ in trace.samples if west <= lon <= east and south <= lat <= north)
    return inside * 2 >= len(trace.samples)


def _distances(trace: Trace) -> list[float]:
    cumulative = [0.0] * len(trace.samples)
    for i in range(1, len(trace.samples)):
        (lat1, lon1, _), (lat2, lon2, _) = trace.samples[i - 1], trace.samples[i]
        cumulative[i] = cumulative[i - 1] + _haversine_m(lat1, lon1, lat2, lon2)
    return cumulative


def long_enough(trace: Trace) -> bool:
    return len(trace.samples) >= MIN_POINTS and _distances(trace)[-1] >= MIN_LENGTH_M


def _tags(trace: Trace, **extra: str) -> dict[str, Any]:
    return {**trace.tags, "ActivityID": trace.activity_id, "ActivitySelector": trace.selector, **extra}


def _ids(trace: Trace) -> dict[str, Any]:
    return {"ActivityName": trace.activity_type, "Activity_ID": trace.activity_id}


def grade_points(trace: Trace) -> list[dict[str, Any]]:
    cumulative = _distances(trace)
    bins: dict[int, list[int]] = {}
    for i, distance in enumerate(cumulative):
        b = int(distance // GRADE_BIN_M)
        bins.setdefault(b, [i, i])[1] = i
    out = []
    for b in sorted(bins):
        lo, hi = bins[b]
        alt_lo, alt_hi = trace.samples[lo][2], trace.samples[hi][2]
        dx = cumulative[hi] - cumulative[lo]
        if hi <= lo or alt_lo is None or alt_hi is None or dx <= 0:
            continue
        slope = 100.0 * (alt_hi - alt_lo) / dx
        out.append(point("ActivityGrade", trace.start + timedelta(seconds=b * GRADE_BIN_M),
                         _tags(trace, steepness_class=_steepness(slope)), {
                             **_ids(trace),
                             "distance_m": round(b * GRADE_BIN_M, 1),
                             "elev_m": round(float(alt_lo), 1),
                             "avg_slope_pct": round(slope, 1),
                         }))
    return out


def _shape(trace: Trace, cumulative: list[float]) -> list[dict[str, float]]:
    """About one point every 15 m, at most about 2000: enough for the map-matching."""
    step = max(15.0, cumulative[-1] / 2000.0)
    shape, next_d = [], 0.0
    for i, (lat, lon, _) in enumerate(trace.samples):
        if cumulative[i] >= next_d or i == len(trace.samples) - 1:
            shape.append({"lat": round(lat, 6), "lon": round(lon, 6)})
            next_d = cumulative[i] + step
    return shape


def match(trace: Trace) -> list[dict[str, Any]]:
    """Valhalla's edges along the trace."""
    if not in_map(trace):
        raise OutOfMap("the trace lies outside the routing map")
    body = {
        "shape": _shape(trace, _distances(trace)), "costing": "pedestrian", "shape_match": "map_snap",
        "filters": {"attributes": ["edge.surface", "edge.use", "edge.road_class", "edge.length"], "action": "include"},
    }
    url = os.getenv("VALHALLA_URL", "http://valhalla:8002").rstrip("/") + "/trace_attributes"
    try:
        response = requests.post(url, json=body, timeout=90)
    except requests.RequestException as err:
        raise ValhallaUnavailable(str(err)) from err
    # Valhalla answers 400 to a trace it read and could not match; any other refusal (a proxy's
    # 404, a 429) says nothing about the trace, and is retried.
    if response.status_code == 400:
        raise Unmatched(response.text[:200])
    try:
        response.raise_for_status()
        edges = response.json().get("edges", [])
    except (requests.RequestException, ValueError) as err:
        raise ValhallaUnavailable(str(err)) from err
    if not edges:
        raise Unmatched("no edge matched")
    return edges


def surface_points(trace: Trace, edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The surfaces and the coloured track, or nothing when the match is implausible."""
    cumulative = _distances(trace)
    total = cumulative[-1]
    matched = sum(edge.get("length", 0.0) for edge in edges) * 1000.0
    # Valhalla measures its edges in km; they are rescaled onto the GPS distance.
    scale = total / matched if matched > 0 else 1.0
    if not PLAUSIBLE_SCALE[0] <= scale <= PLAUSIBLE_SCALE[1]:
        raise Unmatched(f"implausible match: GPS {total:.0f} m, Valhalla {matched:.0f} m")
    segments: list[dict[str, Any]] = []
    d = 0.0
    for edge in edges:
        start, d = d, d + edge.get("length", 0.0) * 1000.0 * scale
        surface, use = str(edge.get("surface", "unknown")), str(edge.get("use", "unknown"))
        if segments and segments[-1]["surface"] == surface and segments[-1]["waytype"] == use:
            segments[-1]["end_m"] = d
        else:
            segments.append({"start_m": start, "end_m": d, "surface": surface, "waytype": use,
                             "road_class": str(edge.get("road_class", "unknown"))})
    out = [point("ActivitySurface", trace.start + timedelta(seconds=s["start_m"]),
                 _tags(trace, surface=s["surface"], waytype=s["waytype"]), {
                     **_ids(trace),
                     "start_m": round(s["start_m"], 1), "end_m": round(s["end_m"], 1),
                     "length_m": round(s["end_m"] - s["start_m"], 1), "road_class": s["road_class"],
                 }) for s in segments]
    step, next_d, k = max(20.0, total / 600.0), 0.0, 0
    for i, (lat, lon, _) in enumerate(trace.samples):
        if cumulative[i] >= next_d or i == len(trace.samples) - 1:
            while k < len(segments) - 1 and cumulative[i] > segments[k]["end_m"]:
                k += 1
            surface = segments[k]["surface"]
            out.append(point("ActivityTrack", trace.start + timedelta(seconds=cumulative[i]), _tags(trace), {
                **_ids(trace), "Latitude": lat, "Longitude": lon, "Surface": surface,
                "Waytype": segments[k]["waytype"], "surf_id": SURFACE_ID.get(surface, OTHER_SURFACE_ID),
                "distance_m": round(cumulative[i], 1),
            }))
            next_d = cumulative[i] + step
    return out
