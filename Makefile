ENV_FILE := .env.aiops
ENV_EXAMPLE := .env.aiops.example
COMPOSE_BASE := docker-compose.yaml
COMPOSE_AIOPS := docker-compose.aiops.yaml
COMPOSE := docker compose --env-file $(ENV_FILE) -f $(COMPOSE_BASE) -f $(COMPOSE_AIOPS)

AI_CONTAINER := ai-dev
AIOPS_PKG_DIR := /workspace/aiops/operator
AIOPS_TESTS_DIR := $(AIOPS_PKG_DIR)/src/tests
TRIVY_IMAGE ?= aquasec/trivy:0.77.0
GO_IMAGE ?= golang:1.23-alpine
TTY_FLAG := $(shell [ -t 0 ] && echo -it || echo -i)
CURRENT_DATE := $(shell date '+%Y%m%d%H%M%S')

KEEP_COUNT ?= 5
IS_VERBOSE_TEST ?= false
TEST_UNIT_NAME ?= test_loopdev_flow.py
CURDIR := $(shell git rev-parse --show-toplevel)

export TASK
export REF
export KEEP_COUNT
export IS_VERBOSE_TEST

.PHONY: help aiops-clean aiops-clean-dry aiops-init aiops-up aiops-stop aiops-down aiops-check aiops-shell \
        rebuilder-set-token diagnose grafana-update loopdev loopdev-auto loopdev-status loopdev-rollback loopdev-abort sec-scan \
				prefect-ui-up prefect-ui-down prefect-ui-logs

help:
	@echo "Usage: make <target> [VARIABLE=value]"
	@echo ""
	@echo "Setup & Lifecycle:"
	@echo "  make aiops-init                     サブモジュール取得・.env.aiops生成・権限を初期化する"
	@echo "  make aiops-up                       監視基盤 + Ollama + rebuilder + ai-dev を一括起動する"
	@echo "  make aiops-stop                     監視基盤を残したまま AIOps 系コンテナのみ停止する"
	@echo "  make aiops-down                     全コンテナを停止・削除する（ボリュームは保持）"
	@echo "  make aiops-check                    ツールチェーンと内部エンドポイント疎通を確認する"
	@echo "  make aiops-shell                    ai-dev コンテナへ対話シェルで接続する"
	@echo ""
	@echo "Observability & LoopDev with Prefect 3:"
	@echo "  make diagnose                       観測サマリーを取得し .loopdev/diagnose-latest.txt へ保存する"
	@echo "  make loopdev TASK='<課題>'          指定課題を起点に修正〜再計測〜ローカルcommitまで反復する"
	@echo "  make loopdev-auto                   監視異常(DEGRADED)検知時のみ自動修復フローを実行する"
	@echo "  make loopdev-status                 現在の作業ブランチ・チェックポイント・状態を表示する"
	@echo "  make loopdev-rollback [REF=<タグ>]  直前の正常状態(または指定REF)へ切り戻しコンテナを復旧する"
	@echo "  make loopdev-abort                  開始前の元ブランチへ戻しコンテナを復旧する"
	@echo ""
	@echo "Cleanup:"
	@echo "  make aiops-clean-dry [KEEP_COUNT=5] 削除対象の古いディレクトリ・ブランチを一覧表示する"
	@echo "  make aiops-clean [KEEP_COUNT=5]     新着 KEEP_COUNT 件を残して古い履歴とブランチを削除する"
	@echo ""
	@echo "Security Report:"
	@echo "  make sec-scan                       Trivy診断を実行し中間CSV・Markdown表を .loopdev/ へ生成する"
	@echo ""
	@echo "Automated Regression Tests:"
	@echo "  make aiops-test                     境界検証・単体テスト・LoopDev回帰テストを一括実行する"
	@echo "  make aiops-test-unit                ai-dev 権限境界と rebuilder 単体テストを実行する"
	@echo "  make aiops-test-flow                pytest によるモジュール単体・Prefect フロー回帰テストを実行する"

aiops-clean-dry:
	$(COMPOSE) exec -e KEEP_COUNT $(AI_CONTAINER) aiops cleanup --keep "$$KEEP_COUNT" --dry-run

aiops-clean:
	$(COMPOSE) exec -e KEEP_COUNT $(AI_CONTAINER) aiops cleanup --keep "$$KEEP_COUNT"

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
	$(COMPOSE) exec $(AI_CONTAINER) aiops check

aiops-shell: aiops-init
	$(COMPOSE) exec $(AI_CONTAINER) /bin/bash

rebuilder-set-token: aiops-init
	sed -i '' -E "s/^(REBUILDER_TOKEN)=.*$$/\1=$$(openssl rand -hex 24)/g" $(ENV_FILE)

