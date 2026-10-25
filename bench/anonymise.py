"""Turn a private recording into fixtures that can enter this public repository.

    python -m bench.anonymise <recording> <fixtures>

What moves, and by how much, is read from `shift.json` in the private recording folder, so a
re-recording lands on the same fake calendar and place, and the repository never holds the key:
- every date moves by a whole number of days, in paths, parameters, JSON strings, epoch
  milliseconds and inside the FIT files;
- every position moves far from home (latitude mirrored, longitude shifted), in JSON and in the
  FIT files;
- every heart rate moves by a few beats;
- every identifier (activities, devices, the profile) is replaced by a small fake one, wherever it
  appears: a value, a key, a path, a FIT file name;
- names, descriptions, street names and country data are dropped.

The curves keep their shape: only constant offsets are applied. `bench.leaks` checks the result.
"""

from __future__ import annotations

import io
import json
import re
import sys
import zipfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from bench.fit import Shift, anonymise_fit
from bench.replay import Recording

DISPLAY_NAME = "athlete"

ID_KEYS = {
    "activityId", "deviceId", "userDeviceId", "userProfileId", "userProfilePK", "userProfileNumber",
    "profileId", "ownerId", "userId", "primaryTrainingDeviceId", "parentId", "applicationKeyDeviceId",
    "unitId", "deviceIdentifier", "summaryId", "userPK", "workoutId",
}
DROPPED_KEYS = {
    "activityName", "description", "locationName", "ownerFullName", "ownerDisplayName",
    "ownerProfileImageUrlSmall", "ownerProfileImageUrlMedium", "ownerProfileImageUrlLarge",
    "fullName", "displayName", "userProfileImage", "names", "admins", "shape", "osm_changeset",
    "wkt_step_name", "notes", "workoutName", "exerciseName",
}
#: Kept, but replaced by a neutral text: the fetcher writes them, so they must stay strings.
NEUTRAL_TEXT = {"activityName": "Outing", "locationName": "Somewhere", "description": None}
HEART_RATE_KEYS = {
    "averageHR", "maxHR", "minHR", "avgHR", "restingHeartRate", "minHeartRate", "maxHeartRate",
    "minAvgHeartRate", "maxAvgHeartRate", "lastSevenDaysAvgRestingHeartRate", "restingHeartRateUsed",
    "lactateThresholdHeartRateUsed", "maxHeartRateUsed", "zoneLowBoundary", "avgHeartRate",
    "lactateThresholdHeartRate", "averageHeartRate", "heartRate", "avgWakingRestingHeartRate",
    "zone1Floor", "zone2Floor", "zone3Floor", "zone4Floor", "zone5Floor",
}
#: `zoneNFloor` is a heart rate in the heart-rate zones, a power in the power zones.
HEART_RATE_ONLY_IN = {"zone1Floor": "heartRateZones", "zone2Floor": "heartRateZones",
                      "zone3Floor": "heartRateZones", "zone4Floor": "heartRateZones",
                      "zone5Floor": "heartRateZones"}
HEART_RATE_ARRAYS = {"heartRateValues": 1}  # array key -> index of the bpm in each row

SHIFT: Shift  # read from the private recording, see `anonymise`

DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
EPOCH_MS = (1_200_000_000_000, 2_100_000_000_000)


