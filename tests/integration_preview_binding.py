"""Exercise trusted previews across the real file reader, investment adapter and planner."""

from copy import deepcopy
import json
import unittest

from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter

import integration_capture_reference
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, preview_planning_prompt, verify_planning_generation
from palamedes_sdk.context_binding import context_binding
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import Observation, SourcePolicy, run_module
from test_expert_prompt import RecordingProvider
from test_expert_review import StageProvider
from test_planning_evidence import cite


class PreviewHostTests(unittest.TestCase):
    def test_checked_reviews_and_stored_evidence_reach_the_planning_consumer(self):
        source = integration_capture_reference.ReferenceHostTests()
        self.addCleanup(source.doCleanups)
        source.setUp()
        host = source.host
        collection = collection_module(source.link)
        quant = quant_module(DataGroundEvidenceAdapter.from_capture, stored_artifact=source.check)
        collect, convert = "Source Capture", "Point-in-Time Analysis"

        def review(module, request):
            preview = preview_module_prompt(module, request, depth=2, max_calls=4)
            sender = StageProvider()
            packet = prepare_module_prompt(module, request, sender, depth=2, max_calls=4, expected_preview=preview)
            self.assertEqual(sender.calls, preview["review_stages"])
            self.assertNotIn("private-marker", str([preview, sender.inputs]))
            return packet, preview

        first, capture_preview = review(collection, collect)
        second, convert_preview = review(quant, convert)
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
                                            mission_record=mission, **opts, expected_preview=preview)
        self.assertEqual(report["domains"], ["collection", "quant", "planning"])
        self.assertTrue(report["preview_checked"])
        self.assertEqual((source.link.call_count, source.read.call_count, provider.calls), (1, 1, 2))
        public = str([packet, preview, result, records, report])
        for marker in ("private-marker", host.path.name, "storage_uri", "value_preview", "content_preview"):
            self.assertNotIn(marker, public)
