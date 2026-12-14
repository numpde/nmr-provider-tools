"""Build reuse accounts for filesystem shape and never treats I/O failure as empty."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.container_guard import require_container

require_container()

from hub import image_build  # ruffer: ignore[ruff-E402] -- Container admission.


class BuildContextInputsTests(unittest.TestCase):
    def test_equal_bytes_with_different_permissions_or_empty_directories_are_distinct_inputs(self) -> None:
        with TemporaryDirectory() as temporary:
            context = Path(temporary)
            source = context / 'source.py'

            source.write_text('SOURCE = True\n')
            source.chmod(0o644)
            original = image_build._build_context_inputs(context)

            source.chmod(0o600)

            self.assertNotEqual(original, image_build._build_context_inputs(context))
            source.chmod(0o644)
            empty = context / 'empty'

            empty.mkdir()
            with_empty = image_build._build_context_inputs(context)

            self.assertNotEqual(original, with_empty)
            empty.chmod(0o700 if (empty.stat().st_mode & 0o777) != 0o700 else 0o755)
            self.assertNotEqual(with_empty, image_build._build_context_inputs(context))

    def test_links_and_unreadable_directory_inventories_fail_at_their_owner(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            context = root / 'context'

            context.mkdir()
            outside = root / 'outside'

            outside.mkdir()
            link = context / 'link'

            link.symlink_to(outside, target_is_directory=True)

            with self.assertRaisesRegex(ValueError, 'links are not captured inputs'):
                image_build._build_context_inputs(context)

            link.unlink()
            failure = PermissionError('Cannot enumerate this context.')

            with patch.object(image_build.os, 'scandir', autospec=True, side_effect=failure):
                with self.assertRaises(PermissionError) as refused:
                    image_build._build_context_inputs(context)

            self.assertIs(failure, refused.exception)

            with self.assertRaises(FileNotFoundError):
                image_build._build_context_inputs(root / 'absent')

    def test_authenticated_sdk_contexts_reject_escape_and_keep_subtree_identity(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            sdk = root / 'sdk'
            subset = sdk / 'subset'

            subset.mkdir(parents=True)
            (subset / 'input.py').write_text('SOURCE = True\n')
            logical = root / 'previous/inputs'

            target = {
                'fixture': {
                    'dockerfile': str(logical / 'source-capture/Dockerfile'),
                    'contexts': {'sdk': str(logical / 'hub/subset')},
                }
            }

            footprint = image_build._shared_build_inputs(
                logical,
                target,
                hub_inputs=sdk,
                python_recipe=sdk / 'images/python.Dockerfile',
                build_request={}
            )

            (sdk / 'unrelated.py').write_text('HOST_ONLY = True\n')

            self.assertEqual(
                footprint,
                image_build._shared_build_inputs(
                    logical,
                    target,
                    hub_inputs=sdk,
                    python_recipe=sdk / 'images/python.Dockerfile',
                    build_request={}
                ),
            )

            (subset / 'input.py').write_text('SOURCE = False\n')

            self.assertNotEqual(
                footprint,
                image_build._shared_build_inputs(
                    logical,
                    target,
                    hub_inputs=sdk,
                    python_recipe=sdk / 'images/python.Dockerfile',
                    build_request={}
                ),
            )

            target['fixture']['contexts']['sdk'] = str(logical / 'hub/../outside')

            with self.assertRaisesRegex(ValueError, 'escapes checkout'):
                image_build._shared_build_inputs(
                    logical,
                    target,
                    hub_inputs=sdk,
                    python_recipe=sdk / 'images/python.Dockerfile',
                    build_request={}
                )