diagnose:
	@mkdir -p $(CURDIR)/loopdev/$(CURRENT_DATE)
	$(COMPOSE) exec $(AI_CONTAINER) aiops diagnose --output /workspace/loopdev/$(CURRENT_DATE)/diagnose-latest.txt

grafana-update:
	scripts/update-grafana-dashboard.sh

loopdev:
	@if [ -z "$$TASK" ]; then \
		echo 'ERROR: TASK が未指定です。例: make loopdev TASK="GET /api/health の仕様を追記する"' >&2; \
		exit 2; \
	fi
	$(COMPOSE) exec -e TASK $(AI_CONTAINER) sh -c 'aiops loopdev --task "$$TASK"'

loopdev-auto:
	$(COMPOSE) exec $(AI_CONTAINER) aiops loopdev --auto

loopdev-status:
	$(COMPOSE) exec $(AI_CONTAINER) aiops status

loopdev-rollback:
	@if [ -n "$$REF" ]; then \
		$(COMPOSE) exec -e REF $(TTY_FLAG) $(AI_CONTAINER) sh -c 'exec aiops rollback "$$REF"'; \
	else \
		$(COMPOSE) exec -e REF $(TTY_FLAG) $(AI_CONTAINER) aiops rollback; \
	fi

loopdev-abort:
	$(COMPOSE) exec $(TTY_FLAG) $(AI_CONTAINER) aiops abort

sec-scan:
	@mkdir -p $(CURDIR)/docs/vulnerabilities
	docker run --rm \
		-v $(CURDIR):/work:ro \
		-v $(CURDIR)/docs/vulnerabilities:/out \
		-v trivy_cache:/root/.cache/ \
		$(TRIVY_IMAGE) fs --scanners vuln,misconfig,secret --format json --output /out/trivy-report.json /work
	$(COMPOSE) exec $(AI_CONTAINER) iops sec-report \
		--input /workspace/.loopdev/trivy-report.json \
		  --csv /workspace/.loopdev/vulnerabilities.csv \
		    --markdown /workspace/.loopdev/vulnerabilities.md

aiops-test: aiops-test-unit aiops-test-flow

aiops-test-unit:
	@echo "=== [1/2] Checking ai-dev container security boundaries ==="
	$(COMPOSE) exec $(AI_CONTAINER) sh -c '\
		test ! -e /var/run/docker.sock && \
		  ! command -v docker >/dev/null 2>&1 && \
		    command -v aiops >/dev/null 2>&1 && \
		      aiops check --skip-network >/dev/null && \
		        echo "Boundary check passed: no docker.sock, no docker CLI, toolchains available."'
	@echo "=== [2/2] Running rebuilder Go unit tests (if present) ==="
	@if ls aiops/rebuilder/*_test.go >/dev/null 2>&1; then \
		docker run --rm -v "$(CURDIR)/aiops/rebuilder:/src:ro" -w /src $(GO_IMAGE) \
			sh -c 'cp -r /src /tmp/rebuilder-src && cd /tmp/rebuilder-src && (test -f go.mod || go mod init rebuilder) && go test -v ./...'; \
	else \
		echo "Skipped: no *_test.go found in aiops/rebuilder/"; \
	fi

aiops-test-flow:
	@echo "=== Running pytest suite (unit + Prefect 3 LoopDev regression) ==="
	if [ "$$IS_VERBOSE_TEST" == "false" ]; then \
		$(COMPOSE) exec $(AI_CONTAINER) pytest -ra --tb=short $(AIOPS_TESTS_DIR); \
	else \
		$(COMPOSE) exec $(AI_CONTAINER) pytest -ra $(AIOPS_TESTS_DIR); \
	fi

aiops-test-method:
	@echo "=== [$$TEST_UNIT_NAME] Running pytest suite (unit + Prefect 3 LoopDev regression) ==="
	$(COMPOSE) exec $(AI_CONTAINER) pytest -ra $(AIOPS_TESTS_DIR)/$$TEST_UNIT_NAME;

prefect-ui-up:
	docker compose --env-file .env.aiops -f docker-compose.yaml -f docker-compose.aiops.yaml up -d --build prefect-server
	@echo "Prefect UI: http://127.0.0.1:$${PREFECT_UI_PORT:-4200}"

prefect-ui-down:
	docker compose --env-file .env.aiops -f docker-compose.yaml -f docker-compose.aiops.yaml stop prefect-server

prefect-ui-logs:
	docker compose --env-file .env.aiops -f docker-compose.yaml -f docker-compose.aiops.yaml logs -f prefect-server

