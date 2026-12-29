# Integrations

<p align="center">
  <strong>English</strong> · <a href="integrations.ko.md">한국어</a>
</p>

Palamedes is designed to sit upstream of execution agents. The host retains
process lifecycle, credentials, side effects, approval, and delivery authority.

## Integration surfaces

| Surface | Use |
| --- | --- |
| CLI | Local human and agent workflows |
| HTTP API | Language-neutral plan-state access |
| Python client | Typed convenience methods and retry behavior |
| Agent wrapper | Bounded mission drafting and handoff |
| Reference adapters | Experimental host patterns |

## HTTP server

```bash
python3 palamedes_server.py --host 127.0.0.1 --port 8787
```

Read endpoints include `/plan`, `/qa`, `/health`, `/cycle`, `/history`,
`/validate`, and `/tools`. Writes include `/plan`, `/evidence`, `/replan`,
restore operations, and generic tool execution. Safe writes use the current
plan fingerprint to reject stale state.

## Python client

```python
from palamedes_sdk import PalamedesClient

client = PalamedesClient("http://127.0.0.1:8787")
cycle = client.get_cycle(history_limit=5)
updated = client.update_plan({"goal": "Ship a validated agent layer"})
```

The client supports stale-write handling, refresh-and-retry policy, post-write
cycle snapshots, restore flows, idempotency keys, and optional health-gated
writes.

## Host responsibilities

A host should:

1. Supply bounded, provenance-aware context.
2. Keep planning and execution identities separate.
3. Require explicit approval before delivery work.
4. Return observable outcomes without declaring attribution prematurely.
5. Respect fingerprint conflicts and restore lineage.

## Local modules and planning evidence

The [offline example](../examples/verified_planning.py) uses DataGround's capture
verifier and the investment adapter with one synthetic inventory row. Run it from
the Palamedes checkout with Python 3.11+ and the investment dependencies. Adjust
the sibling paths for your checkouts. Only the first Python process imports the
two hosts. The planner uses fixed responses. No model or database is required.

```bash
run="$(mktemp -d)"
PYTHONPATH=.:../dataground/api/app/services:../laplaces-demon/src \
  python3 examples/verified_planning.py collect "$run/observation.json"
PYTHONPATH=. python3 examples/verified_planning.py plan "$run/observation.json" "$run/plan"
python3 palamedes.py planning-verify --mission "$run/plan/mission.json" \
  --generation "$run/plan/generation.json" --receipt "$run/plan/receipt.json"
```

Expect `domains` to list `collection`, `quant`, `planning` in order and `valid` to be
true. The draft lacks a citation. The revision copies the verified statement
and ID into one observed ledger entry. Set `--cutoff 2026-01-03T00:04:59Z` on
`collect` with a fresh output path to test rejection one second before capture.

Each [module](../palamedes_sdk/modules.py) supplies its own techniques, execution
function and verifier. A verifier returns a tuple of evidence IDs or raises an
exception. The host saves receipts in order through `record`. A producer can set
`observation_fields=("evidence_id", "claim")` and call
`outcome.export_observation(parents=receipts[:-1])` to share the ID, statement
and receipts while keeping storage paths and raw rows local. The host must
authorize disclosure of the statement and IDs. The example checks metadata,
leaving verification of raw bytes and producer identity to the host.

For a configured model, pass the observation file to `planning-brief --evidence`.
Use a new `--output` path and save the command's JSON output as the receipt for
`planning-verify`. The model receives the statement during drafting and revision.
Only the exact observation can count as evidence in this mode. Other claims
require a validation probe. Offline verification checks local consistency and
does not grant execution authority.

By default, planning selects up to three local techniques and calls the provider
twice. Add `--expert-domain quant --expert-domain collection` to include those
domains. `--expert-catalog` accepts a trusted UTF-8 TSV with the columns
`domain`, `term`, `cues`, `action`, `check`, `source` in order. Separate cues with
`|`. `--expert-depth 0` disables enrichment. Depths 2, 3 and 4 require 6, 7 and 8
calls in total when a technique matches. One repair and recheck cost two more
calls. Set `--max-calls` to bound the total.

