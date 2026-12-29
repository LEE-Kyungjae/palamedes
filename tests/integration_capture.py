"""Run with the DataGround services directory and investment src on PYTHONPATH.

From the Palamedes checkout, use Python 3.11+ with the investment dependencies:
PYTHONPATH=.:../dataground/api/app/services:../laplaces-demon/src python tests/integration_capture.py
"""

import json
import unittest

from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
from provenance import apply_standard_provenance

import test_module_contract
from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief, verify_planning_generation
from palamedes_sdk.modules import Observation
from test_expert_prompt import RecordingProvider
from test_module_boundaries import SourceLinkCases


class HostAdapterTests(SourceLinkCases, test_module_contract.CaptureTests):
    verify_link = staticmethod(verify_capture_artifact_link)
    from_capture = staticmethod(DataGroundEvidenceAdapter.from_capture)

    def test_standard_provenance_through_both_hosts(self):
        original = dict(self.row, raw_uri=self.artifact["storage_uri"], checksum=self.artifact["checksum"])
        del original["source_capture_id"]
        self.row = apply_standard_provenance(
            original, source_id=self.capture["source_id"], source_capture_id=self.capture["source_capture_id"],
            record_index=0, crawl_result_id="batch-1", run_id="collector-1",
        )
        self.artifact, = self.row["_source_artifacts"]
        self.capture.update(artifact_manifest=[self.artifact], crawl_result_id="batch-1", run_id="collector-1")
        outcome = self.convert()
        self.assertEqual(outcome.output["metadata"]["crawl_run_id"], "collector-1")
        self.assertEqual(outcome.output["metadata"]["checksum"], self.artifact["checksum"])
        self.assertEqual(outcome.output["raw_capture_id"], self.row["_source_capture_id"])
        self.assertEqual(outcome.output["metadata"]["adapter_version"], "dataground-source-capture/1")
        self.assertFalse(outcome.receipt["execution_authority_issued"])

        mission = {"mission": "Choose a review gate for the inventory series."}
        provider = RecordingProvider([])
        with self.assertRaisesRegex(ValueError, "chain"):
            outcome.export_observation()
        packet = json.dumps(outcome.export_observation(parents=self.records[:-1]))
        self.assertNotIn(self.artifact["storage_uri"], packet)
        self.assertNotIn("transformation_lineage", packet)
        restored = Observation.from_dict(json.loads(packet))
        observation = restored.checked_observation("quant")
        self.assertEqual(observation, outcome.checked_observation())
        provider.payloads[1]["knowledge_ledger"][0].update(
            status="observed", statement=self.row["claim"], evidence_ids=[outcome.output["evidence_id"]])
        generation = generate_planning_brief(mission, provider, planning_stage="direction",
                                             evidence=restored, record=self.records.append)
        self.assertFalse(generation["draft_validation"]["valid"])
        self.assertTrue(generation["final_validation"]["valid"])
        self.assertEqual(provider.inputs[1]["deterministic_validation_errors"],
                         generation["draft_validation"]["errors"])
        for payload in provider.inputs:
            self.assertEqual(payload["source_observation"], observation)
            self.assertNotIn(self.artifact["storage_uri"], json.dumps(payload))
        generation, chain = json.loads(json.dumps([generation, self.records]))
        tip = fingerprint(chain[-1])
        report = verify_planning_generation(generation, chain[-1], tip, parents=chain[:-1],
                                            mission_record=mission)
        self.assertEqual(report["domains"], ["collection", "quant", "planning"])
        chain[0]["evidence_ids"][0] = "other"
        with self.assertRaisesRegex(ValueError, "chain"):
            verify_planning_generation(generation, chain[-1], tip, parents=chain[:-1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
