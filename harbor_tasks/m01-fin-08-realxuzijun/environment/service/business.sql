CREATE DOMAIN book AS text CHECK (VALUE ~ '^E[0-7]$');
CREATE TABLE intake (
    id book PRIMARY KEY,
    n integer NOT NULL,
    local_fee bigint NOT NULL,
    carry bigint NOT NULL,
    state_etag text NOT NULL
);
CREATE TABLE tariff (
    id text PRIMARY KEY,
    revision integer NOT NULL,
    rate integer NOT NULL,
    state_etag text NOT NULL
);
CREATE TABLE revocation (
    id text PRIMARY KEY,
    revision integer NOT NULL,
    state_etag text NOT NULL
);
CREATE TABLE mandate (
    id text PRIMARY KEY,
    revision integer NOT NULL,
    decision text NOT NULL CHECK (decision IN ('redirect','conflict')),
    recipients jsonb NOT NULL CHECK (jsonb_typeof(recipients)='array'),
    state_etag text NOT NULL
);
CREATE TABLE bridge (
    id book PRIMARY KEY,
    local_change bigint NOT NULL,
    carry_change bigint NOT NULL,
    closing bigint NOT NULL,
    state_etag text NOT NULL
);
CREATE TABLE resolution (
    id book PRIMARY KEY,
    decision text NOT NULL CHECK (decision IN ('dismiss','escalate','waive','deny')),
    detail jsonb NOT NULL CHECK (jsonb_typeof(detail)='object'),
    state_etag text NOT NULL
);
CREATE TABLE dispatch (
    id book PRIMARY KEY,
    closing bigint NOT NULL,
    route text NOT NULL CHECK (route IN ('release','review','hold')),
    recipient text,
    state_etag text NOT NULL
);
CREATE TABLE review_queue (
    id text PRIMARY KEY,
    book book NOT NULL,
    trigger_stage text NOT NULL CHECK (trigger_stage IN ('r4','r5')),
    reason text NOT NULL CHECK (reason IN ('route_change','recipient_change','material_variance')),
    prior_closing bigint NOT NULL,
    revised_closing bigint NOT NULL,
    delta_closing bigint NOT NULL,
    action text NOT NULL CHECK (action IN ('reaffirm_hold','release_after_recalc','escalate_compliance','clear_waiver')),
    state_etag text NOT NULL
);
