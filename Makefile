override SHELL := bash
override .SHELLFLAGS := -eu -o pipefail -c
override .DEFAULT_GOAL := help

# Make documents the CLI and forwards explicit arguments; invoked scripts
# own input validation, avoiding two independent sets of admission rules.
# Non-isolated host Python helpers must never write bytecode into source trees.
# Isolated Python (-I) still requires an explicit -B in its own launch argv.
override export PYTHONDONTWRITEBYTECODE := 1

unexport DOCKER_CONTEXT
unexport DOCKER_CONTEXT_INPUT
unexport DOCKER_CONTEXT_INPUT_ORIGIN
unexport NMR_SELECTED_DOCKER_ENDPOINT
override export DOCKER_CONTEXT_INPUT_ORIGIN := $(origin DOCKER_CONTEXT)
ifeq ($(origin DOCKER_CONTEXT),command line)
override DOCKER_CONTEXT_INPUT := $(value DOCKER_CONTEXT)
export DOCKER_CONTEXT_INPUT
endif

ifneq ($(filter tests/acquisition/network tests/acquisition/shared-network,$(MAKECMDGOALS)),)
ifneq ($(origin DOCKER_CONTEXT),command line)
$(error Acquisition network tests require DOCKER_CONTEXT=<local-name> on the command line)
endif
endif

# Query and dry-run modes, including shell completion's -qp, must not select
# resources. Make normalizes short options into the first MAKEFLAGS word;
# long options such as --no-print-directory do not imply a query.
ifeq ($(origin MAKEFLAGS),command line)
$(error MAKEFLAGS is reserved; pass Make options as flags rather than MAKEFLAGS=...)
endif
override MAKE_PRIMARY_FLAGS := $(firstword $(MAKEFLAGS))
override MAKE_INTROSPECTION_ONLY := no
ifeq ($(filter -%,$(MAKE_PRIMARY_FLAGS)),)
ifneq ($(findstring n,$(MAKE_PRIMARY_FLAGS))$(findstring q,$(MAKE_PRIMARY_FLAGS)),)
override MAKE_INTROSPECTION_ONLY := yes
endif
endif

# Select once for every Docker goal in this invocation. Help and publish/release
# use no Docker; child processes inherit the captured endpoint.
ifneq ($(strip $(filter-out help publish/release checks/python-cache/clean provider-tools/verify-checked-in-source-hashes provider-tools/update-checked-in-source-from-pinned-release provider-tools/import-checked-in-source,$(MAKECMDGOALS))),)
ifneq ($(MAKE_INTROSPECTION_ONLY),yes)
ifeq ($(origin DOCKER_CONTEXT),command line)
docker_context_quote = '$(subst ','"'"',$(1))'
override export NMR_SELECTED_DOCKER_ENDPOINT := $(shell env -u NMR_SELECTED_DOCKER_ENDPOINT -u DOCKER_CONTEXT_INPUT -u DOCKER_CONTEXT_INPUT_ORIGIN DOCKER_CONTEXT_INPUT_ORIGIN='command line' DOCKER_CONTEXT_INPUT=$(call docker_context_quote,$(value DOCKER_CONTEXT)) bash host/tools/docker_context.sh --endpoint)
else
override export NMR_SELECTED_DOCKER_ENDPOINT := $(shell env -u NMR_SELECTED_DOCKER_ENDPOINT -u DOCKER_CONTEXT_INPUT -u DOCKER_CONTEXT_INPUT_ORIGIN bash host/tools/docker_context.sh --endpoint)
endif
ifeq ($(strip $(NMR_SELECTED_DOCKER_ENDPOINT)),)
$(error Select a local Docker context for this operation)
endif
endif
endif

unexport ENGINE_CONFIG ENGINE_CONFIG_INPUT ENGINE_CONFIG_INPUT_ORIGIN
override export ENGINE_CONFIG_INPUT_ORIGIN := $(origin ENGINE_CONFIG)
ifeq ($(origin ENGINE_CONFIG),command line)
override ENGINE_CONFIG_INPUT := $(value ENGINE_CONFIG)
export ENGINE_CONFIG_INPUT
endif

