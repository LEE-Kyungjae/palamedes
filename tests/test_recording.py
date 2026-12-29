"""A host's negative acknowledgement must stop publication and the next review call."""

from copy import deepcopy
from functools import partial
import inspect
import json
import unittest
from unittest.mock import AsyncMock, Mock

import test_capture_batch
import test_capture_reference
import test_storage_reconciliation
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.expert_review import prepare_module_prompt
from palamedes_sdk.modules import Module, run_module
from palamedes_sdk.quant_research import compare_quant_observations
from palamedes_sdk.recording import RecordRejectedError
from palamedes_sdk.storage_reconciliation import check_storage_snapshot
from test_quant_handoff import inventory
from test_review_term_limit import DOMAINS, REQUEST, NarrowingProvider, module


class RecordingTests(unittest.TestCase):
    def setUp(self):
        self.executed = []
        self.source = Module("source", "1", (), self.execute, lambda *_: ("id",))

    def execute(self, inputs, guidance):
        self.executed.append(inputs)
        return {"value": 5}

    def call(self, recorder):
        return run_module(self.source, "", {"local": "private-input"}, record=recorder)

    def test_only_none_or_explicit_success_returns_an_outcome(self):
        expected = self.call(lambda _: None)
        for reply in (True, None, False, 0, 1, "private-output", {"ok": True}, object()):
            with self.subTest(reply=reply):
                record = Mock(return_value=reply)
                if reply is None or reply is True:
                    self.assertEqual(self.call(record), expected)
                else:
                    with self.assertRaises(RecordRejectedError) as failed:
                        self.call(record)
                    self.assertNotIn("private", str(failed.exception))
                record.assert_called_once_with(expected.receipt)
                self.assertNotIn("private", json.dumps(record.call_args.args[0]))
        self.assertEqual(len(self.executed), 9)

    def test_callback_exception_and_rejection_do_not_trigger_a_second_submission(self):
        write = Mock(side_effect=OSError("offline"))
        with self.assertRaisesRegex(OSError, "offline"):
            self.call(write)
        write.assert_called_once()
        record = Mock(return_value=False)
        with self.assertRaisesRegex(ValueError, "Reserved upstream input") as rejected:
            run_module(self.source, "", {"upstream": "private-value"}, record=record)
        self.assertEqual(rejected.exception.__notes__, ["Receipt recorder rejected the write"])
        record.assert_called_once()
        receipt = record.call_args.args[0]
        self.assertEqual((receipt["status"], receipt["phase"]), ("rejected", "input"))
        self.assertNotIn("private", json.dumps(receipt))
        self.assertEqual(len(self.executed), 1)

    def test_declining_a_failure_preserves_the_initial_exception_chain(self):
        cause = OSError("original failure")

        def fail(*args):
            error = RuntimeError("no result")
            error.__notes__ = ["existing note"]
            raise error from cause

        module = Module("source", "1", (), fail, lambda *_: ("id",))
        record = Mock(return_value="private response")
        with self.assertRaisesRegex(RuntimeError, "no result") as rejected:
            run_module(module, "", {}, record=record)
        self.assertIs(rejected.exception.__cause__, cause)
        self.assertEqual(rejected.exception.__notes__, ["existing note", "Receipt recorder rejected the write"])
        record.assert_called_once()
        self.assertEqual(record.call_args.args[0]["error_type"], "RuntimeError")

    def test_visibly_deferred_recorders_are_rejected_before_execution(self):
        async def save(value):
            raise AssertionError("Unexpected asynchronous write")

        async def stream(value):
            yield value

        class Deferred:
            async def __call__(self, data):
                await save(data)

        def lazy(item):
            yield item

        for record in (save, stream, lazy, partial(save), Deferred(), partial(Deferred()), AsyncMock(), partial(AsyncMock())):
            with self.subTest(record=record), self.assertRaisesRegex(TypeError, "synchronous"):
                self.call(record)
        self.assertEqual(self.executed, [])

        task = save(None)
        with self.assertRaises(RecordRejectedError):
            self.call(lambda _: task)
        self.assertEqual(inspect.getcoroutinestate(task), inspect.CORO_CLOSED)

    def test_collection_and_quant_writes_stop_a_batch_at_the_first_decline(self):
        for decline, (verified, converted) in enumerate(((1, 0), (1, 1), (2, 1), (2, 2)), 1):
            host = test_capture_batch.CaptureBatchTests()
            host.setUp()
            saved = []

            def save(receipt):
                if len(saved) + 1 == decline:
                    return False
                saved.append(deepcopy(receipt))
                receipt.clear()
                return True

            with self.subTest(decline=decline), self.assertRaises(RecordRejectedError):
                host.submit_batch(host.a, host.a, host.b, record=save)
            self.assertEqual((host.verify.call_count, host.convert.call_count), (verified, converted))
            self.assertEqual([r["domain"] for r in saved], ["collection", "quant", "collection"][:decline - 1])

    def test_refused_publication_never_enters_the_private_store_or_returns_a_conversion(self):
        host = test_capture_reference.CaptureReferenceTests()
        host.setUp()
        with self.assertRaises(RecordRejectedError):
            host.publish(record=lambda _: False)
        self.assertEqual(host.snapshots, {})
        ref = host.publish(record=lambda _: True)
        host.resolve.assert_not_called()
        with self.assertRaises(TypeError):
            host.consume(ref, record=AsyncMock())
        host.resolve.assert_not_called()
        with self.assertRaises(RecordRejectedError):
            host.consume(ref, record=lambda _: False)
        host.convert.assert_called_once()
        self.assertEqual(host.receipts, [])

    def test_invalid_recorder_does_not_consume_private_inputs(self):
        host = test_capture_reference.CaptureReferenceTests()
        host.setUp()
        with self.assertRaises(TypeError):
            host.publish(store=AsyncMock())
        host.link.assert_not_called()
        batches = test_capture_batch.CaptureBatchTests()
        batches.setUp()

        def entries():
            self.fail("No item should be read")
            yield batches.a

        with self.assertRaises(TypeError):
            test_capture_batch.capture_batch_to_quant(entries(), **dict(batches.options, record=AsyncMock()))
        with self.assertRaises(TypeError):
            compare_quant_observations(entries(), record=AsyncMock(), **inventory().query)

    def test_aggregate_and_comparison_require_host_acceptance(self):
        host = test_storage_reconciliation
        data = host.storage_snapshot(host.assessment(), **host.PRIVATE)
        with self.assertRaises(RecordRejectedError):
            check_storage_snapshot(data, cutoff=host.CUTOFF, share=True, record=lambda _: False)
        series = inventory()
        with self.assertRaises(RecordRejectedError):
            compare_quant_observations([series.base, series.latest], record=lambda _: False, **series.query)


