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

### Checking a delivered file

The [host integration test](../tests/integration_stored_capture.py) uses a
temporary directory, DataGround's reader and synthetic data. Use Python 3.11+,
PyMongo and the investment dependencies. Set `PYTHONPATH` to include the
Palamedes checkout, DataGround's `api` and `api/app/services`, and the
investment repository's `src`.

The following example uses a JSON file with registered fields. Supply the
storage connection and field selectors from the host registry. Pass JSON
objects with string IDs and timestamps that include a time zone.

```python
from functools import partial
from app.services.artifact_json_preview import field_selection
from app.services.stored_artifact_reader import ReadBudget, StoredArtifactReader
from capture_evidence_verifier import verify_capture_artifact_link
from investment_intelligence.adapters.dataground import DataGroundEvidenceAdapter
from palamedes_sdk.dataground_artifacts import StoredArtifactCheck, bind_file_delivery
from palamedes_sdk.evidence_modules import capture_to_quant

reader = StoredArtifactReader(connection)
check = StoredArtifactCheck(
    partial(reader.verify, budget=ReadBudget()),
    partial(field_selection, registered_fields),
)
result = capture_to_quant(
    capture, bind_file_delivery(artifact, delivery), row, cutoff=decision_time,
    verify_link=verify_capture_artifact_link, from_capture=DataGroundEvidenceAdapter.from_capture,
    record=receipts.append, stored_artifact=check, capture_record=original_record,
)
```

DataGround hashes the full record before staging. Pass that exact record as
`capture_record` when `content_hash` covers the record. Palamedes verifies its
digest and the selected manifest entry separately. Only the file reference goes
to the link checker, without the record hash. A negative link verdict always
stops conversion. Omit `capture_record` when `content_hash` covers the file itself.

Delivery metadata requires a delivered file with a name, positive byte count,
URI, SHA-256 and `metadata_committed_at`. The reader runs after time and usage
checks. Quant uses the later of collection and delivery commit. For JSON,
register selectors for `symbol`, `claim`, `event_time`, `known_at` and any supplied
value, unit, currency, revision and citation anchor. If the reader cannot verify
the selected row, conversion stops. For other files omit the field selector.

The receipt lists completed `input_checks`. Checking bytes alone cannot confirm
a claim in a document. A field match establishes agreement with the stored
record. It cannot establish the truth of the source. Planning receives no file
previews, storage paths or connection settings through the observation.

### Handling retries in a capture batch

Use a stable record ID within each source and an explicit `row["revision"]` for each
release. All three key fields must be nonempty strings without surrounding spaces.
The batch keeps `source_id`, `record_id` and `revision` separate, so a delimiter in
one field cannot change the others. A correction needs a new revision.

```python
from palamedes_sdk.capture_batch import CaptureSubmission, capture_batch_to_quant

item = CaptureSubmission(record_id, capture, bind_file_delivery(artifact, delivery), row,
                         capture_record=original_record)
batch = capture_batch_to_quant(
    [item, item], cutoff=decision_time, verify_link=verify_capture_artifact_link,
    from_capture=DataGroundEvidenceAdapter.from_capture, record=receipts.append,
    stored_artifact=check,
)
assert len(batch.evidence_ids) == 2 and len(batch.by_evidence) == 1
outcome, source = batch.by_evidence[batch.evidence_ids[0]]
```

The host supplies a finite batch. Exact retries share one verification and
conversion. Count unique results in `by_evidence`. Use `evidence_ids` to match
them to the original input order. Both stay with the host. For a claim approved
for sharing, use `outcome.export_observation(parents=[source])`.

Different content under the same key, including a changed use or capture,
stops the batch before any host calls. Supply `capture_record` and `use` per item
when required. Pass the entitlement checker for the whole batch. A failed check
stops processing and returns no batch. The host retains receipts already recorded.
Each new call repeats the checks, including file access and license validity.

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
