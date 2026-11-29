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

# A platform operator's step when a team is onboarded: let the team's agents
# use secrets from the team's own namespace, and from nowhere else. The
# runtime's secret provider reads this list only when it starts.
echo "==> Allowing the refunds team's agents to use secrets in team-refunds"
POLICY=$'policies:\n- atespace: refunds\n  allowedNamespaces:\n  - team-refunds\n'
CURRENT="$(k -n ate-system get configmap k8s-credential-provider-namespace-policy -o jsonpath='{.data.namespace-policy\.yaml}')"
if [ "${CURRENT}" != "${POLICY%$'\n'}" ] && [ "${CURRENT}" != "${POLICY}" ]; then
  PATCH="$(POLICY="${POLICY}" python3 -c 'import json, os; print(json.dumps({"data": {"namespace-policy.yaml": os.environ["POLICY"]}}))')"
  k -n ate-system patch configmap k8s-credential-provider-namespace-policy --type merge -p "${PATCH}" >/dev/null
  k -n ate-system rollout restart deployment/k8s-credential-provider >/dev/null
  k -n ate-system rollout status deployment/k8s-credential-provider --timeout=120s
fi

echo "==> The refunds team is ready"
if ! k -n team-refunds get secret openai >/dev/null 2>&1; then
  echo "    Their agent calls an OpenAI model and has no key yet."
  echo "    Put OPENAI_API_KEY=sk-... in a file named .env, then run: make openai-key"
fi
