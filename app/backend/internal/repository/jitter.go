package repository

import (
	"context"
	"database/sql"
	"time"
)

type JitterConfig struct {
	BaseDelayMs int       `json:"base_delay_ms"`
	JitterMs    int       `json:"jitter_ms"`
	DelayTarget string    `json:"delay_target"` // Items: ["BE", "DB", "BOTH"]
	UpdatedAt   time.Time `json:"updated_at"`
}

type Repository struct {
	db *sql.DB
}

func New(db *sql.DB) *Repository {
	return &Repository{db: db}
}

// ジッター設定の取得
func (r *Repository) GetConfig(ctx context.Context) (JitterConfig, error) {
	var cfg JitterConfig
	err := r.db.QueryRowContext(ctx, `
		SELECT base_delay_ms, jitter_ms, delay_target, updated_at
		FROM jitter_configs
		WHERE id = 1
	`).Scan(&cfg.BaseDelayMs, &cfg.JitterMs, &cfg.DelayTarget, &cfg.UpdatedAt)
	return cfg, err
}

// ジッター設定の更新
func (r *Repository) UpdateConfig(ctx context.Context, cfg JitterConfig) (JitterConfig, error) {
	var updated JitterConfig
	err := r.db.QueryRowContext(ctx, `
		UPDATE jitter_configs
		SET base_delay_ms = $1,
		    jitter_ms     = $2,
		    delay_target  = $3,
		    updated_at    = NOW()
		WHERE id = 1
		RETURNING base_delay_ms, jitter_ms, delay_target, updated_at
	`, cfg.BaseDelayMs, cfg.JitterMs, cfg.DelayTarget).Scan(
		&updated.BaseDelayMs, &updated.JitterMs, &updated.DelayTarget, &updated.UpdatedAt,
	)
	return updated, err
}

// [DB起因のエミュレーション] スロークエリスパンの発生
func (r *Repository) SimulateDBSleep(ctx context.Context, delayMs int) error {
	if delayMs <= 0 {
		return nil
	}
	seconds := float64(delayMs) / 1000.0
	_, err := r.db.ExecContext(ctx, `SELECT pg_sleep($1)`, seconds)
	return err
}