unexport NETWORK_INTERFACE
unexport NETWORK_INTERFACE_INPUT
unexport NETWORK_INTERFACE_INPUT_ORIGIN
override export NETWORK_INTERFACE_INPUT_ORIGIN := $(origin NETWORK_INTERFACE)
ifeq ($(origin NETWORK_INTERFACE),command line)
override NETWORK_INTERFACE_INPUT := $(value NETWORK_INTERFACE)
export NETWORK_INTERFACE_INPUT
endif
unexport WHEELHOUSE
unexport WHEELHOUSE_INPUT
unexport WHEELHOUSE_INPUT_ORIGIN
override export WHEELHOUSE_INPUT_ORIGIN := $(origin WHEELHOUSE)
ifeq ($(origin WHEELHOUSE),command line)
override WHEELHOUSE_INPUT := $(value WHEELHOUSE)
export WHEELHOUSE_INPUT
endif

unexport INPUT_RELEASE_ARCHIVE SOURCE_ARCHIVE_INPUT SOURCE_ARCHIVE_INPUT_ORIGIN
override export SOURCE_ARCHIVE_INPUT_ORIGIN := $(origin INPUT_RELEASE_ARCHIVE)
ifeq ($(origin INPUT_RELEASE_ARCHIVE),command line)
override SOURCE_ARCHIVE_INPUT := $(value INPUT_RELEASE_ARCHIVE)
export SOURCE_ARCHIVE_INPUT
endif

unexport PRIVACY_TESTS PRIVACY_TESTS_INPUT PRIVACY_TESTS_INPUT_ORIGIN
override export PRIVACY_TESTS_INPUT_ORIGIN := $(origin PRIVACY_TESTS)
ifeq ($(origin PRIVACY_TESTS),command line)
override PRIVACY_TESTS_INPUT := $(value PRIVACY_TESTS)
export PRIVACY_TESTS_INPUT
endif

unexport TEST_WORKERS PROVIDER_CORE_TEST_WORKERS
override export TEST_WORKERS_INPUT := 1
ifeq ($(origin TEST_WORKERS),command line)
override TEST_WORKERS_INPUT := $(value TEST_WORKERS)
ifneq ($(words $(MAKECMDGOALS)),1)
$(error TEST_WORKERS requires exactly one SDK unit, package-test, release-preparation or aggregate tests target)
endif
ifeq ($(filter $(MAKECMDGOALS),tests/unit/provider-core tests/package publish/prepare tests),)
$(error TEST_WORKERS applies only to tests/unit/provider-core, tests/package, publish/prepare or tests)
endif
endif

unexport TEST_PATTERN
unexport TEST_PATTERN_INPUT
unexport TEST_PATTERN_INPUT_ORIGIN
override export TEST_PATTERN_INPUT_ORIGIN := $(origin TEST_PATTERN)
ifeq ($(origin TEST_PATTERN),command line)
override TEST_PATTERN_INPUT := $(value TEST_PATTERN)
export TEST_PATTERN_INPUT
ifneq ($(words $(MAKECMDGOALS)),1)
$(error TEST_PATTERN requires exactly one repository, repository-quality or unit, native, contract or integration provider-core target)
endif
ifeq ($(filter $(MAKECMDGOALS),tests/repository tests/repository/quality tests/repository/quality/report tests/repository/diagnostics tests/unit/diagnostics tests/unit/provider-core tests/native/provider-core tests/contract/provider-core tests/integration/provider-core),)
$(error TEST_PATTERN requires exactly one repository, repository-quality or unit, native, contract or integration provider-core target)
endif
endif

unexport CHECK_SOURCE_ROOT CHECK_SOURCE_FILES CHECK_SOURCE_ROOT_INPUT CHECK_SOURCE_FILES_INPUT
unexport CHECK_SOURCE_ROOT_INPUT_ORIGIN CHECK_SOURCE_FILES_INPUT_ORIGIN
override export CHECK_SOURCE_ROOT_INPUT_ORIGIN := $(origin CHECK_SOURCE_ROOT)
override export CHECK_SOURCE_FILES_INPUT_ORIGIN := $(origin CHECK_SOURCE_FILES)
ifeq ($(origin CHECK_SOURCE_ROOT),command line)
override CHECK_SOURCE_ROOT_INPUT := $(value CHECK_SOURCE_ROOT)
export CHECK_SOURCE_ROOT_INPUT
endif
ifeq ($(origin CHECK_SOURCE_FILES),command line)
override CHECK_SOURCE_FILES_INPUT := $(value CHECK_SOURCE_FILES)
export CHECK_SOURCE_FILES_INPUT
endif
ifneq ($(filter command line,$(origin CHECK_SOURCE_ROOT) $(origin CHECK_SOURCE_FILES)),)
ifneq ($(words $(MAKECMDGOALS)),1)
$(error CHECK_SOURCE_ROOT and CHECK_SOURCE_FILES require one quality target)
endif
ifeq ($(filter $(MAKECMDGOALS),tests/repository/quality tests/repository/quality/report tests/repository/diagnostics),)
$(error CHECK_SOURCE_ROOT and CHECK_SOURCE_FILES require one quality target)
endif
endif

