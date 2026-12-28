#!/bin/bash -eu

# dependency-scanner.sh
# Searches the codebase for Dockerfile images, versions, and dependency packages.
# NOTE: This script assumes standard file locations (package.json in app/frontend/, go.mod in app/backend/).
IS_HUMAN_READABLE="false"
FILE_EXTENTIONS=".csv"
if [[[ "$@" != ""  ]]] && [[ "$1" == -h ]]; then
	IS_HUMAN_READABLE="true"
	FILE_EXTENTIONS=".txt"
fi

export GIT_ROOT_DIR="$(git rev-parse --show-toplevel)"
export DOC_TOP_DIR="$(git rev-parse --show-toplevel)/docs/dependency/"
readonly ENVIRONMENT_FILE="$(git rev-parse --show-toplevel)/.env.aiops.example"
readonly FRONTEND_PACKAGE_FILE_NAME="package-lock.json"
readonly FILE_NAME_OF_DOCKERFILE_DEPENDECIES="${DOC_TOP_DIR}/dockerfile_dependencies${FILE_EXTENTIONS}"
readonly FILE_NAME_OF_NPM_YARN_DEPENDECIES="${DOC_TOP_DIR}/npm_yarn_dependencies${FILE_EXTENTIONS}"
readonly FILE_NAME_OF_GO_DEPENDECIES="${DOC_TOP_DIR}/go_dependencies${FILE_EXTENTIONS}"

# ==============================================================================
# Helper Functions
# ==============================================================================
# Processes a single Dockerfile
# Arguments: $1 = path to the Dockerfile
process_dockerfile() {
	local dockerfile_path="$1"
	echo "## [Dockerfile] Analyzing: $dockerfile_path" | sed -E "s%${GIT_ROOT_DIR}%\$\{GIT_ROOT_DIR\}%g"
	IMAGES="$(grep -E 'FROM\s+[a-zA-Z0-9._:-]+' "$dockerfile_path" | cut -d' ' -f2 )"

	if [[ "${dockerfile_path}" == */aiops/* ]]; then
		exit 0
	fi

	# 1. Extract Base Image (FROM instruction)
	while IFS= read -r line; do	
		IMAGE_NAME=$(echo ${line} | cut -d':' -f1)
		VERSION_TAG=$(echo ${line} | cut -d':' -f2)
		
		echo "Image Name: ${IMAGE_NAME}"

		# 2. Extract Potential Version/Tags (e.g., FROM alpine:latest or FROM custom/image:v1.2.3)
		# This is a heuristic search, as versions can be complex.
		if [[ -n "$VERSION_TAG" ]]; then
				echo "Image Version/Tag: $VERSION_TAG"
		else
				echo "Image Version/Tag: Not explicitly found"
		fi
	done <<< "${IMAGES}"
}
export -f process_dockerfile

# Processes dependencies from a package.json or package-lock.json file
# Arguments: $1 = path to package.json or package-lock.json
process_frontend_deps() {
		local package_json_path="$1"
		local is_package_file=""
		echo "## Analyzing dependencies in: ${package_json_path}" | sed -E "s%${GIT_ROOT_DIR}%\$\{GIT_ROOT_DIR\}%g"
		if [[ "${package_json_path}" == */package.json ]]; then
			is_package_file="true"
		else
			is_package_file="false"
		fi

		# Use jq for reliable JSON parsing to extract dependencies
		if command -v jq 2>&1 /dev/null; then
			if [[ "${is_package_file}" == "true" ]]; then
					# Extract 'dependencies' and 'devDependencies'
					echo "### Dependencies:"
					jq -r '.dependencies | to_entries[] | "\(.key): \(.value)"' "$package_json_path"
					echo "### Dev Dependencies:"
					jq -r '.devDependencies | to_entries[] | "\(.key): \(.value)"' "$package_json_path"
			else
				echo "### [package-lock.json] Dependencies:"
				jq -r '.packages | to_entries[] | "\(.key): \(.value.version)"' "$package_json_path" | grep -vE "^: " | sed -E 's%node_modules/%%g'
			fi
		else
			echo "# Warning: 'jq' utility not found. Cannot parse JSON dependencies accurately."
		fi
				
}
export -f process_frontend_deps

