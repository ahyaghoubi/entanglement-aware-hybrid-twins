# Artefact targets.
#
# Everything under "offline" runs on a bare machine with no cluster, no Docker
# and no load generators, so the offline-verifiable parts stay verifiable
# anywhere. Targets under "cluster" need k3d, kubectl and the pinned component
# versions in src/manifests/platform/versions.env; docs/reproduction.md gives
# the full procedure.

PYTHON ?= python3
PYTHONPATH_ALL := src:experiments
PYTEST := PYTHONPATH=$(PYTHONPATH_ALL) $(PYTHON) -m pytest

# Inputs to `make analyse`; see README.md, "Run records".
RUNS ?= experiments/runs
OUT ?= experiments/results
PLAN ?= experiments/matrix/pre-registration.json

.DEFAULT_GOAL := help
.PHONY: help deps test test-src test-experiments validate odte-validate \
        forecast-backtest dryrun preflight analyse robustness repetitions clean \
        cluster-up cluster-down

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'

## ---------------------------------------------------------------- offline ---

deps: ## Install the package and its test-only extras (use a virtual environment)
	$(PYTHON) -m pip install -e '.[dev]'

test: ## Run the whole offline test suite (src + experiments)
	$(PYTEST)

test-src: ## Run the platform component tests only
	$(PYTEST) src/tests

test-experiments: ## Run the harness and analysis tests only
	$(PYTEST) experiments/tests

validate: ## Check that manifests, configs and docs agree with each other
	$(PYTEST) src/tests/test_manifests.py

odte-validate: ## Check the ODTE Collector against a synthetic trace with known T, R and A
	PYTHONPATH=src $(PYTHON) -m odte_collector.validation --tolerance 0.01

forecast-backtest: ## Walk-forward backtest of the forecaster models on a synthetic series
	PYTHONPATH=src $(PYTHON) -m forecaster.backtest --synthetic --train-fraction 0.7

dryrun: ## Expand and execute the run matrix in dry-run mode (synthetic records)
	PYTHONPATH=$(PYTHONPATH_ALL) $(PYTHON) -m harness run \
		--matrix experiments/matrix/run-matrix.json --seed 42 --dry-run

preflight: ## Run the machine-state preflight checks and print the JSON report
	PYTHONPATH=$(PYTHONPATH_ALL) $(PYTHON) -m harness preflight

analyse: ## Build comparison tables and verdicts; RUNS=dir OUT=dir PLAN=plan.json
	PYTHONPATH=experiments $(PYTHON) -m analysis \
		--runs $(RUNS) --out $(OUT) --pre-registration $(PLAN)

robustness: ## Campaign 4 verdicts under a block bootstrap and Bonferroni, plus per-arm spread (exploratory); RUNS=dir
	PYTHONPATH=experiments $(PYTHON) -m analysis.robustness \
		--runs $(RUNS) --plan experiments/matrix/pre-registration-v5.json \
		--out $(OUT)/robustness.md

repetitions: ## Which cells need more runs under the adaptive rule (ADR-0027); RUNS=dir
	PYTHONPATH=experiments $(PYTHON) -m analysis.repetitions --runs $(RUNS)

clean: ## Remove caches (never touches experiments/runs or experiments/results)
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
	rm -rf .pytest_cache .ruff_cache .mypy_cache

## ---------------------------------------------------------------- cluster ---

cluster-up: ## Create the k3d cluster with cloud and edge node groups
	k3d cluster create --config src/manifests/platform/k3d-cluster.yaml

cluster-down: ## Delete the k3d cluster
	k3d cluster delete ktwin-thesis
