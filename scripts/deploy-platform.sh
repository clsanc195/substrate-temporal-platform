#!/usr/bin/env bash
# Deploys the platform's own pieces onto a cluster that already has Agent
# Substrate installed: the agent lifecycle manager, the Temporal it uses privately, the
# warm sandbox hosts, and the permissions it needs. Safe to re-run.
set -o errexit -o nounset -o pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${ROOT}"
source scripts/lib.sh

MANAGER_ID="system:serviceaccount:platform:agent-lifecycle-manager"
MANAGER_SPIFFE="spiffe://cluster.local/ns/platform/sa/agent-lifecycle-manager"

echo "==> Building and pushing the agent lifecycle manager"
MANAGER_IMAGE="$(build_push agent-lifecycle-manager lifecycle-manager)"
echo "    ${MANAGER_IMAGE}"

# Reuse the sandbox-host image the Substrate install already built.
ATEWORKER_DIGEST="$(curl -fsS -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
  -o /dev/null -D - "http://${REGISTRY}/v2/ateworker-gvisor/manifests/latest" | tr -d '\r' | awk 'tolower($1)=="docker-content-digest:" {print $2}')"
[ -n "${ATEWORKER_DIGEST}" ] || { echo "error: ateworker-gvisor image not found in ${REGISTRY}; is Substrate installed?" >&2; exit 1; }
ATEWORKER_IMAGE="${REGISTRY}/ateworker-gvisor@${ATEWORKER_DIGEST}"

echo "==> Letting the agent lifecycle manager reach agents through the router"
# The router admits only the identities on its allowlist, which is normally set
# when Substrate is installed (see 'make substrate'). Make sure ours is on it,
# and drop identities this platform used under earlier names.
CURRENT="$(k -n ate-system get deploy atenet-router -o json | python3 -c '
import json, sys
d = json.load(sys.stdin)
for ci, c in enumerate(d["spec"]["template"]["spec"]["containers"]):
    for ai, a in enumerate(c.get("args", [])):
        if a.startswith("--ingress-allowed-spiffe-ids="):
            print(ci, ai, a.split("=", 1)[1])')"
read -r CI AI ALLOWED <<< "${CURRENT}"
WANTED="$(python3 -c '
import sys
ours = sys.argv[2]
kept = [i for i in sys.argv[1].split(",") if i and "/ns/platform/sa/" not in i]
print(",".join(kept + [ours]))' "${ALLOWED}" "${MANAGER_SPIFFE}")"
if [ "${ALLOWED}" = "${WANTED}" ]; then
  echo "    already allowed"
else
  k -n ate-system patch deploy atenet-router --type=json -p "[{\"op\":\"replace\",\"path\":\"/spec/template/spec/containers/${CI}/args/${AI}\",\"value\":\"--ingress-allowed-spiffe-ids=${WANTED}\"}]" >/dev/null
  k -n ate-system rollout status deploy/atenet-router --timeout=180s
fi

echo "==> Deploying the agent lifecycle manager and its private Temporal"
export MANAGER_IMAGE TEMPORAL_IMAGE ATEWORKER_IMAGE
render deploy/platform.yaml | k apply -f - >/dev/null
k -n platform rollout status deploy/temporal --timeout=180s
k -n platform rollout status deploy/agent-lifecycle-manager --timeout=180s

echo "==> Deploying the warm sandbox hosts"
render deploy/agents.yaml | k apply -f - >/dev/null
k -n platform-agents wait workerpool/agents --for=jsonpath='{.status.readyReplicas}'=2 --timeout=180s >/dev/null

echo "==> Letting the agent lifecycle manager manage agents for every team"
# It creates a space per team and deploys their agents into it, which
# needs the runtime's global owner role.
POLICY="$(ate get access-policy --global -o json 2>/dev/null || true)"
if echo "${POLICY}" | grep -q "\"user:${MANAGER_ID}\""; then
  echo "    already granted"
elif echo "${POLICY}" | grep -q '"uid"'; then
  # A policy exists without us on it. Updates replace the whole policy and
  # must carry the uid and version just read.
  echo "${POLICY}" | python3 -c '
import json, sys
policy = json.load(sys.stdin)
policy["bindings"] = [{"role": "owner", "members": ["user:" + sys.argv[1]]}]
print(json.dumps(policy))' "${MANAGER_ID}" | ate update access-policy --global -f -
else
  printf '{"metadata":{"name":"default"},"bindings":[{"role":"owner","members":["user:%s"]}]}' "${MANAGER_ID}" \
    | ate create access-policy --global -f -
fi

echo "==> Platform is ready"