Planning module version 2 stores the model's stage responses in `expert_stages`
and their input and output fingerprints in `expert_review.calls`. The common
request fingerprint is in `expert_review.request_id`. Pass `--mission` to check
the original input. `expert_review.candidates` lists missing terms for each
draft and `selected` identifies the accepted prompt. The verifier can also read
version 1 receipts, which lack per-stage fingerprints. Retaining a term alone
does not show that the plan applies it correctly.

### Checking a licensed source

Before conversion, the Quant module checks the selected artifact, row index,
staging location and time order. A capture with `license_policy` set to
`entitlement:<id>` also requires the investment host's checker and an explicit
purpose. In a host with a registered ledger entry, pass the time of use
separately from the decision cutoff.

```python
from functools import partial
from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
from palamedes_sdk.evidence_modules import capture_to_quant
from investment_intelligence.data_entitlement import require_data_entitlement

use = dict(provider=provider, dataset_id=dataset_id, purpose="automated_research", as_of=use_time)
result = capture_to_quant(
    capture, artifact, row, cutoff=decision_time, verify_link=verify_capture_artifact_link,
    from_capture=DataGroundEvidenceAdapter.from_capture, record=receipts.append,
    use=use, require_entitlement=partial(require_data_entitlement, ledger),
)
```

The checker must return the matching entitlement. A missing, expired or
out-of-scope grant stops conversion. Results produced with this checker stay
local and cannot be exported with `export_observation`. For other policy formats
the host remains responsible for checking use and disclosure.

### Comparing two observations

The [Quant comparison module](../palamedes_sdk/quant_research.py) accepts the
investment host's complete revision history for one metric and subject. In a host
with an `InvestmentLedger`, supply a `resolve(evidence_id)` function that returns
the original pair `(quant_outcome, collection_receipt)`. The dates below match
the [synthetic integration test](../tests/integration_quant_research.py).

```python
from palamedes_sdk.quant_research import (
    compare_quant_observations, comparison_observations, metric_samples_from_ledger,
    verify_quant_comparison,
)

query = dict(metric="stock", subject="COPPER", baseline_at="2026-01-01T00:00:00Z",
             current_at="2026-01-02T00:00:00Z", cutoff="2026-01-03T00:00:00Z")
samples = metric_samples_from_ledger(ledger, resolve, **query)
receipts = []
result = compare_quant_observations(samples, record=receipts.append, **query)
verify_quant_comparison(result, samples, **query)
```

The ledger reader checks the snapshot and both registration times. For a host
without a ledger, pass a sequence of `MetricSample(point.to_dict(), quant_outcome,
collection_receipt)` directly. Supply every revision for both dates. A latest-only
query can hide the earlier value that was actually available.

Each selected revision must have been published and collected by the cutoff.
The two measurements must share a source, unit and currency. `result.output`
contains both observations and the signed difference (current minus baseline)
as a decimal string in the source unit. `result.receipt` records the two evidence
IDs separately. The comparison cannot be exported as a direct observation.
It describes the supplied history and cannot establish that the source is complete.

Supply timestamps with a time zone, such as `2026-01-03T09:00:00+09:00`.
At that cutoff, a revision received at `2026-01-03T00:00:00Z` is eligible.
One received at `2026-01-03T00:00:00.000000001Z` is still in the future.
Palamedes compares all supplied fractional digits. It cannot recover digits
that the host rounded or dropped before recording the timestamp.

### Replay a comparison from a local file

The investment host can save the eligible revisions and the query together.
Use the same `samples` and `query` as above. Prepare a fresh input from the original
history for each cutoff. Keep this file on the host because it can contain storage
locations and source metadata.

```python
from pathlib import Path
from palamedes_sdk.local_files import write_new_json
from palamedes_sdk.quant_research import quant_comparison_input

write_new_json(Path("input.json"), quant_comparison_input(samples, **query))
```

```sh
palamedes quant-compare --input input.json --output report.json
palamedes quant-verify --input input.json --report report.json
```

The first command prints the measurements and saves the comparison with its
receipt. The second recomputes it without a model, database or file reader for
the original captures. It checks consistency with this input. The host must
establish who supplied it and whether the history is complete.

If both source statements may be shared, export them to a new file. The last
command below checks a saved copy against the same calculation.

