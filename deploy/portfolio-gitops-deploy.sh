#!/usr/bin/env bash
set -Eeuo pipefail

# デフォルト設定
REPO_DIR="${REPO_DIR:-/opt/otel-observability-portfolio}"
BRANCH="${BRANCH:-main}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
MAX_RETRIES="${MAX_RETRIES:-3}"

STATE_DIR="/var/lib/portfolio-gitops"
LOCK_FILE="${STATE_DIR}/deploy.lock"
DEPLOYED_SHA_FILE="${STATE_DIR}/deployed_sha"
FAILED_SHA_FILE="${STATE_DIR}/failed_sha"
FAIL_COUNT_FILE="${STATE_DIR}/fail_count"

mkdir -p "${STATE_DIR}"

log() {
  echo "[$(date -Is)] [gitops] $*"
}

# 多重実行防止（前回ビルドが長引いている場合は即終了）
exec 9>"${LOCK_FILE}"
if ! flock -n 9; then
  log "別のデプロイプロセスが実行中のためスキップします。"
  exit 0
fi

cd "${REPO_DIR}"
git config --global --add safe.directory "${REPO_DIR}" 2>/dev/null || true
COMPOSE_CMD=(docker compose -f "${REPO_DIR}/${COMPOSE_FILE} -f ${REPO_DIR}/docker-compose.override.yml")

DEPLOYED_SHA=""
[ -f "${DEPLOYED_SHA_FILE}" ] && DEPLOYED_SHA=$(cat "${DEPLOYED_SHA_FILE}")

git fetch --prune --quiet origin "${BRANCH}"
REMOTE_SHA=$(git rev-parse "origin/${BRANCH}")

# 差分なしは終了
if [ "${REMOTE_SHA}" = "${DEPLOYED_SHA}" ]; then
  exit 0
fi

# 2. サーキットブレーカー
FAILED_SHA=""
FAIL_COUNT=0
[ -f "${FAILED_SHA_FILE}" ] && FAILED_SHA=$(cat "${FAILED_SHA_FILE}")
[ -f "${FAIL_COUNT_FILE}" ] && FAIL_COUNT=$(cat "${FAIL_COUNT_FILE}")

if [ "${REMOTE_SHA}" = "${FAILED_SHA}" ] && [ "${FAIL_COUNT}" -ge "${MAX_RETRIES}" ]; then
  log "ERROR: コミット ${REMOTE_SHA:0:7} は連続 ${FAIL_COUNT} 回失敗しているためデプロイを保留中です。新しい修正コミットをPushしてください。"
  exit 1
fi

log "新規コミットを検知しました: ${DEPLOYED_SHA:-初回} -> ${REMOTE_SHA}"

# 異常終了時の自動ロールバック・失敗回数記録トラップ
on_error() {
  local exit_code=$?
  log "ERROR: デプロイ処理が異常終了しました (exit=${exit_code})。"

  if [ "${REMOTE_SHA}" = "${FAILED_SHA}" ]; then
    echo $((FAIL_COUNT + 1)) > "${FAIL_COUNT_FILE}"
  else
    echo "${REMOTE_SHA}" > "${FAILED_SHA_FILE}"
    echo 1 > "${FAIL_COUNT_FILE}"
  fi

  # 設定ファイルの不整合を防ぐため、正常稼働コミットへ戻す
  if [ -n "${DEPLOYED_SHA}" ] && git cat-file -e "${DEPLOYED_SHA}^{commit}" 2>/dev/null; then
    log "ワーキングツリーを前回成功コミット (${DEPLOYED_SHA:0:7}) へロールバックします。"
    git reset --hard --quiet "${DEPLOYED_SHA}" || true
  fi
  exit "${exit_code}"
}
trap on_error ERR

# 変更ファイル一覧の抽出
FORCE_FULL_DEPLOY=false
CHANGED_FILES=""
if [ -n "${DEPLOYED_SHA}" ] && git cat-file -e "${DEPLOYED_SHA}^{commit}" 2>/dev/null; then
  CHANGED_FILES=$(git diff --name-only "${DEPLOYED_SHA}" "${REMOTE_SHA}")
  log "変更ファイル一覧:"
  echo "${CHANGED_FILES}" | sed 's/^/  - /'
