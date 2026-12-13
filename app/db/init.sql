CREATE TABLE IF NOT EXISTS jitter_configs (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    base_delay_ms INTEGER NOT NULL DEFAULT 200 CHECK (base_delay_ms >= 0 AND base_delay_ms <= 5000),
    jitter_ms INTEGER NOT NULL DEFAULT 100 CHECK (jitter_ms >= 0 AND jitter_ms <= 3000),
    delay_target VARCHAR(16) NOT NULL DEFAULT 'DB' CHECK (delay_target IN ('BE', 'DB', 'BOTH')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO jitter_configs (id, base_delay_ms, jitter_ms, delay_target)
VALUES (1, 200, 100, 'DB')
ON CONFLICT (id) DO NOTHING;
