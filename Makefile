SHELL := /bin/bash
export PATH := $(PATH):$(shell go env GOPATH)/bin

SUBSTRATE := .deps/substrate
ATESPACE  := platform
TEMPORAL  := kubectl -n platform exec deploy/temporal -- temporal
ATE       := kubectl ate
# kubectl-ate warns on every call that it uses the shared install identity.
QUIET     := 2> >(grep -v 'no --token-file given' >&2)

NAME ?= demo-1
MSG  ?= hello
WORK ?= 5
IDLE ?= 30

SUBSTRATE_VERSION := v1.0.1

.PHONY: help deps cluster substrate deploy up down session turn status end history actors workers agent-logs ui headlamp-token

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
	  --ingress-allowed-spiffe-ids=spiffe://cluster.local/ns/ate-system/sa/atenet-client,spiffe://cluster.local/ns/platform/sa/temporal-worker
	cd $(SUBSTRATE) && go install ./cmd/kubectl-ate

deploy: ## Build and deploy Temporal, the worker, the WorkerPool and the agent template
	./scripts/deploy.sh
	kubectl apply -f deploy/headlamp.yaml

up: deps cluster substrate deploy ## Everything, from nothing

down: ## Delete the kind cluster and registry
	cd $(SUBSTRATE) && hack/delete-kind-cluster.sh

## --- Sessions (one workflow = one agent actor) ----------------------------

session: ## Start a session:            make session NAME=demo-1 [IDLE=30]
	$(TEMPORAL) workflow start --type AgentSession --task-queue agent-sessions --workflow-id $(NAME) \
	  --input '{"atespace":"$(ATESPACE)","template":"$(shell cat .deps/current-template)","idle_suspend_seconds":$(IDLE)}'

turn: ## Send the agent a turn:      make turn NAME=demo-1 MSG="hi" [WORK=5]
	$(TEMPORAL) workflow signal --workflow-id $(NAME) --name turn --input '{"input":"$(MSG)","work_seconds":$(WORK)}'

status: ## Show a session's state:      make status NAME=demo-1
	@$(TEMPORAL) workflow query --workflow-id $(NAME) --type status | sed -n 's/.*QueryResult  //p' | python3 -m json.tool

end: ## End a session and delete its actor: make end NAME=demo-1
	$(TEMPORAL) workflow signal --workflow-id $(NAME) --name end

history: ## Show a session's event history: make history NAME=demo-1
	$(TEMPORAL) workflow show --workflow-id $(NAME)

## --- Looking at the runtime -----------------------------------------------

actors: ## List actors and their state
	@$(ATE) get actors -a $(ATESPACE) $(QUIET)

workers: ## List Substrate workers (sandbox hosts) and their load
	@$(ATE) get workers $(QUIET)
	@$(ATE) top workers $(QUIET)

agent-logs: ## Follow an agent's logs (only while it is running): make agent-logs NAME=demo-1
	$(ATE) logs actor $(NAME) -a $(ATESPACE) -f $(QUIET)

ui: ## Port-forward every UI to localhost (Ctrl-C to stop)
	@echo "Temporal    http://localhost:8233   workflows, history, Temporal workers"
	@echo "Headlamp    http://localhost:4466   cluster, pods, logs, WorkerPools (token: make headlamp-token)"
	@echo "Jaeger      http://localhost:16686  traces of resume/suspend"
	@echo "Prometheus  http://localhost:9090   Substrate metrics"
	@echo "Router      http://localhost:4040/statusz  recent requests to actors"
	@trap 'kill 0' INT TERM; \
	kubectl -n platform     port-forward svc/temporal   8233:8233  >/dev/null & \
	kubectl -n kube-system  port-forward svc/headlamp   4466:80    >/dev/null & \
	kubectl -n otel-system  port-forward svc/jaeger     16686:16686 >/dev/null & \
	kubectl -n otel-system  port-forward svc/prometheus 9090:9090  >/dev/null & \
	kubectl -n ate-system   port-forward deploy/atenet-router 4040:4040 >/dev/null & \
	wait

headlamp-token: ## Print a login token for Headlamp
	@kubectl -n kube-system create token headlamp-admin --duration=24h
