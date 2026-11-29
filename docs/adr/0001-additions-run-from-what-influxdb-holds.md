# ADR-001 — the additions are modules, and the enrichments run from what InfluxDB holds

**2026-10-25** · [the other decisions](README.md)

The fork restarted from upstream `main`; its additions came back one by one. Three choices shaped
how.

- **D1** **One module per addition, called from upstream's file by marked lines.** The first
  patch of this fork rewrote `garmin_fetch.py` from an older copy and silently erased five upstream
  commits, among them a login fix and the `CyclingDynamics` measurement. With the additions in
  `additions/` and only `# fork` lines in upstream's file, a merge from upstream can only conflict
  on those lines.

- **D2** **Weather and terrain run after the fetch, from InfluxDB, through one catch-up.** The
  archived fork enriched inside the FIT loop, from the FIT file, and a failure was lost for good:
  58 activities had no surface and nothing would ever retry them. Now the end of every cycle lists
  the activities with a trace in `ActivityGPS` and no `ActivityWeather` or `ActivitySurface`, and
  completes them from the stored trace. The activity just fetched goes through the same path as one
  left behind a week ago, so there is one path to test. ⚠️ Each is filed under the selector its
  readers use: the weather under `ActivitySummary`'s (Garmin's start time), the terrain under
  `ActivityGPS`'s (the first FIT record). The two differ by a few seconds on some activities. The points are the same as the archived
  fork's: the stored trace holds exactly the coordinates and altitudes the FIT gave.

- **D3** **What cannot complete is marked, not retried blindly.** An `EnrichmentStatus` point says
  why an activity has no weather or no surface. `failed` (a service did not answer, or the write
  was refused) is retried after an hour, then twice as long each time up to a day, fifteen times:
  an outage of a week is caught up, a broken setting does not hammer a service forever.
  `out_of_map`, `unmatched` (Valhalla's 400), `excluded`, `too_short` and `no_trace` are final,
  because sending the trace again would give the same answer. The evaluation adds `awaiting`
  (a recent outing with no answer yet, retried like `failed`) and `unanswered` (final). The routing
  map is a bounding box (`VALHALLA_MAP_BBOX`, France by default): a trace outside it is never sent.
  The grade needs no map and is written even when Valhalla fails.

- **D4** **The zone snapshots are dated by the day the cycle fetched.** Garmin keeps no history of
  the zones and gives no date; the archived fork used the clock, which no replay can reproduce.
  The last day of the cycle is what the clock gave in production, and the same on every replay.
