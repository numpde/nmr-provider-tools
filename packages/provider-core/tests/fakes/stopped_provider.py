"""Run the isolated acquisition fixture and publish only reviewed failure facts."""

import asyncio
from dataclasses import replace
import json
from pathlib import Path
import sys
import time


async def main() -> dict:
    """Publish readiness, then return the expiry observation after cleanup."""
    from provider_core.analysis_calls import AnalysisCalls
    from provider_core.api_config import https_trust
    from provider_core.hosting import OperationPolicy
    from provider_core.process_host import ProcessExecutionHost
    from provider_core.runner_session import RunnerSession
    from provider_core.transport import HttpTransport
    from provider_core.upload_workspace import UploadWorkspace, UploadWorkspaceExpiryFailed
    from provider_core.uploads import JobUploads
    from tests.fakes.acquisition import sources
    from tests.fakes.analysis_calls import AnalysisCallScience
    from tests.fakes.uploads import UPLOAD_REF

    socket_path, lock_device, lock_inode, origin, certificate, ttl = sys.argv[1:]
    session = RunnerSession(
        socket_path,
        role="stopped-provider-expiry",
        expected_lock_identity=(int(lock_device), int(lock_inode)),
        startup_seconds=5,
        retirement_seconds=5,
    )
    host = ProcessExecutionHost(
        session=session,
        input_bytes=4096,
        result_bytes=4096,
        state_values=1,
        progress_records=1,
        initialization_seconds=5,
        retirement_seconds=1,
    )
    root = Path(socket_path).parent
    contribution = await host.start(
        contribution_type=AnalysisCallScience,
        constructor="tests.fakes.analysis_calls:construct",
        startup={"root": str(root), "witness_directory": str(root), "scenario": "source-expiry"},
        requirements=frozenset(),
    )
    policy = OperationPolicy(
        queue_stop_request_seconds=5,
        execution_stop_request_seconds=5,
        cleanup_overdue_flag_seconds=2,
        reject_encoded_input_over_bytes=1024,
        reject_encoded_result_over_bytes=1024,
    )
    calls = AnalysisCalls(host=host, contribution=contribution, operation_policy=policy)
    trust = https_trust(Path(certificate).read_bytes(), label="Test TLS peer")
    transport = HttpTransport(trust=trust, exchange_seconds=3, retirement_seconds=0.2)
    original, api, _store = sources()
    api.grant = replace(
        api.grant,
        download_url=origin + "/upload/v1/uploads/" + UPLOAD_REF + "/bytes",
    )

    async def retire_api() -> None:
        return None

    api.retire = retire_api
    uploads = JobUploads(
        "job:example",
        api=api,
        store=transport,
        store_origin=origin,
        limits=original.limits,
    )
    expires_at = asyncio.get_running_loop().time() + float(ttl)
    source = calls.source_workspace(expires_at=expires_at)
    workspace = UploadWorkspace(
        source,
        uploads=uploads,
        retirement_seconds=3,
        retire_readers=calls.close,
    )
    await workspace.open()
    await workspace.inspect()
    receipt = await workspace.acquire(UPLOAD_REF)

    print(json.dumps({
        "directory": str(workspace.directory),
        "expires_at": expires_at,
        "native_pid": host.process_id,
        "byte_length": receipt.byte_length,
        "content_hash": receipt.content_hash,
        "name": receipt.name,
    }), flush=True)

    try:
        await workspace.wait_closed()
    except UploadWorkspaceExpiryFailed as failure:
        deadline = time.monotonic() + 5

        while not (source.closed and session.retirement is not None and session.retirement.scratch_released):
            if time.monotonic() >= deadline:
                raise TimeoutError("Original source cleanup did not settle after provider resume") from failure

            await asyncio.sleep(0.01)

        retained = workspace.receipts[UPLOAD_REF]
        return {
            "failure_type": type(failure).__name__,
            "cause_type": type(failure.cause).__name__,
            "missed_deadline": "missed its fixed deadline" in str(failure.cause),
            "retirement_reason": session.retirement.reason,
            "scratch_released": session.retirement.scratch_released,
            "receipt_bytes": retained.byte_length,
            "receipt_hash": retained.content_hash,
            "workspace_closed": source.closed,
        }
    else:
        raise AssertionError("Expected workspace expiry while the provider was stopped")
    finally:
        if not host.retired:
            await host.__aexit__(None, None, None)

        if not transport.retirement_confirmed:
            await transport.retire()

        session.close()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

    try:
        # Return the final observation only after cleanup and event loop shutdown.
        observation = asyncio.run(main())
    except BaseException as failure:
        try:
            from tests.failure_report import failure_report

            report = failure_report(failure)
        except Exception as diagnostic_error:
            report = {"error": type(failure).__name__, "diagnostic_error": type(diagnostic_error).__name__}

        print(json.dumps(report), flush=True)
        raise

    print(json.dumps(observation), flush=True)
