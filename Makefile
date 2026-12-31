SHELL := /bin/bash
.DEFAULT_GOAL := help

ENV_FILE := .env.aiops
ENV_EXAMPLE := .env.aiops.example
COMPOSE_BASE := docker-compose.yaml
COMPOSE_AIOPS := docker-compose.aiops.yaml
COMPOSE := docker compose --env-file $(ENV_FILE) -f $(COMPOSE_BASE) -f $(COMPOSE_AIOPS)

AI_CONTAINER := ai-dev
TRIVY_IMAGE ?= aquasec/trivy:0.77.0
TTY_FLAG := $(shell [ -t 0 ] && echo -it || echo -i)
CURDIR := $$(git rev-parse --show-toplevel)

KEEP_COUNT ?= 5
export KEEP_COUNT
export TASK
export REF

.PHONY: help aiops-clean aiops-clean-dry aiops-init aiops-up aiops-stop aiops-down aiops-check aiops-shell \
        rebuilder-set-token diagnose grafana-update loopdev loopdev-auto loopdev-status loopdev-rollback loopdev-abort sec-scan 

help:
	@echo "Usage: make <target> [VARIABLE=value]"
	@echo ""
	@echo "Setup & Lifecycle:"
	@echo "  make aiops-clean-dry                AIOpsで作成されたディレクトリとブランチを削除する（動作確認用）"
	@echo "  make aiops-clean                    AIOpsで作成されたディレクトリとブランチを削除する"
	@echo "  make aiops-init                     サブモジュール取得・.env.aiops生成・実行権限を初期化する"
	@echo "  make aiops-up                       監視基盤 + Ollama + ai-dev を一括起動する"
	@echo "  make aiops-stop                     監視基盤を残したまま Ollama と ai-dev のみ停止する"
	@echo "  make aiops-down                     全コンテナを停止・削除する（ボリュームは保持）"
	@echo "  make aiops-check                    ai-dev 内のツールと内部ネットワーク疎通を確認する"
	@echo "  make aiops-shell                    ai-dev コンテナへ対話シェルで接続する"
	@echo ""
	@echo "Observability & LoopDev:"
	@echo "  make diagnose                       観測サマリーを取得し loopdev/diagnose-latest.txt へ保存する"
	@echo "  make loopdev TASK='<課題>'          指定課題を起点に修正〜再計測〜ローカルcommitまで反復する"
	@echo "  make loopdev-auto                   監視異常検知時のみ自動修復ループを実行する"
	@echo "  make loopdev-status                 現在の作業ブランチ・チェックポイント・診断状態を表示する"
	@echo "  make loopdev-rollback [REF=<タグ>]  直前の正常状態へ切り戻しコンテナを復旧する"
	@echo "  make loopdev-abort                  開始前の元ブランチへ戻しコンテナを復旧する"
	@echo ""
	@echo "Security & Documentation Data:"
	@echo "  make sec-scan                       Trivy診断を実行し中間CSV・Markdown表を docs/vulnerabilities/ へ生成する"

aiops-clean-dry:
	@if docker ps --format '{{.Names}}' | grep -qx '$(AI_CONTAINER)'; then \
		$(COMPOSE) exec -e KEEP_COUNT $(AI_CONTAINER) /workspace/scripts/aiops-cleanup.sh --dry-run; \
	else \
		KEEP_COUNT=$(KEEP_COUNT) ./scripts/aiops-cleanup.sh --dry-run; \
	fi

aiops-clean:
	@if docker ps --format '{{.Names}}' | grep -qx '$(AI_CONTAINER)'; then \
		$(COMPOSE) exec -e KEEP_COUNT $(AI_CONTAINER) /workspace/scripts/aiops-cleanup.sh; \
	else \
		KEEP_COUNT=$(KEEP_COUNT) ./scripts/aiops-cleanup.sh; \
	fi

env-init:
	@test -f $(ENV_FILE) || (cp $(ENV_EXAMPLE) $(ENV_FILE) && echo "Created $(ENV_FILE) from $(ENV_EXAMPLE)")

aiops-init: env-init
	git submodule update --init --recursive
	chmod 755 aiops/operator/scripts/entrypoint.sh aiops/ollama-init.sh aiops/operator/scripts/aiops-diagnose.sh scripts/loopdev.sh
	@mkdir -p loopdev
	@if [ -f .git/info/exclude ]; then \
		grep -qxF '.env.aiops' .git/info/exclude || echo '.env.aiops' >> .git/info/exclude; \
		grep -qxF 'loopdev/' .git/info/exclude || echo 'loopdev/' >> .git/info/exclude; \
	fi

