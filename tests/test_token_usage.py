"""A review-only process can account for usage without loading chat or Planning."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import unittest

import palamedes_chat
import palamedes_sdk
from palamedes_sdk.token_usage import normalize_token_usage


class ProviderUsageTests(unittest.TestCase):
    def test_normalization_aliases_and_invalid_counts(self):
        for data, expected in (
            (dict(input_tokens=0, output_tokens=0), dict(input_tokens=0, output_tokens=0, total_tokens=0)),
            (dict(prompt_tokens=3, completion_tokens=4, cached_input_tokens=2, metadata="private"),
             dict(input_tokens=3, output_tokens=4, cached_input_tokens=2, total_tokens=7)),
            (dict(input_tokens=1, prompt_tokens=5, output_tokens=True, completion_tokens=3, total_tokens=6),
             dict(input_tokens=1, output_tokens=3, total_tokens=6)),
            (dict(input_tokens=-2, prompt_tokens=False, cached_input_tokens=5), dict(cached_input_tokens=5)),
            (dict(total_tokens="6", output_tokens=4.0, input_tokens=None), {}),
            (dict(total_tokens=False, input_tokens=6, completion_tokens=1),
             dict(input_tokens=6, output_tokens=1, total_tokens=7)),
        ):
            saved = deepcopy(data)
            self.assertEqual(normalize_token_usage(data), expected)
            self.assertEqual(palamedes_chat._normalize_token_usage(data), expected)
            self.assertEqual(data, saved)

    def test_loading_hosts_without_chat_planning_or_the_cli(self):
        code = """
import json, sys
sys.path.insert(0, sys.argv[1])
blocked = ('palamedes_chat', 'palamedes_planning_brief', 'palamedes', 'investment_intelligence', 'app')
sys.modules.update(dict.fromkeys(blocked))
from palamedes_observe import fingerprint
from palamedes_sdk.capture_batch import CaptureSubmission
from palamedes_sdk.evidence_modules import collection_module, quant_module
from palamedes_sdk.expert_review import preview_module_prompt
from palamedes_sdk.review_usage import ReviewResponse, prepare_metered_review, summarize_metered_review

def invoke(stage, inputs):
    term, = [row['term'] for row in inputs['guidance']['techniques']]
    output = {'text': 'Verify ' + term}
    if stage == 'D2':
        output = {term: 'Match against source.'}
    elif stage == 'D6':
        output = {'pass': True, 'issues': []}
    return ReviewResponse(output, {'input_tokens': 1, 'output_tokens': 2})

report = {}
for module, text in ((collection_module(None), 'Source Capture'), (quant_module(None), 'Point-in-Time Analysis')):
    preview = preview_module_prompt(module, text, depth=2)
    item = prepare_metered_review(module, text, invoke, expected_preview=preview)
    summary = summarize_metered_review(module, item, expected_usage_id=fingerprint(item.usage))
    report[module.domain] = summary['new']['total_tokens']
assert all(sys.modules.get(name) is None for name in blocked)
print(json.dumps(report))
"""
        source = Path(palamedes_sdk.__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(source)],
                                text=True, check=True, capture_output=True, timeout=20)
        self.assertEqual(json.loads(result.stdout), {"collection": 12, "quant": 12})
