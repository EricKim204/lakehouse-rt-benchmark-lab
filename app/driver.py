"""One owned SQL session per benchmark lane."""

import hashlib
import json
import math
import os
import re
from pathlib import Path
from time import monotonic_ns

import duckdb


def _required(name, pattern=None):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Missing {name}")
    if pattern and not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid {name}")
    return value


def connect(target, run_id):
    if target not in ("a", "b"):
        raise ValueError("Invalid target")
    if "LAB_LOCAL_DIR" in os.environ:
        database = Path(_required("LAB_LOCAL_DIR")) / "finance.duckdb"
        connection = duckdb.connect(str(database), read_only=True)
        return Session(connection, connection, "main", None)

    identifier = r"[A-Za-z_][A-Za-z_0-9]*"
    catalog = _required("LAB_CATALOG", identifier)
    schema = _required("LAB_SCHEMA", identifier)
    warehouse = _required(f"LAB_{target.upper()}_ID", r"[A-Za-z0-9_-]+")
    host = _required("DATABRICKS_HOST", r"(?:https://)?[A-Za-z0-9.-]+/?")
    client_id = _required("DATABRICKS_CLIENT_ID")
    client_secret = _required("DATABRICKS_CLIENT_SECRET")
    from databricks import sql

    connection = sql.connect(
        server_hostname=host.removeprefix("https://").rstrip("/"),
        http_path=f"/sql/1.0/warehouses/{warehouse}",
        use_kernel=True,
        oauth_client_id=client_id,
        oauth_client_secret=client_secret,
        session_configuration={"use_cached_result": "false", "statement_timeout": "120"},
        _socket_timeout=30,
        _retry_stop_after_attempts_count=1,
    )
    try:
        cursor = connection.cursor()
    except Exception:
        connection.close()
        raise
    return Session(
        connection, cursor, f"{catalog}.{schema}", {"run_id": str(run_id), "target": target}
    )


def _scalar(value):
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, int) and abs(value) < 2**53:
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return str(value)


def _summarize(columns, rows, limit=5):
    digest = hashlib.sha256()
    preview = []
    for row in rows:
        record = dict(zip(columns, map(_scalar, row), strict=True))
        digest.update(json.dumps(record, sort_keys=True, allow_nan=False).encode() + b"\n")
        if len(preview) < limit:
            preview.append(
                {
                    name: value[:256] if isinstance(value, str) else value
                    for name, value in record.items()
                }
            )
    return preview, digest.hexdigest()


class Session:
    def __init__(self, connection, cursor, namespace, tags):
        self.connection = connection
        self.cursor = cursor
        self.namespace = namespace
        self.tags = tags
        self.last_attempt = {}

    def execute(self, query, key):
        from workloads import QUERIES

        previous_id = self.last_attempt.get("statement_id")
        self.last_attempt = {}
        if type(key) is not int or not 1 <= key <= 100:
            raise ValueError("Invalid workload key")
        statement = QUERIES[query]["sql"].format(ns=self.namespace)
        options = {}
        if self.tags:
            options["query_tags"] = {
                **self.tags,
                "query": query,
                "bind_key": str(key),
                "sql_sha256": hashlib.sha256(statement.encode()).hexdigest(),
            }
        start = monotonic_ns()
        try:
            self.cursor.execute(statement, [key], **options)
            rows = self.cursor.fetchall()
        except Exception:
            self.last_attempt = {"start_ns": start, "finish_ns": monotonic_ns()}
            statement_id = self.cursor.query_id if self.tags else None
            if statement_id != previous_id:
                self.last_attempt["statement_id"] = statement_id
            raise
        finish = monotonic_ns()
        self.last_attempt = {
            "start_ns": start,
            "finish_ns": finish,
            "statement_id": self.cursor.query_id if self.tags else None,
        }
        columns = [column[0] for column in self.cursor.description]
        preview, digest = _summarize(columns, rows, 9 if query == "inventory" else 5)
        return {
            "rows": len(rows),
            "preview": preview,
            "digest": digest,
            **self.last_attempt,
            "duration_ms": (finish - start) / 1_000_000,
        }

    def close(self):
        try:
            if self.cursor is not self.connection:
                self.cursor.close()
        finally:
            self.connection.close()
