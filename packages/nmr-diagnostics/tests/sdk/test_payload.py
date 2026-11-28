"""Exercise the real SDK JSON boundary; this suite needs provider dependencies."""

from dataclasses import dataclass
import asyncio
import gc
import json
import unittest
import weakref

from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitive, Sensitivity, render, sensitivity, snapshot
from provider_core.payload import EncodedPayload, JsonDataclassCodec, PayloadRejected

from provider_core.contribution import (
    CallBinding,
    CallRef,
    ConfiguredIdentity,
    ConcurrencyRequirement,
    ImplementationBinding,
    IsolationRequirement,
    NoState,
)

from provider_core.embedded_host import Allocation, InProcessExecutionHost
from provider_core.hosting import Invocation, OperationPolicy, Outcome, ResultState


@dataclass
class ModelFailure:
    diagnostic: DiagnosticSnapshot


@dataclass
class ModelSuccess:
    sample_count: int


@dataclass
class BatchResult:
    entries: list[ModelFailure | ModelSuccess]


@dataclass
class BatchInput:
    count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class BatchBinding(ImplementationBinding[None, None]):
    run: CallBinding[BatchInput, NoState, BatchResult]


class DiagnosticPayloadTests(unittest.TestCase):
    def test_split_credential_label_cannot_hide_an_interpolated_password(self):
        with sensitivity(Sensitivity.INPUT):
            password = "SYNTHETIC-HUNTER-CANARY"
            sample_count = 10
            captured = snapshot(DiagnosticError(t"{password=}; {sample_count=}"))

        codec = JsonDataclassCodec(format="test.batch.v1", value_type=BatchResult)
        encoded = codec.encode(BatchResult([ModelFailure(captured)]))
        self.assertNotIn(password.encode(), encoded)
        decoded = codec.decode(encoded).entries[0].diagnostic
        self.assertEqual(captured.occurrence, decoded.occurrence)
        displayed = render(decoded, allowed=frozenset({Sensitivity.INPUT}))
        self.assertIn("10", displayed)
        self.assertIn("credential field omitted", displayed)

    def test_sdk_admits_no_unreviewed_external_text(self):
        try:
            raise ValueError(
                "token=hidden-token; formula=C17H19NO3; peaks=[(7.1, 'd'), (6.8, 's')]",  # machine-string: Inject exact credential and input echo spellings to assert their absence from encoded bytes.
            )
        except ValueError as error:
            captured = snapshot(error)

        original = BatchResult([ModelSuccess(7), ModelFailure(captured)])
        codec = JsonDataclassCodec(format="test.batch.v1", value_type=BatchResult)
        encoded = codec.encode(original)

        for private in (b"hidden-token", b"C17H19NO3", b"[(7.1, 'd'), (6.8, 's')]"):
            self.assertNotIn(private, encoded)

        decoded = codec.decode(encoded)

        self.assertEqual(7, decoded.entries[0].sample_count)
        self.assertEqual(captured.occurrence, decoded.entries[1].diagnostic.occurrence)
        self.assertIn("unreviewed external text omitted", render(decoded.entries[1].diagnostic, allowed=frozenset({Sensitivity.EXTERNAL})))

    def test_actual_sdk_codec_preserves_batch_order_sibling_and_occurrence(self):
        with sensitivity(Sensitivity.INPUT):
            expected_points = 20
            got_points = 19
            location = Sensitive("OPERATOR-CANARY", level=Sensitivity.OPERATOR)
            error = DiagnosticError(t"{expected_points=} but {got_points=}; {location=}")

        captured = snapshot(error)
        original = BatchResult([ModelSuccess(10), ModelFailure(captured), ModelSuccess(12)])
        codec = JsonDataclassCodec(format="test.batch.v1", value_type=BatchResult)
        encoded = EncodedPayload(codec=codec, value=original)
        decoded = codec.decode(encoded.content)

        self.assertEqual([ModelSuccess, ModelFailure, ModelSuccess], [type(entry) for entry in decoded.entries])
        self.assertEqual(10, decoded.entries[0].sample_count)
        self.assertEqual(12, decoded.entries[2].sample_count)
        diagnostic = decoded.entries[1].diagnostic

        self.assertEqual(captured.occurrence, diagnostic.occurrence)
        self.assertIn("20", render(diagnostic, allowed=frozenset({Sensitivity.INPUT})))
        self.assertNotIn("OPERATOR-CANARY", render(diagnostic, allowed=frozenset({Sensitivity.INPUT})))
        self.assertEqual(encoded.content, codec.encode(decoded))

    def test_sdk_codec_rejects_snapshot_schema_drift(self):
        codec = JsonDataclassCodec(format="test.batch.v1", value_type=BatchResult)
        original = BatchResult([ModelFailure(snapshot(DiagnosticError("Cannot decode")))])
        document = json.loads(codec.encode(original))
        document["entries"][0]["diagnostic"]["diagnostic"]["unknown"] = True

        with self.assertRaises(PayloadRejected):
            codec.decode(json.dumps(document).encode())

    def test_sdk_bytes_release_original_scientific_frames(self):
        class ScientificArray:
            pass

        codec = JsonDataclassCodec(format="test.batch.v1", value_type=BatchResult)

        def fail():
            scientific_array = ScientificArray()
            reference = weakref.ref(scientific_array)

            try:
                raise DiagnosticError("Cannot decode spectrum")
            except DiagnosticError as error:
                encoded = codec.encode(BatchResult([ModelFailure(snapshot(error))]))

            return (encoded, reference)

        (encoded, reference) = fail()

        gc.collect()
        self.assertIsNone(reference())
        decoded = codec.decode(encoded).entries[0].diagnostic

        self.assertIn("Cannot decode spectrum", render(decoded))
        self.assertEqual(__file__, decoded.locations[-1].file.scalar)
        self.assertEqual("fail", decoded.locations[-1].function.scalar)
        self.assertGreater(decoded.locations[-1].line.scalar, 0)
        self.assertNotIn(__file__, render(decoded, allowed=frozenset({Sensitivity.INPUT})))
        self.assertIn(__file__, render(decoded, allowed=frozenset({Sensitivity.OPERATOR})))


class DiagnosticResultBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_oversized_batch_evidence_keeps_science_outcome_without_replay(self):
        with sensitivity(Sensitivity.INPUT):
            chunk = "x" * 2048
            failures = [DiagnosticError(t"{chunk=}{chunk=}{chunk=}{chunk=}{chunk=}{chunk=}{chunk=}{chunk=}") for _ in range(20)]

        original = BatchResult([ModelSuccess(7), ModelFailure(snapshot(ExceptionGroup("Independent entry details", failures))), ModelSuccess(11)])
        calculations = []

        def calculate(scientific_input: BatchInput) -> BatchResult:
            calculations.append(scientific_input.count)

            return original

        call = CallBinding.from_function(
            name="run",
            input_type=BatchInput,
            result_type=BatchResult,
            input_format="test.batch-input.v1",
            result_format="test.batch-result.v1",
            resources=frozenset(),
            concurrency=ConcurrencyRequirement.PARALLEL,
            function=calculate,
        )

        binding = BatchBinding(
            identity=ConfiguredIdentity(binding_id="test.diagnostic-budget", implementation="test.diagnostic-budget.v1", contract_version=1, configuration=None, assets=frozenset()),
            run=call,
            resident_resources=frozenset(),
            isolation=IsolationRequirement.SHARED_PROCESS,
            instance=None,
            analysis=None,
        )

        result_limit = 262144

        self.assertGreater(len(call.result_codec.encode(original)), result_limit)

        host = InProcessExecutionHost(
            allocations=(Allocation(name="budget", binding=binding),),
            input_bytes=4096,
            result_bytes=result_limit,
            state_values=1,
            progress_records=1,
            initialization_seconds=5,
            retirement_seconds=5,
        )

        analysis = host.open_analysis(allocations=host.allocations)

        async def settle(control):
            async with asyncio.timeout(10):
                observation = await control.observe(after=None, wait_seconds=0)

                while not observation.settled:
                    observation = await control.observe(after=observation.revision, wait_seconds=1)

            self.assertEqual((), observation.failures)

        try:
            invocation = Invocation(
                operation_id="one-calculation",
                target=CallRef(binding_id=binding.description.binding_id, binding_revision=binding.description.binding_revision, name="run"),
                payload=call.input_codec.encode(BatchInput(1)),
                states={},
                reservation=next(iter(analysis.reservations)),
                policy=OperationPolicy(queue_stop_request_seconds=5, execution_stop_request_seconds=10, cleanup_overdue_flag_seconds=5, reject_encoded_input_over_bytes=4096, reject_encoded_result_over_bytes=result_limit),
            )

            operation = analysis.submit(invocation)

            async with asyncio.timeout(10):
                observation = await operation.observe(after=None, wait_seconds=0)

                while not observation.finished:
                    observation = await operation.observe(after=observation.revision, wait_seconds=1)

            self.assertIs(Outcome.SUCCEEDED, observation.outcome)
            self.assertIs(ResultState.ENCODING_FAILED, observation.result_state)
            self.assertIsNone(observation.result)
            self.assertIs(operation, analysis.submit(invocation))
            self.assertEqual([1], calculations)
            self.assertEqual(7, original.entries[0].sample_count)
            self.assertEqual(11, original.entries[2].sample_count)
        finally:
            await settle(analysis.close())
            await settle(host.retire())


if __name__ == "__main__":
    unittest.main()
