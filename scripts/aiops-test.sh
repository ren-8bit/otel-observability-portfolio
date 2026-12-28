#!/bin/bash -eu

docker_commands=(docker compose -f docker-compose.aiops.yaml)
claude_container="$(${docker_commands[@]} ps | grep ai-dev | sed -E 's/[[:blank:]]+/ /g' | cut -d' ' -f 4)"

run_docker_command() {
  "${docker_commands[@]}" exec "${claude_container}" sh -c "$@"
  echo "---"
}

# echo -n "Go version: "
run_docker_command 'go version'
echo -n "Node version: "
run_docker_command 'node -v'
echo -n "Claude Code version: "
run_docker_command 'claude --version'
# echo "Docker compose version:"
run_docker_command 'docker compose version'
echo "Git status:"
run_docker_command 'git status -s'
echo "Run backend tests:"
run_docker_command 'cd /workspace/app/backend && go test ./...'
echo "Run frontend tests:"
run_docker_command 'cd /workspace/app/frontend && npm install && npm run build'

echo "Run a sample case:"
run_docker_command '
  echo "[->] Run claude:"
  claude -p "app/backend/cmd/server/main.go を読み、エントリーポイントの処理を2行で要約してください" \
    --model "${AIOPS_ACTIVE_MODEL}" \
    --allowedTools "Read,Grep,Glob" && \
  echo "[->] Run curl to ollama:" &&
  curl -sS ${ANTHROPIC_BASE_URL:-http://ollama:11434}/api/generate \
    -d "{\"model\": \"${AIOPS_ACTIVE_MODEL}\", \"keep_alive\": 0}" &&
  echo -e "\n[->] Completed..."
'

exit 0
