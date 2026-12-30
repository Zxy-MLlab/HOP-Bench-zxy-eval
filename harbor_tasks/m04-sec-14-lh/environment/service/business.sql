CREATE DOMAIN tail AS text CHECK (VALUE ~ '^FLT-80[1-8]$');
CREATE TABLE intake (id tail PRIMARY KEY, net_cycles integer NOT NULL, waiver text NOT NULL, hold_v1 boolean NOT NULL);
CREATE TABLE acknowledgement (id text PRIMARY KEY, policy_version text NOT NULL);
CREATE TABLE disposition (id tail PRIMARY KEY, held boolean NOT NULL);
CREATE TABLE cascade (id text PRIMARY KEY DEFAULT 'fleet' CHECK (id='fleet'), held_docs text[] NOT NULL, triggered boolean NOT NULL);
