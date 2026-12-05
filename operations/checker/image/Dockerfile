# Bootstrap needs only stdlib and the shared exact-artifact transfer owner.
FROM python-base AS bootstrap
LABEL org.nmr-provider-tools.role=checker-bootstrap
COPY operations/checker/image/dependencies.py /opt/provider-tools/operations/checker/image/
COPY tools/container_guard.py tools/artifacts.py tools/installer.py /opt/provider-tools/tools/
COPY tools/adapters/__init__.py tools/adapters/debian.py tools/adapters/pip_install.py /opt/provider-tools/tools/adapters/
COPY tools/validation/__init__.py /opt/provider-tools/tools/validation/
COPY tools/validation/upstream/__init__.py tools/validation/upstream/debian.py /opt/provider-tools/tools/validation/upstream/
COPY packages/type-requirements/src/type_requirements.py /opt/provider-tools/
COPY packages/acquisition/acquisition_tool/adapters/public_release.py /opt/provider-tools/acquisition_tool/adapters/
COPY requirements/checker-dependencies.json /opt/provider-tools/requirements/
COPY requirements/installer-release.json /opt/provider-tools/installer/release.json
WORKDIR /opt/provider-tools
USER 65532:65532

# Python installation belongs to the common complete-environment stage.
# This stage owns only the checker's admitted Debian tool and runtime payload.
FROM environment AS checker
LABEL org.nmr-provider-tools.role=checker
COPY --from=bootstrap /opt/provider-tools /opt/provider-tools
COPY --from=dependencies / /build/dependencies/
COPY --from=dependencies pip-*.whl /opt/provider-tools/installer/wheels/
WORKDIR /opt/provider-tools
USER root
RUN --network=none NMR_PROVIDER_TOOLS_IN_CONTAINER=1 python -B -m operations.checker.image.dependencies install --declaration requirements/checker-dependencies.json --directory /build/dependencies && rm -rf /build
USER 65532:65532
WORKDIR /workspace