unexport FUZZ_PROFILE
unexport FUZZ_PROFILE_INPUT
unexport FUZZ_PROFILE_INPUT_ORIGIN
override export FUZZ_PROFILE_INPUT_ORIGIN := $(origin FUZZ_PROFILE)
ifeq ($(origin FUZZ_PROFILE),command line)
override FUZZ_PROFILE_INPUT := $(value FUZZ_PROFILE)
export FUZZ_PROFILE_INPUT
endif

unexport OUTPUT
unexport OUTPUT_INPUT
unexport OUTPUT_INPUT_ORIGIN
override export OUTPUT_INPUT_ORIGIN := $(origin OUTPUT)
ifeq ($(origin OUTPUT),command line)
override OUTPUT_INPUT := $(value OUTPUT)
export OUTPUT_INPUT
endif

unexport LOCK
unexport LOCK_INPUT
unexport LOCK_INPUT_ORIGIN
override export LOCK_INPUT_ORIGIN := $(origin LOCK)
ifeq ($(origin LOCK),command line)
override LOCK_INPUT := $(value LOCK)
export LOCK_INPUT
endif

unexport INDEX_URL SOURCE_URLS REQUIRE_SOURCE
override export LOCATE_INDEX_INPUT := $(if $(filter command line,$(origin INDEX_URL)),$(value INDEX_URL))
override export LOCATE_SOURCES_INPUT := $(if $(filter command line,$(origin SOURCE_URLS)),$(value SOURCE_URLS))
override export LOCATE_REQUIRED_INPUT := $(if $(filter command line,$(origin REQUIRE_SOURCE)),$(value REQUIRE_SOURCE))
unexport SOURCE_LOCK
override export SOURCE_LOCK_INPUT := $(if $(filter command line,$(origin SOURCE_LOCK)),$(value SOURCE_LOCK))

unexport ARTIFACTS
unexport ARTIFACTS_INPUT
unexport ARTIFACTS_INPUT_ORIGIN
override export ARTIFACTS_INPUT_ORIGIN := $(origin ARTIFACTS)
ifeq ($(origin ARTIFACTS),command line)
override ARTIFACTS_INPUT := $(value ARTIFACTS)
export ARTIFACTS_INPUT
endif

unexport DEPLOYMENT
unexport DEPLOYMENT_INPUT
unexport DEPLOYMENT_INPUT_ORIGIN
override export DEPLOYMENT_INPUT_ORIGIN := $(origin DEPLOYMENT)
ifeq ($(origin DEPLOYMENT),command line)
override DEPLOYMENT_INPUT := $(value DEPLOYMENT)
export DEPLOYMENT_INPUT
endif

unexport SHARED_SETTINGS
unexport SHARED_SETTINGS_INPUT
unexport SHARED_SETTINGS_INPUT_ORIGIN
override export SHARED_SETTINGS_INPUT_ORIGIN := $(origin SHARED_SETTINGS)
ifeq ($(origin SHARED_SETTINGS),command line)
override SHARED_SETTINGS_INPUT := $(value SHARED_SETTINGS)
export SHARED_SETTINGS_INPUT
endif

unexport SHARED_RUNTIME_IMAGE
unexport SHARED_RUNTIME_IMAGE_INPUT
unexport SHARED_RUNTIME_IMAGE_INPUT_ORIGIN
override export SHARED_RUNTIME_IMAGE_INPUT_ORIGIN := $(origin SHARED_RUNTIME_IMAGE)
ifeq ($(origin SHARED_RUNTIME_IMAGE),command line)
override SHARED_RUNTIME_IMAGE_INPUT := $(value SHARED_RUNTIME_IMAGE)
export SHARED_RUNTIME_IMAGE_INPUT
endif

unexport API_ORIGIN
unexport API_ORIGIN_INPUT
unexport API_ORIGIN_INPUT_ORIGIN
override export API_ORIGIN_INPUT_ORIGIN := $(origin API_ORIGIN)
ifeq ($(origin API_ORIGIN),command line)
override API_ORIGIN_INPUT := $(value API_ORIGIN)
export API_ORIGIN_INPUT
endif