```sh
palamedes quant-verify --input input.json --report report.json --export-evidence pair.json
palamedes quant-verify --input input.json --report report.json --evidence pair.json
```

Pass only `pair.json` to `planning-brief --evidence`. To check an existing plan,
run `planning-verify` with its generation, receipt and `--evidence pair.json`.
The planner checks the source receipts in order. Different cutoffs can select
the same pair, so keep the Quant input and report to verify the cutoff.
All output paths must be new. Duplicate JSON keys are rejected.

### Citing several sources in a plan

`comparison_observations` replays the comparison with the same cutoff and history.
It returns the original claims for the baseline and current values in that order.
Use the `result`, `samples` and `query` above only if you can share both claims.

```python
from pathlib import Path
from palamedes_sdk.local_files import write_new_json

pair = comparison_observations(result, samples, **query)
write_new_json(Path("observations.json"), pair.to_dict())
```

Pass `evidence=pair` to `generate_planning_brief` or use `--evidence observations.json`
with the CLI. For separate observations, use `--evidence baseline.json --evidence current.json`.
The planner must cite each statement verbatim in its own `observed` item with just its
evidence ID. The packet omits the difference and any interpretation. Planning accepts
up to 24 observations with up to 1,600 characters each for the ID and statement.
The projected list must fit in 96,000 bytes of compact UTF-8 JSON.

Modules that accept an `ObservationSet` declare `consumes_observation_set=True`.
Save `pair.receipts()` as `parents` alongside the consumer receipt. Shared ancestors
appear once. A `palamedes-module/2` receipt binds the statements in `parent_ids` order.
A single source still uses `parent_id`. Planning replay checks the citations against
the receipts. To check the cutoff and arithmetic, run `verify_quant_comparison`
with the original history.

### Sharing module receipts

An observation carries its receipt and the entire chain of parent receipts.
Keep host notes, provider responses and storage paths in a separate local record
keyed by `receipt_id`. An extra field on any receipt stops the handoff. Use the
original receipt emitted by the module when replaying a run.

Both receipt versions require a list of technique names in `terms`. This list
may be empty. The review checks the selection against its original guidance.
A projected observation requires both `observation_fields`
and `observation_id`. Optional `input_checks` contain check names only.
Keep the original 64-character lowercase hexadecimal fingerprints, including
`module_prompt_id` when present. The host must still verify the producer and
approve the contents of identifiers, labels and claims for sharing.

## Custom cognition providers

Provider selection is registry-based. A host can add a provider without
changing the cognition cycle by registering a `ProviderRegistration` before
constructing the CLI parser or calling `provider_from_config`.

```python
from palamedes_chat import (
    ProviderCapability,
    ProviderRegistration,
    register_chat_provider,
)

register_chat_provider(
    ProviderRegistration(
        capability=ProviderCapability(
            name="company-llm",
            transport="internal-gateway",
            default_model="reasoner-v1",
            supports_streaming=True,
            supports_usage=True,
            structured_json_mode="prompt_validated",
            credential_kind="workload_identity",
        ),
        factory=lambda config: CompanyProvider(config),
        health=lambda config: {
            "provider": "company-llm",
            "status": "ok",
            "credential_hint": "workload identity",
        },
    )
)
```

The provider object implements `stream(messages)` and exposes stable
`provider_name`, `model`, and optional `last_usage`. Capability metadata is
discoverable through `provider_capabilities()`. Registration does not grant
tool, delivery, or decision authority; providers only supply bounded cognition
outputs to the existing validators.

## Detailed guides

- [AgentScope integration](integration-agentscope.md)
- [Agent team integration](integration-agent-teams.md)
- [Agents bootstrap](palamedes-agents-bootstrap.md)
- [Agent skills](palamedes-agents-skills.md)
- [Pre-planner contract](palamedes-pre-planner-contract.md)
- [Reference agent patterns](reference-agent-patterns.md)
- [Python SDK](../palamedes_sdk/client.py)
- [TypeScript consumer](../palamedes_reference_consumer.ts)
- [Kernel adapter example](../examples/palamedes_kernel_adapter.py)
- [Planner host example](../examples/palamedes_planner_host.py)

Reference surfaces are experimental unless [STABILITY.md](../STABILITY.md)
states otherwise.