class CheckpointWriteTests(unittest.TestCase):
    def setUp(self):
        self.mission = {"mission": REQUEST, "private": "private-input"}
        self.settings = dict(planning_stage="direction", expert_depth=4, expert_term_limit=1,
                             expert_diagnostic=True, expert_full=True, supporting_domains=DOMAINS, max_calls=11)
        self.stages = "D1 D2 D2b D3 D4 D5 D6 D7 D6b".split()

    def test_each_declined_checkpoint_stops_before_the_next_call_and_only_accepted_work_is_reused(self):
        reference = generate_planning_brief(self.mission, NarrowingProvider(), **self.settings)
        for n, stage in enumerate(self.stages):
            with self.subTest(stage=stage):
                first, resumed = NarrowingProvider(), NarrowingProvider()
                saved, records = [], []

                def store(data):
                    if len(saved) == n:
                        return False
                    saved.append(deepcopy(data))
                    data.clear()
                    return True

                with self.assertRaises(RecordRejectedError):
                    generate_planning_brief(self.mission, first, review_checkpoint=store, record=records.append,
                                            **self.settings)
                self.assertEqual(first.calls, self.stages[:n + 1])
                self.assertEqual(first.plans, [])
                self.assertEqual(len(saved), n)
                failed, = records
                self.assertEqual((failed["status"], failed["phase"], failed["error_type"]),
                                 ("rejected", "execute", "RecordRejectedError"))
                self.assertNotIn("private", json.dumps(failed))
                state = saved[-1] if saved else None
                options = dict(self.settings, resume_review=state)
                preview = preview_planning_prompt(self.mission, provider=resumed, **options)
                if n:
                    self.assertEqual(preview["review_resume"]["minimum_new_calls"], 11 - n)
                self.assertFalse(resumed.calls)
                restored = generate_planning_brief(self.mission, resumed, review_checkpoint=saved.append,
                                                    record=records.append, **options)
                self.assertEqual(resumed.calls, self.stages[n:])
                self.assertEqual(len(saved), len(self.stages))
                self.assertEqual(len(resumed.plans), 2)
                self.assertEqual(restored["planning_brief"], reference["planning_brief"])
                receipt = records[-1]
                status = verify_planning_generation(restored, receipt, fingerprint(receipt),
                                                    mission_record=self.mission, include_review_summary=True)
                self.assertEqual(status["review_summary"]["new"]["calls"], 11 - n)
                self.assertFalse(status["execution_authority_issued"])

    def test_declined_module_checkpoint_stops_a_portable_review(self):
        provider, saved = NarrowingProvider(), []

        def checkpoint(data):
            if len(saved) == 2:
                return "private-response"
            saved.append(data)
            return True

        with self.assertRaises(RecordRejectedError) as failed:
            prepare_module_prompt(module(), REQUEST, provider, depth=4, full=True, checkpoint=checkpoint, term_limit=1)
        self.assertNotIn("private", str(failed.exception))
        self.assertEqual(provider.calls, self.stages[:3])
        replay = NarrowingProvider()
        prepared = prepare_module_prompt(module(), REQUEST, replay, depth=4, full=True, term_limit=1,
                                         checkpoint=saved.append, resume=saved[-1])
        self.assertEqual(replay.calls, self.stages[2:])
        self.assertEqual(len(saved), len(self.stages))
        outcome = run_module(module(), REQUEST, {}, record=lambda _: True, prepared_prompt=prepared)
        self.assertEqual(outcome.receipt["status"], "verified")

    def test_final_receipt_decline_cannot_publish_a_plan(self):
        provider = NarrowingProvider()
        save = Mock(return_value=False)
        checkpoints = []
        with self.assertRaises(RecordRejectedError):
            generate_planning_brief(self.mission, provider, review_checkpoint=checkpoints.append,
                                    record=save, **self.settings)
        save.assert_called_once()
        self.assertEqual((provider.calls, len(checkpoints), len(provider.plans)), (self.stages, 9, 2))
        retry = NarrowingProvider()
        generate_planning_brief(self.mission, retry, resume_review=checkpoints[-1], record=lambda _: True,
                                **self.settings)
        self.assertEqual((retry.calls, len(retry.plans)), ([], 2))

    def test_deferred_checkpoint_sinks_never_start_review(self):
        provider = NarrowingProvider()
        with self.assertRaisesRegex(TypeError, "synchronous"):
            generate_planning_brief(self.mission, provider, review_checkpoint=AsyncMock(), **self.settings)
        with self.assertRaisesRegex(TypeError, "synchronous"):
            prepare_module_prompt(module(), REQUEST, provider, depth=2, checkpoint=AsyncMock())
        self.assertEqual((provider.calls, provider.plans), ([], []))


if __name__ == "__main__":
    unittest.main()
