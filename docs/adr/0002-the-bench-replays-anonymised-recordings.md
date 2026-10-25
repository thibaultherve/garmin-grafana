# ADR-002 — the bench replays anonymised recordings into a real InfluxDB

**2026-10-25** · [the other decisions](README.md)

- **D1** **One seam: recorded responses in, a real InfluxDB 1.11 out.** Garmin is replaced under
  `garminconnect`, at its HTTP session, so any version of the fetcher replays without knowing
  which library methods it calls; Open-Meteo and Valhalla are replaced at `requests`. The database
  is the one production runs, started in Docker, because only a real InfluxDB refuses a field-type
  conflict the way production does. A test reads points from it, never a module's internals.

- **D2** **The fixtures are real outings, anonymised so that every distance survives.**
  Latitudes are mirrored to the other hemisphere and longitudes shifted: the two moves that keep
  every haversine distance, so the map-matching, the grade bins and the downsampled shapes come
  out identical. Dates move by whole days, heart rates by a few beats, identifiers are replaced,
  names and street names dropped. `bench.leaks` checks the result without knowing the shift.

- **D3** **The shift is secret.** Whoever knows it can undo the anonymisation, so it lives in
  `shift.json` next to the private recording, outside this public repository. A re-recording
  anonymised with the same shift lands on the same fake calendar and place.
