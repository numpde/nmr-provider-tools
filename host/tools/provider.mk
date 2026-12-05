# Included by the repository Makefile after declaring REPOSITORY_ROOT and its
# domain variables. Inputs remain literal data until the shared shell owner reads
# them; no profile roster, engine, route or wheel pool is selected by default.
ifndef REPOSITORY_ROOT
$(error Set REPOSITORY_ROOT before including the shared provider fragment)
endif
override SHELL := /bin/bash
override .SHELLFLAGS := -eu -o pipefail -c
override provider_tools := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
override export REPRO_EXPLICIT_INPUTS := $(foreach name,PROFILE WHEELHOUSE DEPLOYMENT STAGE UPGRADE_PACKAGE,$(if $(filter command line,$(origin $(name))),$(name)))
override export REPRO_PROFILE := $(value PROFILE)
override export REPRO_WHEELHOUSE := $(value WHEELHOUSE)
override export REPRO_DEPLOYMENT := $(value DEPLOYMENT)
override export REPRO_STAGE := $(value STAGE)
override export REPRO_UPGRADE_PACKAGE := $(value UPGRADE_PACKAGE)
override export DOCKER_CONTEXT_INPUT := $(value DOCKER_CONTEXT)
override export DOCKER_CONTEXT_INPUT_ORIGIN := $(origin DOCKER_CONTEXT)
override export NETWORK_INTERFACE_INPUT := $(if $(filter command line,$(origin NETWORK_INTERFACE)),$(value NETWORK_INTERFACE))
override export NETWORK_INTERFACE_INPUT_ORIGIN := $(origin NETWORK_INTERFACE)
unexport PROFILE WHEELHOUSE DEPLOYMENT STAGE UPGRADE_PACKAGE DOCKER_CONTEXT NETWORK_INTERFACE NMR_SELECTED_DOCKER_ENDPOINT

override provider_inputs := source "$(provider_tools)/operator.sh" "$(REPOSITORY_ROOT)"; source "$(provider_tools)/docker_context.sh"; select_docker_context

.PHONY: packages/tool packages/prepare packages/lock packages/stage packages/apply packages/acquire packages/check build
packages/tool: ## Acquire the declared Wheelhouse release; select PROFILE, WHEELHOUSE, DOCKER_CONTEXT and NETWORK_INTERFACE.
packages/prepare: ## Acquire exact declared source wheels before resolving an environment.
packages/lock: ## Resolve and apply one complete environment; optionally select UPGRADE_PACKAGE.
packages/stage: ## Resolve and retain a complete environment for review without replacing its lock.
packages/apply: ## Apply the exact reviewed STAGE run if its captured inputs still match.
packages/acquire: ## Acquire the complete locked wheel selection into WHEELHOUSE.
packages/check: ## Verify the complete locked wheel selection offline.
build: ## Build the declared target offline from committed source and its complete environment.
packages/tool packages/prepare packages/lock packages/stage packages/apply packages/acquire packages/check build:
	@$(provider_inputs); \
	profiles=$$(env -u COMPOSE_FILE -u COMPOSE_PROFILES -u COMPOSE_ENV_FILES docker --host "$$NMR_SELECTED_DOCKER_ENDPOINT" compose \
		--project-directory "$(REPOSITORY_ROOT)" --env-file /dev/null -f "$(REPOSITORY_ROOT)/compose/images.yaml" \
		config --no-path-resolution --format json | python3 -I -S -B "$(provider_tools)/image_build.py" profiles); \
	profile=$$(choose PROFILE "$$profiles"); wheel_pool=$$(choose WHEELHOUSE); \
	package_action='$(@F)'; route=none; package_options=(); \
	if [[ " $$REPRO_EXPLICIT_INPUTS " == *' STAGE '* && $$package_action != apply ]]; then printf '%s\n' 'STAGE belongs only to packages/apply.' >&2; exit 2; fi; \
	if [[ " $$REPRO_EXPLICIT_INPUTS " == *' UPGRADE_PACKAGE '* && $$package_action != lock && $$package_action != stage ]]; then printf '%s\n' 'UPGRADE_PACKAGE belongs only to packages/lock or packages/stage.' >&2; exit 2; fi; \
	case $$package_action in tool|prepare|lock|stage|acquire) route=$$(choose_network_interface "$$NETWORK_INTERFACE_INPUT" "$$NETWORK_INTERFACE_INPUT_ORIGIN");; esac; \
	if [[ $$package_action == apply ]]; then package_options+=(--stage "$$(choose STAGE)"); fi; \
	if [[ " $$REPRO_EXPLICIT_INPUTS " == *' UPGRADE_PACKAGE '* ]]; then package_options+=(--upgrade-package "$$(choose UPGRADE_PACKAGE)"); fi; \
	if [[ $$package_action == build ]]; then \
		exec bash "$(provider_tools)/image_build.sh" "$(REPOSITORY_ROOT)" "$$NMR_SELECTED_DOCKER_ENDPOINT" "$$profile" "$$wheel_pool"; \
	fi; \
	exec bash "$(provider_tools)/package.sh" "$(REPOSITORY_ROOT)" "$$NMR_SELECTED_DOCKER_ENDPOINT" "$$package_action" "$$wheel_pool" "$$route" --profile "$$profile" "$${package_options[@]}"

.PHONY: up down tmp/clean tmp/timer/install
up: ## Admit the selected deployment before cooperative retirement and startup.
down: ## Cooperatively retire the selected deployment and preserve its volumes.
up down:
	@$(provider_inputs); deployment=$$(choose DEPLOYMENT); \
	exec bash "$(REPOSITORY_ROOT)/make/deploy.sh" '$@' "$$NMR_SELECTED_DOCKER_ENDPOINT" "$$deployment"

tmp/clean: ## Remove expired completed runs, preserving unfinished runs and borrowed inputs.
	@python3 -I -S -B "$(provider_tools)/work.py" --root "$(REPOSITORY_ROOT)" clean

tmp/timer/install: ## Install the existing daily cleanup owner for this checkout.
	@python3 -I -S -B "$(provider_tools)/work.py" --root "$(REPOSITORY_ROOT)" timer-install
