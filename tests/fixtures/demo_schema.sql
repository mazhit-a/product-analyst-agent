DROP SCHEMA IF EXISTS analyst_demo CASCADE;
CREATE SCHEMA analyst_demo;
SET search_path = analyst_demo;

CREATE TABLE workspaces (
    id uuid PRIMARY KEY,
    team text NOT NULL,
    is_internal boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE notes (
    id bigserial PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES workspaces(id),
    edited_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE orders (
    id bigserial PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES workspaces(id),
    status text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE api_requests (
    id bigserial PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES workspaces(id),
    endpoint text NOT NULL,
    status_code integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ui_events (
    id bigserial PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES workspaces(id),
    name text NOT NULL,
    kind text NOT NULL DEFAULT 'ok',
    app_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
