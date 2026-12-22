# E2E tests for the SAE Helm chart. Run `make help` (or just `make`) for an overview.

SHELL := bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

# ---- Variables (override on the command line, e.g. `make test SCENARIO=baseline KEEP=1`)
CLUSTER       ?= sae-e2e## k3d cluster name
SCENARIO      ?=## Scenario to run / inspect (e.g. baseline); empty = all scenarios
KEEP          ?= 0## 1 = keep cluster and the last scenario's deployment after `make test`
IMPORT_IMAGES ?= 1## 1 = pull images with your docker (and its login) and import them into k3d; 0 = k3s pulls them itself
VERBOSE       ?= 0## 1 = also log commands, tool output (k3d, helm, docker) and every pod state change
ARGS          ?=## Extra pytest arguments, e.g. ARGS="-x -k content"
PORT          ?= 6379## Local port for `make port-forward`

# Pinned tools in .bin win over the ones on PATH; never touch a virtualenv active in the calling shell
export PATH := $(CURDIR)/.bin:$(PATH)
unexport VIRTUAL_ENV

KUBECONFIG_FILE := $(CURDIR)/.kube/$(CLUSTER).yaml
KUBE_ENV        := KUBECONFIG=$(KUBECONFIG_FILE) KUBECACHEDIR=$(CURDIR)/.cache/kube
CLI             := poetry run python -m harness.cli --cluster $(CLUSTER) $(if $(filter 1 true yes,$(VERBOSE)),--verbose)
VENV_STAMP      := .venv/.installed

TEST_PATH = $(if $(SCENARIO),e2e/test_$(subst -,_,$(SCENARIO)).py,e2e)
PYTEST_FLAGS = --cluster-name $(CLUSTER) \
	$(if $(filter 1 true yes,$(KEEP)),--keep-cluster) \
	$(if $(filter 1 true yes,$(IMPORT_IMAGES)),--import-images) \
	$(if $(filter 1 true yes,$(VERBOSE)),--verbose-log)

.PHONY: help tools deps test dev cluster-up cluster-down cluster-status shell port-forward clean clean-all

help: ## Show this help
	@echo "Usage: make <target> [VARIABLE=value ...]"
	@echo
	@echo "Targets:"
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/^([a-z-]+):.*## (.*)$$/  \1|\2/' | column -t -s '|'
	@echo
	@echo "Variables:"
	@grep -E '^[A-Z_]+ +\?=.*## ' $(MAKEFILE_LIST) | sed -E 's/^([A-Z_]+) +\?= *([^#]*)## (.*)$$/  \1|\3 (default: \2)/; s/\(default: \)/(default: empty)/' | column -t -s '|'

tools: ## Make k3d, helm and kubectl available (pinned versions into .bin if missing)
	@bin/install-tools.sh

deps: $(VENV_STAMP) ## Install the Python dependencies (poetry, in tests/.venv)

$(VENV_STAMP): pyproject.toml poetry.lock
	poetry install --no-interaction --quiet
	@touch $@

test: tools deps ## Run the scenarios (SCENARIO=<name> for one); deletes the cluster unless KEEP=1
	@[[ -e "$(TEST_PATH)" ]] || { echo "unknown scenario '$(SCENARIO)': $(TEST_PATH) does not exist" >&2; exit 1; }
	poetry run pytest $(TEST_PATH) $(PYTEST_FLAGS) $(ARGS)

dev: KEEP := 1
dev: test ## Like test, but keeps cluster and the last scenario's deployment (reruns reuse the cluster)

cluster-up: tools deps ## Create (or start) the cluster without running tests
	@$(CLI) up >/dev/null
	@echo "cluster $(CLUSTER) is up; use 'make shell' to work with it"

cluster-down: tools deps ## Delete the cluster
	@$(CLI) down

cluster-status: tools deps ## Show whether the cluster runs and the pods of all scenarios
	@$(CLI) status

shell: tools deps ## Start a shell with KUBECONFIG etc. set for the cluster (exit to leave)
	@$(CLI) kubeconfig >/dev/null
	@echo "e2e shell for cluster '$(CLUSTER)' (kubeconfig: $(KUBECONFIG_FILE)); 'exit' to leave"
	@$(KUBE_ENV) kubectl get namespaces -o name | sed -n 's|^namespace/\(e2e-.*\)|  scenario namespace: \1|p'
	@bin/e2e-shell.sh $(CLUSTER) $(KUBECONFIG_FILE) $(CURDIR)/.cache/kube

port-forward: tools deps ## Forward the valkey of SCENARIO to localhost:PORT (e.g. for sae-introspection)
	@[[ -n "$(SCENARIO)" ]] || { echo "set SCENARIO, e.g. make port-forward SCENARIO=baseline" >&2; exit 1; }
	@$(CLI) kubeconfig >/dev/null
	$(KUBE_ENV) kubectl port-forward -n e2e-$(SCENARIO) svc/sae-$(SCENARIO)-valkey $(PORT):6379

clean: ## Delete the cluster and remove venv, caches, kubeconfigs and test artifacts
	@if [[ -e $(VENV_STAMP) ]]; then $(CLI) down; fi
	rm -rf .venv .cache .kube e2e-artifacts .pytest_cache

clean-all: clean ## Like clean, and also remove the downloaded tools in .bin
	rm -rf .bin