class Anonymiser:
    def __init__(self, display_name: str) -> None:
        self.display_name = display_name
        self.ids: dict[int, int] = {}

    # --- identifiers -------------------------------------------------------------------------

    def collect_ids(self, value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ID_KEYS and isinstance(item, (int, str)) and str(item).isdigit():
                    self.fake_id(int(item))
                self.collect_ids(item)
        elif isinstance(value, list):
            for item in value:
                self.collect_ids(item)

    def fake_id(self, real: int) -> int:
        if real not in self.ids:
            self.ids[real] = 1_000_000_001 + len(self.ids)
        return self.ids[real]

    def text(self, value: str) -> str:
        value = value.replace(self.display_name, DISPLAY_NAME)
        value = UUID.sub("00000000-0000-0000-0000-000000000000", value)
        value = DATE.sub(lambda m: self.shift_date(m.group(0)), value)
        for real, fake in sorted(self.ids.items(), key=lambda kv: -len(str(kv[0]))):
            value = value.replace(str(real), str(fake))
        return value

    @staticmethod
    def shift_date(text: str) -> str:
        try:
            return (date.fromisoformat(text) + timedelta(days=SHIFT.days)).isoformat()
        except ValueError:
            return text

    # --- JSON ---------------------------------------------------------------------------------

    def json(self, value: Any, path: str = "", key: str = "") -> Any:
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for k, item in value.items():
                if k in NEUTRAL_TEXT:
                    out[k] = NEUTRAL_TEXT[k] if item is not None else None
                    continue
                if k in DROPPED_KEYS or k.lower().endswith("uuid"):
                    continue
                out[self.text(k)] = self.json(item, path, k)
            return out
        if isinstance(value, list):
            if key in HEART_RATE_ARRAYS:
                index = HEART_RATE_ARRAYS[key]
                return [self._bpm_row(row, index) for row in value]
            if key == "sleepHeartRate":
                return [{**self.json(row, path), "value": self._bpm(row.get("value"))} for row in value]
            return [self.json(item, path, key) for item in value]
        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, int) and EPOCH_MS[0] <= value <= EPOCH_MS[1]:
            return value + SHIFT.seconds * 1000
        if isinstance(value, (int, float)):
            if key in ID_KEYS and int(value) in self.ids:
                return self.ids[int(value)]
            if "atitude" in key or key in ("lat",):
                return -value
            if "ongitude" in key or key in ("lon",):
                return round(value + SHIFT.lon_deg, 7)
            if key in HEART_RATE_KEYS and (key not in HEART_RATE_ONLY_IN or HEART_RATE_ONLY_IN[key] in path):
                return self._bpm(value)
            if key == "value" and "lactateThresholdHeartRate" in path:
                return self._bpm(value)
            return value
        if isinstance(value, str):
            if key in ID_KEYS and value.isdigit() and int(value) in self.ids:
                return str(self.ids[int(value)])
            return self.text(value)
        return value

    def _bpm(self, value: Any) -> Any:
        return value + SHIFT.bpm if isinstance(value, (int, float)) and value > 0 else value

    def _bpm_row(self, row: Any, index: int) -> Any:
        if isinstance(row, list) and len(row) > index:
            row = [self.json(x) if i != index else self._bpm(x) for i, x in enumerate(row)]
        return row

    # --- FIT archives -------------------------------------------------------------------------

    def archive(self, body: bytes) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(body)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
            for name in src.namelist():
                data = src.read(name)
                if name.lower().endswith(".fit"):
                    data = anonymise_fit(data, SHIFT)
                # A fixed date: the same recording always gives the same bytes.
                dst.writestr(zipfile.ZipInfo(self.text(name), date_time=(1980, 1, 1, 0, 0, 0)), data,
                             compress_type=zipfile.ZIP_DEFLATED)
        return out.getvalue()


def anonymise(source: Path, target: Path) -> None:
    global SHIFT
    SHIFT = Shift(**json.loads((source / "shift.json").read_text(encoding="utf-8")))
    raw = Recording(source)
    out = Recording(target)
    anonymiser = Anonymiser(raw.meta["display_name"])
    garmin = raw.lines("garmin.jsonl")
    http = raw.lines("http.jsonl")
    for exchange in garmin:
        if "body" in exchange:
            try:
                anonymiser.collect_ids(json.loads(exchange["body"]))
            except json.JSONDecodeError:
                pass
    for exchange in garmin:
        for m in re.findall(r"/activity/(\d+)", exchange["path"]):
            anonymiser.fake_id(int(m))

    seen: set[str] = set()
    garmin_out = []
    for exchange in garmin:
        new = {
            "method": exchange["method"],
            "path": anonymiser.text(exchange["path"]),
            "params": {k: anonymiser.text(v) for k, v in exchange["params"].items()},
            "status": exchange["status"],
            "content_type": exchange["content_type"],
        }
        key = json.dumps([new["method"], new["path"], new["params"]])
        if key in seen:
            continue
        seen.add(key)
        body = raw.body(exchange)
        if "file" in exchange:
            out.store_body(new, anonymiser.archive(body), "application/zip")
        else:
            text = body.decode("utf-8")
            try:
                text = json.dumps(anonymiser.json(json.loads(text), new["path"]), ensure_ascii=False)
            except json.JSONDecodeError:
                text = anonymiser.text(text)
            new["body"] = text
        garmin_out.append(new)

    http_out = []
    for exchange in http:
        params = dict(exchange["params"])
        if "latitude" in params:
            params["latitude"] = str(-float(params["latitude"]))
        if "longitude" in params:
            params["longitude"] = str(round(float(params["longitude"]) + SHIFT.lon_deg, 4))
        params = {k: anonymiser.text(v) for k, v in params.items()}
        body_sent = exchange.get("json")
        if body_sent and body_sent.get("shape"):
            body_sent = {**body_sent, "shape": [
                {"lat": -p["lat"], "lon": round(p["lon"] + SHIFT.lon_deg, 6)}
                for p in body_sent["shape"]
            ]}
        answer = anonymiser.json(json.loads(raw.body(exchange)))
        http_out.append({**{k: v for k, v in exchange.items() if k not in ("body", "params", "json", "url")},
                         "url": "http://valhalla:8002/trace_attributes" if exchange["service"] == "valhalla"
                         else "https://archive-api.open-meteo.com/v1/archive",
                         "params": params, "json": body_sent,
                         "body": json.dumps(answer, ensure_ascii=False)})

    out.write_lines("garmin.jsonl", garmin_out)
    out.write_lines("http.jsonl", http_out)
    out.write_meta({"display_name": DISPLAY_NAME})


if __name__ == "__main__":
    anonymise(Path(sys.argv[1]), Path(sys.argv[2]))
