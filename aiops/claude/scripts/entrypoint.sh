#!/bin/sh
set -eu

CLAUDE_CFG_ROOT_DIR="/root/.claude"
CLAUDE_WORK_ROOT_DIR="/workspace"

# 1. 非対話実行（claude -p）が初回セットアップ画面で止まらないよう初期設定を生成する
CLAUDE_GLOBAL_CFG="/root/.claude.json"
if [ ! -f "${CLAUDE_GLOBAL_CFG}" ]; then
  printf '{\n  "hasCompletedOnboarding": true\n}\n' > "${CLAUDE_GLOBAL_CFG}"
fi

mkdir -p "${CLAUDE_CFG_ROOT_DIR}"
if [ ! -f "${CLAUDE_CFG_ROOT_DIR}/settings.json" ]; then
  cat << __EOF__ > "${CLAUDE_CFG_ROOT_DIR}/settings.json"
{
  "env": {
    "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "${AIOPS_NUM_CTX}"
  },
  "permissions": {
    "allow": [
      "Read",
      "Edit",
      "Write",
      "Grep",
      "Glob"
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

exec "$@"