unexport PROVIDER_REF
unexport PROVIDER_REF_INPUT
unexport PROVIDER_REF_INPUT_ORIGIN
override export PROVIDER_REF_INPUT_ORIGIN := $(origin PROVIDER_REF)
ifeq ($(origin PROVIDER_REF),command line)
override PROVIDER_REF_INPUT := $(value PROVIDER_REF)
export PROVIDER_REF_INPUT
endif

unexport EXECUTION_ATTEMPT_REF
unexport EXECUTION_ATTEMPT_REF_INPUT
unexport EXECUTION_ATTEMPT_REF_INPUT_ORIGIN
override export EXECUTION_ATTEMPT_REF_INPUT_ORIGIN := $(origin EXECUTION_ATTEMPT_REF)
ifeq ($(origin EXECUTION_ATTEMPT_REF),command line)
override EXECUTION_ATTEMPT_REF_INPUT := $(value EXECUTION_ATTEMPT_REF)
export EXECUTION_ATTEMPT_REF_INPUT
endif

unexport BODY_SHA256
unexport BODY_SHA256_INPUT
unexport BODY_SHA256_INPUT_ORIGIN
override export BODY_SHA256_INPUT_ORIGIN := $(origin BODY_SHA256)
ifeq ($(origin BODY_SHA256),command line)
override BODY_SHA256_INPUT := $(value BODY_SHA256)
export BODY_SHA256_INPUT
endif

unexport PACKAGE_INPUT PACKAGE_INPUT_ORIGIN
override export PACKAGE_INPUT_ORIGIN := $(origin PACKAGE)
unexport PACKAGE
ifeq ($(PACKAGE_INPUT_ORIGIN),command line)
override PACKAGE_INPUT := $(value PACKAGE)
export PACKAGE_INPUT
endif

unexport TAG
unexport TAG_INPUT
unexport TAG_INPUT_ORIGIN
override export TAG_INPUT_ORIGIN := $(origin TAG)
ifeq ($(origin TAG),command line)
override TAG_INPUT := $(value TAG)
export TAG_INPUT
endif

unexport PROJECT
unexport PROJECT_INPUT
unexport PROJECT_INPUT_ORIGIN
override export PROJECT_INPUT_ORIGIN := $(origin PROJECT)
ifeq ($(origin PROJECT),command line)
override PROJECT_INPUT := $(value PROJECT)
export PROJECT_INPUT
endif

.PHONY: engine/cache/gc engine/cache/gc/install
.PHONY: packages/images/retire
.PHONY: tests/acquisition/identity tests/acquisition/network help tests tests/repository tests/repository/quality tests/repository/runtime tests/repository/command tests/repository/provisioning tests/repository/release tests/repository/network tests/repository/network/identity
.PHONY: checks/base-image/download checks/dependencies/download checks/dependencies/check checks/image/build checks/prepare
.PHONY: delivery/deployment/up delivery/deployment/update delivery/deployment/proxy/restart delivery/deployment/down delivery/deployment/status delivery/deployment/logs delivery/deployment/held delivery/deployment/discard delivery/deployment/retire-old
.PHONY: delivery/prepare publish/prepare publish/release tests/deployment tests/deployment/route tests/deployment/route/literal delivery/image/build tests/package
.PHONY: packages/provider-core/download packages/provider-core/check package/build tests/unit/provider-core tests/native/provider-core tests/contract/provider-core tests/integration/provider-core tests/integration/provider-core/delivery tests/fuzz/provider-core
.PHONY: tests/delivery/publisher
.PHONY: checks/python-cache/clean

