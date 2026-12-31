#!/bin/bash 
set -euo pipefail

WORKSPACE_DIR="$(git rev-parse --show-toplevel)"
cd "${WORKSPACE_DIR}"

STATE_DATE="$(date '+%Y%m%d%H%M%S')"
STATE_DIR="${WORKSPACE_DIR}/loopdev/${STATE_DATE}"
DIAGNOSE_SCRIPT="${WORKSPACE_DIR}/aiops/operator/scripts/aiops-diagnose.sh"
REBUILDER_URL="${REBUILDER_URL:-http://rebuilder:8090}"
REBUILDER_TOKEN="${REBUILDER_TOKEN:-}"
REBUILDER_TIMEOUT_SEC="${REBUILDER_TIMEOUT_SEC:-320}"

# ループとタイムアウトの設定
MAX_LOOPS="${MAX_LOOPS:-3}"
CLAUDE_TIMEOUT_SEC="${CLAUDE_TIMEOUT_SEC:-600}"
REMEASURE_WAIT_SEC="${REMEASURE_WAIT_SEC:-30}"
REMEASURE_PROM_WINDOW="${REMEASURE_PROM_WINDOW:-2m}"
SKIP_DOC_SYNC="${SKIP_DOC_SYNC:-false}"

ACTIVE_MODEL="${AIOPS_ACTIVE_MODEL:-gemma4:e4b[1m]}"
OLLAMA_API_URL="${OLLAMA_API_URL:-${ANTHROPIC_BASE_URL:-http://ollama:11434}}"
ENVOY_BASE_URL="${ENVOY_BASE_URL:-http://envoy:8080}"

HAS_WIKI_SUBMODULE="false"
if [ -e "${WORKSPACE_DIR}/docs/wiki/.git" ]; then
  HAS_WIKI_SUBMODULE="true"
fi

log() {
  printf '[loopdev %s] %s\n' "$(date -u '+%Y/%m/%d %H:%M:%S')" "$*"
}

err() {
  printf '[loopdev %s] [ERROR] %s\n' "$(date -u '+%Y/%m/%d %H:%M:%S')" "$*" >&2
}

usage() {
  cat <<'EOF'
Usage:
  scripts/loopdev.sh "<タスク内容>"       指定した課題を起点に LoopDev を実行する
  scripts/loopdev.sh --auto               監視異常(DEGRADED)がある場合のみ自動修復を実行する
  scripts/loopdev.sh --rollback [ref]     直前の正常SHA(または指定タグ)へ切り戻し、コンテナを復旧する
  scripts/loopdev.sh --abort              ループ開始前の元ブランチへ戻し、コンテナを復旧する
  scripts/loopdev.sh --status             現在のブランチ・チェックポイント・診断状態を表示する
EOF
}

create_link_in_parent_dir(){
  cd "${1}"
  ln -sf "${STATE_DATE}/${2}" "../"
  cd -
}

# Function Arguments:
#  $1: last_failure_context
#  $2: attempt
output_fail_log(){
  printf '%s\n' "${1}" > "${STATE_DIR}/failure-${2}.txt"
  cd "${STATE_DIR}"
  ln -sf "failure-${2}.txt" "last-failure.txt"
  cd -
  
  return 0
}

ensure_local_exclude() {
  mkdir -p "${STATE_DIR}"
  local exclude_file="${WORKSPACE_DIR}/.git/info/exclude"
  if [ -f "${exclude_file}" ] && ! grep -qxF 'loopdev/' "${exclude_file}"; then
    printf '\nloopdev/\n' >> "${exclude_file}"
  fi
}

require_commands() {
  local cmd
  for cmd in git claude go npm jq curl timeout; do
    if ! command -v "${cmd}" >/dev/null 2>&1; then
      err "必要なコマンドが見つかりません: ${cmd} (portfolio-ai-dev コンテナ内で実行してください)"
      exit 2
    fi
  done
}

