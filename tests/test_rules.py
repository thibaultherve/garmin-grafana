"""The four cleanliness rules, and the fixes kept on upstream's code, read from the database."""

from __future__ import annotations

import io
import json
import zipfile

from bench.compare import compare
from bench.fit import blank_field
from bench.replay import OPEN_METEO, VALHALLA, Recording
from conftest import (DAY_LONG, DAY_STRUCTURED, DAY_TWO_GPS, DAYS, FIXTURES, RUN_ID, WALK_ID, count, cycle,
                      rewrite_garmin, rows, run, write_lines)

LAP, LAP_START_TIME = 19, 2


def test_replaying_twice_writes_the_same_points_as_once(influx, db, tmp_path):
    cycles = [cycle(day) for day in DAYS]
    run(influx, db + "_once", cycles, tmp=tmp_path)
    run(influx, db + "_twice", cycles + cycles, tmp=tmp_path)

    assert compare(influx.address, db + "_once", db + "_twice") == {}


def test_no_stress_sentinel_is_stored(influx, db, tmp_path):
    recorded = sum(
        1 for e in Recording(FIXTURES).lines("garmin.jsonl") if "dailyStress" in e["path"]
        for v in (json.loads(e["body"]).get("stressValuesArray") or []) if v[1] is not None and v[1] < 0)
    run(influx, db, [cycle(DAY_TWO_GPS)], tmp=tmp_path)

    assert recorded > 0
    assert count(influx, db, 'SELECT count("stressLevel") FROM "StressIntraday" WHERE "stressLevel" < 0') == 0
    assert count(influx, db, 'SELECT count("stressLevel") FROM "StressIntraday"') > 0


def test_a_standstill_keeps_its_zero_speed(influx, db, tmp_path):
    run(influx, db, [cycle(DAY_TWO_GPS)], tmp=tmp_path)

    assert count(influx, db, f"SELECT count(\"Speed\") FROM \"ActivityGPS\" WHERE \"ActivityID\" = '{WALK_ID}' AND \"Speed\" = 0") > 0


def test_two_activities_synced_in_separate_cycles_both_keep_their_gps(influx, db, tmp_path):
    run(influx, db, [cycle(DAY_TWO_GPS, hidden=(WALK_ID,)), cycle(DAY_TWO_GPS)], tmp=tmp_path)

    for activity in (RUN_ID, WALK_ID):
        assert count(influx, db, f"SELECT count(\"DurationSeconds\") FROM \"ActivityGPS\" WHERE \"ActivityID\" = '{activity}'") > 0


def test_a_lap_without_start_time_neither_stops_the_cycle_nor_loses_the_activity(influx, db, fixtures_copy, tmp_path):
    recording = Recording(fixtures_copy)
    exchanges = recording.lines("garmin.jsonl")
    download = next(e for e in exchanges if e["path"].endswith(f"/activity/{RUN_ID}"))
    archive = fixtures_copy / "files" / download["file"]
    with zipfile.ZipFile(archive) as source:
        members = {name: source.read(name) for name in source.namelist()}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as target:
        for name, data in members.items():
            target.writestr(name, blank_field(data, LAP, LAP_START_TIME) if name.endswith(".fit") else data)
    archive.write_bytes(buffer.getvalue())

    run(influx, db, [cycle(DAY_TWO_GPS)], fixtures=fixtures_copy, tmp=tmp_path)

    for activity in (RUN_ID, WALK_ID):
        assert count(influx, db, f"SELECT count(\"Index\") FROM \"ActivityLap\" WHERE \"ActivityID\" = '{activity}'") > 0
        assert count(influx, db, f"SELECT count(\"DurationSeconds\") FROM \"ActivityGPS\" WHERE \"ActivityID\" = '{activity}'") > 0
    assert count(influx, db, 'SELECT count("temperature_c") FROM "ActivityWeather"') == 2


def test_a_failed_enrichment_writes_nothing_partial_marks_it_and_is_completed_later(influx, db, tmp_path):
    run(influx, db, [cycle(DAY_STRUCTURED, services=(OPEN_METEO, VALHALLA))], tmp=tmp_path)

    assert count(influx, db, 'SELECT count("temperature_c") FROM "ActivityWeather"') == 0
    assert count(influx, db, 'SELECT count("length_m") FROM "ActivitySurface"') == 0
    assert count(influx, db, 'SELECT count("distance_m") FROM "ActivityTrack"') == 0
    assert count(influx, db, 'SELECT count("avg_slope_pct") FROM "ActivityGrade"') > 0, "the grade needs no map"
    marks = {(r["Enrichment"], r["status"]) for r in rows(influx, db, 'SELECT "status" FROM "EnrichmentStatus" GROUP BY *')}
    assert marks == {("weather", "failed"), ("surface", "failed")}

    run(influx, db, [cycle(DAY_LONG)], tmp=tmp_path)

    structured = "20231221T093724UTC-running"
    assert count(influx, db, f"SELECT count(\"temperature_c\") FROM \"ActivityWeather\" WHERE \"ActivitySelector\" = '{structured}'") == 1
    assert count(influx, db, f"SELECT count(\"length_m\") FROM \"ActivitySurface\" WHERE \"ActivitySelector\" = '{structured}'") > 0
    assert rows(influx, db, 'SELECT "status" FROM "EnrichmentStatus"') == []


