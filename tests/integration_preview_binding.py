"""Exercise trusted previews across the real file reader, investment adapter and planner."""

from copy import deepcopy
import json
import unittest

from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter

import integration_capture_reference
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.capture_reference import capture_for_quant
from palamedes_sdk.context_binding import context_binding
from palamedes_sdk.evidence_modules import capture_to_quant, collection_module, quant_module
from palamedes_sdk.expert_review import ModuleReview, prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import Observation, SourcePolicy, run_module
from test_expert_prompt import RecordingProvider
from test_expert_review import StageProvider
from test_planning_evidence import cite


class PreviewHostTests(unittest.TestCase):
    def test_independent_hosts_keep_reviews_private_when_reopening_a_capture(self):
        source = integration_capture_reference.ReferenceHostTests()
        self.addCleanup(source.doCleanups)
        source.setUp()
        host = source.host

        def prepare(module, request):
            saved = []
            options = dict(depth=3, diagnostic=True, max_calls=7)
            prepare_module_prompt(module, request, StageProvider(repair=True), checkpoint=saved.append, **options)
            prefix = saved[4]
            preview = preview_module_prompt(module, request, resume=prefix, **options)
            sender = StageProvider()
            packet = prepare_module_prompt(module, request, sender, resume=prefix, expected_preview=preview, **options)
            self.assertEqual(sender.calls, ["D7", "D6b"])
            return ModuleReview(request, packet, preview)

        first = prepare(collection_module(source.link), "Source Capture host-only")
        adapter = quant_module(DataGroundEvidenceAdapter.from_capture, stored_artifact=source.check)
        second = prepare(adapter, "Point-in-Time Analysis host-only")
        message = capture_for_quant(
            host.capture, host.artifact, host.row, collection_review=first,
            verify_link=source.link, record=host.records.append,
            store=lambda identity, result, row: source.saved.__setitem__(identity, json.dumps([vars(result), row])),
        )
        self.assertEqual(set(message), {"contract", "reference_id"})
        self.assertEqual(host.records[0]["module_preview_id"], fingerprint(first.expected_preview))
        source.read.assert_not_called()
        outcome, parent = source.convert(json.loads(json.dumps(message)), quant_review=second)
        verify_module_prompt(adapter, second.request, second.packet,
                             expected_preview=second.expected_preview, outcome=outcome)
        packet = outcome.export_observation(parents=[parent])
        for marker in ("host-only", "private-marker", "storage_uri", "review_resume", "checkpoint_id"):
            self.assertNotIn(marker, str([message, packet]))
        host.plan(outcome)
        host.path.write_bytes(host.path.read_bytes().replace(b"100", b"101"))
        with self.assertRaisesRegex(ValueError, "Stored bytes"):
            source.convert(message, quant_review=second)
        self.assertEqual((source.link.call_count, source.read.call_count, host.calls.count("quant")), (1, 2, 1))

    def test_checked_reviews_and_stored_evidence_reach_the_planning_consumer(self):
        source = integration_capture_reference.ReferenceHostTests()
        self.addCleanup(source.doCleanups)
        source.setUp()
        host = source.host
        collection = collection_module(source.link)
        quant = quant_module(DataGroundEvidenceAdapter.from_capture, stored_artifact=source.check)
        collect, convert = "Source Capture", "Point-in-Time Analysis"

        def review(module, request):
            preview = preview_module_prompt(module, request, depth=2, max_calls=4, module_version=module.version)
            sender = StageProvider()
            packet = prepare_module_prompt(module, request, sender, depth=2, max_calls=4, expected_preview=preview)
            self.assertEqual(sender.calls, preview["review_stages"])
            self.assertNotIn("private-marker", str([preview, sender.inputs]))
            return packet, preview

        first, capture_preview = review(collection, collect)
        second, convert_preview = review(quant, convert)
        # The collection version 2 here is hypothetical. Quant 2 reads curated rows without a file.
        for before, after in ((dict(capture_preview, module_version="2"), convert_preview),
                              (capture_preview, dict(convert_preview, module_version="2"))):
            with self.assertRaisesRegex(ValueError, "expected preview"):
                capture_to_quant(
                    host.capture, host.artifact, host.row, cutoff=host.cutoff, verify_link=source.link,
                    from_capture=DataGroundEvidenceAdapter.from_capture, record=host.records.append,
                    stored_artifact=source.check, collection_review=ModuleReview(collect, first, before),
                    quant_review=ModuleReview(convert, second, after),
                )
        self.assertEqual(host.records, [])
        source.link.assert_not_called()
        source.read.assert_not_called()
        rejected = []
        with self.assertRaisesRegex(ValueError, "expected preview"):
            run_module(collection, collect, dict(capture=host.capture, artifact=host.artifact),
                       record=rejected.append, prepared_prompt=first,
                       expected_preview=preview_module_prompt(collection, collect, depth=4, full=True))
        source.link.assert_not_called()
        records = []
        captured = run_module(collection, collect, dict(capture=host.capture, artifact=host.artifact),
                              record=records.append, prepared_prompt=first, expected_preview=capture_preview)
        verify_module_prompt(collection, collect, first, expected_preview=capture_preview, outcome=captured)
        with self.assertRaisesRegex(ValueError, "expected preview"):
            run_module(quant, convert, dict(row=host.row, cutoff=host.cutoff), parent=captured,
                       record=rejected.append, prepared_prompt=second, expected_preview=capture_preview)
        source.read.assert_not_called()
        self.assertEqual([r["phase"] for r in rejected], ["input", "input"])
        outcome = run_module(quant, convert, dict(row=host.row, cutoff=host.cutoff), parent=captured,
                             record=records.append, prepared_prompt=second, expected_preview=convert_preview)
        verify_module_prompt(quant, convert, second, expected_preview=convert_preview, outcome=outcome)
        self.assertEqual([r["module_preview_id"] for r in records],
                         [fingerprint(capture_preview), fingerprint(convert_preview)])
        self.assertEqual((source.link.call_count, source.read.call_count), (1, 1))
        packet = outcome.export_observation(parents=[captured.receipt])
        evidence = Observation.from_dict(json.loads(json.dumps(packet)))
        mission, context = {"mission": "백테스트와 수집 승인 조건을 검토해"}, "inventory cut-off " + host.cutoff
        policy = SourcePolicy((("quant", "3"),), required_domains=("quant",))
        binding = context_binding("quant", context, evidence)
        opts = dict(context=context, expected_context_binding=binding, source_policy=policy)
        planning = dict(opts, planning_stage="direction", supporting_domains=("quant", "collection"),
                        evidence=evidence, max_calls=2)
        preview = preview_planning_prompt(mission, **planning)
        provider = RecordingProvider([])
        cite(provider.payloads[-1], evidence.observation)
        wrong = deepcopy(preview)
        wrong["parent_id"] = captured.receipt_id
        with self.assertRaisesRegex(ValueError, "expected preview"):
            generate_planning_brief(mission, provider, **planning, expected_preview=wrong, record=records.append)
        self.assertEqual((provider.calls, len(records)), (0, 2))
        result = generate_planning_brief(mission, provider, **planning, expected_preview=preview, record=records.append)
        report = verify_planning_generation(result, records[-1], fingerprint(records[-1]), parents=records[:-1],
                                            mission_record=mission, **opts, expected_preview=preview,
                                            expected_evidence=Observation.from_dict(packet))
        self.assertEqual(report["domains"], ["collection", "quant", "planning"])
        self.assertTrue(report["preview_checked"] and report["evidence_checked"])
        self.assertEqual((source.link.call_count, source.read.call_count, provider.calls), (1, 1, 2))
        public = str([packet, preview, result, records, report])
        for marker in ("private-marker", host.path.name, "storage_uri", "value_preview", "content_preview"):
            self.assertNotIn(marker, public)
