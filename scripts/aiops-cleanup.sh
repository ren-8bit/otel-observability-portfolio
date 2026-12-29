#!/bin/bash
set -euo pipefail
shopt -s extglob

WORKSPACE_DIR="$(git rev-parse --show-toplevel)"
cd "${WORKSPACE_DIR}"

# 保持する新着ストック数
KEEP_COUNT="${KEEP_COUNT:-5}"
KEEP_DIR_COUNT_OVERRIDE="${KEEP_DIR_COUNT:-}"
KEEP_BRANCH_COUNT_OVERRIDE="${KEEP_BRANCH_COUNT:-}"

# ディレクトリ整理の設定
LOOPDEV_DIR="${LOOPDEV_DIR:-'loopdev/'}"
DIR_SORT_BY="${DIR_SORT_BY:-mtime}"

# ブランチ整理の設定
BRANCH_PATTERNS="${BRANCH_PATTERNS:-loopdev/* aiops/*}"
PROTECTED_BRANCHES="${PROTECTED_BRANCHES:-main master develop production staging feature}"
CLEAN_SUBMODULE_BRANCHES="${CLEAN_SUBMODULE_BRANCHES:-true}"
FORCE_BRANCH_DELETE="${FORCE_BRANCH_DELETE:-false}"

DRY_RUN="${DRY_RUN:-false}"
CLEAN_DIRS="true"
CLEAN_BRANCHES="true"
TAB="$(printf '\t')"

log() {
  printf '[cleanup] %s\n' "$*"
}

err() {
  printf '[cleanup ERROR] %s\n' "$*" >&2
}

usage() {
  cat <<'EOF'
Usage:
  scripts/aiops-cleanup.sh [options]

Options:
  -k, --keep <N>             保持する新着ストック数を指定する (既定: KEEP_COUNT=5)
  -d, --dir <path>           整理対象の親ディレクトリを指定する (既定: loopdev または .loopdev)
  -p, --patterns "<globs>"   対象ブランチのパターンを指定する (既定: "loopdev/* aiops/*")
  -n, --dry-run              削除を実行せず、保持・削除の一覧だけを表示する
      --dirs-only            ディレクトリの整理のみ実行する
      --branches-only        Git ブランチの整理のみ実行する
  -h, --help                 ヘルプを表示する

Environment Variables:
  KEEP_COUNT                 ディレクトリ・ブランチ共通の保持ストック数 (0 以上の整数)
  KEEP_DIR_COUNT             ディレクトリのみ別の保持数にする場合の上書き値
  KEEP_BRANCH_COUNT          ブランチのみ別の保持数にする場合の上書き値
  DIR_SORT_BY                ディレクトリの並び順基準 (mtime | name, 既定: mtime)
  CLEAN_SUBMODULE_BRANCHES   docs/wiki サブモジュール内も整理するか (true | false)
  FORCE_BRANCH_DELETE        未マージブランチも削除するか (true=-D | false=-d)
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -k|--keep)
      KEEP_COUNT="${2:-}"
      shift 2
      ;;
    -d|--dir)
      LOOPDEV_DIR="${2:-}"
      shift 2
      ;;
    -p|--patterns)
      BRANCH_PATTERNS="${2:-}"
      shift 2
      ;;
    -n|--dry-run)
      DRY_RUN="true"
      shift
      ;;
    --dirs-only)
      CLEAN_DIRS="true"
      CLEAN_BRANCHES="false"
      shift
      ;;
    --branches-only)
      CLEAN_DIRS="false"
      CLEAN_BRANCHES="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      err "不明なオプションです: $1"
      usage >&2
      exit 2
      ;;
  esac
done

KEEP_DIR_COUNT="${KEEP_DIR_COUNT_OVERRIDE:-${KEEP_COUNT}}"
KEEP_BRANCH_COUNT="${KEEP_BRANCH_COUNT_OVERRIDE:-${KEEP_COUNT}}"

validate_non_negative_int() {
  local name="$1"
  local val="$2"
  case "${val}" in
    ''|*[!0-9]*)
      err "${name} には 0 以上の整数を指定してください (指定値: '${val}')"
      exit 2
      ;;
  esac
}

validate_non_negative_int "KEEP_DIR_COUNT" "${KEEP_DIR_COUNT}"
validate_non_negative_int "KEEP_BRANCH_COUNT" "${KEEP_BRANCH_COUNT}"

# GNU stat と BSD stat の両方に対応する更新時刻取得
get_mtime_epoch() {
  local target="$1"
  stat -c '%Y' "${target}" 2>/dev/null || stat -f '%m' "${target}" 2>/dev/null || printf '0'
}

get_mtime_readable() {
  local target="$1"
  local out=""
  if out="$(stat -c '%y' "${target}" 2>/dev/null)"; then
    printf '%.19s' "${out}"
  elif out="$(stat -f '%Sm' -t '%Y-%m-%d %H:%M:%S' "${target}" 2>/dev/null)"; then
    printf '%s' "${out}"
  else
    printf '-'
  fi
}

