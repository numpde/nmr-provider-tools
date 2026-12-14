"""Verified upload snapshots reach caller-owned consumers.

Archive policy belongs to nmr-input. These authored ZIP fixtures exercise the
SDK acquisition and snapshot boundary without copying an archive reader.
"""

import hashlib
import json
import pathlib
import unittest
from dataclasses import replace
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from provider_core.upload_file import read_upload_file, read_upload_files
from tests.fakes.acquisition import file_sources, private_source_directory, snapshot_source, store_headers
from tests.fakes.transport import Client, Stream
from tests.fakes.uploads import UPLOAD_REF
from tests.integration.uploads.fixtures import zip_bytes


class SourceReceivingTests(unittest.IsolatedAsyncioTestCase):
    async def test_acquired_receipt_reaches_the_consumer_through_one_verified_snapshot(self):
        for source_format in ('json', 'zip'):
            with self.subTest(source_format=source_format):
                body = (
                    b'{"record":1}'
                    if source_format == 'json'
                    else zip_bytes((("first.json", b'{"record":1}'), ("second.json", b'{"record":2}')))
                )

                (owner, api, transport, _) = file_sources(source_bytes=len(body), total_bytes=len(body))
                digest = 'sha256:' + hashlib.sha256(body).hexdigest()
                api.member = replace(api.member, byte_length=len(body), content_hash=digest)
                api.grant = replace(api.grant, byte_length=len(body), content_hash=digest)
                client = Client(Stream([body]), headers=store_headers(body))

                await owner.inspect()

                with private_source_directory() as (root, directory):
                    with patch('provider_core.adapters.httpcore.httpcore.AsyncConnectionPool', return_value=client):
                        receipt = await owner.acquire_file(UPLOAD_REF, directory_fd=directory, retirement_seconds=0.1)

                    with patch('provider_core.upload_file.read_upload_file', wraps=read_upload_file) as snapshot_reads:
                        received = read_upload_files(
                            {UPLOAD_REF: receipt},
                            job_ref=receipt.job_ref,
                            directory_fd=directory,
                            maximum_bytes=len(body),
                            maximum_total_bytes=len(body),
                        )[UPLOAD_REF]

                    snapshot_reads.assert_called_once_with(receipt, directory_fd=directory, maximum_bytes=len(body))
                    self.assertEqual(received.job_ref, receipt.job_ref)
                    self.assertEqual(received.upload_ref, receipt.upload_ref)
                    self.assertEqual(received.byte_length, len(body))
                    self.assertEqual(received.content_hash, receipt.content_hash)
                    self.assertEqual(received.data, body)

                    # The consumer parses the verified snapshot after the source
                    # changes, rather than reopening the acquired pathname.
                    source_path = pathlib.Path(root, receipt.name)

                    source_path.write_bytes(b'x' * len(body))

                    if source_format == 'zip':
                        with BytesIO(received.data) as stream, ZipFile(stream) as archive:
                            documents = [json.loads(archive.read(name)) for name in archive.namelist()]

                        self.assertEqual(documents, [{"record": 1}, {"record": 2}])
                    else:
                        self.assertEqual(json.loads(received.data), {"record": 1})

                    self.assertEqual((owner.received_bytes, owner.requests_started), (len(body), 4))
                    self.assertTrue(transport.retirement_confirmed)
                    self.assertTrue(source_path.exists())

    def test_logical_member_names_grant_no_extraction_path_into_the_source_directory(self):
        member_name = '../untrusted-name.jdx'
        body = zip_bytes(((member_name, b'authored spectrum bytes'),))

        with private_source_directory() as (root, directory), TemporaryDirectory() as scratch:
            receipt = snapshot_source(root, body)
            received = read_upload_file(receipt, directory_fd=directory, maximum_bytes=len(body))

            with (
                patch.object(ZipFile, 'extract') as extract,
                patch.object(ZipFile, 'extractall') as extractall,
                BytesIO(received.data) as stream,
                ZipFile(stream) as archive,
            ):
                contents = archive.read(member_name)

            extract.assert_not_called()
            extractall.assert_not_called()

            with TemporaryDirectory(dir=scratch, prefix='jcamp-') as temporary:
                spectrum_path = pathlib.Path(temporary) / 'spectrum.jdx'

                spectrum_path.write_bytes(contents)
                self.assertEqual(spectrum_path.read_bytes(), b'authored spectrum bytes')
                self.assertTrue(spectrum_path.is_relative_to(scratch))
                self.assertFalse(spectrum_path.is_relative_to(root))

            self.assertFalse(spectrum_path.exists())
            self.assertEqual(list(pathlib.Path(root).iterdir()), [pathlib.Path(root, receipt.name)])
            self.assertEqual(pathlib.Path(root, receipt.name).read_bytes(), body)