aiops-up: aiops-init
	$(COMPOSE) up -d --build --force-recreate ai-dev rebuilder

aiops-stop: env-init
	$(COMPOSE) stop ai-dev rebuilder

aiops-down: aiops-init
	$(COMPOSE) down ai-dev rebuilder

aiops-check:
	$(COMPOSE) exec $(AI_CONTAINER) sh -c '\
		echo "--- Tool Versions ---"; \
		go version; node -v && claude --version; \
		echo "--- Internal Network Reachability ---"; \
		for url in \
			http://rebuilder:8090/health \
			http://prometheus:9090/-/ready \
			http://loki:3100/ready \
			http://tempo:3200/ready \
			http://envoy:9901/ready; do \
			code=$$(curl -sS -o /dev/null -w "%{http_code}" --max-time 3 "$$url" 2>/dev/null || echo "ERR"); \
			printf "%-40s status=%s\n" "$$url" "$$code"; \
		done'

aiops-shell: aiops-init
	$(COMPOSE) exec $(AI_CONTAINER) /bin/bash

rebuilder-set-token: aiops-init
	sed -i '' -E "s/^(REBUILDER_TOKEN)=.*$$/\1=$$(openssl rand -hex 24)/g" $(ENV_FILE)

diagnose:
	$(COMPOSE) exec $(AI_CONTAINER) /workspace/aiops/operator/scripts/aiops-diagnose.sh \
		--output /workspace/loopdev/diagnose-latest.txt

grafana-update:
	scripts/update-grafana-dashboard.sh

loopdev:
	@if [ -z "$$TASK" ]; then \
		echo 'ERROR: TASK が未指定です。例: make loopdev TASK="GET /api/health の仕様を追記する"' >&2; \
		exit 2; \
	fi
	$(COMPOSE) exec -e TASK $(AI_CONTAINER) sh -c '/workspace/scripts/loopdev.sh "$$TASK"'

loopdev-auto:
	$(COMPOSE) exec $(AI_CONTAINER) /workspace/scripts/loopdev.sh --auto

loopdev-status:
	$(COMPOSE) exec $(AI_CONTAINER) /workspace/scripts/loopdev.sh --status

loopdev-rollback:
	$(COMPOSE) exec -e REF $(TTY_FLAG) $(AI_CONTAINER) sh -c 'exec /workspace/scripts/loopdev.sh --rollback "$$REF"'

loopdev-abort:
	$(COMPOSE) exec $(TTY_FLAG) $(AI_CONTAINER) /workspace/scripts/loopdev.sh --abort

sec-scan:
	@mkdir -p $(CURDIR)/docs/vulnerabilities
	docker run --rm \
		-v $(CURDIR):/work:ro \
		-v $(CURDIR)/docs/vulnerabilities:/out \
		-v trivy_cache:/root/.cache/ \
		$(TRIVY_IMAGE) fs --scanners vuln,misconfig,secret --format json --output /out/trivy-report.json /work
	$(COMPOSE) exec $(AI_CONTAINER) jq -r \
		'["Target","Package","Installed","Fixed","Severity","CVE"], (.Results[]? | .Target as $$t | .Vulnerabilities[]? | [$$t, .PkgName, .InstalledVersion, (.FixedVersion // "-"), .Severity, .VulnerabilityID]) | @csv' \
		/workspace/docs/vulnerabilities/trivy-report.json > docs/vulnerabilities/vulnerabilities.csv
	@{ \
		echo "| Target | Package | Installed | Fixed | Severity | CVE |"; \
		echo "|---|---|---|---|---|---|"; \
		$(COMPOSE) exec $(AI_CONTAINER) jq -r \
			'.Results[]? | .Target as $$t | .Vulnerabilities[]? | select(.Severity == "HIGH" or .Severity == "CRITICAL") | "| \($$t) | \(.PkgName) | \(.InstalledVersion) | \(.FixedVersion // "-") | \(.Severity) | \(.VulnerabilityID) |"' \
			/workspace/docs/vulnerabilities/trivy-report.json; \
	} > docs/vulnerabilities/vulnerabilities.md
	@echo "Generated: docs/vulnerabilities/trivy-report.json, docs/vulnerabilities/vulnerabilities.csv, docs/vulnerabilities/vulnerabilities.md"
