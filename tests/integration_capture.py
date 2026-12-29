"""Run with the DataGround services directory and investment src on PYTHONPATH.

From the Palamedes checkout, use Python 3.11+ with the investment dependencies:
PYTHONPATH=.:../dataground/api/app/services:../laplaces-demon/src python tests/integration_capture.py
"""

import unittest

from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
from provenance import apply_standard_provenance

import test_module_contract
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
