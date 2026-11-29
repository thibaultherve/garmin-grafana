# What this fork adds to upstream

Branch `garvis` = upstream `main` + the rows below. Every addition lives in
`src/garmin_grafana/additions/`; upstream's `garmin_fetch.py` only carries the calling lines,
each marked `# fork` (`git grep -n "# fork"` lists them all).

## Additions

| Addition | Module | Writes | Read by | Upstream equivalent |
|---|---|---|---|---|
| Zone snapshots | `snapshots.zones` | `HRZones` (per sport: zone floors, max / threshold / resting HR, method), `PowerZones` (running FTP and floors), dated the last day the cycle fetched; selection key `zones` | Skopia (references, recording), coach MCP, Grafana activity/cycling/fitness | Partial: `ActivitySummary.hrZoneLowBoundary_1..5`, per activity only |
| HRV status | `snapshots.hrv_status` | `HRVStatus` (weekly and last-night averages, baseline band, status), from the HRV response upstream already fetches | coach MCP, Grafana load | None: upstream drops `hrvSummary` |
| Heat and altitude acclimation | `snapshots.heat_altitude` | `HeatAltitudeAcclimation`, from the training-status response upstream already fetches | coach MCP, Grafana load and fitness | None |
| Monthly load balance | `snapshots.training_status_fields` | Fields of `TrainingStatus`: `monthlyLoadAerobicLow/High`, `monthlyLoadAnaerobic` and their six targets (floats), `trainingBalanceFeedbackPhrase` | coach MCP, Grafana load | None |
| Training-effect label | `snapshots.activity_summary_fields` | Field `ActivitySummary.trainingEffectLabel` | Skopia, coach MCP, garmin-toolbox | None (`ActivitySession.Primary_Benefit` is never filled by fitparse) |
| Workout linkage of laps | `workout.lap_fields` | Fields `ActivityLap.Intensity`, `LapTrigger`, `WktStepIndex` | Skopia, coach MCP | None |
| Structured workout | `workout.points` | `WorkoutStep` (one point per executed step), `WorkoutTarget` (per second: target band and step averages); the activity's two series are deleted before every rewrite | Skopia, garmin-toolbox, Grafana activity/cycling | None |
| Weather | `weather`, run by `enrich` | `ActivityWeather` from the Open-Meteo archive: start, `mid_` and `end_` samples with a WBGT estimate; selection key `weather` | Skopia, coach MCP, Grafana activity/cycling/fitness | Only the watch sensor, `ActivityGPS.Temperature` |
| Terrain | `terrain`, run by `enrich` | `ActivityGrade` (100 m bins, from the watch's altitude, without Valhalla), `ActivitySurface` and `ActivityTrack` (Valhalla `trace_attributes`, plausibility gate 0.6-1.4); `ENRICH_SURFACE_VALHALLA`, `VALHALLA_URL`, `VALHALLA_MAP_BBOX` | Skopia, coach MCP, Grafana activity/cycling | None (open upstream PR #261 purges series on refetch, close in spirit) |
| Athlete's evaluation | `evaluation`, run by `enrich` | Fields `ActivitySummary.directWorkoutFeel`, `directWorkoutRpe`, `directWorkoutComplianceScore` (integers, Garmin's names and scales), merged into upstream's summary point from one `get_activity` call per outing; the history is filled the same way, newest first, 2 s between calls, and the first Garmin refusal ends the cycle's evaluations. No answer: `awaiting` for an outing under 3 days old (`EVALUATION_ANSWER_WINDOW_S`), `unanswered` after. Runs when `activity` is selected | Skopia, the cleanliness check | None (upstream's activity list does not carry them) |
| Catch-up of enrichments | `enrich.catch_up` | `EnrichmentStatus` markers (`failed` and `awaiting`: retried after 1 h, then twice as long each time up to a day, 15 times in all, about eleven days; `out_of_map`, `unmatched`, `excluded`, `too_short`, `no_trace`, `unanswered`: never retried); runs at the end of every cycle, never stops it. The weather is filed under the summary's selector, the terrain under the trace's | The cleanliness check | None |

## Fixes kept on upstream's code

| Fix | Where | Why it is still needed |
|---|---|---|
| B5 stress sentinels | `get_intraday_stress` | Upstream stores −1 and −2 ("off wrist", "in activity") as stress values |
| B6 zero speed | `fetch_activity_GPS`, `Speed` | Upstream's falsy `or` turns a standstill into a missing value. The altitude half of the old fix is dropped: an altitude of exactly 0 never occurs here |
| B8 per-activity skip | `fetch_activity_GPS`, three `continue` | Upstream's `return []` throws away the day's other activities when one was already parsed: a second activity synced in a later cycle loses its GPS. Upstream refused it once, inside the catch-all PR #244 |
| Message without `start_time` | `fetch_activity_GPS`, session / length / lap times | Fix 2 of upstream PR #244: such a message crashed the cycle into a restart loop |

Dropped in favour of upstream: B4 (null `elapsedDuration`, fixed by upstream PR #287). Not
ported: B12, a guard for the bulk importer, which never runs here.

## Tools (`src/garmin_grafana/tools/`)

- `typeguard`: compares `schema.json` with `SHOW FIELD KEYS` of a database; non-zero on conflict.
- `cleanliness`: counts duplicates, gaps and orphans. Both only read.

## Resync with upstream

1. `git fetch upstream && git switch garvis && git merge upstream/main` (never rebase: the NAS
   runs commits of this branch).
2. Conflicts can only touch the `# fork` lines: keep upstream's version of the line around them,
   then put the call back.
3. `uv lock` if upstream moved a dependency, then `uv run pytest`: `test_same_data` must still
   show only the decided differences, and `test_the_schema_lists_what_the_fork_writes` tells
   whether a type moved.
4. Deploy as `CLAUDE.md` says.