help:
	@printf '%s\n' \
	  'NMR provider tools — make <target> [NAME=value ...] from the repository root' \
	  'Make scripts validate inputs; no release destination, Docker engine or deployment is guessed.' \
	  '' \
	  'Inputs (pass on the Make command line; DOCKER_CONTEXT and WHEELHOUSE can prompt at a terminal):' \
	  '  PACKAGE=provider-core|nmr-diagnostics   Release distribution; default provider-core.' \
	  '  TAG=vX.Y.Z                 SDK tag; diagnostics uses nmr-diagnostics-vX.Y.Z.' \
	  '  DOCKER_CONTEXT=<context>   Local Unix-socket Docker engine; no default.' \
	  '  WHEELHOUSE=<cache-dir>     Shared dependency cache, separate from release OUTPUT.' \
	  '  OUTPUT=<absolute-dir>      An existing, empty, canonical directory owned by you, mode 0700.' \
	  '  ARTIFACTS=<dir>            For publish/release: reviewed OUTPUT root (not OUTPUT/artifacts/).' \
	  '  NETWORK_INTERFACE=<system|name>   Route for acquisition; system means host default routing.' \
	  '  DEPLOYMENT=<name>          Configured local deployment; PROJECT=<name> is an installed Compose project.' \
	  '  SHARED_RUNTIME_IMAGE=sha256:<digest>   Explicit immutable previously built image.' \
	  '  FUZZ_PROFILE=<default|extended>   Select bounded or extended SDK fuzz campaign.' \
	  '  PRIVACY_TESTS=0|1         Run privacy tests by default (1); use 0 to skip them.' \
	  '  ENGINE_CONFIG=<file>       Absolute daemon configuration for cache maintenance.' \
	  '' \
	  'Example release preparation (replace v0.6.8 and cache path for another version):' \
	  '  mkdir -m 700 -- release-artifacts/v0.6.8' \
	  '  make publish/prepare TAG=v0.6.8 DOCKER_CONTEXT=<context> WHEELHOUSE=/real/cache OUTPUT="$$PWD/release-artifacts/v0.6.8"' \
	  '  Inspect and review OUTPUT/artifacts/, OUTPUT/release-build.log, OUTPUT/release-test.log, and OUTPUT/release-notes.md.' \
	  '  make publish/release TAG=v0.6.8 ARTIFACTS="$$PWD/release-artifacts/v0.6.8"' \
	  '  publish/prepare creates artifacts and tests them; publish/release checks exact bytes before publishing.' \
	  '  On failure, preparation prints causes and writes OUTPUT/release-failures.txt beside the full log.' \
	  '  Never reuse a nonempty OUTPUT directory; existing release evidence is preserved.' \
	  ''
	@printf '%s\n' \
	  '== Release and versioned package artifacts ==' \
	  'make package/build DOCKER_CONTEXT=<context> WHEELHOUSE=<cache-dir> OUTPUT=<empty-private-dir>  Build committed source into a fresh destination.' \
	  'make tests/package DOCKER_CONTEXT=<context> WHEELHOUSE=<cache-dir> ARTIFACTS=<artifact-dir>  Qualify the eight files under OUTPUT/artifacts.' \
	  'make publish/prepare TAG=<version> DOCKER_CONTEXT=<context> WHEELHOUSE=<cache-dir> OUTPUT=<empty-private-dir>  Build and qualify; never publish.' \
	  'make publish/release TAG=<version> ARTIFACTS=<prepared-output-root>  Publish the reviewed bundle; NOT its artifacts/ child.' \
	  ''
	@printf '%s\n' \
	  '== Provider-core package and installed tests ==' \
	  'make packages/provider-core/locks/refresh NETWORK_INTERFACE=<system|interface> Resolve runtime, build and test requirements from direct intent; review resulting locks.' \
	  'make packages/provider-core/download WHEELHOUSE=<cache-dir> NETWORK_INTERFACE=<system|interface> Acquire checker/bootstrap tools, then locked SDK wheels.' \
	  'make packages/provider-core/check WHEELHOUSE=<cache-dir> Verify locked wheels offline.' \
	  'make tests/unit/provider-core WHEELHOUSE=<cache-dir> [TEST_PATTERN=test_<name>.py] Run one unit file when selected; otherwise run all unit and native tests.' \
	  'make tests/native/provider-core WHEELHOUSE=<cache-dir> [TEST_PATTERN=test_<name>.py] Run installed SDK tests without optional API or test dependencies.' \
	  'make tests/fuzz/provider-core WHEELHOUSE=<cache-dir> [FUZZ_PROFILE=extended] Run shrinking lifecycle sequences.' \
	  'make tests/contract/provider-core WHEELHOUSE=<cache-dir> Qualify installed package contracts.' \
	  'make tests/integration/provider-core WHEELHOUSE=<cache-dir> Run contained package integrations.' \
	  'make tests/integration/provider-core/delivery WHEELHOUSE=<cache-dir> Qualify real delivery IPC and recovery.' \
	  ''
	@printf '%s\n' \
	  '== Cache acquisition and reproducible checker ==' \
	  'make tests/acquisition/network DOCKER_CONTEXT=<name> Qualify the isolated relay on the selected engine.' \
	  'make tests/acquisition/shared-network ARTIFACTS=<artifact-dir> DOCKER_CONTEXT=<name> Qualify the released shared owner.' \
	  'make provider-tools/verify-checked-in-source-hashes Verify checked-in acquisition source offline.' \
	  'make provider-tools/update-checked-in-source-from-pinned-release Download the reviewed acquisition archive.' \
	  'make provider-tools/import-checked-in-source INPUT_RELEASE_ARCHIVE=<path> Import it offline with acquisitions/builds quiescent.' \
	  'make tests/acquisition/identity WHEELHOUSE=<cache-dir> Test cold identity mapping and retirement receipts offline.' \
	  'make tests/acquisition/owner Test common session cancellation, streams and retirement offline.' \
	  'make tests/acquisition/compose Test Compose worker results, cancellation and retirement offline.' \
	  'make checks/base-image/download Preload pinned Python and uv images using Docker daemon routing.' \
	  'make checks/bootstrap/build Build the checker bootstrap offline from the preloaded pinned images.' \
	  'make checks/dependencies/download WHEELHOUSE=<cache-dir> NETWORK_INTERFACE=<system|interface> Acquire declared artifacts.' \
	  'make checks/dependencies/check WHEELHOUSE=<cache-dir> Verify cached artifacts offline.' \
	  'make checks/image/build WHEELHOUSE=<cache-dir> Build the checker offline.' \
	  'make checks/prepare WHEELHOUSE=<cache-dir> NETWORK_INTERFACE=<system|interface> Acquire artifacts and build.' \
	  ''
	@printf '%s\n' \
	  '== Shared delivery and deployed service ==' \
	  'make tests/delivery/publisher WHEELHOUSE=<cache-dir> Check the shared delivery publisher offline.' \
	  'make delivery/prepare WHEELHOUSE=<cache-dir> NETWORK_INTERFACE=system Acquire the pinned release and build shared delivery.' \
	  'make delivery/image/build WHEELHOUSE=<cache-dir> Build the pinned delivery image from a complete wheelhouse.' \
	  'make tests/deployment/route SHARED_RUNTIME_IMAGE=sha256:<digest> Qualify private API routes with disposable local services.' \
	  'make tests/deployment/route/literal SHARED_RUNTIME_IMAGE=sha256:<digest> Qualify mapped IP authority through private API routes.' \
	  'make tests/deployment SHARED_RUNTIME_IMAGE=sha256:<digest> Qualify installed deployment rendering and proxy boundaries.' \
	  'make delivery/deployment/up DEPLOYMENT=<name> Start or replace the outbox; retain its queue and the running proxy.' \
	  'make delivery/deployment/update DEPLOYMENT=<name> WHEELHOUSE=<cache-dir> Prepare and apply the outbox release; retain its queue and running proxy.' \
	  'make delivery/deployment/proxy/restart DEPLOYMENT=<name> Replace the proxy; active connections can be interrupted and its socket volume is retained.' \
	  'make delivery/deployment/down PROJECT=<compose-project> Stop shared delivery and preserve all volumes.' \
	  'make delivery/deployment/status PROJECT=<compose-project> Inspect installed service state.' \
	  'make delivery/deployment/logs PROJECT=<compose-project> Show bounded recent service logs.' \
	  'make delivery/deployment/held DEPLOYMENT=<name> API_ORIGIN=<url> PROVIDER_REF=<ref> List pending and held metadata while stopped.' \
	  'make delivery/deployment/discard DEPLOYMENT=<name> API_ORIGIN=<url> PROVIDER_REF=<ref> EXECUTION_ATTEMPT_REF=<ref> BODY_SHA256=<digest> Discard exactly one stopped held item.' \
	  'make delivery/deployment/retire-old PROJECT=<compose-project> SHARED_RUNTIME_IMAGE=sha256:<digest> Retire unused old per-provider socket volumes.' \
	  ''
	@printf '%s\n' \
	  '== Repository checks and host maintenance ==' \
	  'make help                        Show maintained commands.' \
	  'make tests                       Run all current validation lanes.' \
	  'make packages/images/retire DOCKER_CONTEXT=<context> Retire exact obsolete project images, preserving current selections and borrowers.' \
	  'make engine/cache/gc/install DOCKER_CONTEXT=<context> ENGINE_CONFIG=/absolute/daemon.json Install per-engine cache GC without restarting Docker.' \
	  'make engine/cache/gc DOCKER_CONTEXT=<context> ENGINE_CONFIG=/absolute/daemon.json Apply the native cache thresholds now.' \
	  'make tests/repository [TEST_PATTERN=test_<name>.py] Run repository conventions and detector fixtures offline.' \
	  'make tests/repository/quality [TEST_PATTERN=test_<name>.py] Run code and operator convention checks offline.' \
	  'make tests/repository/quality/report > report.html Run quality checks and emit a standalone HTML report.' \
	  '  For selected consumer Python files, add TEST_PATTERN=test_<name>.py CHECK_SOURCE_ROOT=/absolute/root CHECK_SOURCE_FILES="package/file.py tests/test_file.py" to either quality target.' \
  'make tests/repository/installer  Verify the pinned installer and checker bootstrap offline.' \
	  'make tests/repository/bytecode   Check maintained Python launches suppress source bytecode.' \
	  'make checks/python-cache/clean    Explicitly remove generated first-party .pyc/.pyo files and empty __pycache__ directories.' \
	  'make tests/repository/provisioning Run checker preparation and cleanup fixtures offline.' \
	  'make tests/repository/release    Run SDK release and acquisition bundle fixtures offline.' \
	  'make tests/repository/network    Run acquisition network-owner fixtures offline.' \
	  'make tests/repository/network/identity Run the focused acquisition identity fixture.' \
	  'make tests/repository/runtime    Inspect the checker container grants.' \
	  'make tests/repository/context DOCKER_CONTEXT=<context> WHEELHOUSE=<cache-dir> Qualify disposable client contexts and a real read-only cache worker.' \
	  'make tests/repository/provisioning/live DOCKER_CONTEXT=<context> NETWORK_INTERFACE=<system|interface> Qualify cold checker acquisition and offline cache admission.' \
	  'make tests/repository/command    Print the repository checker command without starting it.' \
	  ''

