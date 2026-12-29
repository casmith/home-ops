# Restoring the dailytrace database

dailytrace runs on TimescaleDB. The `dailytrace-db-backup` CronJob writes a
plain SQL dump every 6 hours to
`192.168.10.3:/volume1/cluster/db-backup/dailytrace` and deletes dumps older
than 90 days, always keeping the newest 28.

**Do not pipe a dump straight into a new database.** In testing that lost
events. The TimescaleDB extension must be at the version the dump was taken
with, and the load must run between `timescaledb_pre_restore()` and
`timescaledb_post_restore()`.

Do not use `deuce unflush postgres` here: it loads the dump straight into the
database, without those TimescaleDB steps.

## 1. Make the dump available to the pod

Copy it to `/volume1/cluster/db-restore` on the NAS, which the database pod
mounts at `/restore`. Then open a shell in the pod:

```sh
kubectl exec -it -n default deploy/dailytrace-db -- sh
```

Run the rest of steps 2 to 4 in that one shell.

## 2. Restore into a new database

This leaves the live database alone.

Use the unpacked file as shown; do not pipe `zcat` into other commands in this
pod. Postgres is PID 1 there, so a pipe that breaks early can look like a
crashed backend and make it drop every connection and restart.

```sh
export PGUSER=$POSTGRES_USER
gunzip -c /restore/dailytrace_<timestamp>.sql.gz > /tmp/dump.sql

# The TimescaleDB version the dump needs
VERSION=$(awk '$1 == "timescaledb_version" { print $2 }' /tmp/dump.sql)
echo "$VERSION"

createdb -T template0 dailytrace_restore
psql -X -d dailytrace_restore -c "CREATE EXTENSION timescaledb VERSION '$VERSION'"
psql -X -d dailytrace_restore -c "SELECT timescaledb_pre_restore()"
psql -X -q -d dailytrace_restore -v ON_ERROR_STOP=1 -f /tmp/dump.sql >/dev/null; echo "exit $?"
psql -X -d dailytrace_restore -c "SELECT timescaledb_post_restore()"
```

Stop if `VERSION` is empty, or if the load prints an `ERROR` or anything other
than `exit 0`. Drop `dailytrace_restore` before trying again.

If `CREATE EXTENSION` says the version is not available, use an older
`timescale/timescaledb` image that includes it.

## 3. Check it

```sh
for db in dailytrace dailytrace_restore; do
  psql -X -d $db -c "SELECT count(*), max(recorded_at) FROM events"
done
```

If the live database is lost, check only `dailytrace_restore`.

## 4. Swap it in

Stop the app first, from another terminal:

```sh
kubectl scale -n default deploy/dailytrace-backend --replicas=0
```

Then, in the pod. If there is no old `dailytrace` database, skip the first
two commands:

```sh
psql -X -d dailytrace -c "SELECT _timescaledb_functions.stop_background_workers()"
psql -X -d postgres -c "ALTER DATABASE dailytrace RENAME TO dailytrace_old"
psql -X -d dailytrace_restore -c "SELECT _timescaledb_functions.stop_background_workers()"
psql -X -d postgres -c "ALTER DATABASE dailytrace_restore RENAME TO dailytrace"
psql -X -d dailytrace -c "ALTER EXTENSION timescaledb UPDATE"
psql -X -d dailytrace -c "SELECT _timescaledb_functions.start_background_workers()"
```

With a dump from an older version, summary jobs may show `Failed` until their
next run after the `ALTER EXTENSION`.

Start the app again:

```sh
kubectl scale -n default deploy/dailytrace-backend --replicas=2
```

Once you are happy with the result, delete the old database and the unpacked
dump, in the pod:

```sh
dropdb dailytrace_old
rm /tmp/dump.sql
```

## After a TimescaleDB image update

A new image does not update the extension inside the database. Skipping this
made every summary refresh fail from 2026-11-22 to 2026-12-23. Take a dump,
then run this as the first command of a new session:

```sh
kubectl exec -n default deploy/dailytrace-db -- sh -c \
  'psql -X -U "$POSTGRES_USER" -d dailytrace -c "ALTER EXTENSION timescaledb UPDATE"'
```

Check that the jobs succeed:

```sh
kubectl exec -n default deploy/dailytrace-db -- sh -c \
  'psql -X -U "$POSTGRES_USER" -d dailytrace -c "SELECT job_id, last_run_status, last_successful_finish FROM timescaledb_information.job_stats"'
```
