"""Qualify the core retirement seam with one real, non-scientific child.

Rationale: NMRPeak 1697dc84dd1d76ae25b04efc8183fd80614000e5,
nmrpeak_provider/runner_session.py:395-443 explicitly retires a channel without
claiming exit. SECS 34f5915c1534278bbf61b4c6592afa44cf94ab08,
src/secs_inference/provider/worker.py:251-295 reserves stop acknowledgement for
the supervisor that confirms its child exited. This fixture exercises that
distinction through AnalysisSession; it copies neither sibling protocol nor
scientific validation. Real process trees, grants and warm reuse stay unqualified.
"""

import asyncio
import json
import sys
import pathlib
from contextlib import suppress

from provider_core.analysis import AnalysisFailure, AnalysisSuccess, PreparedAnalysis
from provider_core.payload import EncodedPayload
from tests.fakes.outcomes import BytesCodec, FailureCode
from provider_core.attempt_record import ProtectedEvidence


class ChildChannelClosed(RuntimeError):
    """EOF prevented a reply; the retained child may still be executing."""


class ChildStopUnconfirmed(RuntimeError):
    """The owner has not confirmed exit and pipe cleanup for its exact child."""


class ScriptedChild:
    def __init__(self):
        self.child_process = None
        self.pipes_closed = False

    # silent-defaults: allow-contract -- Ordinary child tests lend no descriptors; the Upload lifetime witness explicitly lends its source directory.
    async def start(self, mode, *, pass_fds=()):
        if not (self.child_process is None):
            raise RuntimeError(f"{self.child_process.pid=} already belongs to this session; retain that child through cleanup")

        self.child_process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            str(pathlib.Path(__file__).with_name("child_peer.py")),
            mode,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=4096,
            pass_fds=pass_fds,
        )

    async def send(self, value):
        self.child_process.stdin.write(json.dumps(value).encode() + b"\n")
        await self.child_process.stdin.drain()

    async def receive(self):
        line = await self.child_process.stdout.readline()

        if not (line):
            raise ChildChannelClosed(f"{self.child_process.pid=} closed stdout; stopping and draining that child is still required")

        return json.loads(line)

    async def stop(self):
        if (self.child_process is None) or self.pipes_closed:
            return

        if self.child_process.returncode is None:
            # A raced kill cannot attest exit. Still await the retained child
            # and drain its owned pipes below; no replacement process exists.
            with suppress(ProcessLookupError):
                self.child_process.kill()

        await asyncio.wait_for(self.child_process.wait(), 1)
        await asyncio.wait_for(self.child_process.communicate(), 1)
        await asyncio.wait_for(self.child_process.stdin.wait_closed(), 1)
        self.pipes_closed = True


class ChildSession:
    """A scripted admission/one-generation binding, with exact-child ownership."""

    def __init__(self, store, mode):
        (self.store, self.mode) = (store, mode)
        self.child = ScriptedChild()
        self.phases = []
        self.generations = 0
        self.generation_started = asyncio.Event()
        self._prepared = None

    # Match the required session port; child retirement tests emit no conditions.
    async def prepare(self, acknowledged, instructions, *, report_condition):  # noqa: ARG002
        if acknowledged.start.input != instructions.identity:
            raise ValueError(f"{acknowledged.start.input=} should match {instructions.identity=}")

        self.phases.append(type(self.store.records[0]))
        await self.child.start(self.mode)
        fingerprint = instructions.identity.input_fingerprint

        await self.child.send({"operation": "prepare", "source_fingerprint": fingerprint})
        preparation_reply = await self.child.receive()
        evidence = ProtectedEvidence("fixture.child.evidence.v1", b"scripted preparation, not chemical validation")

        if preparation_reply == {"state": "rejected"}:
            return AnalysisFailure(
                code=FailureCode.INPUT_REJECTED,
                message="The scripted peer rejected preparation before generation.",
                error=ValueError("The scripted peer rejected preparation before generation."),
            )

        if preparation_reply != (expected_preparation_reply := {"state": "prepared", "source_fingerprint": fingerprint}):
            raise ValueError(f"{preparation_reply=} should match {expected_preparation_reply=}")

        self._prepared = PreparedAnalysis(ProtectedEvidence("fixture.child.input.v1", fingerprint.encode("ascii")))

        return self._prepared

    # Match the required session port; child retirement tests emit no conditions.
    async def execute(self, handle, *, report_condition):  # noqa: ARG002
        if (handle is not self._prepared) or (handle is None):
            raise ValueError(f"{handle=} should be non-None and identical to {self._prepared=}")

        self._prepared = None

        self.phases.append(type(self.store.records[0]))
        self.generations += 1

        await self.child.send({"operation": "generate"})

        if (generation_acknowledgement := await self.child.receive()) != (expected_generation_acknowledgement := {"state": "generating"}):
            raise ValueError(f"{generation_acknowledgement=} should match {expected_generation_acknowledgement=}")

        self.generation_started.set()
        generation_reply = await self.child.receive()

        return AnalysisSuccess(
            result=EncodedPayload(
                codec=BytesCodec(format="fixture.child.result.v1"),
                value=json.dumps(generation_reply).encode(),
            ),
            evidence=ProtectedEvidence("fixture.child.evidence.v1", b"one scripted generation"),
        )

    async def retire(self):
        self._prepared = None

        if (self.mode == "close_output") and (not self.child.pipes_closed):
            raise ChildStopUnconfirmed(f"{self.child.pipes_closed=} should be True before retiring {self.child.child_process=}")

        await self.child.stop()