detect_compose_project() {
  local detected=""
  detected=$(docker inspect $(docker compose ps | grep backend | cut -d' ' -f1) --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null || true)
  if [ -z "${detected}" ]; then
    detected=$(docker inspect $(docker compose ps | grep envoy | cut -d' ' -f1) --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null || true)
  fi
  printf '%s' "${detected:-${COMPOSE_PROJECT_NAME:-otel-observability-portfolio}}"
}

rebuild_app_containers() {
  local targets="${1:-backend frontend}"
  local endpoint=""
  case "${targets}" in
    "backend")
      endpoint="/rebuild/backend"
      ;;
    "frontend")
      endpoint="/rebuild/frontend"
      ;;
    "backend frontend"|"frontend backend"|"all")
      endpoint="/rebuild/all"
      ;;
    *)
      err "許可されていない再ビルド対象です: ${targets}"
      return 1
      ;;
  esac

  if [ -z "${REBUILDER_TOKEN}" ]; then
    err "REBUILDER_TOKEN が未設定のため rebuilder を呼び出せません。"
    return 1
  fi

  log "rebuilder 経由でコンテナを再ビルド・再起動します (endpoint=${endpoint})"
  local tmp_resp http_code
  tmp_resp="${STATE_DIR}/last-rebuild.log"
  http_code=$(curl -sS \
    --max-time "${REBUILDER_TIMEOUT_SEC}" \
    -o "${tmp_resp}" \
    -w '%{http_code}' \
    -X POST \
    # -H "X-Rebuilder-Token: ${REBUILDER_TOKEN}" \
    "${REBUILDER_URL%/}${endpoint}" 2>&1 || printf '000')

  if [ "${http_code}" != "200" ]; then
    err "rebuilder の呼び出しに失敗しました (HTTP ${http_code})"
    tail -n 30 "${tmp_resp}" >&2 || true
    return 1
  fi
}

unload_ollama_model() {
  curl -sS --max-time 5 "${OLLAMA_API_URL%/}/api/generate" -d "{\"model\": \"${ACTIVE_MODEL}\", \"keep_alive\": 0}" >/dev/null 2>&1 || true
}

ensure_clean_worktree() {
  if [ -n "$(git status --porcelain --ignore-submodules=none)" ]; then
    err "親リポジトリに未コミットの変更があります。コミットまたは退避してから実行してください。"
    git status -s >&2
    exit 1
  fi
  if [ "${HAS_WIKI_SUBMODULE}" = "true" ] && [ -n "$(git -C docs/wiki status --porcelain)" ]; then
    err "docs/wiki サブモジュールに未コミットの変更があります。先に整理してください。"
    git -C docs/wiki status -s >&2
    exit 1
  fi
}

warmup_and_wait() {
  local wait_sec="$1"
  log "疎通確認とメトリクス反映のため ${wait_sec} 秒待機します..."
  local i
  for i in 1 2 3; do
    curl -sS -o /dev/null --max-time 3 "${ENVOY_BASE_URL}/" >/dev/null 2>&1 || true
    curl -sS -o /dev/null --max-time 3 -H "X-Portfolio-Client: fe-spa" "${ENVOY_BASE_URL}/api/__health/backend" >/dev/null 2>&1 || true
    sleep 2
  done
  local remain=$((wait_sec - 6))
  if [ "${remain}" -gt 0 ]; then
    sleep "${remain}"
  fi
}

