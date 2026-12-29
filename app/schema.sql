CREATE TABLE IF NOT EXISTS lab_runs (
    id text PRIMARY KEY,
    active integer UNIQUE CHECK (active = 1),
    status text NOT NULL,
    config text NOT NULL,
    events text NOT NULL DEFAULT '[]',
    summary text NOT NULL DEFAULT '{}',
    error text,
    stop_requested integer NOT NULL DEFAULT 0,
    updated double precision NOT NULL
);
CREATE TABLE IF NOT EXISTS lab_dashboard_events (
    run_id text NOT NULL REFERENCES lab_runs(id),
    cursor_id integer NOT NULL,
    seq integer NOT NULL,
    payload text NOT NULL,
    PRIMARY KEY (run_id, cursor_id)
);
CREATE INDEX IF NOT EXISTS lab_dashboard_events_seq ON lab_dashboard_events(run_id, seq);
CREATE TABLE IF NOT EXISTS lab_heartbeat (
    slot integer PRIMARY KEY,
    updated double precision NOT NULL
);
CREATE TABLE IF NOT EXISTS lab_targets (
    slot integer PRIMARY KEY,
    observed double precision NOT NULL,
    payload text NOT NULL
);