else
  FORCE_FULL_DEPLOY=true
  log "初回デプロイ（または履歴書き換え）のため全ビルドを実行します。"
fi

# ワーキングツリーを最新コミットへ同期
git reset --hard --quiet "${REMOTE_SHA}"


NEED_BUILD_BACKEND=false
NEED_BUILD_FRONTEND=false

if [ "${FORCE_FULL_DEPLOY}" = "true" ]; then
  NEED_BUILD_BACKEND=true
  NEED_BUILD_FRONTEND=true
else
  echo "${CHANGED_FILES}" | grep -qE "^(app/backend/|${COMPOSE_FILE}$)" && NEED_BUILD_BACKEND=true
  echo "${CHANGED_FILES}" | grep -qE "^(app/frontend/|${COMPOSE_FILE}$)" && NEED_BUILD_FRONTEND=true
fi

if [ "${NEED_BUILD_BACKEND}" = "true" ]; then
  log "[1/2] backend イメージをビルド中..."
  DOCKER_BUILDKIT=1 "${COMPOSE_CMD[@]}" build backend
else
  log "[1/2] backend イメージのビルドをスキップ..."
fi

if [ "${NEED_BUILD_FRONTEND}" = "true" ]; then
  log "[2/2] frontend イメージをビルド中..."
  DOCKER_BUILDKIT=1 "${COMPOSE_CMD[@]}" build frontend
else
  log "[2/2] frontend イメージのビルドをスキップ..."
fi

# 5. コンテナのロールアウト
log "コンテナのロールアウトを実行中..."
"${COMPOSE_CMD[@]}" up -d --no-build --remove-orphans

# 6. バインドマウント設定ファイル更新時の対象コンテナ再起動
if [ "${FORCE_FULL_DEPLOY}" = "false" ] && [ -n "${CHANGED_FILES}" ]; then
  RESTART_TARGETS=()
  echo "${CHANGED_FILES}" | grep -qE "^envoy/" && RESTART_TARGETS+=("envoy")
  echo "${CHANGED_FILES}" | grep -qE "^otel-collector/" && RESTART_TARGETS+=("otel-collector")
  echo "${CHANGED_FILES}" | grep -qE "^observability/prometheus\.yml$" && RESTART_TARGETS+=("prometheus")
  echo "${CHANGED_FILES}" | grep -qE "^observability/loki-config\.yaml$" && RESTART_TARGETS+=("loki")
  echo "${CHANGED_FILES}" | grep -qE "^observability/tempo-config\.yaml$" && RESTART_TARGETS+=("tempo")
  echo "${CHANGED_FILES}" | grep -qE "^observability/grafana/" && RESTART_TARGETS+=("grafana")

  if [ "${#RESTART_TARGETS[@]}" -gt 0 ]; then
    log "設定変更に伴い対象コンテナを再起動します: ${RESTART_TARGETS[*]}"
    "${COMPOSE_CMD[@]}" restart "${RESTART_TARGETS[@]}"
  fi
fi

# 7. ロールアウト後の稼働ヘルス検証
log "コンテナ起動状態を検証中..."
sleep 30

UNHEALTHY=0
for cid in $("${COMPOSE_CMD[@]}" ps -a -q); do
  cname=$(docker inspect --format '{{.Name}}' "${cid}" | sed 's#^/##')
  cstate=$(docker inspect --format '{{.State.Status}}' "${cid}")
  if [ "${cstate}" != "running" ]; then
    log "ERROR: コンテナ ${cname} が異常状態です (status=${cstate})"
    UNHEALTHY=1
  fi
done

if [ "${UNHEALTHY}" -ne 0 ]; then
  false # trap on_error を発火させる
fi

# 8. 成功状態の記録と古いキャッシュの整理
echo "${REMOTE_SHA}" > "${DEPLOYED_SHA_FILE}"
rm -f "${FAILED_SHA_FILE}" "${FAIL_COUNT_FILE}"

docker image prune -f >/dev/null 2>&1 || true
docker builder prune -f --keep-storage=1GB >/dev/null 2>&1 || docker builder prune -f >/dev/null 2>&1 || true

log "ロールアウト完了: ${REMOTE_SHA:0:7} が正常稼働中です。"
