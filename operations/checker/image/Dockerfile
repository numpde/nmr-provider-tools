FROM environment AS checker
LABEL org.nmr-provider-tools.role=checker
# The installed checker seeds isolated test environments from an authenticated wheel.
COPY --from=hub /wheels/ /opt/provider-tools/installer/wheels/
COPY requirements/installer-release.json /opt/provider-tools/installer/release.json
USER 65532:65532
WORKDIR /workspace