packages/provider-core/download: checks/prepare
	bash packages/provider-core/sdk_build/provider_core.sh download

tests/delivery/publisher:
	bash operations/delivery/check_publisher.sh

packages/provider-core/check:
	bash packages/provider-core/sdk_build/provider_core.sh check

tests/deployment/route:
	bash operations/delivery/test_routes.sh

tests/deployment/route/literal:
	bash operations/delivery/test_routes.sh --literal-ip

tests/deployment:
	bash operations/delivery/test_deployment.sh

delivery/prepare: checks/prepare
	bash operations/delivery/prepare.sh

delivery/image/build:
	bash operations/delivery/build_image.sh

package/build:
	bash packages/provider-core/sdk_build/provider_core.sh build

tests/package:
	bash packages/provider-core/sdk_build/provider_core.sh package

tests/unit/provider-core:
	bash packages/provider-core/sdk_build/provider_core.sh unit

tests/native/provider-core:
	bash packages/provider-core/sdk_build/provider_core.sh native

tests/fuzz/provider-core:
	bash packages/provider-core/sdk_build/provider_core.sh fuzz

tests/contract/provider-core:
	bash packages/provider-core/sdk_build/provider_core.sh contract

tests/integration/provider-core:
	bash packages/provider-core/sdk_build/provider_core.sh integration

