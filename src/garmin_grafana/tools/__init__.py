"""Read-only checks run against a database: before a deploy, after it, and on demand.

Both only issue `SHOW` and `SELECT`. They read the connection from the same `INFLUXDB_*`
variables as the fetcher, so inside the container they need no argument:

    python -m garmin_grafana.tools.typeguard
    python -m garmin_grafana.tools.cleanliness
"""
