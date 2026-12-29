"""Run with the DataGround services directory and investment src on PYTHONPATH.

From the Palamedes checkout, use Python 3.11+ with the investment dependencies:
PYTHONPATH=.:../dataground/api/app/services:../laplaces-demon/src python tests/integration_capture.py
"""

import unittest

from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter

import test_module_contract


class HostAdapterTests(test_module_contract.CaptureTests):
    verify_link = staticmethod(verify_capture_artifact_link)
    from_capture = staticmethod(DataGroundEvidenceAdapter.from_capture)


if __name__ == "__main__":
    unittest.main(verbosity=2)
