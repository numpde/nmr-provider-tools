"""Capture bounded endpoint definitions without consuming credential material."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from provider_core.interpreter_settings import read_interpreter_endpoints
from provider_core.startup_file import StartupFileRejected, read_startup_file


class InterpreterEndpointDirectoryTests(unittest.TestCase):
    def test_order_hidden_definitions_and_exact_capture_preserve_provenance(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for name in ('20-secondary.toml', '.hidden.toml', '00-primary.toml'):
                (directory / name).write_text('url="https://example.test/chat"\nmodel="model"\nkey_file="private.key"\nca_file="trust.pem"\n')
            calls = []

            def read_definition(path, *, maximum_bytes):
                calls.append((path.name, maximum_bytes))
                return read_startup_file(path, maximum_bytes=maximum_bytes)

            endpoints = read_interpreter_endpoints(directory, read_definition=read_definition)
            self.assertEqual(['.hidden', '00-primary', '20-secondary'], [entry['configuration_id'] for entry in endpoints])
            self.assertEqual([('.hidden.toml', 65536), ('00-primary.toml', 65536), ('20-secondary.toml', 65536)], calls)
            self.assertTrue(all(entry['key_file'] == str(directory / 'private.key') for entry in endpoints))
            self.assertTrue(all(entry['ca_file'] == str(directory / 'trust.pem') for entry in endpoints))
            self.assertFalse((directory / 'private.key').exists())
            self.assertFalse((directory / 'trust.pem').exists())

    def test_cardinality_refuses_before_definition_reads(self):
        for entry_count, endpoint_count in ((0, 0), (5, 5), (33, 1)):
            with self.subTest(entry_count=entry_count), TemporaryDirectory() as temporary:
                directory = Path(temporary)
                for number in range(entry_count):
                    suffix = '.toml' if number < endpoint_count else '.other'
                    (directory / (str(number) + suffix)).touch()

                def forbidden_read(*args, **kwargs):
                    self.fail('Invalid directory cardinality read a definition')

                with self.assertRaises(ValueError):
                    read_interpreter_endpoints(directory, read_definition=forbidden_read)

    def test_four_independent_size_allowances_are_preserved(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            declaration = b'key_file="key"\n#'
            for number in range(4):
                (directory / f'{number}.toml').write_bytes(declaration + b'x' * (65536 - len(declaration)))
            self.assertEqual(4, len(read_interpreter_endpoints(directory)))
            with (directory / '0.toml').open('ab') as stream:
                stream.write(b'x')
            with self.assertRaises(StartupFileRejected):
                read_interpreter_endpoints(directory)

    def test_sibling_escape_and_nontext_references_refuse(self):
        for reference in ('"../key"', '"/key"', '"."', '".."', '""', '4'):
            with self.subTest(reference=reference), TemporaryDirectory() as temporary:
                directory = Path(temporary)
                (directory / 'endpoint.toml').write_text('key_file=' + reference)
                with self.assertRaisesRegex(ValueError, 'sibling file'):
                    read_interpreter_endpoints(directory)

    def test_invalid_definition_bytes_do_not_produce_endpoints(self):
        for definition in (b'\xff', b'key_file=['):
            with self.subTest(definition=definition), TemporaryDirectory() as temporary:
                directory = Path(temporary)
                (directory / 'endpoint.toml').write_bytes(definition)
                with self.assertRaises((UnicodeError, ValueError)):
                    read_interpreter_endpoints(directory)
