REPOSITORY_ROOT := $(CURDIR)
include $(REPOSITORY_ROOT)/hub/bootstrap/tools/hub.mk

discovered_value := $(shell printf '%s' discovery-ran)

.PHONY: show-discovery
show-discovery:
	@printf '%s\n' '$(discovered_value)'
