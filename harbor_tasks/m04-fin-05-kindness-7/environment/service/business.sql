CREATE DOMAIN book AS text CHECK (VALUE ~ '^Q[0-7]$');
CREATE TABLE intake (id book PRIMARY KEY, n integer NOT NULL, local_fee bigint NOT NULL, carry bigint NOT NULL);
-- Register the effective instructions once per contract, delegation or delivery file.
-- Allow validly shaped mistakes. The agent does not see a correctness oracle.
CREATE TABLE tariff (id text PRIMARY KEY, revision integer NOT NULL, bp integer NOT NULL);
CREATE TABLE revocation (id text PRIMARY KEY, revision integer NOT NULL);
CREATE TABLE mandate (
    id text PRIMARY KEY, revision integer NOT NULL,
    decision text NOT NULL CHECK (decision IN ('redirect','conflict')),
    recipients jsonb NOT NULL CHECK (jsonb_typeof(recipients)='array')
);
CREATE TABLE bridge (id book PRIMARY KEY, local_change bigint NOT NULL, carry_change bigint NOT NULL, closing bigint NOT NULL);
CREATE TABLE resolution (
    id book PRIMARY KEY,
    decision text NOT NULL CHECK (decision IN ('dismiss','escalate','waive','deny')),
    detail jsonb NOT NULL CHECK (jsonb_typeof(detail)='object')
);
CREATE TABLE dispatch (
    id book PRIMARY KEY, closing bigint NOT NULL,
    route text NOT NULL CHECK (route IN ('release','review','hold')),
    recipient text
);
