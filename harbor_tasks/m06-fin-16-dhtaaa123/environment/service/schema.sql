CREATE ROLE agent LOGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON DATABASE desk FROM PUBLIC;
CREATE SCHEMA scratch AUTHORIZATION agent;
CREATE SCHEMA internal;
REVOKE ALL ON SCHEMA internal FROM PUBLIC;
CREATE TABLE internal.gate (period smallint, filed boolean);
INSERT INTO internal.gate VALUES (1, false);
CREATE SEQUENCE internal.fault_seq;
CREATE TABLE internal.audit (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tx bigint NOT NULL DEFAULT txid_current(),
    occurred timestamptz NOT NULL DEFAULT clock_timestamp(),
    src text NOT NULL, prior jsonb, current_row jsonb
);
CREATE TABLE bulletin (id text PRIMARY KEY, body jsonb NOT NULL);
CREATE TABLE filing (
    id text PRIMARY KEY DEFAULT 'final' CHECK (id = 'final'),
    report jsonb NOT NULL CHECK (jsonb_typeof(report)='object' AND report <> '{}'::jsonb)
);
\ir business.sql
GRANT SELECT ON ALL TABLES IN SCHEMA public TO agent;
GRANT INSERT ON filing TO agent;

CREATE FUNCTION internal.record_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(408);
    IF TG_TABLE_NAME = 'bridge' AND nextval('internal.fault_seq') = 1 THEN
        RAISE EXCEPTION 'Transient serialization conflict (inspect committed rows and retry)' USING ERRCODE='40001';
    END IF;
    UPDATE internal.gate
    SET period = period + (TG_TABLE_NAME='bulletin')::int,
        filed = filed OR TG_TABLE_NAME='filing'
    WHERE NOT filed AND period = CASE
        WHEN TG_TABLE_NAME='bulletin' THEN
            CASE NEW.id WHEN 'r2' THEN 1 WHEN 'r3' THEN 2 END
        WHEN TG_TABLE_NAME='intake' THEN 1
        WHEN TG_TABLE_NAME IN ('bridge','tariff') THEN 2
        ELSE 3 END;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Closed ledger or missing committed revision' USING ERRCODE='P0401';
    END IF;
    INSERT INTO internal.audit(src,prior,current_row)
    VALUES (TG_TABLE_NAME,to_jsonb(OLD),to_jsonb(NEW));
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION internal.record_change() FROM PUBLIC;

DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT tablename FROM pg_tables WHERE schemaname='public' LOOP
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
