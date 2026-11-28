#!/usr/bin/env bash
# Deploys the example solution team: their agent, their workflow engine and
# their worker. Everything here stands in for what a team would run themselves.
set -o errexit -o nounset -o pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${ROOT}"
source scripts/lib.sh

scripts/deploy-agent.sh examples/refunds/agent

echo "==> Building the refunds team's workflow worker"
BUILD="$(with_sdk examples/refunds/workflow platform_sdk)"
WORKER_IMAGE="$(build_push refunds-worker "${BUILD}")"
rm -rf "${BUILD}"
echo "    ${WORKER_IMAGE}"

echo "==> Deploying the team's workflow engine and worker"
export WORKER_IMAGE TEMPORAL_IMAGE
render examples/refunds/deploy/team.yaml | k apply -f - >/dev/null
k -n team-refunds rollout status deploy/temporal --timeout=180s
k -n team-refunds rollout status deploy/refunds-worker --timeout=180s
echo "==> The refunds team is ready"
