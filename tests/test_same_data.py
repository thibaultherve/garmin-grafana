"""The restart keeps the data: on the same inputs, the archived fork and this branch write the same
points, measurement by measurement, except where the spec decided otherwise."""

from __future__ import annotations

from bench.compare import compare
from conftest import DAYS, cycle, run

#: The decided differences, and nothing else.
#: - `CyclingDynamics` is upstream's measurement, which the first patch had erased.
#: - The zone snapshots are dated by the day the cycle fetched, no longer by the clock.
#: - The summaries gain the athlete's evaluation, and nothing else.
DECIDED = {"CyclingDynamics", "HRZones", "PowerZones", "ActivitySummary"}
EVALUATION = {"directWorkoutFeel", "directWorkoutRpe", "directWorkoutComplianceScore"}


def test_both_branches_write_the_same_points_but_for_the_decided_differences(influx, db, archive, tmp_path):
    cycles = [cycle(day) for day in DAYS]
    run(influx, db + "_old", cycles, source=archive, tmp=tmp_path)
    run(influx, db + "_new", cycles, tmp=tmp_path)

    report = compare(influx.address, db + "_old", db + "_new")

    assert set(report) == DECIDED, {m: d.as_dict() for m, d in report.items() if m not in DECIDED}
    assert report["CyclingDynamics"].only_old == 0
    for zones in ("HRZones", "PowerZones"):
        assert not (report[zones].fields_changed or report[zones].fields_only_old or report[zones].fields_only_new)
    summary = report["ActivitySummary"]
    assert set(summary.fields_only_new) == EVALUATION
    assert not (summary.only_old or summary.only_new or summary.fields_changed or summary.fields_only_old)
