#!/bin/sh -eu

BASE_MODEL="${AIOPS_MODEL:-gemma4:e4b}"
CUSTOM_MODEL="${AIOPS_CUSTOM_MODEL:-gemma4-loopdev}"
NUM_CTX="${AIOPS_NUM_CTX:-8192}"
NUM_BATCH="${AIOPS_NUM_BATCH:-128}"

echo "[ollama-init] Waiting for Ollama API..."
until ollama list >/dev/null 2>&1; do
  sleep 2
done

echo "[ollama-init] Pulling base model: ${BASE_MODEL}"
ollama pull "${BASE_MODEL}"

cat <<EOF > /tmp/Modelfile
FROM ${BASE_MODEL}
PARAMETER num_ctx ${NUM_CTX}
PARAMETER num_batch ${NUM_BATCH}
EOF

echo "[ollama-init] Creating custom model: ${CUSTOM_MODEL} (num_ctx=${NUM_CTX}, num_batch=${NUM_BATCH})"
ollama create "${CUSTOM_MODEL}" -f /tmp/Modelfile
echo "[ollama-init] Completed."

exit 0