# [MODE: CODE_FIX] 後の変更禁止パス強制復元
sanitize_code_fix_tree() {
  # docs/wiki サブモジュールへの変更をすべて破棄する
  if [ "${HAS_WIKI_SUBMODULE}" = "true" ]; then
    git -C docs/wiki checkout -- . >/dev/null 2>&1 || true
    git -C docs/wiki clean -fd >/dev/null 2>&1 || true
  fi

  # app/backend と app/frontend 以外の変更・未追跡ファイルを破棄する
  local path
  while IFS= read -r path; do
    [ -z "${path}" ] && continue
    case "${path}" in
      app/backend/Dockerfile|app/frontend/Dockerfile|app/frontend/nginx.conf|app/db/*)
        log "変更禁止ファイルを復元します: ${path}"
        git checkout -- "${path}" >/dev/null 2>&1 || rm -rf "${path}"
        ;;
      app/backend/*|app/frontend/*)
        ;;
      *)
        log "許可外パスの変更を破棄します: ${path}"
        if git ls-files --error-unmatch "${path}" >/dev/null 2>&1; then
          git checkout -- "${path}" >/dev/null 2>&1 || true
        else
          rm -rf "${path}"
        fi
        ;;
    esac
  done <<EOF
$(git status --porcelain --ignore-submodules=all | sed -E 's/^.. //; s/.* -> //')
EOF
}

# [MODE: DOC_SYNC] 後の保護 / ステージング済みコードを保持し、README.md と docs/wiki 以外を復元
sanitize_doc_sync_tree() {
  # ステージング後に追加で書き換えられた app/* 側の差分をステージング状態へ戻す
  git checkout -- app/backend app/frontend >/dev/null 2>&1 || true

  local path
  while IFS= read -r path; do
    [ -z "${path}" ] && continue
    case "${path}" in
      README.md|docs/wiki|docs/wiki/*)
        ;;
      *)
        # ステージング済みのファイルは維持し、未ステージの不正変更や未追跡ファイルのみ除去する
        if ! git diff --cached --name-only | grep -qxF "${path}"; then
          log "DOC_SYNC 許可外の変更を破棄します: ${path}"
          if git ls-files --error-unmatch "${path}" >/dev/null 2>&1; then
            git checkout -- "${path}" >/dev/null 2>&1 || true
          else
            rm -rf "${path}"
          fi
        fi
        ;;
    esac
  done <<EOF
$(git status --porcelain --ignore-submodules=all | awk 'substr($0,2,1) != " " { sub(/^.../, ""); sub(/.* -> /, ""); print }')
EOF
}

reset_to_ref() {
  local target_ref="$1"
  local rebuild_containers="${2:-true}"
  local current_branch
  current_branch=$(git symbolic-ref --short HEAD 2>/dev/null || printf '')

  log "Git treeを ${target_ref} へ切り戻します..."
  git reset --hard "${target_ref}"
  git clean -fd -e loopdev -e app/frontend/node_modules

  if [ "${HAS_WIKI_SUBMODULE}" = "true" ]; then
    git -C docs/wiki reset --hard >/dev/null 2>&1 || true
    git -C docs/wiki clean -fd >/dev/null 2>&1 || true
    git submodule update --force docs/wiki
    if [ -n "${current_branch}" ]; then
      git -C docs/wiki checkout -B "${current_branch}" >/dev/null 2>&1 || true
      git -C docs/wiki config "branch.${current_branch}.pushRemote" "no_push" || true
    fi
  fi

  local target_dir="$(find loopdev -type f -name last_good_sha -exec ls -lt {} + | sort -nr | head -n 1 | sed -E "s/ +/ /g" | cut -d' ' -f9)"
  if [ -n "${target_dir}" ]; then
    create_link_in_parent_dir "${target_dir%last_good_sha}" "last_good_sha"
  fi

  if [ "${rebuild_containers}" = "true" ]; then
    rebuild_app_containers "backend frontend"
  fi
}

prepare_branch() {
  local current_branch
  current_branch=$(git symbolic-ref --short HEAD 2>/dev/null || printf 'HEAD')

  case "${current_branch}" in
    loopdev/*)
      log "既存の作業ブランチを継続利用します: ${current_branch}"
      ;;
    *)
      printf '%s\n' "${current_branch}" > "${STATE_DIR}/orig_branch"
      create_link_in_parent_dir "${STATE_DIR}" "orig_branch"
      if [ "${HAS_WIKI_SUBMODULE}" = "true" ]; then
        local wiki_orig
        wiki_orig=$(git -C docs/wiki symbolic-ref --short HEAD 2>/dev/null || git -C docs/wiki rev-parse HEAD)
        printf '%s\n' "${wiki_orig}" > "${STATE_DIR}/orig_wiki_ref"
        create_link_in_parent_dir "${STATE_DIR}" "orig_wiki_ref"
      fi

      # push禁止のブランチ
      local new_branch
      new_branch="loopdev/$(date -u '+%Y%m%d-%H%M%S')-$(git rev-parse --short HEAD)"
      log "ローカル作業ブランチを作成します: ${new_branch}"
      git checkout -b "${new_branch}"
      git config "branch.${new_branch}.pushRemote" "no_push"

      if [ "${HAS_WIKI_SUBMODULE}" = "true" ]; then
        git -C docs/wiki checkout -B "${new_branch}"
        git -C docs/wiki config "branch.${new_branch}.pushRemote" "no_push"
      fi
      current_branch="${new_branch}"
      ;;
  esac

  git rev-parse HEAD > "${STATE_DIR}/last_good_sha"
  create_link_in_parent_dir "${STATE_DIR}" "last_good_sha"
  git tag -f "loopdev-last-good" HEAD >/dev/null
}

cmd_status() {
  printf '=== LOOPDEV STATUS ===\n'
  printf 'current_branch: %s\n' "$(git symbolic-ref --short HEAD 2>/dev/null || git rev-parse --short HEAD)"
  printf 'orig_branch:    %s\n' "$(cat "${STATE_DIR}/orig_branch" 2>/dev/null || printf 'none')"
  printf 'last_good_sha:  %s\n' "$(cat "${STATE_DIR}/last_good_sha" 2>/dev/null || printf 'none')"
  printf 'checkpoints:\n'
  git tag -l 'loopdev-*' --sort=-creatordate | head -n 10 | sed 's/^/  - /'
  if [ -x "${DIAGNOSE_SCRIPT}" ]; then
    printf '\n'
    "${DIAGNOSE_SCRIPT}" | tail -n 5
  fi
}

cmd_rollback() {
  local target="${1:-}"
  if [ -z "${target}" ]; then
    if [ -f "${STATE_DIR%${STATE_DATE}}/last_good_sha" ]; then
      target=$(cat "${STATE_DIR%${STATE_DATE}}/last_good_sha")
    elif git rev-parse -q --verify "refs/tags/loopdev-last-good" >/dev/null; then
      target="loopdev-last-good"
    else
      err "切り戻し先のチェックポイントが見つかりません。タグ名または SHA を指定してください。"
      exit 1
    fi
  fi
  reset_to_ref "${target}" "true"
  log "切り戻しとコンテナ復旧が完了しました。 (Current HEAD=$(git rev-parse --short HEAD))"
}

cmd_abort() {
  if [ ! -f "${STATE_DIR%${STATE_DATE}}/orig_branch" ]; then
    err "loopdev/orig_branch が記録されていません。手動でブランチを切り替えてください。"
    exit 1
  fi
  local orig_branch
  orig_branch=$(cat "${STATE_DIR%${STATE_DATE}}/orig_branch")

  log "[${orig_branch}] 未コミットの変更を破棄し、開始前のブランチへ復旧します..."
  log $(git reset --hard)
  log $(git clean -fd -e loopdev -e app/frontend/node_modules)
  log $(git checkout "${orig_branch}")

  if [ "${HAS_WIKI_SUBMODULE}" = "true" ]; then
    git -C docs/wiki reset --hard >/dev/null 2>&1 || true
    git -C docs/wiki clean -fd >/dev/null 2>&1 || true
    if [ -f "${STATE_DIR}/orig_wiki_ref" ]; then
      git -C docs/wiki checkout "$(cat "${STATE_DIR}/orig_wiki_ref")" >/dev/null 2>&1 || git submodule update --force docs/wiki
    else
      log $(git submodule update --force docs/wiki)
    fi
  fi

  rebuild_app_containers "backend frontend"
  log "[${orig_branch}] 元ブランチへの復旧が完了しました。"
}

run_unit_verification() {
  local check_be="$1"
  local check_fe="$2"
  local verify_log="${STATE_DIR}/last-verify.log"
  : > "${verify_log}"

  if [ "${check_be}" = "true" ]; then
    log "単体検証 (Backend): go test ./..."
    if ! (cd "${WORKSPACE_DIR}/app/backend" && go test ./...) >> "${verify_log}" 2>&1; then
      err "Backend のテストまたはコンパイルに失敗しました。"
      return 1
    fi
  fi

  if [ "${check_fe}" = "true" ]; then
    log "単体検証 (Frontend): npm run build"
    if [ ! -d "${WORKSPACE_DIR}/app/frontend/node_modules/vite" ]; then
      (cd "${WORKSPACE_DIR}/app/frontend" && npm install --no-audit --no-fund) >> "${verify_log}" 2>&1
    fi
    if ! (cd "${WORKSPACE_DIR}/app/frontend" && npm run build) >> "${verify_log}" 2>&1; then
      err "Frontend のビルドに失敗しました。"
      return 1
    fi
  fi

  return 0
}

run_loopdev() {
  local mode="$1"
  local task_input="${2:-}"

  ensure_local_exclude
  require_commands
  ensure_clean_worktree

  log "初期の観測サマリーを取得します..."
  "${DIAGNOSE_SCRIPT}" --output "${STATE_DIR}/diagnose-initial.txt" >/dev/null

  local initial_status initial_reasons
  initial_status=$(grep '^DIAGNOSE_STATUS=' "${STATE_DIR}/diagnose-initial.txt" | cut -d= -f2- || printf 'UNKNOWN')
  initial_reasons=$(grep '^DEGRADED_REASONS=' "${STATE_DIR}/diagnose-initial.txt" | cut -d= -f2- || printf 'none')

  if [ "${mode}" = "auto" ]; then
    if [ "${initial_status}" = "OK" ]; then
      log "DIAGNOSE_STATUS=OK のため、自動修復の対象はありません。"
      exit 0
    fi
    task_input="監視サマリーで検知された異常 (${initial_reasons}) の原因を app/backend または app/frontend から特定して修正し、SLO と疎通を正常化してください。"
  fi

  prepare_branch
  cd "${STATE_DIR}"
  ln -s "diagnose-initial.txt" "diagnose-latest.txt"
  cd -

  local last_failure_context=""
  local attempt=1

  while [ "${attempt}" -le "${MAX_LOOPS}" ]; do
    log "=== LoopDev Attempt ${attempt} / ${MAX_LOOPS} ==="
    local last_good_sha
    last_good_sha=$(cat "${STATE_DIR}/last_good_sha")

    # 1. [MODE: CODE_FIX]
    local code_prompt
    code_prompt=$(cat << EOF
[MODE: CODE_FIX]
以下の課題と観測サマリーにもとづき、許可されたパス内の最小限のコード修正を実施してください。

## 課題
${task_input}

## 直近の観測サマリー
$(cat "${STATE_DIR}/diagnose-latest.txt")
EOF
    )

    if [ -n "${last_failure_context}" ]; then
      code_prompt=$(cat << EOF
${code_prompt}

## 前回ループでの失敗原因（同じ失敗を避けて修正すること）
${last_failure_context}
EOF
      )
    fi

    log "Claude Code ([MODE: CODE_FIX], model=${ACTIVE_MODEL}) を実行します..."
    if ! timeout "${CLAUDE_TIMEOUT_SEC}" claude -p "${code_prompt}" \
      --model "${ACTIVE_MODEL}" \
      --allowedTools "Read,Grep,Glob,Edit(app/backend/**),Write(app/backend/**),Edit(app/frontend/**),Write(app/frontend/**)" \
      --disallowedTools "Bash,WebFetch,WebSearch" --output-format json | jq '{result: .result, usage: .usage}' \
      > "${STATE_DIR}/claude-code-fix-${attempt}.log" 2>&1; then
      log "Claude Code がタイムアウトまたはゼロ以外で終了しました。ログを確認します。"
    fi
    unload_ollama_model
    sanitize_code_fix_tree

    local changed_be="false"
    local changed_fe="false"
    [ -n "$(git status --porcelain -- app/backend)" ] && changed_be="true"
    [ -n "$(git status --porcelain -- app/frontend)" ] && changed_fe="true"

    if [ "${changed_be}" = "false" ] && [ "${changed_fe}" = "false" ]; then
      last_failure_context="app/backend および app/frontend にファイル差分が生成されませんでした。対象ファイルを直接編集してください。"
      output_fail_log "${last_failure_context}" "${attempt}"
      err "コード差分が生成されませんでした (施行回数： ${attempt})"
      attempt=$((attempt + 1))
      continue
    fi

    # 2. 単体検証（ビルド・テスト）
    if ! run_unit_verification "${changed_be}" "${changed_fe}"; then
      last_failure_context="ビルドまたは単体テストが失敗しました:
$(tail -n 35 "${STATE_DIR}/last-verify.log")"
      output_fail_log "${last_failure_context}" "${attempt}"
      reset_to_ref "${last_good_sha}" "false"
      attempt=$((attempt + 1))
      continue
    fi

    # 3. コンテナ反映とテレメトリ再計測
    local rebuild_targets=""
    [ "${changed_be}" = "true" ] && rebuild_targets="backend"
    [ "${changed_fe}" = "true" ] && rebuild_targets="${rebuild_targets:+${rebuild_targets} }frontend"

    if ! rebuild_app_containers "${rebuild_targets}"; then
      last_failure_context="docker compose build に失敗しました。コンパイル構成を確認してください。"
      output_fail_log "${last_failure_context}" "${attempt}"
      reset_to_ref "${last_good_sha}" "true"
      attempt=$((attempt + 1))
      continue
    fi

    warmup_and_wait "${REMEASURE_WAIT_SEC}"

    log "再計測 (PROM_WINDOW=${REMEASURE_PROM_WINDOW}) を実行します..."
    if ! $(touch "${STATE_DIR}/diagnose-${attempt}.txt" && ln -sf "diagnose-${attempt}.txt" "${STATE_DIR}/diagnose-latest.txt" \
          && PROM_WINDOW="${REMEASURE_PROM_WINDOW}" "${DIAGNOSE_SCRIPT}" --strict --output "${STATE_DIR}/diagnose-${attempt}.txt" >/dev/null); then
      local after_reasons
      after_reasons=$(grep '^DEGRADED_REASONS=' "${STATE_DIR}/diagnose-latest.txt" | cut -d= -f2- || printf 'unknown')
      last_failure_context=$(cat << EOF
コンテナ反映後の再計測で異常 (${after_reasons}) が検知されました:
$(cat "${STATE_DIR}/diagnose-latest.txt")
EOF
      )
      output_fail_log "${last_failure_context}" "${attempt}"
      err "再計測で DEGRADED (${after_reasons}) と判定されたため、自動切り戻しを実行します。"
      reset_to_ref "${last_good_sha}" "true"
      attempt=$((attempt + 1))
      continue
    fi

    # 4. 合格コードをステージングして保護し、[MODE: DOC_SYNC] を実行する
    log "単体検証と再計測を通過しました。コード差分をステージングします。"
    git add -- app/backend app/frontend

    if [ "${SKIP_DOC_SYNC}" != "true" ]; then
      local code_diff_excerpt doc_prompt
      code_diff_excerpt=$(git diff --cached -U2 | awk 'NR<=120')
      doc_prompt=$(cat << EOF
[MODE: DOC_SYNC]
検証を通過した以下のコード差分にもとづき、仕様 / エンドポイント / 挙動に変更がある場合のみ README.md または docs/wiki 配下の該当ドキュメントを更新してください。記載変更が不要な場合はファイルを編集せず理由のみ答えてください。

## 実施した課題
${task_input}

## 変更ファイル一覧
$(git diff --cached --stat)

## コード差分（抜粋）
${code_diff_excerpt}
EOF
      )

      log "Claude Code ([MODE: DOC_SYNC], model=${ACTIVE_MODEL}) を実行します..."
      log $(timeout "${CLAUDE_TIMEOUT_SEC}" claude -p "${doc_prompt}" \
        --model "${ACTIVE_MODEL}" \
        --allowedTools "Read,Grep,Glob,Edit(README.md),Edit(docs/wiki/**),Write(docs/wiki/**)" \
        --disallowedTools "Bash,WebFetch,WebSearch" --output-format json | jq '{result: .result, usage: .usage}' \
        > "${STATE_DIR}/claude-doc-sync-${attempt}.log" 2>&1 || true)
      unload_ollama_model
      sanitize_doc_sync_tree
    fi

    # 5. サブモジュールと親リポジトリのローカルコミット
    local step_ts step_tag short_task
    step_ts=$(date -u '+%Y%m%d-%H%M%S')
    step_tag="loopdev-step-${step_ts}-${attempt}"
    short_task=$(printf '%s' "${task_input}" | tr '\r\n' ' ' | cut -c1-50)

    if [ "${HAS_WIKI_SUBMODULE}" = "true" ] && [ -n "$(git -C docs/wiki status --porcelain)" ]; then
      log "docs/wiki サブモジュールの変更をローカルコミットします..."
      log $(git -C docs/wiki add -A)
      log $(git -C docs/wiki commit -m "docs(loopdev): ${short_task}")
      log $(git add docs/wiki)
    fi

    if [ -n "$(git status --porcelain -- README.md)" ]; then
      log $(git add README.md)
    elif [ "${HAS_WIKI_SUBMODULE}" = "false" ] && [ -d "${WORKSPACE_DIR}/docs/wiki" ] && [ -n "$(git status --porcelain -- docs/wiki)" ]; then
      log $(git add docs/wiki)
    fi

    git commit -m "feat(loopdev): ${short_task}"
    git rev-parse HEAD > "${STATE_DIR}/last_good_sha"
    create_link_in_parent_dir "${STATE_DIR}" "last_good_sha"
    git tag -f "${step_tag}" HEAD >/dev/null
    git tag -f "loopdev-last-good" HEAD >/dev/null
    test -f "${STATE_DIR}/last-failure.txt" && unlink "${STATE_DIR}/last-failure.txt"

    log "=== LoopDev 完了 ==="
    log "branch:     $(git symbolic-ref --short HEAD)"
    log "commit:     $(git rev-parse --short HEAD)"
    log "checkpoint: ${step_tag}"
    log "直前へ戻す場合: scripts/loopdev.sh --rollback <切り戻し先タグまたはSHA>"
    log "元ブランチへ戻す場合: scripts/loopdev.sh --abort"
    exit 0
  done

  err "最大試行回数 (${MAX_LOOPS} 回) 以内に検証を通過できませんでした。環境は直前の正常状態へ切り戻されています。"
  err "最後の失敗理由: ${STATE_DIR}/last-failure.txt"
  exit 1
}

case "${1:-}" in
  -h|--help)
    usage
    exit 0
    ;;
  --status)
    cmd_status
    ;;
  --rollback)
    cmd_rollback "${2:-}"
    ;;
  --abort)
    cmd_abort
    ;;
  --auto|"")
    run_loopdev "auto"
    ;;
  *)
    run_loopdev "task" "$*"
    ;;
esac

exit 0
