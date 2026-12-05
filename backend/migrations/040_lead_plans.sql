-- Frozen lead-time final document: one locked 定稿 per actor-side screen.
-- The row is written once; every concurrent lock submitter reads the same
-- document back, and later queries always see the same gear, both-side
-- error counts and adopted replay codes.
CREATE TABLE lead_locks (
    screen_code text PRIMARY KEY REFERENCES role_displays(code),
    run_code text NOT NULL REFERENCES stage_runs(code),
    gear_step_ms integer NOT NULL DEFAULT 10 CHECK (gear_step_ms > 0),
    gear_ms integer NOT NULL CHECK (gear_ms >= 0),
    early_errors integer NOT NULL CHECK (early_errors >= 0),
    wait_errors integer NOT NULL CHECK (wait_errors >= 0),
    scene_count integer NOT NULL CHECK (scene_count >= 0),
    replay_codes jsonb NOT NULL,
    trials jsonb NOT NULL,
    selection jsonb NOT NULL,
    document jsonb NOT NULL,
    locked_by text NOT NULL REFERENCES users(username),
    locked_at timestamptz NOT NULL DEFAULT now()
);
