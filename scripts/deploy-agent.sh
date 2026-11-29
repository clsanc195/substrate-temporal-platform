#!/usr/bin/env bash
# Deploys an agent from a folder: builds its image, hands it to the platform,
# and reports the freeze test. This is the command a solution team runs.
#
#   scripts/deploy-agent.sh examples/refunds/agent
#
# The folder needs a Dockerfile and an agent.conf (NAME, TEAM, and optionally
# CPU_MILLICORES, MEMORY_MB, OUTBOUND_HOST and OUTBOUND_SECRET). Nothing in it
# refers to how agents are hosted.
set -o errexit -o nounset -o pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="$(cd "${1:?usage: deploy-agent.sh <agent-folder>}" && pwd)"
cd "${ROOT}"
source scripts/lib.sh

CPU_MILLICORES=500
MEMORY_MB=256
OUTBOUND_HOST=""    # one outside address the agent may call; everything else stays blocked
OUTBOUND_SECRET=""  # "name/key" of a secret in the team's namespace, added to those calls by the platform
source "${DIR}/agent.conf"
: "${NAME:?agent.conf must set NAME}" "${TEAM:?agent.conf must set TEAM}"

echo "==> Building ${TEAM}/${NAME}"
BUILD="$(with_sdk "${DIR}" platform_agent)"
IMAGE="$(build_push "${TEAM}-${NAME}" "${BUILD}")"
rm -rf "${BUILD}"
echo "    ${IMAGE}"

OUTBOUND="[]"
if [ -n "${OUTBOUND_HOST}" ]; then
  OUTBOUND="[{\"host\":\"${OUTBOUND_HOST}\",\"secret\":\"${OUTBOUND_SECRET}\"}]"
fi

echo "==> Deploying, then checking it can be frozen and woken"
if RESULT="$(manager_call POST "/v1/teams/${TEAM}/agents/${NAME}/versions" \
    "{\"image\":\"${IMAGE}\",\"cpu_millicores\":${CPU_MILLICORES},\"memory_mb\":${MEMORY_MB},\"outbound\":${OUTBOUND}}")"; then
  echo "${RESULT}" | python3 -c '
import json, sys
r = json.load(sys.stdin)
for c in r["checks"]:
    print("    pass  " + c["name"])
if r["status"] == "unchanged":
    print("    this exact image is already deployed")
print("==> " + r["team"] + "/" + r["kind"] + " is live as version " + r["version"])'
else
  echo "==> Not deployed:" >&2
  echo "${RESULT}" | python3 -c 'import json,sys; print("    " + str(json.load(sys.stdin).get("detail")))' >&2 || echo "    ${RESULT}" >&2
  exit 1
fi
