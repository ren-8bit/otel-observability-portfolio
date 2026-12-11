package main

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"portfolio-backend/internal/handler"
	"portfolio-backend/internal/repository"
	"portfolio-backend/internal/telemetry"
)

func healthHandler(w http.ResponseWriter, r *http.Request) {
	// TODO: DB接続などの依存関係処理
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusOK)
	_ = json.NewEncoder(w).Encode(map[string]string{"status": "ok"})
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	shutdownTelemetry, err := telemetry.Init(ctx)
	if err != nil {
		slog.Error("failed to initialize telemetry", "err", err)
		os.Exit(1)
	}

	dsn := os.Getenv("DATABASE_URL")
	if dsn == "" {
		slog.Error("DATABASE_URL is required")
		os.Exit(1)
	}

	db, err := telemetry.OpenDB(ctx, dsn)
	if err != nil {
		slog.Error("failed to connect database", "err", err)
		os.Exit(1)
	}
	defer db.Close()

	repo := repository.New(db)
	mux := http.NewServeMux()
	handler.RegisterRoutes(mux, repo)

	http.HandleFunc("/healthz", healthHandler)
	srv := &http.Server{
		Addr:              ":8080",
		Handler:           telemetry.WrapHTTPHandler(mux),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      30 * time.Second, // ジッター遅延検証に耐えられるよう余裕を確保
		IdleTimeout:       60 * time.Second,
	}

	go func() {
		slog.Info("backend server listening", "addr", srv.Addr)
		if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			slog.Error("http server error", "err", err)
			stop()
		}
	}()

	<-ctx.Done()
	slog.Info("shutting down backend server")

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()

	_ = srv.Shutdown(shutdownCtx)
	_ = shutdownTelemetry(shutdownCtx)
}
