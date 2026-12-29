\set ON_ERROR_STOP on
BEGIN;
\ir ../app/schema.sql
GRANT USAGE ON SCHEMA public TO :"console_role", :"worker_role";
GRANT SELECT ON lab_runs, lab_heartbeat TO :"console_role", :"worker_role";
GRANT SELECT ON lab_dashboard_events TO :"console_role", :"worker_role";
GRANT INSERT ON lab_dashboard_events TO :"worker_role";
GRANT INSERT (id,active,status,config,updated), UPDATE (active,status,stop_requested)
    ON lab_runs TO :"console_role";
GRANT UPDATE (active,status,updated,events,summary,error) ON lab_runs TO :"worker_role";
GRANT INSERT, UPDATE ON lab_heartbeat TO :"worker_role";
GRANT SELECT ON lab_targets TO :"console_role", :"worker_role";
GRANT INSERT, UPDATE ON lab_targets TO :"worker_role";
COMMIT;
