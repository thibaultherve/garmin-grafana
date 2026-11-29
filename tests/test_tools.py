"""The type guard and the cleanliness check, on databases seeded on purpose."""

from __future__ import annotations

import argparse

import pytest

from bench.schema import fields
from conftest import DAYS, cycle, run, write_lines
from garmin_grafana.tools import cleanliness, typeguard
from garmin_grafana.tools.readonly import WriteRefused, connect
from garmin_grafana.tools.typeguard import written

GPS = "ActivityGPS,ActivityID={id},ActivitySelector={sel},Device={device} Latitude={lat},Longitude=86.8,DurationSeconds={i}.0,Activity_ID={id}i {t}000000000"


def _db(influx, name: str):
    host, port = influx.address.split(":")
    return connect(argparse.Namespace(host=host, port=int(port), user="", password="", db=name))


def _trace(id_: int, selector: str, start: int, device: str = "Forerunner\\ 955", n: int = 30) -> str:
    return "\n".join(GPS.format(id=id_, sel=selector, device=device, lat=-45.9 - i * 0.0005, i=i, t=start + i)
                     for i in range(n))


@pytest.fixture
def clean(influx, db, tmp_path):
    run(influx, db, [cycle(day) for day in DAYS], tmp=tmp_path)
    return db


def test_the_guard_passes_on_what_the_fork_writes_and_fails_on_a_conflict(influx, clean):
    assert typeguard.conflicts(written(), typeguard.stored(_db(influx, clean))) == []

    write_lines(influx, clean + "_conflict", "TrainingStatus,Device=x monthlyLoadAerobicLow=120i 1702339200000000000")
    found = typeguard.conflicts(written(), typeguard.stored(_db(influx, clean + "_conflict")))

    assert [(c.measurement, c.field, c.written, c.stored) for c in found] == [
        ("TrainingStatus", "monthlyLoadAerobicLow", "float", frozenset({"integer"}))]


def test_the_check_finds_nothing_on_a_clean_replay(influx, clean):
    report = cleanliness.check(_db(influx, clean))

    assert report.totals == {"duplicates": 0, "gaps": 0, "orphans": 0}


def test_the_check_finds_exactly_the_seeded_duplicate_gap_and_orphan(influx, clean):
    doubled = "20231212T085603UTC-running"
    write_lines(influx, clean, "\n".join([
        # the run of the first day, written again under another device
        _trace(1000000003, doubled, 1702371363, device="Default"),
        # an activity with a summary and a trace, but no weather, no surface, no evaluation, no marker
        _trace(1000000088, "20231213T100000UTC-walking", 1702461600),
        "ActivitySummary,ActivityID=1000000088,ActivitySelector=20231213T100000UTC-walking,Device=Forerunner\\ 955 "
        'activityType="walking",distance=1500.0,Activity_ID=1000000088i 1702461600000000000',
        # a stress sentinel stored as a value
        "StressIntraday,Device=Forerunner\\ 955 stressLevel=-2i 1702400000000000000",
        # a series of an earlier companion, with a field no code writes any more
        "TrainingStatus,Device=Forerunner\\ 955,source=fetch_garmin_extras load_aerobic_high=12.0 1702400000000000000",
    ]))

    report = cleanliness.check(_db(influx, clean))

    assert report.duplicates == {"ActivityGPS": 1}
    assert report.gaps == {"no weather": 1, "no surface": 1, "no evaluation": 1}
    assert report.orphans == {"negative stress": 1, "unwritten fields": 1, "companion series": 1}


def test_both_tools_refuse_anything_but_a_read(influx, clean):
    with pytest.raises(WriteRefused):
        _db(influx, clean).query('DROP MEASUREMENT "ActivityGPS"')
    with pytest.raises(WriteRefused):
        _db(influx, clean).query('SELECT * INTO "copy" FROM "ActivityGPS"')


def test_the_schema_lists_what_the_fork_writes(influx, clean):
    assert fields(influx.address, clean) == written()
