# Shared helpers for the deploy scripts. Source this file; do not run it.

export PATH="${PATH}:$(go env GOPATH 2>/dev/null)/bin"

CTX="${KUBE_CONTEXT:-kind-kind}"
REGISTRY="${REGISTRY:-localhost:5001}"
# Temporal CLI 1.10.1 (server 1.32.2, UI 2.56.4), pinned by digest.
TEMPORAL_IMAGE="${TEMPORAL_IMAGE:-temporalio/temporal@sha256:b228dadf9cdb6c7c02a1394b89dd76f827aac9760e458fce42f0899a10141225}"

k() { kubectl --context "${CTX}" "$@"; }

# kubectl-ate warns on every call that it acts as the shared install identity;
# that is the intended identity for this single-user cluster.
ate() { kubectl ate --context "${CTX}" "$@" 2> >(grep -v 'no --token-file given' >&2); }

ARCH="$(k get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}')"

# render FILE: fills ${NAME} placeholders from exported variables of the same name.
render() {
  python3 - "$1" <<'PY'
import os, re, sys
text = open(sys.argv[1]).read()
print(re.sub(r"\$\{([A-Z_]+)\}", lambda m: os.environ.get(m.group(1), m.group(0)), text), end="")
PY
}

# build_push NAME CONTEXT: builds an image, pushes it to the cluster registry,
# and prints its digest-pinned reference.
build_push() {
  local ref="${REGISTRY}/$1:latest"
  # No provenance attestation: it embeds a timestamp, which would change the
  # digest (and so create a new agent version) on every build of the same code.
  docker build -q --provenance=false --platform "linux/${ARCH}" -t "${ref}" "$2" >/dev/null
  docker push -q "${ref}" >/dev/null
  docker inspect --format '{{index .RepoDigests 0}}' "${ref}"
}

# with_sdk SOURCE_DIR PACKAGE: copies a folder into a temporary build context
# together with one of the platform's libraries, and prints the context's path.
with_sdk() {
  local ctx
  ctx="$(mktemp -d)"
  cp -R "$1/." "${ctx}/"
  cp -R "sdk/$2" "${ctx}/$2"
  find "${ctx}" -name '__pycache__' -type d -prune -exec rm -rf {} +
  echo "${ctx}"
}

# manager_call METHOD PATH [JSON]: calls the agent lifecycle manager through a temporary
# port-forward and prints the response body. Fails on a non-2xx status.
manager_call() {
  local port=18555 pf status body
  k -n platform port-forward svc/agent-lifecycle-manager "${port}:80" >/dev/null 2>&1 &
  pf=$!
  trap "kill ${pf} 2>/dev/null || true" RETURN
  for _ in $(seq 1 30); do curl -fsS "http://localhost:${port}/healthz" >/dev/null 2>&1 && break; sleep 0.3; done
  body="$(mktemp)"
  local args=(-sS -o "${body}" -w '%{http_code}' --max-time 300 -X "$1")
  if [ $# -ge 3 ]; then args+=(-H 'Content-Type: application/json' -d "$3"); fi
  status="$(curl "${args[@]}" "http://localhost:${port}$2")"
  cat "${body}"; rm -f "${body}"
  [[ "${status}" == 2* ]]
}
