#!/bin/sh -eu

BASE_MODEL="${AIOPS_MODEL:-gemma4:e4b}"
CUSTOM_MODEL="${AIOPS_CUSTOM_MODEL:-gemma4-loopdev}"
NUM_CTX="${AIOPS_NUM_CTX:-16384}"

until ollama list >/dev/null 2>&1; do sleep 2; done
ollama pull "${BASE_MODEL}"

printf 'FROM %s\nPARAMETER num_ctx %s\n' "${BASE_MODEL}" "${NUM_CTX}" > /tmp/Modelfile
ollama create "${CUSTOM_MODEL}" -f /tmp/Modelfile

exit 0