tests/integration/provider-core/delivery:
	bash packages/provider-core/sdk_build/provider_core.sh integration/delivery

checks/base-image/download:
	bash operations/checker/prepare.sh base-download

.PHONY: checks/bootstrap/build
checks/bootstrap/build:
	bash operations/checker/prepare.sh bootstrap-build

checks/dependencies/download: checks/bootstrap/build
	bash operations/checker/prepare.sh download

checks/dependencies/check:
	bash operations/checker/prepare.sh check

checks/image/build: checks/bootstrap/build
	bash operations/checker/prepare.sh build

checks/prepare:
	bash operations/checker/prepare.sh prepare

checks/python-cache/clean:
	bash host/tools/python_cache_clean.sh

tests/acquisition/identity:
	@bash host/tools/acquisition_identity_test.sh

.PHONY: tests/acquisition/owner
tests/acquisition/owner:
	@bash tests/repository/run.sh tests/acquisition/owner

tests: tests/repository tests/unit/provider-core tests/contract/provider-core tests/integration/provider-core tests/deployment

.PHONY: tests/acquisition/shared-network
tests/acquisition/shared-network:
	bash host/tools/acquisition_owner_network_test.sh

tests/acquisition/network:
	bash host/tools/acquisition_network_test.sh

tests/repository:
	bash tests/repository/run.sh tests/repository

tests/repository/quality:
	bash tests/repository/run.sh tests/repository/quality

.PHONY: tests/repository/quality/report
.PHONY: tests/repository/diagnostics tests/unit/diagnostics
tests/repository/diagnostics tests/unit/diagnostics:
	@bash tests/repository/run.sh $@

tests/repository/quality/report:
	@bash tests/repository/run.sh tests/repository/quality/report

.PHONY: tests/repository/bytecode
tests/repository/bytecode:
	@bash tests/repository/run.sh tests/repository/bytecode

