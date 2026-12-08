"""Capture configuration values and the same source revision for their owners."""

from dataclasses import dataclass
import tomllib

from provider_core.startup_file import read_startup_file


@dataclass(frozen=True, slots=True)
class ConfigurationSnapshot:
    """Hand decoding owners one document and its provenance input.

    The file source retains the exact admitted bytes. A replacement source must
    bind its revision bytes to the returned document in one acquisition. The
    document is a parse result, not a deeply immutable runtime policy; owners
    decode it into their existing settings before starting work.
    """

    document: dict
    revision_bytes: bytes

    @classmethod
    def load(cls, source, *, read_file=read_startup_file):
        """Resolve the deployment's bootstrap source and acquire it once.

        Today the source is its admitted TOML path. Future storage selection
        belongs inside this boundary and its bootstrap binding; callers forward
        the source unchanged and never select a database reader themselves.
        ``read_file`` retains file admission and focused test seams, not a
        provider-specific settings backend. Decode errors keep their original
        types so existing provider failure boundaries can translate them.
        """
        return cls.from_toml(read_file(source, maximum_bytes=65536))

    @classmethod
    def from_toml(cls, content: bytes):
        """Decode already captured file bytes without acquiring the source again."""
        return cls(tomllib.loads(content.decode("utf-8")), content)
