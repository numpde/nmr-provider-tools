"""Small real process-host contribution for shared-analysis lifecycle tests."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import time
import sys
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from provider_core.analysis_calls import AnalysisCalls
from provider_core.hosting import OperationPolicy
from provider_core.process_host import ProcessExecutionHost
from tests.fakes.runner import RunningSupervisor
from provider_core.contribution_errors import CallRejected
from provider_core.hosting import StartDeadlineExpired
from provider_core.payload import JsonDataclassCodec
from provider_core.scientific import Analysis, Contribution, operation
from provider_core.upload_file import UploadFileReadFailed, UploadFileSet, VerifiedUploadFile, read_upload_file


@dataclass(frozen=True, slots=True, kw_only=True)
class Input:
    value: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Result:
    value: int
    process_id: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadResult:
    data: str
    content_hash: str


class RejectingResultCodec(JsonDataclassCodec):
    def decode(self, payload):
        raise CallRejected("codec_rejected", "The local result codec refused this payload")


class AnalysisCallScience(Contribution):
    def __init__(self, *, startup):
        super().__init__()
        self.root = Path(startup["root"])
        self.calls = 0

    @operation()
    def read_sources(self, *, files: UploadFileSet) -> ReadResult:
        (self.root / "source-read-started").touch()
        source, = files.read().values()
        return ReadResult(data=source.data.decode("ascii"), content_hash=source.content_hash)

    @operation()
    def calculate(self, *, value: Input) -> Result:
        self.calls += 1
        (self.root / "calls").write_text(str(self.calls), encoding="ascii")

        if value.value < 0:
            raise CallRejected("input_rejected", "A nonnegative value is required")

        if value.value == 3:
            (self.root / "calculation_started").touch()

            while not (self.root / "release-calculation").exists():
                time.sleep(0.01)

        return Result(value=value.value + self.calls, process_id=os.getpid())

    @operation()
    def expire_during_calculation(self, *, value: Input) -> Result:
        self.calls += 1
        (self.root / "calls").write_text(str(self.calls), encoding="ascii")
        raise StartDeadlineExpired("Raised from calculation after the operation started")

    @operation(result_codec=RejectingResultCodec(format="test.rejecting-result.v1", value_type=Result))
    def codec_rejection(self, *, value: Input) -> Result:
        self.calls += 1
        (self.root / "calls").write_text(str(self.calls), encoding="ascii")
        return Result(value=value.value + self.calls, process_id=os.getpid())

    @operation()
    def uncertain_upload_close(self, *, value: Input) -> Result:
        import provider_core.upload_file as upload_file

        source = self.root / "uncertain-source" / "member.jdx"
        source_bytes = source.read_bytes()
        receipt = VerifiedUploadFile(
            job_ref="test-job",
            upload_ref="test-upload",
            byte_length=len(source_bytes),
            content_hash="sha256:" + hashlib.sha256(source_bytes).hexdigest(),
            name=source.name,
        )
        directory_fd = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY)
        original_close = os.close
        source_identity = os.stat(source)

        def fail_source_close(descriptor):
            try:
                descriptor_stat = os.fstat(descriptor)
            except OSError:
                return original_close(descriptor)

            if (descriptor_stat.st_dev, descriptor_stat.st_ino) == (source_identity.st_dev, source_identity.st_ino):
                (self.root / "reader_pid").write_text(str(os.getpid()), encoding="ascii")

                raise OSError("Injected close uncertainty for the verified source descriptor")

            return original_close(descriptor)

        upload_file.os.close = fail_source_close

        try:
            read_upload_file(receipt, directory_fd=directory_fd, maximum_bytes=4096)
        except UploadFileReadFailed:
            raise
        finally:
            upload_file.os.close = original_close
            original_close(directory_fd)

        return Result(value=value.value, process_id=os.getpid())


class AnalysisCallSession(Analysis[AnalysisCallScience]):
    def initialize(self) -> None:
        root = self.contribution.root
        hold = root / "hold-analysis-initialization"

        if hold.exists():
            (root / "analysis-initialization-started").touch()

            while not (root / "release-analysis-initialization").exists():
                time.sleep(0.01)

            hold.unlink()


AnalysisCallScience.analysis_type = AnalysisCallSession


def construct(*, startup):
    return AnalysisCallScience(startup=startup)


class AnalysisCallsTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="analysis-calls-")))
        worker = Path(__file__).parent.parent / "fakes/scientific_process_worker.py"
        runner = RunningSupervisor(
            operation_seconds=None,
            role="analysis-calls",
            worker_argv=(sys.executable, "-I", "-B", str(worker)),
            environment={
                "PROVIDER_CORE_IN_CONTAINER": os.environ["PROVIDER_CORE_IN_CONTAINER"],
                "SCIENTIFIC_PROCESS_IGNORE_TERM": (
                    "1"
                    if self._testMethodName in (
                        "test_close_retires_a_blocked_original_call_before_joining_it",
                        "test_uncertain_upload_close_retires_process_before_workspace_unlinks",
                    ) else "0"
                ),
            },
        )
        self.addCleanup(runner.close)
        self.session = runner.session(startup_seconds=5, retirement_seconds=4)
        self.addCleanup(self.session.close)
        self.host = ProcessExecutionHost(
            session=self.session,
            input_bytes=4096,
            result_bytes=4096,
            state_values=1,
            progress_records=1,
            initialization_seconds=5,
            retirement_seconds=1,
        )
        self.addAsyncCleanup(self.retire_host)
        self.contribution = await self.host.start(
            contribution_type=AnalysisCallScience,
            constructor="tests.fakes.analysis_calls:construct",
            startup={
                "root": str(self.root),
                "witness_directory": str(self.root),
                "scenario": ("lost-reply" if self._testMethodName == "test_lost_submit_reply_never_replays_an_effect" else "analysis-calls"),
            },
            requirements=frozenset(),
        )
        self.policy = OperationPolicy(
            queue_stop_request_seconds=5,
            execution_stop_request_seconds=5,
            cleanup_overdue_flag_seconds=2,
            reject_encoded_input_over_bytes=1024,
            reject_encoded_result_over_bytes=1024,
        )

    async def retire_host(self):
        if not self.host.retiring:
            await self.host.__aexit__(None, None, None)

        if self.host.retirement is not None:
            observation = await self.host.retirement.observe(after=None, wait_seconds=0)

            while not observation.settled:
                observation = await self.host.retirement.observe(
                    after=observation.revision,
                    wait_seconds=1,
                )

    def open_calls(self):
        return AnalysisCalls(host=self.host, contribution=self.contribution, operation_policy=self.policy)