# Processes dependencies from a go.mod file
# Arguments: $1 = path to go.mod
process_backend_deps() {
		local go_mod_path="$1"
		echo "## Analyzing module dependencies in: $go_mod_path" | sed -E "s%${GIT_ROOT_DIR}%\$\{GIT_ROOT_DIR\}%g"

		# Print the required modules (direct dependencies)
		echo "### Required Go Modules (Dependencies):"
		# grep for 'require' lines, skipping comments and blank lines
		grep -vE '^($|module |go |require |\)|\/)' "$go_mod_path" | sed -E 's/^[[:blank:]]+//g' | cut -d' ' -f1-2 | sed -E 's/ /: /g'
}
export -f process_backend_deps

# ==============================================================================
# Main Functions
# ==============================================================================

echo "=============================================================================="
echo "           Codebase Dependency and Image Scanner Tool"
echo "=============================================================================="

# --- 1. Scan for Dockerfile Info (Images/Versions) ---
echo -e "\n[->] Scanning Dockerfiles for base images and versions..."
find "${GIT_ROOT_DIR}/" -type f -name "Dockerfile" -exec bash -c 'process_dockerfile "$0"' {} \; 2>&1 | \
	tee "${FILE_NAME_OF_DOCKERFILE_DEPENDECIES}"

# --- 2. Scan for Frontend Dependencies (NPM/Yarn) ---
echo -e "\n[->] Scanning Frontend (NPM/Yarn) dependencies..."
find "${GIT_ROOT_DIR}/app/frontend" -name "${FRONTEND_PACKAGE_FILE_NAME}" -exec bash -c 'process_frontend_deps "$0"' {} \; 2>&1 | \
	tee "${FILE_NAME_OF_NPM_YARN_DEPENDECIES}"

# --- 3. Scan for Backend Dependencies (Go Modules) ---
echo -e "\n[->] Scanning Backend (Go) dependencies..."
find "${GIT_ROOT_DIR}/app/backend" -name "go.mod" -exec bash -c 'process_backend_deps "$0"' {} \; 2>&1 | \
	tee "${FILE_NAME_OF_GO_DEPENDECIES}"

## Export the environment variables
AIOPS_DOCKER_CLI_VERSION=$(docker -v | sed -E 's/^Docker version ([0-9]+)(\.[0-9]+){1,2}, .+$/\1/g')
AIOPS_GO_VERSION="$(grep -A 1 "golang" "${FILE_NAME_OF_DOCKERFILE_DEPENDECIES}" | tail -n 1 | sed -E 's%^Image Version/Tag: ([0-9\.]+)($|-.+$)%\1%g')"
AIOPS_NODE_VERSION="$(grep -A 1 "node" "${FILE_NAME_OF_DOCKERFILE_DEPENDECIES}" | tail -n 1 | sed -E 's%^Image Version/Tag: ([0-9\.]+)($|-.+$)%\1%g')"

echo -e "\n[->] Output the environment vriables..."
echo "AIOPS_DOCKER_CLI_VERSION=${AIOPS_DOCKER_CLI_VERSION}
AIOPS_GO_VERSION=${AIOPS_GO_VERSION}
AIOPS_NODE_VERSION=${AIOPS_NODE_VERSION}"

sed -i '' -E "s/^(AIOPS_DOCKER_CLI_VERSION)=.+$/\1=${AIOPS_DOCKER_CLI_VERSION}/g" "${ENVIRONMENT_FILE}"
sed -i '' -E "s/^(AIOPS_GO_VERSION)=.+$/\1=${AIOPS_GO_VERSION}/g"  "${ENVIRONMENT_FILE}"
sed -i '' -E "s/^(AIOPS_NODE_VERSION)=.+$/\1=${AIOPS_NODE_VERSION}/g" "${ENVIRONMENT_FILE}"

echo -e "\nScan complete. Review the output above."

exit 0
