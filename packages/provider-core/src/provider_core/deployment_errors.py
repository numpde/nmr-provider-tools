"""Keep deployment refusal identity stable for library and module CLI calls."""

from provider_core.container_guard import require_container

require_container()

from provider_core.validation.errors import ValueRejected


class BindingDefinitionRejected(ValueRejected):
    """A safe definition refusal; native/parser evidence remains its cause."""


class RouteProjectionRejected(ValueRejected):
    """A safe refusal of an explicit image, identity, path or storage grant."""


class SourceCapacityRejected(ValueRejected):
    """The selected worker cannot accommodate its declared source allowances."""
