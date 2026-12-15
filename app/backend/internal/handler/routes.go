package handler

import (
	"context"
	"encoding/json"
	"log/slog"
	"math/rand/v2"
	"net/http"
	"time"

	"portfolio-backend/internal/repository"
	"portfolio-backend/internal/telemetry"
)

type Handler struct {
	repo *repository.Repository
}

func RegisterRoutes(mux *http.ServeMux, repo *repository.Repository) {
	h := &Handler{repo: repo}
	mux.HandleFunc("GET /__health/backend", h.lightHealthCheckHandler)
	mux.HandleFunc("GET /api/health", h.handleHealth)
	mux.HandleFunc("GET /api/jitter/config", h.handleGetConfig)
	mux.HandleFunc("POST /api/jitter/config", h.handleUpdateConfig)
	mux.HandleFunc("POST /api/jitter/execute", h.handleExecuteJitter)
}

func (h *Handler) handleHealth(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

// 軽量ヘルスチェック
func (h *Handler) lightHealthCheckHandler(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

func (h *Handler) handleGetConfig(w http.ResponseWriter, r *http.Request) {
	cfg, err := h.repo.GetConfig(r.Context())
	if err != nil {
		slog.ErrorContext(r.Context(), "failed to get jitter config", "err", err)
		writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "failed to load config"})
		return
	}
	writeJSON(w, http.StatusOK, cfg)
}

func (h *Handler) handleUpdateConfig(w http.ResponseWriter, r *http.Request) {
	var req repository.JitterConfig
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid json body"})
		return
	}
	if req.BaseDelayMs < 0 || req.BaseDelayMs > 5000 || req.JitterMs < 0 || req.JitterMs > 3000 {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "delay values out of allowed range"})
		return
	}
	switch req.DelayTarget {
	case "BE", "DB", "BOTH":
	default:
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "delay_target must be BE, DB, or BOTH"})
		return
	}

	updated, err := h.repo.UpdateConfig(r.Context(), req)
	if err != nil {
		slog.ErrorContext(r.Context(), "failed to update jitter config", "err", err)
		writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "failed to save config"})
		return
	}

	slog.InfoContext(r.Context(), "jitter config updated",
		"base_delay_ms", updated.BaseDelayMs,
		"jitter_ms", updated.JitterMs,
		"delay_target", updated.DelayTarget,
	)
	writeJSON(w, http.StatusOK, updated)
}

func (h *Handler) handleExecuteJitter(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	start := time.Now()

	cfg, err := h.repo.GetConfig(ctx)
	if err != nil {
		slog.ErrorContext(ctx, "failed to fetch config for execution", "err", err)
		writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "failed to load config"})
		return
	}

	extraJitter := 0
	if cfg.JitterMs > 0 {
		extraJitter = rand.IntN(cfg.JitterMs + 1)
	}
	totalDelayMs := cfg.BaseDelayMs + extraJitter

	beDelayMs, dbDelayMs := 0, 0
	switch cfg.DelayTarget {
	case "BE":
		beDelayMs = totalDelayMs
	case "DB":
		dbDelayMs = totalDelayMs
	case "BOTH":
		beDelayMs = totalDelayMs / 2
		dbDelayMs = totalDelayMs - beDelayMs
	}

	// BEアプリ層の遅延シミュレーション
	if beDelayMs > 0 {
		_ = telemetry.TraceSection(ctx, "app.simulate_be_jitter", func(_ context.Context) error {
			time.Sleep(time.Duration(beDelayMs) * time.Millisecond)
			return nil
		})
	}

	// DB層のスロークエリ遅延シミュレーション
	if dbDelayMs > 0 {
		if err := h.repo.SimulateDBSleep(ctx, dbDelayMs); err != nil {
			slog.ErrorContext(ctx, "failed to simulate db sleep", "err", err)
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "db sleep failed"})
			return
		}
	}

	elapsedMs := time.Since(start).Milliseconds()
	traceID := telemetry.TraceIDFromContext(ctx)

	slog.InfoContext(ctx, "jitter simulation executed",
		"delay_target", cfg.DelayTarget,
		"be_delay_ms", beDelayMs,
		"db_delay_ms", dbDelayMs,
		"elapsed_ms", elapsedMs,
	)

	writeJSON(w, http.StatusOK, map[string]any{
		"trace_id":     traceID,
		"delay_target": cfg.DelayTarget,
		"be_delay_ms":  beDelayMs,
		"db_delay_ms":  dbDelayMs,
		"actual_ms":    elapsedMs,
		"executed_at":  time.Now().UTC(),
	})
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}
