package main

import (
	"bytes"
	"context"
	"crypto/subtle"
	"log"
	"net/http"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"sync"
	"time"
)

var allowedRoutes = map[string][]string{
	"/rebuild/backend":  {"backend"},
	"/rebuild/frontend": {"frontend"},
	"/rebuild/all":      {"backend", "frontend"},
}

type rebuilderServer struct {
	token          string
	composeFile    string
	defaultProject string
	timeout        time.Duration
	mu             sync.Mutex
}

func main() {
	token := strings.TrimSpace(os.Getenv("REBUILDER_TOKEN"))
	if token == "" {
		log.Fatal("REBUILDER_TOKEN must be set")
	}

	timeoutSec := 300
	if raw := strings.TrimSpace(os.Getenv("REBUILDER_TIMEOUT_SEC")); raw != "" {
		if v, err := strconv.Atoi(raw); err == nil && v >= 30 {
			timeoutSec = v
		}
	}

	srv := &rebuilderServer{
		token:          token,
		composeFile:    envOrDefault("COMPOSE_FILE_PATH", "/workspace/docker-compose.yaml"),
		defaultProject: envOrDefault("COMPOSE_PROJECT_NAME", "otel-observability-portfolio"),
		timeout:        time.Duration(timeoutSec) * time.Second,
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/health", srv.handleHealth)
	for path := range allowedRoutes {
		mux.HandleFunc(path, srv.handleRebuild)
	}

	addr := envOrDefault("REBUILDER_LISTEN_ADDR", ":8090")
	httpServer := &http.Server{
		Addr:              addr,
		Handler:           mux,
		ReadHeaderTimeout: 5 * time.Second,
		WriteTimeout:      srv.timeout + 15*time.Second,
	}

	log.Printf("rebuilder listening on %s (compose=%s, timeout=%s)", addr, srv.composeFile, srv.timeout)
	log.Fatal(httpServer.ListenAndServe())
}

func envOrDefault(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func (s *rebuilderServer) handleHealth(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed\n", http.StatusMethodNotAllowed)
		return
	}
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write([]byte("ok\n"))
}

func (s *rebuilderServer) handleRebuild(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed\n", http.StatusMethodNotAllowed)
		return
	}

	provided := r.Header.Get("X-Rebuilder-Token")
	if subtle.ConstantTimeCompare([]byte(provided), []byte(s.token)) != 1 {
		http.Error(w, "unauthorized\n", http.StatusUnauthorized)
		return
	}

	targets, ok := allowedRoutes[r.URL.Path]
	if !ok {
		http.NotFound(w, r)
		return
	}

	if !s.mu.TryLock() {
		http.Error(w, "another rebuild is already in progress\n", http.StatusConflict)
		return
	}
	defer s.mu.Unlock()

	project := s.detectComposeProject(r.Context())
	args := append([]string{
		"compose",
		"--project-name", project,
		"-f", s.composeFile,
		"up", "-d", "--build", "--no-deps",
	}, targets...)

	ctx, cancel := context.WithTimeout(r.Context(), s.timeout)
	defer cancel()

	log.Printf("starting rebuild: project=%s targets=%v", project, targets)
	cmd := exec.CommandContext(ctx, "docker", args...)
	var out bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &out

	err := cmd.Run()
	body := tailBytes(out.Bytes(), 16384)

	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	if err != nil {
		log.Printf("rebuild failed: targets=%v err=%v", targets, err)
		w.WriteHeader(http.StatusInternalServerError)
		_, _ = w.Write(body)
		_, _ = w.Write([]byte("\nrebuilder error: " + err.Error() + "\n"))
		return
	}

	log.Printf("rebuild succeeded: targets=%v", targets)
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(body)
}

func (s *rebuilderServer) detectComposeProject(parent context.Context) string {
	for _, name := range []string{"portfolio-backend", "portfolio-envoy"} {
		ctx, cancel := context.WithTimeout(parent, 5*time.Second)
		out, err := exec.CommandContext(
			ctx,
			"docker", "inspect", name,
			"--format", `{{index .Config.Labels "com.docker.compose.project"}}`,
		).Output()
		cancel()
		if err == nil {
			if proj := strings.TrimSpace(string(out)); proj != "" && proj != "<no value>" {
				return proj
			}
		}
	}
	return s.defaultProject
}

func tailBytes(b []byte, max int) []byte {
	if len(b) <= max {
		return b
	}
	return b[len(b)-max:]
}
