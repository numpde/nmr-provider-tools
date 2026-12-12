# Declared bases and named contexts are supplied by the common package/build owner.
ARG PYTHON_BASE
FROM ${PYTHON_BASE} AS installed
RUN --network=none --mount=from=os_packages,target=/os_packages \
    set -eu; set -- /os_packages/*.deb; \
    if [ -f "$1" ]; then dpkg --install "$@"; fi
# Native and CUDA dependencies stay cached when portable Python wheels change.
# Both projections come from the same complete checked environment. Only the
# final installed stage is complete and eligible for use by other targets.
RUN --network=none --mount=from=platform_wheels,target=/wheels \
    python -m pip install --no-index --no-deps --require-hashes -r /wheels/install.txt
RUN --network=none --mount=from=portable_wheels,target=/wheels \
    python -m pip install --no-index --no-deps --require-hashes -r /wheels/install.txt \
    && python -m pip check
# Scientific libraries use getpwuid even with numeric container users.
RUN getent group 65532 >/dev/null || groupadd --gid 65532 scientific
RUN getent passwd 65532 >/dev/null || useradd --uid 65532 --gid 65532 --no-create-home --home-dir /tmp scientific
# Installed SDK entrypoints run inside this image; deployments need not repeat
# the SDK's contained-execution marker for every application and test service.
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PROVIDER_CORE_IN_CONTAINER=1

FROM ${PYTHON_BASE} AS resolver
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_CACHE_DIR=/tmp/uv UV_PYTHON_DOWNLOADS=never HOME=/tmp PYTHONDONTWRITEBYTECODE=1
USER 65532:65532
ENTRYPOINT ["uv", "pip", "compile"]

FROM environment AS provider
WORKDIR /opt/provider
RUN install -d -m 700 -o 65532 -g 65532 /run/provider-lifetime /run/credentials
COPY --from=model *.py ./
COPY . ./
USER 65532:65532
ENTRYPOINT ["python", "main.py"]

FROM environment AS runner
ENV PYTHONPATH=/opt/inference
WORKDIR /opt/inference
RUN install -d -m 700 -o 65532 -g 65532 /run/runner \
    && install -m 600 -o 65532 -g 65532 /dev/null /run/runner/.owner-session.lock
ARG UPSTREAM_PACKAGE
COPY --from=upstream ${UPSTREAM_PACKAGE}/ ./${UPSTREAM_PACKAGE}/
COPY --from=model *.py ./
USER 65532:65532
ENTRYPOINT ["python", "-m", "provider_core.runner"]

FROM environment AS sanitize
COPY sanitize.py /opt/sanitize/sanitize.py
USER 100:101
ENTRYPOINT ["python", "-IB", "/opt/sanitize/sanitize.py"]