def test_a_trace_outside_the_map_is_marked_and_never_sent_again(influx, db, tmp_path):
    france = {"VALHALLA_MAP_BBOX": "-5.5,41.2,9.8,51.2"}
    run(influx, db, [cycle(DAY_LONG), cycle(DAY_LONG)], env=france, tmp=tmp_path)

    marks = rows(influx, db, 'SELECT "status", "attempts" FROM "EnrichmentStatus" WHERE "Enrichment" = \'surface\'')
    assert [(m["status"], m["attempts"]) for m in marks] == [("out_of_map", 1)]
    assert count(influx, db, 'SELECT count("length_m") FROM "ActivitySurface"') == 0
    assert count(influx, db, 'SELECT count("avg_slope_pct") FROM "ActivityGrade"') > 0


def test_a_sport_excluded_on_purpose_is_not_sent_to_valhalla(influx, db, tmp_path):
    # Valhalla is down: an activity that reached it would be marked failed, not excluded.
    ski = "20231215T090000UTC-resort_skiing_snowboarding_ws"
    lines = "\n".join(
        f"ActivityGPS,ActivityID=1000000077,ActivitySelector={ski},Device=Forerunner\\ 955 "
        f"Latitude={-45.9 - i * 0.0005},Longitude={86.8 + i * 0.0005},Altitude={1500.0 - i},DurationSeconds={float(i)},"
        f"Activity_ID=1000000077i {1702630800 + i}000000000" for i in range(60))
    write_lines(influx, db, lines)

    run(influx, db, [cycle(DAY_LONG, services=(VALHALLA, OPEN_METEO))], tmp=tmp_path)

    marks = {r["status"] for r in rows(influx, db, f"SELECT \"status\" FROM \"EnrichmentStatus\" WHERE \"ActivitySelector\" = '{ski}' AND \"Enrichment\" = 'surface'")}
    assert marks == {"excluded"}



def test_a_snapshot_sentinel_or_null_leaves_the_field_absent(influx, db, fixtures_copy, tmp_path):
    def sentinel_load(status):
        for device in status["mostRecentTrainingLoadBalance"]["metricsTrainingLoadBalanceDTOMap"].values():
            device["monthlyLoadAerobicLow"] = -1
        return status

    def null_average(hrv):
        hrv["hrvSummary"]["weeklyAvg"] = None
        return hrv

    rewrite_garmin(fixtures_copy, "trainingstatus/aggregated", sentinel_load)
    rewrite_garmin(fixtures_copy, "/hrv-service/hrv/", null_average)
    run(influx, db, [cycle(DAY_LONG)], fixtures=fixtures_copy, tmp=tmp_path)

    assert count(influx, db, 'SELECT count("monthlyLoadAerobicHigh") FROM "TrainingStatus"') == 1
    assert count(influx, db, 'SELECT count("monthlyLoadAerobicLow") FROM "TrainingStatus"') == 0
    assert count(influx, db, 'SELECT count("lastNightAvg") FROM "HRVStatus"') == 1
    assert count(influx, db, 'SELECT count("weeklyAvg") FROM "HRVStatus"') == 0


def test_the_weather_is_filed_under_the_summary_when_the_trace_starts_later(influx, db, fixtures_copy, tmp_path):
    # Garmin's start three seconds before the watch's first record: two selectors for one run.
    def earlier_start(activities):
        for activity in activities:
            if activity["activityId"] == RUN_ID:
                activity["startTimeGMT"] = activity["startTimeGMT"][:-2] + "00"
        return activities

    rewrite_garmin(fixtures_copy, "activitylist-service", earlier_start)
    run(influx, db, [cycle(DAY_TWO_GPS)], fixtures=fixtures_copy, tmp=tmp_path)

    weather = {r["ActivitySelector"]: r["duration_min"] for r in
               rows(influx, db, 'SELECT "duration_min" FROM "ActivityWeather" GROUP BY "ActivitySelector"')}
    assert weather == {"20231212T085600UTC-running": 37.5, "20231212T093535UTC-walking": 57.3}
    surface = "SELECT count(\"length_m\") FROM \"ActivitySurface\" WHERE \"ActivitySelector\" = '20231212T085603UTC-running'"
    assert count(influx, db, surface) > 0
