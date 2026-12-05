"""Download public HTTPS artifacts without a Git or GitHub CLI identity."""

import argparse
from email.message import Message
import hashlib
import json
import logging
import os
import pathlib
import re
import stat
import tempfile
import reprlib
import shutil
import urllib.parse
import urllib.request
from typing import BinaryIO


class _HttpsRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, *, proxy_authority: str | None = None) -> None:
        super().__init__()
        self.proxy_authority = proxy_authority

    def redirect_request(
        self,
        original_request: urllib.request.Request,
        response_stream: BinaryIO,
        status_code: int,
        reason_phrase: str,
        response_headers: Message,
        redirect_url: str,
    ) -> urllib.request.Request | None:
        """Follow GitHub's asset redirects while retaining HTTPS transport."""

        if not ((redirect_scheme := urllib.parse.urlsplit(redirect_url).scheme) == (expected_scheme := "https")):
            raise ValueError(f"{reprlib.repr(redirect_scheme)=} should match {expected_scheme=}")

        redirected_request = super().redirect_request(
            original_request,
            response_stream,
            status_code,
            reason_phrase,
            response_headers,
            redirect_url
        )

        if (redirected_request is not None) and (self.proxy_authority is not None):
            redirected_request.set_proxy(self.proxy_authority, "https")

        return redirected_request


def download_asset(
    repository: str,
    tag: str,
    asset_name: str,
    destination: pathlib.Path,
    *,
    timeout_seconds: float,
    proxy_port: int,
) -> None:
    """Fetch through the owned loopback proxy, including every HTTPS redirect.

    An empty ProxyHandler disables ambient proxy and bypass discovery. Explicit
    Request routing preserves CONNECT and TLS/SNI at urllib's existing owner;
    NO_PROXY cannot turn this transfer or a redirect into a direct connection.
    The caller owns proxy lifetime and authenticates the downloaded bytes.
    """

    # The port comes from the route owner's bound listener, not configuration.
    proxy_authority = f"127.0.0.1:{proxy_port}"

    asset_url = f"https://github.com/{repository}/releases/download/{tag}/{asset_name}"  # machine-string: GitHub public release asset route
    asset_request = urllib.request.Request(asset_url)

    asset_request.set_proxy(proxy_authority, "https")

    asset_opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _HttpsRedirects(proxy_authority=proxy_authority)
    )

    with asset_opener.open(asset_request, timeout=timeout_seconds) as asset_response, destination.open("xb") as archive:
        shutil.copyfileobj(asset_response, archive)


def _artifact_digest(path: pathlib.Path) -> str:
    """Hash a bounded regular artifact without following links or opening FIFOs."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)

    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f"Cannot verify artifact: {path.name=} is not a regular file")

        return _copy_artifact(stream)


def _copy_artifact(source, output=None) -> str:
    """Bound both cached and downloaded bytes before accepting their digest."""
    digest = hashlib.sha256()
    total = 0

    while block := source.read(65536):
        total += len(block)

        if total > (8 * 1024 * 1024):
            raise ValueError("Cannot acquire artifact: content exceeds 8 MiB")

        digest.update(block)

        if output is not None:
            output.write(block)

    return digest.hexdigest()


def fetch_verified_artifact(pool: pathlib.Path, url: str, name: str, sha256: str) -> None:
    """Reuse or atomically publish one declared small public artifact.

    The acquisition caller owns networking, worker lifetime and the writable
    pool. This owner verifies bytes; it neither resolves packages nor resumes
    partial transfers. A failed cached digest is refused rather than replaced.
    """

    if (not name) or (pathlib.PurePosixPath(name).name != name) or (name in (".", "..")):
        raise ValueError("Cannot acquire artifact: name must be one filename")

    if not re.fullmatch("[0-9a-f]{64}", sha256):
        raise ValueError("Cannot acquire artifact: sha256 must be 64 lowercase hexadecimal digits")

    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError("Cannot acquire artifact: URL must use HTTPS")

    destination = pool / name

    try:
        cached_digest = _artifact_digest(destination)
    except FileNotFoundError:
        pass
    else:
        if cached_digest != sha256:
            raise ValueError(f"Cannot use cached artifact: {name=} has a different SHA-256")

        logging.info("Verified cached %s", name)

        return

    opener = urllib.request.build_opener(_HttpsRedirects())

    with tempfile.NamedTemporaryFile(dir=pool, prefix=".artifact-", delete=False) as output:
        temporary = pathlib.Path(output.name)

        try:
            logging.info("Downloading %s", name)

            with opener.open(url, timeout=120) as response:
                downloaded_digest = _copy_artifact(response, output)

            output.close()

            if downloaded_digest != sha256:
                raise ValueError(f"Cannot publish downloaded artifact: {name=} has a different SHA-256")

            temporary.chmod(0o644)
            temporary.replace(destination)
            logging.info("Downloaded and verified %s", name)
        finally:
            temporary.unlink(missing_ok=True)


def main() -> None:
    """Fetch the explicit declaration into the acquisition caller's selected pool."""
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("--declaration", type=pathlib.Path, required=True)
    parser.add_argument("--pool", type=pathlib.Path, required=True)
    arguments = parser.parse_args()
    declaration = json.loads(arguments.declaration.read_text())

    fetch_verified_artifact(arguments.pool, declaration["url"], declaration["name"], declaration["sha256"])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
