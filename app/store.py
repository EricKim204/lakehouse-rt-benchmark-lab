import json
import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from threading import Lock

import psycopg

LEASE_SECONDS = 45


class Busy(Exception):
    pass


class Conflict(Exception):
    pass


class LeaseExpired(Exception):
    pass


class Store:
    def __init__(self):
        self.local = os.getenv("LAB_LOCAL_DIR")
        self.lock = Lock()
        self._lease = (None, 0)
        self.db = None
        if self.local:
            self.db = sqlite3.connect(Path(self.local) / "state.db", check_same_thread=False)
            self.db.executescript(Path(__file__).with_name("schema.sql").read_text())

    def _connect(self):
        from databricks.sdk import WorkspaceClient

        token = WorkspaceClient().postgres.generate_database_credential(
            endpoint=os.environ["LAKEBASE_ENDPOINT"]
        )
        return psycopg.connect(
            host=os.environ["PGHOST"],
            dbname=os.environ["PGDATABASE"],
            user=os.getenv("PGUSER") or os.environ["DATABRICKS_CLIENT_ID"],
            password=token.token,
            sslmode="require",
            connect_timeout=10,
        )

    @contextmanager
    def _transaction(self, run_id=None):
        with self.lock:
            owner, deadline = self._lease

            def check_deadline():
                if run_id is not None and run_id == owner and time.monotonic() >= deadline:
                    raise LeaseExpired

            check_deadline()
            if not self.local and (self.db is None or self.db.closed):
                self.db = self._connect()
            try:
                with closing(self.db.cursor()) as cursor:

                    def execute(sql, *args):
                        check_deadline()
                        cursor.execute(sql if self.local else sql.replace("?", "%s"), args)
                        return cursor

                    yield execute
                check_deadline()
                self.db.commit()
            except Exception:
                if self.local or not self.db.closed:
                    self.db.rollback()
                raise

    def replay(self, run_id, config):
        existing = self.get(run_id)
        if existing and existing["config"] != config:
            raise Conflict
        return existing

    def create(self, config, context=None, run_id=None):
        run_id = run_id or uuid.uuid4().hex
        try:
            with self._transaction() as execute:
                execute(
                    "INSERT INTO lab_runs(id,active,status,config,updated) "
                    "VALUES (?,1,'queued',?,?)",
                    run_id,
                    json.dumps({**config, "_context": context}),
                    time.time(),
                )
        except (sqlite3.IntegrityError, psycopg.errors.UniqueViolation) as error:
            existing = self.replay(run_id, config)
            if existing:
                return existing
            raise Busy from error
        return self.get(run_id)

    @staticmethod
    def _unpack(row):
        config = json.loads(row[2])
        context = config.pop("_context", None)
        summary = json.loads(row[4])
        series = summary.pop("_series", [])
        diagnostics = summary.pop("_diagnostics", None)
        return {
            "id": row[0],
            "status": row[1],
            "config": config,
            "context": context,
            "events": json.loads(row[3]),
            "summary": summary,
            "series": series,
            "diagnostics": diagnostics,
            "error": row[5],
            "updated": row[6],
        }

    def last_inventory(self):
        field = "json_extract(config, '$.query')" if self.local else "config::jsonb ->> 'query'"
        with self._transaction() as execute:
            row = execute(
                f"SELECT id FROM lab_runs WHERE {field}='inventory' ORDER BY updated DESC LIMIT 1"
            ).fetchone()
        return self.get(row[0]) if row else None

    def recent(self):
        with self._transaction() as execute:
            rows = execute(
                "SELECT id,status,config,'[]',summary,error,updated FROM lab_runs "
                "ORDER BY CASE WHEN active=1 THEN 0 ELSE 1 END, updated DESC LIMIT 30"
            ).fetchall()
        items = []
        for row in rows:
            item = self._unpack(row)
            items.append(
                {key: item[key] for key in ("id", "status", "config", "summary", "updated")}
            )
        return items

    def get(self, run_id, *, after=None, limit=512, user=None):
        if after is not None and (after < 0 or limit < 1 or user is not None):
            raise ValueError("Expected a nonnegative cursor and positive limit without user")
        if user is not None and user < 0:
            raise ValueError("Expected a nonnegative user index")
        return self._read(run_id, after, limit, user)

    def _read(self, run_id, after=None, limit=512, user=None, *, metadata_only=False):
        with self._transaction() as execute:
            row = execute(
                "SELECT id,status,config,events,summary,error,updated FROM lab_runs WHERE id=?",
                run_id,
            ).fetchone()
            if not row:
                return None
            run = self._unpack(row)
            if run["config"].get("mode") != "dashboard":
                return run
            if metadata_only:
                run["events"] = []
                return run

            inline = run["events"]
            sql = "SELECT payload FROM lab_dashboard_events WHERE run_id=?"
            args = [run_id]
            if user is not None:
                first = user * 8 + 1
                inline = [event for event in inline if first <= event["seq"] < first + 8]
                sql += " AND seq BETWEEN ? AND ?"
                args.extend([first, first + 7])
            elif after is not None:
                inline = inline[after : after + limit + 1]
                sql += " AND cursor_id > ?"
                args.append(after)
            sql += " ORDER BY cursor_id"
            if after is not None:
                sql += " LIMIT ?"
                args.append(limit + 1 - len(inline))
            rows = execute(sql, *args).fetchall()

        run["events"] = inline + [json.loads(payload) for (payload,) in rows]
        if after is not None:
            run["has_more"] = len(run["events"]) > limit
            run["events"] = run["events"][:limit]
            run["next_cursor"] = after + len(run["events"])
        return run

    def stop(self, run_id):
        with self._transaction() as execute:
            execute(
                "UPDATE lab_runs SET stop_requested=1, "
                "active=CASE WHEN status='queued' THEN NULL ELSE active END, "
                "status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END "
                "WHERE id=? AND active=1",
                run_id,
            )
        return self._read(run_id, metadata_only=True)

    def claim(self):
        with self._transaction() as execute:
            deadline = time.monotonic() + LEASE_SECONDS
            now = time.time()
            execute(
                "UPDATE lab_runs SET status='failed', active=NULL, error='Worker lease expired' "
                "WHERE active=1 AND updated<=?",
                now - LEASE_SECONDS,
            )
            row = execute(
                "UPDATE lab_runs SET status='running',updated=? "
                "WHERE active=1 AND status='queued' RETURNING id",
                now,
            ).fetchone()
        if row:
            self._lease = (row[0], deadline)
            return self.get(row[0])

    def admitted(self, run_id):
        owner, deadline = self._lease
        return owner == run_id and time.monotonic() < deadline

    def append(self, run_id, events, series=None):
        with suppress(LeaseExpired), self._transaction(run_id) as execute:
            previous = execute(
                "UPDATE lab_runs SET summary=? WHERE id=? AND active=1 "
                "AND status='running' AND updated>? RETURNING events,config",
                json.dumps({"_series": series or []}, allow_nan=False),
                run_id,
                time.time() - LEASE_SECONDS,
            ).fetchone()
            if not previous or not events:
                return
            inline = json.loads(previous[0])
            if json.loads(previous[1])["mode"] != "dashboard":
                execute(
                    "UPDATE lab_runs SET events=? WHERE id=?",
                    json.dumps((inline + events)[-200:], allow_nan=False),
                    run_id,
                )
                return

            # The fenced UPDATE locks this run until commit. Legacy inline rows own 1..N.
            batch = (
                "SELECT key + 1 AS pos, json_extract(value, '$.seq') AS seq, value AS payload "
                "FROM json_each(?)"
                if self.local
                else "SELECT ordinality AS pos, (value ->> 'seq')::integer AS seq, "
                "value::text AS payload "
                "FROM json_array_elements(?::json) WITH ORDINALITY"
            )
            execute(
                "INSERT INTO lab_dashboard_events(run_id,cursor_id,seq,payload) "
                "SELECT ?, (SELECT COALESCE(MAX(cursor_id), ?) FROM lab_dashboard_events "
                f"WHERE run_id=?) + pos, seq, payload FROM ({batch}) AS batch",
                run_id,
                len(inline),
                run_id,
                json.dumps(events, allow_nan=False),
            )

    def stopped(self, run_id):
        if not self.admitted(run_id):
            return True
        with suppress(LeaseExpired):
            with self._transaction(run_id) as execute:
                deadline = time.monotonic() + LEASE_SECONDS
                now = time.time()
                row = execute(
                    "UPDATE lab_runs SET updated=? WHERE id=? AND active=1 "
                    "AND status='running' AND updated>? RETURNING stop_requested",
                    now,
                    run_id,
                    now - LEASE_SECONDS,
                ).fetchone()
            if row and self.admitted(run_id):
                self._lease = (run_id, deadline)
                return bool(row[0])
        if self._lease[0] == run_id:
            self._lease = (run_id, 0)
        return True

    def finish(self, run_id, status, summary, error=None):
        with suppress(LeaseExpired), self._transaction(run_id) as execute:
            execute(
                "UPDATE lab_runs SET active=NULL,status=CASE WHEN stop_requested=1 "
                "THEN 'cancelled' ELSE ? END,summary=COALESCE(?,summary),error=?,updated=? "
                "WHERE id=? AND active=1 AND status='running' AND updated>?",
                status,
                json.dumps(summary, allow_nan=False) if summary else None,
                error,
                time.time(),
                run_id,
                time.time() - LEASE_SECONDS,
            )

    def publish_targets(self, targets):
        with self._transaction() as execute:
            execute(
                "INSERT INTO lab_targets(slot,observed,payload) VALUES (1,?,?) "
                "ON CONFLICT(slot) DO UPDATE SET observed=excluded.observed,payload=excluded.payload",
                time.time(),
                json.dumps(targets),
            )

    def target_snapshot(self):
        with self._transaction() as execute:
            row = execute("SELECT observed,payload FROM lab_targets WHERE slot=1").fetchone()
        return (row[0], json.loads(row[1])) if row else (None, [])

    def heartbeat(self):
        with self._transaction() as execute:
            execute(
                "INSERT INTO lab_heartbeat(slot,updated) VALUES (1,?) "
                "ON CONFLICT(slot) DO UPDATE SET updated=excluded.updated",
                time.time(),
            )

    def online(self):
        with self._transaction() as execute:
            return bool(
                execute(
                    "SELECT 1 FROM lab_heartbeat WHERE slot=1 AND updated>?", time.time() - 15
                ).fetchone()
            )
