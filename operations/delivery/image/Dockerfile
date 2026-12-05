FROM environment
LABEL org.nmr-provider-tools.role=delivery
ENV PROVIDER_CORE_IN_CONTAINER=1 PYTHONDONTWRITEBYTECODE=1
COPY operations/delivery/image/delivery_deployment.py /opt/provider-tools/delivery_deployment.py
COPY requirements/delivery-release.json /opt/provider-tools/delivery-release.json
COPY operations/delivery/image/check_runtime.py /opt/build/check_runtime.py
RUN --network=none /usr/local/bin/python -I -B /opt/build/check_runtime.py \
    && /usr/local/bin/python -I -B -m provider_core.delivery_main --help \
    && /usr/local/bin/python -I -B -m provider_core.provider_proxy --help \
    && /usr/local/bin/python -I -B /opt/provider-tools/delivery_deployment.py --help \
    && rm -rf /opt/build
WORKDIR /opt/provider-core
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/python", "-I", "-B", "-m", "provider_core.delivery_main"]
