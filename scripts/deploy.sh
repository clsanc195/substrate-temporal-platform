#!/usr/bin/env bash
# Builds the agent and worker images, pushes them to the kind registry, and
# deploys Temporal, the Temporal worker, the WorkerPool and the ActorTemplate.
# Safe to re-run.
set -o errexit -o nounset -o pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${ROOT}"
export PATH="${PATH}:$(go env GOPATH)/bin"

CTX="${KUBE_CONTEXT:-kind-kind}"
REGISTRY="${REGISTRY:-localhost:5001}"
ATESPACE="platform"
# Temporal CLI 1.10.1 (server 1.32.2, UI 2.56.4), pinned by digest.
TEMPORAL_IMAGE="${TEMPORAL_IMAGE:-temporalio/temporal@sha256:b228dadf9cdb6c7c02a1394b89dd76f827aac9760e458fce42f0899a10141225}"

k() { kubectl --context "${CTX}" "$@"; }
# kubectl-ate warns on every call that it acts as the shared install identity;
# that is the intended identity for this single-user cluster.
ate() { kubectl ate --context "${CTX}" "$@" 2> >(grep -v 'no --token-file given' >&2); }
render() { sed -e "s|\${WORKER_IMAGE}|${WORKER_IMAGE:-}|g" -e "s|\${TEMPORAL_IMAGE}|${TEMPORAL_IMAGE}|g" \
               -e "s|\${ATEWORKER_IMAGE}|${ATEWORKER_IMAGE:-}|g" -e "s|\${AGENT_IMAGE}|${AGENT_IMAGE:-}|g" \
               -e "s|\${TEMPLATE_NAME}|${TEMPLATE_NAME:-}|g" "$1"; }

build_push() { # name, build context, extra docker build args... -> prints digest-pinned reference
  local name="$1" context="$2" ref="${REGISTRY}/poc-$1:latest"
  shift 2
  docker build -q --platform "linux/${ARCH}" "$@" -t "${ref}" "${context}" >/dev/null
  docker push -q "${ref}" >/dev/null
  docker inspect --format '{{index .RepoDigests 0}}' "${ref}"
}

ARCH="$(k get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}')"
AGENT="${AGENT:-stub}" # a directory under agents/

echo "==> Building the Temporal worker"
mkdir -p bin/linux
CGO_ENABLED=0 GOOS=linux GOARCH="${ARCH}" go build -trimpath -o bin/linux/worker ./cmd/worker

echo "==> Building and pushing images"
AGENT_IMAGE="$(build_push "agent-${AGENT}" "agents/${AGENT}")"
WORKER_IMAGE="$(build_push worker . --build-arg TARGET=worker)"
echo "    agent:  ${AGENT_IMAGE}"
echo "    worker: ${WORKER_IMAGE}"

# Reuse the sandbox-host image the Substrate install already built.
ATEWORKER_DIGEST="$(curl -fsS -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
  -o /dev/null -D - "http://${REGISTRY}/v2/ateworker-gvisor/manifests/latest" | tr -d '\r' | awk 'tolower($1)=="docker-content-digest:" {print $2}')"
[ -n "${ATEWORKER_DIGEST}" ] || { echo "error: ateworker-gvisor image not found in ${REGISTRY}; is Substrate installed?" >&2; exit 1; }
ATEWORKER_IMAGE="${REGISTRY}/ateworker-gvisor@${ATEWORKER_DIGEST}"

echo "==> Deploying Temporal and the Temporal worker"
render deploy/platform.yaml | k apply -f - >/dev/null
k -n platform rollout status deploy/temporal --timeout=180s
k -n platform rollout status deploy/temporal-worker --timeout=180s

echo "==> Deploying the agent WorkerPool"
render deploy/agents.yaml | k apply -f - >/dev/null
k -n platform-agents wait workerpool/agents --for=jsonpath='{.status.readyReplicas}'=2 --timeout=180s >/dev/null

echo "==> Configuring the '${ATESPACE}' atespace"
ate get atespace "${ATESPACE}" >/dev/null 2>&1 || ate create atespace "${ATESPACE}"
# "get" exits 0 with a "has no access policy" message when none exists, so
# check for the binding itself.
if ate get access-policy -a "${ATESPACE}" -o yaml 2>/dev/null | grep -q 'temporal-worker'; then
  echo "    access policy already present"
else
  ate create access-policy -a "${ATESPACE}" -f deploy/access-policy.yaml
fi

# Templates are immutable: one template per agent image digest.
TEMPLATE_NAME="${AGENT}-agent-$(echo "${AGENT_IMAGE##*sha256:}" | cut -c1-10)"
if ate get actor-template "${TEMPLATE_NAME}" -a "${ATESPACE}" >/dev/null 2>&1; then
  echo "    template ${TEMPLATE_NAME} already present"
else
  render "agents/${AGENT}/actor-template.yaml" | ate create actor-template -f -
fi

echo "==> Waiting for the template's golden snapshot"
for _ in $(seq 1 90); do
  out="$(ate get actor-template "${TEMPLATE_NAME}" -a "${ATESPACE}" -o json 2>/dev/null || true)"
  if echo "${out}" | grep -q '"goldenTag"'; then ready=1; break; fi
  sleep 2
done
[ "${ready:-0}" = 1 ] || { echo "error: golden snapshot not ready; run: kubectl ate get actor-template ${TEMPLATE_NAME} -a ${ATESPACE} -o yaml" >&2; exit 1; }

echo "${TEMPLATE_NAME}" > .deps/current-template
echo "==> Done. Current template: ${TEMPLATE_NAME}"
