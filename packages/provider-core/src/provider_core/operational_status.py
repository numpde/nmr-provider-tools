"""Read installed SDK identity and one declared operational boundary.

The deployment owner passes a literal JSON request to this installed module;
it neither evaluates generated source nor enters scientific application owners.
"""

import asyncio
import hashlib
from importlib import import_module, metadata, util
import json
from pathlib import Path
import sys
import time
from typing import TYPE_CHECKING

from provider_core.container_guard import require_container
from provider_core.failure_collection import FailureCollector

if TYPE_CHECKING:
    from provider_core.provider_clients import ProviderClients

require_container()


def sdk_identity() -> dict[str, object]:
    """Hash installed SDK code and wheel metadata without trusting a version alone."""
    distribution = metadata.distribution('provider-core')
    package = Path(distribution.locate_file('provider_core'))
    imported = Path(next(iter(util.find_spec('provider_core').submodule_search_locations)))

    if imported.resolve() != package.resolve():
        raise RuntimeError(f'Cannot identify the installed SDK: {imported=} differs from {package=}')

    files = [
        ('provider_core/' + path.relative_to(package).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest())
        for path in package.rglob('*')
        if path.is_file() and ('__pycache__' not in path.parts) and (path.suffix != '.pyc')
    ]

    for name in ('METADATA', 'WHEEL'):
        record = next(path for path in distribution.files if str(path).endswith('.dist-info/' + name))

        files.append((name, hashlib.sha256(Path(distribution.locate_file(record)).read_bytes()).hexdigest()))

    content = json.dumps(sorted(files), separators=(',', ':')).encode()

    return {'version': distribution.version, 'content_sha256': hashlib.sha256(content).hexdigest(), 'files': len(files)}


def worker_status(request: dict[str, object]) -> dict[str, object]:
    """Observe fresh process identity through the installed readiness owner."""
    from provider_core.process_status import check_status

    observed = check_status(Path(request['path']), request['role'])

    return {
        'status': 'ready',
        **{
            name: observed[name]
            for name in ('role', 'phase', 'pid', 'start_ticks')
        },
        'observation_age_seconds': time.monotonic() - observed['updated_monotonic'],
    }


def provider_clients(request: dict[str, object]) -> 'ProviderClients':
    """Construct clients through the declared product configuration owner."""

    if 'clients_factory' in request:
        (module, function) = request['clients_factory'].split(':')
        factory = getattr(import_module(module), function)

        return factory(Path(request['config']), proxy_socket=request['proxy_socket'])

    from provider_core.configuration import ConfigurationSnapshot
    from provider_core.provider_clients import ProviderClients
    from provider_core.shared_grants import SharedGrants

    configuration = ConfigurationSnapshot.load(Path(request['config']))
    document = configuration.document

    return ProviderClients.from_config(document['api'], grants=SharedGrants(**document['shared']))


async def provider_status(request: dict[str, object]) -> dict[str, object]:
    """Read one authenticated inventory page and retire its original exchange."""
    probe_clients = provider_clients(request)
    failures = FailureCollector(message='Provider inventory and exchange retirement failed')
    probe_api = probe_clients.new_api()

    with failures.capture():
        # configuration-invariant: Readiness requests one row and never consumes or pages through work.
        await probe_api.execution_attempts(state='in_progress', limit=1, cursor=None, owner=probe_api)

    with failures.capture():
        await probe_api.retire(owner=probe_api)

    failures.raise_if_any()
    observation = {'status': 'connected', 'provider_ref': probe_clients.provider_ref}

    if request.get('include_last_hello') is True:
        from provider_core.process_status import last_accepted_hello

        observation['last_accepted_hello'] = last_accepted_hello(probe_clients.provider_ref)

    return observation


def main() -> int:
    """Emit public observations and SDK-rendered failure evidence."""
    result = {}

    try:
        request = json.loads(sys.argv[1])

        if not isinstance(request, dict) or (request.keys() - {'worker', 'provider', 'startup'}):
            raise ValueError('Cannot observe operational status: declare provider, worker or startup probes')

        result['sdk'] = sdk_identity()

        if 'startup' in request:
            from provider_core.startup_identity import observe

            result['startup'] = observe(
                request['startup']['paths'],
                config_source=request['startup'].get('config_source')
            )

        if 'worker' in request:
            result['worker'] = worker_status(request['worker'])

        if 'provider' in request:
            result['provider'] = asyncio.run(provider_status(request['provider']))
    except Exception as cause:
        from provider_core.diagnostics import failure_evidence, failure_evidence_json

        # Use the existing disclosure owner even when invoked directly. The
        # deployment controller retains this bounded evidence beside the result.
        evidence = failure_evidence(cause, secrets=())

        diagnostic = failure_evidence_json(evidence, secrets=(), maximum_bytes=16384)

        print('Operational readiness not confirmed: ' + diagnostic.decode('utf-8'), file=sys.stderr)

        result['failure'] = {'exception_type': type(cause).__name__}

        print(json.dumps(result, sort_keys=True, allow_nan=False))

        return 1

    print(json.dumps(result, sort_keys=True, allow_nan=False))

    return 0


if __name__ == '__main__':
    raise SystemExit(main())