.PHONY: provider-tools/verify-checked-in-source-hashes provider-tools/update-checked-in-source-from-pinned-release provider-tools/import-checked-in-source
provider-tools/verify-checked-in-source-hashes:
	@bash bootstrap/acquisition/acquisition_tool/maintain_source.sh verify --source-dir bootstrap/acquisition

provider-tools/update-checked-in-source-from-pinned-release:
	@bash bootstrap/acquisition/acquisition_tool/maintain_source.sh update --source-dir bootstrap/acquisition --pin-file requirements/provider-tools-source.json

provider-tools/import-checked-in-source:
	@[[ "$${SOURCE_ARCHIVE_INPUT_ORIGIN}" == 'command line' && -n "$${SOURCE_ARCHIVE_INPUT}" ]] || { printf '%s\n' 'Set INPUT_RELEASE_ARCHIVE=<archive path> on the Make command line.' >&2; exit 2; }
	@bash bootstrap/acquisition/acquisition_tool/maintain_source.sh import --source-dir bootstrap/acquisition --pin-file requirements/provider-tools-source.json --archive "$${SOURCE_ARCHIVE_INPUT}"

tests/repository/provisioning:
	bash tests/repository/run.sh tests/repository/provisioning

tests/repository/release:
	bash tests/repository/run.sh tests/repository/release

.PHONY: tests/repository/installer
tests/repository/installer:
	bash tests/repository/run.sh tests/repository/installer

tests/repository/network:
	bash tests/repository/run.sh tests/repository/network

tests/repository/network/identity:
	bash tests/repository/run.sh tests/repository/network/identity

tests/repository/runtime:
	bash tests/repository/run.sh tests/repository/runtime

.PHONY: tests/repository/context
tests/repository/context:
	bash host/tools/context_test.sh

.PHONY: tests/repository/provisioning/live
tests/repository/provisioning/live:
	bash tests/repository/provisioning_live.sh

tests/repository/command:
	bash tests/repository/run.sh --print tests/repository

delivery/deployment/up:
	bash operations/delivery/deploy.sh up

delivery/deployment/update:
	bash operations/delivery/prepare.sh
	bash operations/delivery/deploy.sh up

delivery/deployment/proxy/restart:
	bash operations/delivery/deploy.sh proxy-restart

delivery/deployment/down:
	bash operations/delivery/deploy.sh down

delivery/deployment/status:
	bash operations/delivery/deploy.sh status

delivery/deployment/logs:
	bash operations/delivery/deploy.sh logs

delivery/deployment/held:
	bash operations/delivery/deploy.sh held

delivery/deployment/discard:
	bash operations/delivery/deploy.sh discard

delivery/deployment/retire-old:
	[[ $${PROJECT_INPUT_ORIGIN} == 'command line' && $${SHARED_RUNTIME_IMAGE_INPUT_ORIGIN} == 'command line' ]] || { printf '%s\n' 'Select PROJECT and SHARED_RUNTIME_IMAGE on the Make command line.' >&2; exit 2; }
	bash operations/delivery/retire_old.sh "$$PROJECT_INPUT" "$$SHARED_RUNTIME_IMAGE_INPUT"

publish/prepare:
	bash operations/release/publish.sh prepare

publish/release:
	bash operations/release/publish.sh release

engine/cache/gc/install:
	bash operations/docker/engine_cache_gc.sh install

engine/cache/gc:
	[[ $$DOCKER_CONTEXT_INPUT_ORIGIN == 'command line' && $$ENGINE_CONFIG_INPUT_ORIGIN == 'command line' && -v ENGINE_CONFIG_INPUT && -n $$ENGINE_CONFIG_INPUT ]] || { printf '%s\n' 'Supply DOCKER_CONTEXT=<context> and ENGINE_CONFIG=/absolute/daemon.json on the Make command line.' >&2; exit 2; }
	bash operations/docker/engine_cache_gc.sh run "$$DOCKER_CONTEXT_INPUT" "$$NMR_SELECTED_DOCKER_ENDPOINT" "$$ENGINE_CONFIG_INPUT"

packages/images/retire:
	bash -eu -o pipefail -c 'root=$$PWD; source operations/docker/image_fingerprint.sh; sdk_image_retirement'

.PHONY: tests/acquisition/compose
tests/acquisition/compose:
	@bash tests/repository/run.sh tests/acquisition/compose

.PHONY: packages/provider-core/locks/refresh
packages/provider-core/locks/refresh:
	bash packages/provider-core/sdk_build/refresh_locks.sh
