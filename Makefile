SHELL := /bin/bash
.DEFAULT_GOAL := help

-include .env
export

GIT_COMMIT ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo dev)
export GIT_COMMIT
COMPOSE := docker compose
RUN := $(COMPOSE) exec -T app
# host-side tools (eval, load, judge, report) run in the locked uv environment
PY := uv run --frozen python
CONFIG ?= baseline
CONCURRENCY ?= 4
REPEATS ?= 2
APP_URL ?= http://127.0.0.1:$(or $(APP_PORT),8000)
EXTERNAL_URL ?= http://127.0.0.1:$(or $(EXTERNAL_PORT),8001)

.PHONY: help env build up health seed test eval load down clean logs switch rollback \
        release-check release-check-llm judge report reindex-memory demo-update demo trace-examples review cli validate-data traces

help:  ## Show commands
	@grep -hE '^[a-zA-Z_-]+:.*?## ' Makefile | awk 'BEGIN{FS=":.*?## "}{printf "  %-18s %s\n",$$1,$$2}'

env:  ## Create/complete .env (generates tokens, keeps existing values)
	@python3 scripts/init_env.py

build:  ## Build the image (app + domain service + tests)
	$(COMPOSE) build external

up: env build  ## Build and start everything; existing data is kept
	$(COMPOSE) up -d --wait
	@$(MAKE) --no-print-directory health

health:  ## Check app + required dependencies; LLM availability shown separately
	@python3 scripts/health.py $(APP_URL)

seed:  ## Load supplied data (idempotent; never removes created tickets)
	$(RUN) python -m scripts.seed

test: build  ## Functional + failure tests (mock LLM, isolated DB/collections, no paid calls)
	$(COMPOSE) --profile test run --rm tests

eval:  ## Evaluate CONFIG with the real LLM on dev/eval/own cases (REPEATS attempts)
	@$(MAKE) --no-print-directory switch CONFIG=$(CONFIG)
	$(PY) -m eval.run --config $(CONFIG) --repeats $(REPEATS) --app $(APP_URL) --external $(EXTERNAL_URL) $(EVAL_ARGS)

load:  ## Load test CONFIG at CONCURRENCY (30 requests after warm-up)
	@$(MAKE) --no-print-directory switch CONFIG=$(CONFIG)
	$(PY) -m eval.load --config $(CONFIG) --concurrency $(CONCURRENCY) --app $(APP_URL) $(LOAD_ARGS)

switch:  ## Switch the running app to CONFIG with a controlled restart (data kept)
	@python3 scripts/switch_config.py $(CONFIG)
	AGENT_CONFIG=$(CONFIG) $(COMPOSE) up -d --no-deps --wait --force-recreate app
	@python3 scripts/health.py $(APP_URL) --expect-config $(CONFIG)

rollback:  ## Switch back to the previously active config
	@$(MAKE) --no-print-directory switch CONFIG=$$(python3 scripts/switch_config.py --previous)

release-check:  ## Pre-release gate without paid calls: tests + compact scenario suite on the simulator
	@$(MAKE) --no-print-directory test
	@$(MAKE) --no-print-directory switch CONFIG=mock
	$(PY) -m eval.run --config mock --suite release --repeats 1 --app $(APP_URL) --external $(EXTERNAL_URL) --gate

release-check-llm:  ## Manual/protected gate with the real model: compares CONFIG to baseline results
	$(PY) -m eval.gate --candidate $(CONFIG)

judge:  ## LLM-judge semantic facts of an eval run: make judge RUN=results/eval/<run>
	$(PY) -m eval.judge $(RUN)

report:  ## Recompute summaries of all saved eval runs (results/summary.md, <run>/summary.md)
	$(PY) -m eval.report

reindex-memory:  ## Rebuild the memory vector index from Postgres (deleted facts are not restored)
	curl -fsS -X POST -H "X-Admin-Token: $(ADMIN_TOKEN)" $(APP_URL)/v1/admin/memory/rebuild; echo

demo-update:  ## Document-update experiment on a copy of the corpus (separate collection)
	@mkdir -p reports/demo
	$(RUN) python -m scripts.demo_update 2>&1 | grep -v "Loading weights" | tee reports/demo/document_update.txt

demo:  ## Live demo of the minimal demo list incl. switch + rollback (real model) -> reports/demo/
	$(PY) scripts/demo.py --app $(APP_URL) --external $(EXTERNAL_URL) --switch

trace-examples:  ## Produce + export the 5 example traces analysed in the report -> reports/traces/
	$(PY) scripts/trace_examples.py --app $(APP_URL)

review:  ## Manual-review sheet for judge verdicts: make review RUNS="results/eval/A results/eval/B"
	$(PY) -m eval.review $(RUNS) --n 30

traces:  ## Export traces: TRACE_IDS="rid1 rid2" (to reports/traces) or RUN=results/eval/<run> (all requests)
	$(PY) scripts/export_traces.py --app $(APP_URL) $(if $(RUN),--run $(RUN),$(TRACE_IDS))

cli:  ## Minimal chat client: make cli USER_ID=alice
	$(PY) scripts/cli.py --user $(or $(USER_ID),alice) --app $(APP_URL)

validate-data:  ## Check the supplied fixtures
	python3 tools/validate_data.py

logs:
	$(COMPOSE) logs -f --tail=100 app external

down:  ## Stop services, keep data
	$(COMPOSE) down

clean:  ## Remove containers, volumes and images of THIS project only (all its data is lost)
	$(COMPOSE) --profile test down --volumes --remove-orphans
	-docker image rm nimbusdesk-hw3:local 2>/dev/null
	rm -rf var/external_state
