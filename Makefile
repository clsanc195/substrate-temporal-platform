SHELL := /bin/bash
export PATH := $(PATH):$(shell go env GOPATH)/bin

SUBSTRATE := .deps/substrate
SUBSTRATE_VERSION := v1.0.1
# The refunds team's workflow engine (their Temporal), used by the demo targets.
TEAM_TEMPORAL := kubectl -n team-refunds exec deploy/temporal -- temporal
# The platform's agent lifecycle manager, reached from inside the cluster.
MANAGER := kubectl -n platform exec deploy/agent-lifecycle-manager -- python -c
ATE := kubectl ate
QUIET := 2> >(grep -v 'no --token-file given' >&2)

ID     ?= refund-1001
ORDER  ?= A-1002
AMOUNT ?= 480
REASON ?= it stopped working after two days
BY     ?= dana

.PHONY: help deps cluster substrate platform example openai-key up down refund refund-status approve reject agents \
        hosts agent-logs ui headlamp-token

help:
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

## --- Infrastructure -------------------------------------------------------

deps: ## Fetch the pinned Substrate source (installer, kind scripts, kubectl-ate)
	@test -d $(SUBSTRATE) || git clone --depth 1 --branch $(SUBSTRATE_VERSION) \
	  https://github.com/agent-substrate/substrate.git $(SUBSTRATE)

cluster: deps ## Create the kind cluster and local image registry
	cd $(SUBSTRATE) && hack/create-kind-cluster.sh

substrate: ## Install Agent Substrate into the cluster (about 10 minutes)
	cd $(SUBSTRATE) && ATE_INSTALL_KIND=true go run ./cmd/ate-setup deploy ate-system \
	  --credential-provider='{"name":"k8s.io"}' \
	  --ingress-allowed-spiffe-ids=spiffe://cluster.local/ns/ate-system/sa/atenet-client,spiffe://cluster.local/ns/platform/sa/agent-lifecycle-manager
	cd $(SUBSTRATE) && go install ./cmd/kubectl-ate

platform: ## Deploy the platform: agent lifecycle manager, its private Temporal, sandbox hosts
	./scripts/deploy-platform.sh
	kubectl apply -f deploy/headlamp.yaml

example: ## Deploy the example team: their agent, workflow engine and worker
	./scripts/deploy-example.sh

openai-key: ## Store the refunds team's OpenAI key as a cluster secret. Reads OPENAI_API_KEY from the environment or .env
	@if [ -z "$$OPENAI_API_KEY" ] && [ -f .env ]; then set -a; source ./.env; set +a; fi; \
	  test -n "$$OPENAI_API_KEY" || { echo "Set OPENAI_API_KEY in your environment, or in a file named .env"; exit 1; }; \
	  printf %s "$$OPENAI_API_KEY" | kubectl -n team-refunds create secret generic openai \
	    --from-file=api-key=/dev/stdin --dry-run=client -o yaml | kubectl replace --force -f - >/dev/null 2>&1 \
	  || printf %s "$$OPENAI_API_KEY" | kubectl -n team-refunds create secret generic openai --from-file=api-key=/dev/stdin >/dev/null
	@echo "Stored as secret team-refunds/openai. The agent never sees it: the platform adds it to calls to api.openai.com."

up: deps cluster substrate platform example ## Everything, from nothing

down: ## Delete the kind cluster and registry
	cd $(SUBSTRATE) && hack/delete-kind-cluster.sh

## --- The example business process (run as the refunds team) ----------------

refund: ## Start a refund request:  make refund ID=refund-1001 ORDER=A-1002 AMOUNT=480 REASON="..."
	$(TEAM_TEMPORAL) workflow start --type RefundRequest --task-queue refunds --workflow-id $(ID) \
	  --input '{"order_id":"$(ORDER)","amount":$(AMOUNT),"reason":"$(REASON)"}'

refund-status: ## Where a refund request stands:  make refund-status ID=refund-1001
	@$(TEAM_TEMPORAL) workflow query --workflow-id $(ID) --type status | sed -n 's/.*QueryResult  //p' | python3 -m json.tool

approve: ## A manager approves it:  make approve ID=refund-1001 BY=dana
	$(TEAM_TEMPORAL) workflow signal --workflow-id $(ID) --name decide --input '{"approved":true,"by":"$(BY)"}'

reject: ## A manager rejects it:  make reject ID=refund-1001 BY=dana
	$(TEAM_TEMPORAL) workflow signal --workflow-id $(ID) --name decide --input '{"approved":false,"by":"$(BY)"}'

## --- Looking at the platform ------------------------------------------------

agents: ## List agents and whether each is running or frozen
	@$(MANAGER) 'import json,urllib.request as u; a=json.load(u.urlopen("http://localhost:8080/v1/agents")); \
	  print("%-44s %-10s %-9s %5s %7s  %s" % ("AGENT","TEAM","STATE","WAKES","FREEZES","VERSION")); \
	  [print("%-44s %-10s %-9s %5d %7d  %s" % (x["agent_id"],x["team"],x["state"],x["wakes"],x["freezes"],x["version"])) for x in a]'

hosts: ## List sandbox hosts and their load
	@$(ATE) get workers $(QUIET)
	@$(ATE) top workers $(QUIET)

agent-logs: ## Follow one agent's output (only while it is running):  make agent-logs AGENT=<id> TEAM=refunds
	$(ATE) logs actor $(AGENT) -a $(or $(TEAM),refunds) -f $(QUIET)

ui: ## Port-forward every UI to localhost (Ctrl-C to stop)
	@echo "For the solution team"
	@echo "  Their workflows   http://localhost:8234   the team's own Temporal: refund requests, step by step"
	@echo "For the platform"
	@echo "  Lifecycle manager http://localhost:8080/docs   the API any workflow engine calls"
	@echo "  Agent lifecycles  http://localhost:8233   the platform's private Temporal: wakes and freezes"
	@echo "  Headlamp          http://localhost:4466   cluster, pods, logs (token: make headlamp-token)"
	@echo "  Jaeger            http://localhost:16686  inside one wake or freeze"
	@echo "  Prometheus        http://localhost:9090   runtime metrics"
	@echo "  Router            http://localhost:4040/statusz  requests reaching agents"
	@trap 'kill 0' INT TERM; \
	kubectl -n team-refunds port-forward svc/temporal      8234:8233  >/dev/null & \
	kubectl -n platform     port-forward svc/agent-lifecycle-manager 8080:80    >/dev/null & \
	kubectl -n platform     port-forward svc/temporal      8233:8233  >/dev/null & \
	kubectl -n kube-system  port-forward svc/headlamp      4466:80    >/dev/null & \
	kubectl -n otel-system  port-forward svc/jaeger        16686:16686 >/dev/null & \
	kubectl -n otel-system  port-forward svc/prometheus    9090:9090  >/dev/null & \
	kubectl -n ate-system   port-forward deploy/atenet-router 4040:4040 >/dev/null & \
	wait

headlamp-token: ## Print a login token for Headlamp
	@kubectl -n kube-system create token headlamp-admin --duration=24h
