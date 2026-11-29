"""Small real process-host contribution for shared-analysis lifecycle tests."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import time
from pathlib import Path

from provider_core.contribution_errors import CallRejected
from provider_core.payload import JsonDataclassCodec
from provider_core.scientific import Contribution, operation
from provider_core.upload_file import UploadFileReadFailed, VerifiedUploadFile, read_upload_file


@dataclass(frozen=True, slots=True, kw_only=True)
class Input:
    value: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Result:
    value: int
    process_id: int


class RejectingResultCodec(JsonDataclassCodec):
    def decode(self, payload):
        raise CallRejected("codec_rejected", "The local result codec refused this payload")


class AnalysisCallScience(Contribution):
    def __init__(self, *, startup):
        super().__init__()
        self.root = Path(startup["root"])
        self.calls = 0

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


def construct(*, startup):
    return AnalysisCallScience(startup=startup)
