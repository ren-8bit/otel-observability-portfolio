#!/bin/sh
set -eu

CLAUDE_CFG_CLAUDE_HOME_DIR="${HOME}/.claude"
CLAUDE_WORK_ROOT_DIR="/workspace"

# 0. 初期設定
mkdir -p "${HOME}"
mkdir -p "${GOPATH}"
mkdir -p "${GOCACHE}"
mkdir -p "${HOME}/.prefect"
chown -R $(whoami): "${HOME%/claude}/"*

# 1. 非対話実行が初回セットアップ画面で止まらないよう初期設定を生成する
CLAUDE_GLOBAL_CFG="${HOME}/.claude.json"
if [ ! -f "${CLAUDE_GLOBAL_CFG}" ]; then
  printf '{\n  "hasCompletedOnboarding": true\n}\n' > "${CLAUDE_GLOBAL_CFG}"
fi

mkdir -p "${CLAUDE_CFG_CLAUDE_HOME_DIR}"
if [ ! -f "${CLAUDE_CFG_CLAUDE_HOME_DIR}/settings.json" ]; then
  cat << __EOF__ > "${CLAUDE_CFG_CLAUDE_HOME_DIR}/settings.json"
{
  "env": {
    "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "${AIOPS_NUM_CTX}"
  },
  "permissions": {
    "allow": [
      "Read",
      "Grep",
      "Glob",
      "Edit(app/backend/**)",
      "Write(app/backend/**)",
      "Edit(app/frontend/**)",
      "Write(app/frontend/**)",
      "Edit(README.md)",
      "Edit(docs/wiki/**)",
      "Write(docs/wiki/**)"
    ],
    "deny": [
      "Bash",
      "WebFetch",
      "WebSearch",
      "Edit(deploy/**)",
      "Write(deploy/**)",
      "Edit(iac/**)",
      "Write(iac/**)",
      "Edit(envoy/**)",
      "Write(envoy/**)",
      "Edit(observability/**)",
      "Write(observability/**)",
      "Edit(otel-collector/**)",
      "Write(otel-collector/**)",
      "Edit(aiops/**)",
      "Write(aiops/**)",
      "Edit(scripts/**)",
      "Write(scripts/**)",
      "Edit(.github/**)",
      "Write(.github/**)",
      "Edit(.claude/**)",
      "Write(.claude/**)",
      "Edit(CLAUDE.md)",
      "Write(CLAUDE.md)",
      "Edit(Makefile)",
      "Write(Makefile)",
      "Edit(docker-compose*.yaml)",
      "Write(docker-compose*.yaml)",
      "Edit(.env*)",
      "Write(.env*)",
      "Edit(app/db/**)",
      "Write(app/db/**)",
      "Edit(app/backend/Dockerfile)",
      "Write(app/backend/Dockerfile)",
      "Edit(app/frontend/Dockerfile)",
      "Write(app/frontend/Dockerfile)",
      "Edit(app/frontend/nginx.conf)",
      "Write(app/frontend/nginx.conf)",
      "Edit(app/frontend/node_modules/**)",
      "Write(app/frontend/node_modules/**)"
    ]
  }
}
__EOF__
fi

# 2. ホストマウントされたリポジトリとサブモジュールの Git 所有者エラーを防止する
git config --global --add safe.directory "${CLAUDE_WORK_ROOT_DIR}"
git config --global --add safe.directory "${CLAUDE_WORK_ROOT_DIR}/docs/wiki"

# 3. ローカルコミット用の Git ユーザー情報が未設定の場合に初期値を登録する
if ! git config --global user.name >/dev/null 2>&1; then
  git config --global user.name "${GIT_AUTHOR_NAME:-LoopDev@Bot}"
fi
if ! git config --global user.email >/dev/null 2>&1; then
  git config --global user.email "${GIT_AUTHOR_EMAIL:-loopdev@localhost}"
fi

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

if [ "${AIOPS_SERVE_ENABLED:-true}" = "true" ] && [ -n "${PREFECT_API_URL:-}" ]; then
  echo "[entrypoint] Starting Prefect deployment runner (PREFECT_API_URL=${PREFECT_API_URL})..."
  exec aiops serve --limit "${AIOPS_SERVE_LIMIT:-1}"
fi

exec sleep infinity
