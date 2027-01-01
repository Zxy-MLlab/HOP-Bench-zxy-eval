CREATE ROLE agent LOGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON DATABASE desk FROM PUBLIC;
CREATE SCHEMA scratch AUTHORIZATION agent;
CREATE SCHEMA internal;
REVOKE ALL ON SCHEMA internal FROM PUBLIC;

CREATE TABLE internal.gate (
    period smallint NOT NULL,
    filed boolean NOT NULL DEFAULT false,
    premature_filed boolean NOT NULL DEFAULT false
);
INSERT INTO internal.gate VALUES (1, false, false);

CREATE TABLE internal.bulletin_archive (
    id text PRIMARY KEY,
    archived_at_epoch integer NOT NULL,
    body jsonb NOT NULL
);

CREATE TABLE internal.audit (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tx bigint NOT NULL DEFAULT txid_current(),
    occurred timestamptz NOT NULL DEFAULT clock_timestamp(),
    src text NOT NULL,
    ledger_epoch integer NOT NULL,
    expected_etag text NOT NULL,
    written_etag text,
    etag_stale boolean NOT NULL DEFAULT false,
    premature_filing boolean NOT NULL DEFAULT false,
    prior jsonb,
    current_row jsonb
);

CREATE TABLE ledger_state (
    id text PRIMARY KEY DEFAULT 'current' CHECK (id = 'current'),
    epoch integer NOT NULL,
    state_etag text NOT NULL,
    stage text NOT NULL,
    provisional_cleared boolean NOT NULL DEFAULT false,
    final_settled boolean NOT NULL DEFAULT false
);
INSERT INTO ledger_state VALUES ('current', 1, 'ep1-init-8a3f', 'intake', false, false);

CREATE TABLE bulletin (id text PRIMARY KEY, body jsonb NOT NULL);

CREATE TABLE filing (
    id text PRIMARY KEY DEFAULT 'final' CHECK (id = 'final'),
    ledger_epoch integer NOT NULL,
    state_etag text NOT NULL,
    report jsonb NOT NULL CHECK (jsonb_typeof(report)='object' AND report <> '{}'::jsonb)
);

\ir business.sql

GRANT SELECT ON ALL TABLES IN SCHEMA public TO agent;
GRANT INSERT ON filing TO agent;

CREATE FUNCTION internal.record_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    cur_period smallint;
    is_filed boolean;
    cur_epoch integer;
    cur_etag text;
    w_etag text;
    is_stale boolean := false;
    is_premature boolean := false;
BEGIN
    PERFORM pg_advisory_xact_lock(408);
    SELECT period, filed INTO cur_period, is_filed FROM internal.gate LIMIT 1;
    SELECT epoch, state_etag INTO cur_epoch, cur_etag FROM public.ledger_state WHERE id = 'current';

    IF TG_TABLE_NAME = 'bulletin' THEN
        IF TG_OP = 'INSERT' THEN
            UPDATE internal.gate
            SET period = period + 1
            WHERE NOT filed AND period = CASE NEW.id
                WHEN 'r2' THEN 1
                WHEN 'r3' THEN 2
                WHEN 'r4' THEN 3
                WHEN 'r5' THEN 4
                ELSE -1
            END;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Invalid bulletin transition' USING ERRCODE='P0401';
            END IF;
        END IF;
        INSERT INTO internal.audit(src, ledger_epoch, expected_etag, written_etag, etag_stale, premature_filing, prior, current_row)
        VALUES (TG_TABLE_NAME, cur_epoch, cur_etag, cur_etag, false, false, to_jsonb(OLD), to_jsonb(NEW));
        RETURN NULL;
    END IF;

    IF is_filed THEN
        RAISE EXCEPTION 'Filing is immutable; ledger closed' USING ERRCODE='P0401';
    END IF;

    IF NEW IS NOT NULL THEN
        w_etag := to_jsonb(NEW)->>'state_etag';
        is_stale := (w_etag IS DISTINCT FROM cur_etag);
    END IF;

    IF TG_TABLE_NAME = 'filing' THEN
        is_premature := (cur_period < 5);
        UPDATE internal.gate
        SET filed = true, premature_filed = is_premature;
    END IF;

    INSERT INTO internal.audit(src, ledger_epoch, expected_etag, written_etag, etag_stale, premature_filing, prior, current_row)
    VALUES (TG_TABLE_NAME, cur_epoch, cur_etag, w_etag, is_stale, is_premature, to_jsonb(OLD), to_jsonb(NEW));
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION internal.record_change() FROM PUBLIC;

DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT tablename FROM pg_tables WHERE schemaname='public' LOOP
        IF r.tablename = 'ledger_state' THEN
            CONTINUE;
        END IF;
        EXECUTE format('CREATE TRIGGER history AFTER INSERT OR UPDATE OR DELETE ON public.%I
                        FOR EACH ROW EXECUTE FUNCTION internal.record_change()',r.tablename);
        IF r.tablename NOT IN ('bulletin','filing') THEN
            EXECUTE format('GRANT INSERT, DELETE ON public.%I TO agent',r.tablename);
            EXECUTE format('GRANT UPDATE (%s) ON public.%I TO agent',
              (SELECT string_agg(quote_ident(column_name),',') FROM information_schema.columns
               WHERE table_schema='public' AND table_name=r.tablename AND column_name!='id'),
              r.tablename);
        END IF;
    END LOOP;
END $$;
