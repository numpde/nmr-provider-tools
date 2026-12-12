"""Route selection uses the shared menu without inheriting ambient authority."""

import os
import shlex
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class AcquisitionInterfaceTests(unittest.TestCase):
    """Exercise the real chooser without a network connection or engine."""

    def setUp(self) -> None:
        """Give each process an isolated consumer directory."""
        self.consumer_root = Path(self.enterContext(TemporaryDirectory()))
        self.operator_path = Path(__file__).resolve().parents[2] / 'host/tools/operator.sh'

    def _select_route(
        self,
        *,
        supplied_value: str,
        input_origin: str,
        allow_system: bool = True,
        shell_prefix: str = '',
        shell_suffix: str = '',
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                'bash',
                '-euc',
                'source "$1" "$2"; shift 2; '
                + shell_prefix
                + 'choose_network_interface "$1" "$2" "$3"; '
                + shell_suffix,
                'bash',
                str(self.operator_path),
                str(self.consumer_root),
                supplied_value,
                input_origin,
                'true' if allow_system else 'false',
            ],
            env=os.environ | {'REPRO_EXPLICIT_INPUTS': 'NETWORK_INTERFACE', 'REPRO_NETWORK_INTERFACE': 'system'},
            cwd=self.consumer_root,
            start_new_session=True,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )

    def test_explicit_and_previously_resolved_routes_need_no_terminal(self) -> None:
        """A child reuses the selected value instead of asking or choosing again."""

        for (supplied_value, input_origin) in (('lo', 'command line'), ('system', 'command line'), ('lo', 'undefined')):
            with self.subTest(route=supplied_value, origin=input_origin):
                chooser_process = self._select_route(supplied_value=supplied_value, input_origin=input_origin)

                self.assertEqual(0, chooser_process.returncode, msg=chooser_process.stderr)
                self.assertEqual(supplied_value + '\n', chooser_process.stdout)

    def test_empty_explicit_input_refuses_and_ambient_values_cannot_select(self) -> None:
        """An explicit cancellation differs from a missing controlling terminal."""

        for (input_origin, expected_diagnostic) in (
            ('command line', 'NETWORK_INTERFACE selection cancelled'),
            ('undefined', 'a terminal is required'),
        ):
            with self.subTest(origin=input_origin):
                chooser_process = self._select_route(supplied_value='', input_origin=input_origin)

                self.assertEqual(2, chooser_process.returncode)
                self.assertEqual('', chooser_process.stdout)
                self.assertIn(expected_diagnostic, chooser_process.stderr)

    def test_named_device_selection_does_not_offer_the_system_route(self) -> None:
        for (supplied_value, expected_status) in (('system', 2), ('lo', 0)):
            with self.subTest(supplied_value=supplied_value):
                chooser_process = self._select_route(
                    supplied_value=supplied_value,
                    input_origin='command line',
                    allow_system=False,
                )

                self.assertEqual(expected_status, chooser_process.returncode, chooser_process.stderr)
                self.assertEqual('lo\n' if expected_status == 0 else '', chooser_process.stdout)

                if expected_status != 0:
                    self.assertIn('Invalid NETWORK_INTERFACE=system', chooser_process.stderr)

    def test_missing_named_devices_refuses_before_prompt_or_free_input(self) -> None:
        chooser_process = self._select_route(
            supplied_value='',
            input_origin='undefined',
            allow_system=False,
            shell_prefix='_network_interface_available() { return 1; }; choose() { printf forbidden; }; ',
        )

        self.assertEqual(2, chooser_process.returncode)
        self.assertEqual('', chooser_process.stdout)
        self.assertIn('No named network interface', chooser_process.stderr)

    def test_unavailable_and_shell_sensitive_names_never_run_commands(self) -> None:
        """Explicit route values are literal choices, never shell programs."""

        for supplied_value in ('missing-interface', '../lo', '.', 'lo;touch sentinel', '$(touch sentinel)'):
            with self.subTest(route=supplied_value):
                chooser_process = self._select_route(supplied_value=supplied_value, input_origin='command line')

                self.assertEqual(2, chooser_process.returncode)
                self.assertEqual('', chooser_process.stdout)
                self.assertIn('not an available network interface', chooser_process.stderr)
                self.assertFalse((self.consumer_root / 'sentinel').exists())

    def test_caller_operator_inputs_survive_the_function(self) -> None:
        """Route admission shadows, then restores, the caller's operator inputs."""

        chooser_process = self._select_route(
            supplied_value='lo',
            input_origin='command line',
            shell_suffix='[[ $REPRO_EXPLICIT_INPUTS == NETWORK_INTERFACE && $REPRO_NETWORK_INTERFACE == system ]]',
        )

        self.assertEqual(0, chooser_process.returncode, msg=chooser_process.stderr)
        self.assertEqual('lo\n', chooser_process.stdout)

    def test_interface_disappearance_after_menu_selection_refuses(self) -> None:
        """The chooser cannot publish a route that disappeared during its prompt."""

        chooser_process = self._select_route(
            supplied_value='',
            input_origin='undefined',
            shell_prefix='''
availability_checks=0
_network_interface_available() {
    [[ $1 == lo ]] || return 1
    availability_checks=$((availability_checks + 1))
    [[ $availability_checks == 1 ]]
}
choose() { printf 'lo\\n'; }
''',
        )

        self.assertEqual(2, chooser_process.returncode)
        self.assertEqual('', chooser_process.stdout)
        self.assertIn('no longer available', chooser_process.stderr)

    def test_terminal_accepts_literal_or_number_and_has_no_default(self) -> None:
        """Interactive acquisition uses the same literal/number menu as other inputs."""

        for (operator_response, expected_route) in (('1', 'system'), ('lo', 'lo'), ('', None), ('99999', None)):
            with self.subTest(response=operator_response):
                selected_path = self.consumer_root / 'selected'

                selected_path.unlink(missing_ok=True)

                chooser_command = shlex.join(
                    [
                        'bash',
                        '-euc',
                        'source "$1" "$2"; choose_network_interface "" undefined > "$3"',
                        'bash',
                        str(self.operator_path),
                        str(self.consumer_root),
                        str(selected_path),
                    ]
                )

                chooser_process = subprocess.run(
                    ['script', '--quiet', '--return', '--command', chooser_command, '/dev/null'],
                    input=operator_response + '\n',
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                    env=os.environ | {'REPRO_EXPLICIT_INPUTS': 'NETWORK_INTERFACE', 'REPRO_NETWORK_INTERFACE': 'lo'},
                )

                if expected_route is None:
                    self.assertEqual(2, chooser_process.returncode, msg=chooser_process.stdout + chooser_process.stderr)
                    self.assertEqual('', selected_path.read_text())
                else:
                    self.assertEqual(0, chooser_process.returncode, msg=chooser_process.stdout + chooser_process.stderr)
                    self.assertEqual(expected_route + '\n', selected_path.read_text())