validate_target_dir() {
  local resolved_dir="$1"
  local resolved_ws
  resolved_ws="${WORKSPACE_DIR}"

  case "${resolved_dir}" in
    ""|"/"|"${resolved_ws}"|!(${resolved_ws}/loopdev*) )
      err "保護対象のディレクトリは一括削除の対象に指定できません: ${resolved_dir}"
      exit 1
      ;;
    "${resolved_ws}/loopdev"*)
      ;;
    *)
      err "リポジトリ外のディレクトリは指定できません: ${resolved_dir}"
      exit 1
      ;;
  esac
}

collect_subdirs() {
  local parent_dir="$1"
  local entry mtime readable
  for entry in "${parent_dir}"/*/; do
    [ -d "${entry}" ] || continue
    entry="${entry%/}"
    [ ! -L "${entry}" ] || continue
    case "$(basename "${entry}")" in
      .*) continue ;;
    esac
    mtime="$(get_mtime_epoch "${entry}")"
    readable="$(get_mtime_readable "${entry}")"
    printf '%s\t%s\t%s\n' "${mtime}" "${readable}" "${entry}"
  done
}

cleanup_directories() {
  log "=== 1. ディレクトリ整理 (target=${LOOPDEV_DIR}, keep=${KEEP_DIR_COUNT}, sort=${DIR_SORT_BY}, dry_run=${DRY_RUN}) ==="

  if [ ! -d "${LOOPDEV_DIR}" ]; then
    log "対象ディレクトリが存在しないためスキップします: ${LOOPDEV_DIR}"
    return 0
  fi

  local resolved_dir
  resolved_dir="$(cd "${LOOPDEV_DIR}" && pwd -P)"
  validate_target_dir "${resolved_dir}"

  local sort_args=(-t "${TAB}" -k1,1rn -k3,3r)
  if [ "${DIR_SORT_BY}" = "name" ]; then
    sort_args=(-t "${TAB}" -k3,3r)
  fi

  local sorted_entries=()
  local mtime readable dir_path
  while IFS="${TAB}" read -r mtime readable dir_path; do
    [ -n "${dir_path:-}" ] || continue
    sorted_entries+=("${mtime}${TAB}${readable}${TAB}${dir_path}")
  done <<EOF
$(collect_subdirs "${resolved_dir}" | sort "${sort_args[@]}")
EOF

  local total="${#sorted_entries[@]}"
  if [ "${total}" -eq 0 ]; then
    log "直下にサブディレクトリはありません。"
    return 0
  fi

  local i=0
  while [ "${i}" -lt "${total}" ] && [ "${i}" -lt "${KEEP_DIR_COUNT}" ]; do
    IFS="${TAB}" read -r mtime readable dir_path <<EOF
${sorted_entries[${i}]}
EOF
    log "[KEEP $((i + 1))/${KEEP_DIR_COUNT}] ${readable}  ${dir_path#"${WORKSPACE_DIR}/"}"
    i=$((i + 1))
  done

  if [ "${total}" -le "${KEEP_DIR_COUNT}" ]; then
    log "削除対象のディレクトリはありません (現在 ${total} 件 <= 保持数 ${KEEP_DIR_COUNT} 件)"
    return 0
  fi

  # 古い順（末尾から KEEP_DIR_COUNT 番目まで逆順）に削除する
  local idx=$((total - 1))
  local deleted_count=0
  while [ "${idx}" -ge "${KEEP_DIR_COUNT}" ]; do
    IFS="${TAB}" read -r mtime readable dir_path <<EOF
${sorted_entries[${idx}]}
EOF
    local rel_path="${dir_path}"
    if [ "${DRY_RUN}" = "true" ]; then
      log "[DRY-RUN DELETE] ${readable}  ${rel_path}"
    else
      rm -rf "${dir_path}"
      log "[DELETED] ${readable}  ${rel_path}"
    fi
    deleted_count=$((deleted_count + 1))
    idx=$((idx - 1))
  done

  log "ディレクトリ整理結果: 保持 $((total - deleted_count)) 件 / 削除 ${deleted_count} 件"
}

# パス名展開を抑止してブランチパターン配列を作成する
set -f
# shellcheck disable=SC2206
PATTERN_LIST=( ${BRANCH_PATTERNS} )
# shellcheck disable=SC2206
FIXED_PROTECTED_LIST=( ${PROTECTED_BRANCHES} )
set +f

matches_branch_pattern() {
  local branch="$1"
  local pat
  [ "${#PATTERN_LIST[@]}" -gt 0 ] || return 1
  for pat in "${PATTERN_LIST[@]}"; do
    # shellcheck disable=SC2254
    case "${branch}" in
      ${pat}) return 0 ;;
    esac
  done
  return 1
}

is_fixed_protected_branch() {
  local branch="$1"
  local extra_orig="$2"
  local item
  if [ -n "${extra_orig}" ] && [ "${branch}" = "${extra_orig}" ]; then
    return 0
  fi
  if [ "${#FIXED_PROTECTED_LIST[@]}" -gt 0 ]; then
    for item in "${FIXED_PROTECTED_LIST[@]}"; do
      [ "${branch}" = "${item}" ] && return 0
    done
  fi
  return 1
}

is_worktree_checked_out() {
  local branch="$1"
  local wt_list="$2"
  [ -n "${wt_list}" ] || return 1
  printf '%s\n' "${wt_list}" | grep -qxF "${branch}"
}

cleanup_repo_branches() {
  local repo_dir="$1"
  local label="$2"
  local orig_ref_file="$3"

  log "=== 2. ブランチ整理 [${label}] (patterns='${BRANCH_PATTERNS}', keep=${KEEP_BRANCH_COUNT}, dry_run=${DRY_RUN}) ==="

  if ! git -C "${repo_dir}" rev-parse --git-dir >/dev/null 2>&1; then
    log "Git リポジトリが見つからないためスキップします: ${repo_dir}"
    return 0
  fi

  local orig_branch=""
  if [ -f "${orig_ref_file}" ]; then
    orig_branch="$(cat "${orig_ref_file}" 2>/dev/null || true)"
  fi

  local checked_out_branches=""
  checked_out_branches="$(git -C "${repo_dir}" worktree list --porcelain 2>/dev/null \
    | awk '/^branch refs\/heads\//{sub(/^branch refs\/heads\//, ""); print}' || true)"
  local current_head=""
  current_head="$(git -C "${repo_dir}" symbolic-ref --short -q HEAD 2>/dev/null || true)"
  if [ -n "${current_head}" ]; then
    checked_out_branches="$(printf '%s\n%s' "${checked_out_branches}" "${current_head}")"
  fi

  local matched_branches=()
  local cdate bname
  while IFS="${TAB}" read -r cdate bname; do
    [ -n "${bname:-}" ] || continue
    matches_branch_pattern "${bname}" || continue
    if is_fixed_protected_branch "${bname}" "${orig_branch}"; then
      log "[PROTECTED BASE] ${bname}"
      continue
    fi
    matched_branches+=("${cdate}${TAB}${bname}")
  done <<EOF
$(git -C "${repo_dir}" for-each-ref --sort=-committerdate --format="%(committerdate:iso8601)${TAB}%(refname:short)" refs/heads/)
EOF

  local total="${#matched_branches[@]}"
  if [ "${total}" -eq 0 ]; then
    log "パターンに一致するローカルブランチはありません。"
    return 0
  fi

  local i=0
  while [ "${i}" -lt "${total}" ] && [ "${i}" -lt "${KEEP_BRANCH_COUNT}" ]; do
    IFS="${TAB}" read -r cdate bname <<EOF
${matched_branches[${i}]}
EOF
    log "[KEEP $((i + 1))/${KEEP_BRANCH_COUNT}] ${cdate}  ${bname}"
    i=$((i + 1))
  done

  if [ "${total}" -le "${KEEP_BRANCH_COUNT}" ]; then
    log "削除対象のブランチはありません (現在 ${total} 件 <= 保持数 ${KEEP_BRANCH_COUNT} 件)"
    return 0
  fi

  local del_flag="-D"
  if [ "${FORCE_BRANCH_DELETE}" != "true" ]; then
    del_flag="-d"
  fi

  # 古い順（末尾から KEEP_BRANCH_COUNT 番目まで逆順）に削除する
  local idx=$((total - 1))
  local deleted_count=0
  local skipped_count=0
  while [ "${idx}" -ge "${KEEP_BRANCH_COUNT}" ]; do
    IFS="${TAB}" read -r cdate bname <<EOF
${matched_branches[${idx}]}
EOF
    if is_worktree_checked_out "${bname}" "${checked_out_branches}"; then
      log "[SKIP/CHECKED-OUT] ${cdate}  ${bname} (チェックアウト中のため保護)"
      skipped_count=$((skipped_count + 1))
      idx=$((idx - 1))
      continue
    fi

    if [ "${DRY_RUN}" = "true" ]; then
      log "[DRY-RUN DELETE] ${cdate}  ${bname}"
      deleted_count=$((deleted_count + 1))
    else
      if git -C "${repo_dir}" branch "${del_flag}" "${bname}" >/dev/null; then
        log "[DELETED] ${cdate}  ${bname}"
        deleted_count=$((deleted_count + 1))
      else
        err "ブランチの削除に失敗しました (${del_flag}): ${bname}"
        skipped_count=$((skipped_count + 1))
      fi
    fi
    idx=$((idx - 1))
  done

  log "ブランチ整理結果 [${label}]: 保持 $((KEEP_BRANCH_COUNT + skipped_count)) 件 / 削除 ${deleted_count} 件"
}

if [ "${CLEAN_DIRS}" = "true" ]; then
  cleanup_directories
fi

if [ "${CLEAN_BRANCHES}" = "true" ]; then
  cleanup_repo_branches "${WORKSPACE_DIR}" "parent-repo" "${WORKSPACE_DIR}/.loopdev/orig_branch"
  if [ "${CLEAN_SUBMODULE_BRANCHES}" = "true" ] && [ -e "${WORKSPACE_DIR}/docs/wiki/.git" ]; then
    cleanup_repo_branches "${WORKSPACE_DIR}/docs/wiki" "docs/wiki" "${WORKSPACE_DIR}/.loopdev/orig_wiki_ref"
  fi
fi
