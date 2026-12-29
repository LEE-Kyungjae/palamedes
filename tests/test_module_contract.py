import unittest
from copy import deepcopy
from types import SimpleNamespace

from palamedes_observe import fingerprint
from palamedes_planning_brief import generate_planning_brief
from palamedes_sdk.evidence_modules import capture_to_quant, quant_module
from palamedes_sdk.expert_prompt import Technique
from palamedes_sdk.modules import InputChecks, Module, run_module, verify_receipt_chain
from test_expert_prompt import RecordingProvider


class ModuleTests(unittest.TestCase):
    def test_verified_input_check_names_are_explicit_and_replayable(self):
        for names in ((), ("",), ("upper case",), ("path/raw",), ("ok", "ok"), (None,), "check"):
            with self.assertRaises(ValueError):
                InputChecks(names)
        receipts = []
        module = Module("local", "1", (), lambda *_: {"result": True}, lambda *_: ("id",),
                        check_input=lambda _: InputChecks(("source_file", "schema.v1")))
        result = run_module(module, "", {}, record=receipts.append)
        self.assertEqual(receipts[0]["input_checks"], ["source_file", "schema.v1"])
        verify_receipt_chain(receipts, result.receipt_id)
        for invalid in ("source_file", ["source_file", "source_file"], [None], [], ["private/location"]):
            bad = dict(receipts[0], input_checks=invalid)
            with self.assertRaises(ValueError):
                verify_receipt_chain([bad], fingerprint(bad))

    def test_input_check_is_isolated_and_rejection_prevents_execution(self):
        receipts = []
        calls = []

        def execute(inputs, guidance):
            calls.append(inputs)
            return inputs

        for verdict in (False, 0, 1, {}, True, None):
            with self.subTest(verdict=verdict):
                def check(inputs):
                    inputs["data"].clear()
                    return verdict

                module = Module("local", "1", (), execute, lambda *_: ("id",), check_input=check)
                data = {"data": ["untouched"]}
                if verdict is True or verdict is None:
                    self.assertEqual(run_module(module, "", data, record=receipts.append).output, data)
                else:
                    with self.assertRaisesRegex(ValueError, "input rejected"):
                        run_module(module, "", data, record=receipts.append)
                    self.assertEqual(receipts[-1]["phase"], "input")
                    self.assertNotIn("output_id", receipts[-1])
        self.assertEqual(calls, [{"data": ["untouched"]}] * 2)

    def test_planning_receipts_and_extension(self):
        technique = Technique("planning", "Scope Check", "범위", "a", "b", "local")
        records = []
        mission = {"mission": "범위 검토", "non_goals": ["private"]}
        result = generate_planning_brief(mission, RecordingProvider([]), planning_stage="direction",
                                         techniques=(technique,), record=records.append)
        self.assertEqual(records[0]["terms"], ["Scope Check"])
        self.assertEqual(records[0]["output_id"], fingerprint(result))
        self.assertIn(result["planning_brief"]["planning_brief_fingerprint"], records[0]["evidence_ids"])
        self.assertNotIn("private", str(records))
        with self.assertRaises(ValueError):
            generate_planning_brief(mission, RecordingProvider([]), planning_stage="bad", record=records.append)
        self.assertEqual(records[1]["status"], "rejected")
        self.assertNotIn("output_id", records[1])

    def test_fail_closed_and_isolate_callbacks(self):
        inputs = {"nested": ["original"]}
        records = []

        def execute(data, guidance):
            data["nested"].clear()
            return {"value": 1}

        def verify(data, output):
            self.assertEqual(data, inputs)
            output.clear()
            return ("evidence",)

        module = Module("example", "1", (), execute, verify)
        result = run_module(module, "test", inputs, record=records.append)
        self.assertEqual(result.output, {"value": 1})
        self.assertEqual(inputs["nested"], ["original"])
        result.output["value"] = 2
        with self.assertRaisesRegex(ValueError, "upstream"):
            run_module(module, "test", inputs, record=records.append, parent=result)
        for invalid in ((), ("",), True, None):
            bad = Module("example", "1", (), execute, lambda *_: invalid)
            with self.assertRaises(ValueError):
                run_module(bad, "test", inputs, record=records.append)
            self.assertEqual(records[-1]["phase"], "verify")
        with self.assertRaises(OSError):
            run_module(module, "test", inputs, record=lambda _: (_ for _ in ()).throw(OSError()))

    def test_unrelated_techniques_are_rejected(self):
        with self.assertRaises(ValueError):
            Module("planning", "1", (Technique("other", "a", "b", "c", "d", "e"),), dict, dict)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.capture = dict(source_capture_id="c1", source_id="inventory",
                            captured_at="2026-01-03T00:05:00Z", content_hash="sample",
                            artifact_manifest=[{"storage_uri": "local://sample"}])
        self.artifact = dict(source_capture_id="c1", storage_uri="local://sample", checksum="sample")
        self.row = dict(source_capture_id="c1", symbol="COPPER", claim="Inventory was 100 tonnes.",
                        event_time="2026-01-02T23:00:00Z", known_at="2026-01-03T00:00:00Z",
                        quality_status="curated", value=100, unit="tonne",
                        transformation_lineage=["parse:v1"])
        self.records = []
        self.cutoff = "2026-01-03T09:05:00+09:00"

    @staticmethod
    def verify_link(**kwargs):
        return dict(linked=True, status="ok", missing_links=[])

    @staticmethod
    def from_capture(capture, row, **kwargs):
        return SimpleNamespace(to_dict=lambda: {
            **row, "raw_capture_id": capture["source_capture_id"], "source_id": capture["source_id"],
            "subject": row["symbol"], "quality": row["quality_status"], "metadata": capture,
            "evidence_id": "e1", "collected_at": capture.get("collected_at") or capture["captured_at"],
            "license_policy": capture.get("license_policy", "unknown"),
            "revision": row.get("revision", "original"), "citation_anchor": row.get("citation_anchor", ""),
            "currency": row.get("currency", ""), "unit": row.get("unit", ""),
        })

    def convert(self):
        return capture_to_quant(self.capture, self.artifact, self.row, cutoff=self.cutoff,
                                verify_link=self.verify_link, from_capture=self.from_capture,
                                record=self.records.append)

    def test_equal_cutoff_and_replay(self):
        initial = self.convert()
        self.assertEqual([item["domain"] for item in self.records], ["collection", "quant"])
        self.assertEqual(initial.receipt["parent_id"], fingerprint(self.records[0]))
        self.assertEqual(initial.output["raw_capture_id"], "c1")
        self.assertEqual(initial.output["value"], 100)
        self.assertEqual(tuple(initial.output["transformation_lineage"]), ("parse:v1",))
        self.assertEqual(initial, self.convert())

    def test_upload_timestamp_alone_cannot_fall_back_to_metadata_only_verification(self):
        for location in ("artifact", "capture", "row"):
            with self.subTest(location=location):
                capture, artifact, row = deepcopy((self.capture, self.artifact, self.row))
                row["_source_artifacts"] = [dict(artifact)]
                target = {"artifact": artifact, "capture": capture["artifact_manifest"][0],
                          "row": row["_source_artifacts"][0]}[location]
                target["uploaded_at"] = "2026-01-05T00:00:00Z"
                with self.assertRaisesRegex(ValueError, "delivery"):
                    capture_to_quant(
                        capture, artifact, row, cutoff=self.cutoff, verify_link=self.verify_link,
                        from_capture=lambda *_args, **_kwargs: self.fail("Unexpected conversion"),
                        record=self.records.append,
                    )
                self.assertEqual(self.records[-1]["status"], "rejected")
        self.assertEqual(self.convert().receipt["status"], "verified")

    def test_bad_capture_stops_before_quant(self):
        for key, value in [("checksum", "bad"), ("source_capture_id", "bad"), ("storage_uri", "")]:
            with self.subTest(key=key):
                previous = deepcopy(self.artifact)
                self.artifact[key] = value
                self.records.clear()
                with self.assertRaises(ValueError):
                    self.convert()
                self.assertEqual(len(self.records), 1)
                self.assertEqual(self.records[0]["status"], "rejected")
                self.artifact = previous

    def test_mismatched_or_unavailable_rows(self):
        for key, value in [("source_capture_id", "bad"), ("quality_status", "quarantined"),
                           ("known_at", "2026-01-03T00:07:00Z")]:
            with self.subTest(key=key):
                previous = deepcopy(self.row)
                self.row[key] = value
                with self.assertRaises(ValueError):
                    self.convert()
                self.assertEqual(self.records[-1]["domain"], "quant")
                self.assertEqual(self.records[-1]["status"], "rejected")
                self.row = previous
        for cutoff in ("2026-01-03T00:04:59Z", "2026-01-03T00:05:00"):
            self.cutoff = cutoff
            with self.assertRaises(ValueError):
                self.convert()
            self.assertEqual(self.records[-1]["phase"], "input")

    def test_raw_upstream_bypass_is_rejected(self):
        for inputs in ({}, {"upstream": {"capture": self.capture}}):
            with self.assertRaisesRegex(ValueError, "upstream"):
                run_module(quant_module(self.from_capture), "backtest", inputs, record=self.records.append)

    def test_reviewed_module_requests_preserve_source_values_and_exclude_data(self):
        from palamedes_sdk.evidence_modules import collection_module
        from palamedes_sdk.expert_review import prepare_module_prompt, verify_module_prompt
        from test_expert_review import StageProvider

        expected = self.convert()
        provider = StageProvider()
        previous = None
        for module, text, inputs, term in (
            (collection_module(self.verify_link), "원본 수집 체계를 검토해",
             {"capture": self.capture, "artifact": self.artifact}, "Source Capture"),
            (quant_module(self.from_capture), "백테스트의 판단 시점을 검토해",
             {"row": self.row, "cutoff": self.cutoff}, "Point-in-Time Analysis"),
        ):
            prompt = prepare_module_prompt(module, text, provider, depth=2, max_calls=4)
            outcome = run_module(module, text, inputs, record=self.records.append, parent=previous,
                                 prepared_prompt=prompt)
            self.assertEqual(outcome.receipt["terms"], [term])
            verify_module_prompt(module, text, prompt, outcome=outcome)
            previous = outcome
        exported = previous.export_observation(parents=self.records[-2:-1])
        self.assertEqual(exported["observation"], expected.checked_observation("quant"))
        self.assertEqual(previous.checked_output("quant"), expected.checked_output("quant"))
        self.assertEqual(len(provider.calls), 8)
        for field in (self.artifact["storage_uri"], self.row["claim"], self.row["symbol"], self.cutoff):
            self.assertNotIn(field, str(provider.inputs))

    def test_adapter_cannot_drop_lineage(self):
        original = self.from_capture

        def lossy(*args, **kwargs):
            output = original(*args, **kwargs).to_dict()
            output.pop("transformation_lineage")
            return SimpleNamespace(to_dict=lambda: output)

        self.from_capture = lossy
        with self.assertRaisesRegex(ValueError, "identity"):
            self.convert()
        self.assertEqual(self.records[-1]["status"], "rejected")


class LanguageTests(unittest.TestCase):
    def test_domain_phrasing_and_exclusions(self):
        from palamedes_sdk.expert_domains import COLLECTION, PLANNING, QUANT
        from palamedes_sdk.expert_prompt import expert_prompt

        request = "연결모듈 사이의 입력과 수집체계를 검토해줘"
        cases = [(PLANNING, request, "Interface Contract"),
                 (COLLECTION, request, "Source Capture"),
                 (QUANT, "판단 시점에 알 수 없던 자료", "Point-in-Time Analysis")]
        for techniques, text, term in cases:
            with self.subTest(term=term):
                result = expert_prompt(text, techniques[0].domain, techniques)
                self.assertEqual([item["term"] for item in result["techniques"]], [term])
        self.assertFalse(expert_prompt("연결모듈은 유지", "planning", PLANNING))
        self.assertFalse(expert_prompt("수집체계 제외", "collection", COLLECTION))
