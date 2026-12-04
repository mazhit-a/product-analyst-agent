DROP SCHEMA IF EXISTS analyst_demo CASCADE;
CREATE SCHEMA analyst_demo;
SET search_path = analyst_demo;

CREATE TABLE accounts (
    account_id uuid PRIMARY KEY,
    role text NOT NULL DEFAULT 'member',
    signed_up_at timestamptz NOT NULL DEFAULT now(),
    is_internal boolean NOT NULL DEFAULT false
);
CREATE TABLE events (
    id bigserial PRIMARY KEY,
    event text NOT NULL,
    account_id uuid REFERENCES accounts(account_id),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    client text NOT NULL DEFAULT 'web',
    app_version text,
    properties jsonb NOT NULL DEFAULT '{}'
);
CREATE TABLE orders (
    id bigserial PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES accounts(account_id),
    amount numeric(12, 2) NOT NULL DEFAULT 0,
    status text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    fulfilled_at timestamptz
);
CREATE TABLE workspaces (
    workspace_key text PRIMARY KEY,
    owner_account_id uuid NOT NULL REFERENCES accounts(account_id),
    team_id text NOT NULL
);
