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

Use synchronous callbacks for receipts (`record`), module review checkpoints
(`checkpoint`) and planning checkpoints (`review_checkpoint`). Return `None`
or `True` once the host accepts the write. A callback such as `list.append`
already returns `None`. If the underlying store returns an ID or byte count,
check it in the callback and return `True` on success. Returning `False` or
any other value raises [`RecordRejectedError`](../palamedes_sdk/recording.py).
Exceptions from the store propagate to the caller. If the module already failed
and the host declines its failure receipt, the original error propagates with
the refusal in its `__notes__`.

A rejected receipt stops delivery of the outcome. Earlier writes and completed
calls still count. For example, if collection declines the first receipt, Quant
never converts that row. A refused checkpoint stops the review before another
model call. Resume from the last checkpoint the host actually saved and include
the failed attempt in your cost accounting. A successful callback alone cannot
prove that a host will retain the data after a restart.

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

Python callers can pass `supporting_domains=("quant", "collection")` directly
to `generate_planning_brief`. An explicit `techniques` tuple replaces the
defaults. Pass an empty tuple to use no techniques.

With both domains enabled, “Keep the backtest and source capture. Review the
decision gate.” selects only `Decision Gate`. If you drop the second sentence,
no techniques match. Even at depth 4, Planning makes just two calls for the
draft and revision. Other modules make no prompt review calls.

“Don’t add technical terms. Review the backtest.” skips the extra review even
if the mission still lists hypotheses and a success signal. “Stop reviewing
the backtest and verify data lineage.” selects only `Data Lineage`. A condition
such as “Stop here if the backtest fails.” keeps the backtest technique.
These rules affect prompt review. The host handles cancellation of planning
or work already in progress.

With both domains enabled, “Check citation accuracy, data vintages and row-level
validation.” suggests three techniques. Each host still needs to run its own checks.

| Technique | What to verify |
| --- | --- |
| Planning · [Citation Verification](../palamedes_sdk/modules.py) | Compare the statement, evidence ID and ordered source receipts with an independent copy. Assess the conclusion separately. |
| Quant · [Data Vintage](../palamedes_sdk/quant_research.py) | Distinguish releases of the same observation. Check publication and collection times against the cutoff. When using a ledger, also check registration time. |
| Collection · [Row-Level Validation](../palamedes_sdk/dataground_artifacts.py) | Compare registered fields at the specified record index with the ingested row. A file check alone leaves the row unverified. |

For this request, `--expert-depth 2 --expert-term-limit 2` takes at least seven
calls, including `D2b` to narrow the three candidates. “Defer citation verification.
Check data vintages and row-level validation.” leaves two candidates and takes
at least six calls. “Do not postpone the backtest.” keeps the backtest in scope.
After upgrading, rerun `prompt-preview` to check the terms and call budget. Keep
the original catalog and selection rules to replay a saved module review.

The selector checks for list punctuation, conjunctions and instructions within
192 characters of each cue. For long requests, put each preservation rule in
`constraints` and list out-of-scope items separately in `non_goals`. If the
selected guidance changes, start a fresh review.

Planning also recognizes two pairs of mission fields. A consequential choice
with a success signal suggests a decision gate. A next probe with falsifiers
or hypotheses suggests a validation probe. The technique's `source_fields`
lists the field names. For example, `["next_probe", "falsifiers"]` tells the
planner what to test and what would count against it. The selector never
uses evidence or context to add techniques. Non-goals and explicit restrictions
can suppress a match. Pass `--mission` to `planning-verify` to recheck these
field associations. A match can trigger extra calls at depths 2 through 4.

For saved results with `source_fields`, `planning-verify --mission` checks
whether current rules allow the recorded association. A rule change can
invalidate that association even if the receipt still matches the result.
Keep the original record and run `prompt-preview` with the same mission and
options to inspect the selection and any exclusions.

### Running DataGround and Quant separately

The same example can load the DataGround verifier in one process and the
investment adapter in another. Both processes can access a private directory
of synthetic records. Planning needs only the approved observation.

```bash
run="$(mktemp -d)"
PYTHONPATH=.:../dataground/api/app/services \
  python3 examples/verified_planning.py capture "$run/private" "$run/ref.json"
PYTHONPATH=.:../laplaces-demon/src \
  python3 examples/verified_planning.py quant "$run/private" "$run/ref.json" "$run/observation.json"
PYTHONPATH=. python3 examples/verified_planning.py plan "$run/observation.json" "$run/plan"
python3 palamedes.py planning-verify --mission "$run/plan/mission.json" \
  --generation "$run/plan/generation.json" --receipt "$run/plan/receipt.json" \
  --evidence "$run/observation.json" --evidence-from quant 2
```

The [reference API](../palamedes_sdk/capture_reference.py) keeps the row,
storage URI and verification report out of `ref.json`. The file contains the
contract `palamedes-capture-reference/1` and a fingerprint of the contract,
collection receipt ID and row. A reference grants no access. The host must
authorize retention before saving and authorize each lookup before returning
data. Never use the example's directory as a store for restricted records.

* `capture_for_quant` checks the link and row. The host's
  `store(reference_id, source, row)` saves the private snapshot and returns
  `None` or `True`. The collection receipt covers the link only. If the store
  fails, the caller gets no reference.
* `quant_from_reference` calls `resolve(reference_id)` to obtain a
  `(source, row)` tuple. A missing or mismatched reference stops here, before
  Quant runs. The result is a pair of the Quant outcome and collection receipt.
  Pass `use`, `require_entitlement` and `stored_artifact` as in `capture_to_quant`.
  Every use checks the cutoff and any applicable grant and stored file.

A full-output consumer can set `Module.check_parent(receipt, output)` to
compare private copies after the source policy passes. Return `None` or
`True` to accept. Quant checks the collection root, evidence IDs, report,
record checks and file metadata before any reader or adapter call. Consumers
of observations cannot register this callback.

### Use a separate review on each capture host

Run `preview_module_prompt` and `prepare_module_prompt` on each host. Use
`collection_module(verify_link)` on the first host and
`quant_module(from_capture, stored_artifact=check)` on the second. Only
`message` crosses the boundary. Here `check` is the file checker registered by
the Quant host. If you supplied a custom `selection`, pass the same context
as the fourth argument to `ModuleReview`.

```python
from palamedes_sdk.capture_reference import capture_for_quant, quant_from_reference
from palamedes_sdk.expert_review import ModuleReview

collection_review = ModuleReview(collect_request, collect_packet, collect_preview)
message = capture_for_quant(
    capture, artifact, row, verify_link=verify_link, record=record_collection,
    store=store, collection_review=collection_review,
)

quant_review = ModuleReview(quant_request, quant_packet, quant_preview)
result, parent = quant_from_reference(
    message, resolve=resolve, cutoff=cutoff, from_capture=from_capture,
    record=record_quant, quant_review=quant_review, stored_artifact=check,
)
```

For a single host, pass `collection_review`, `quant_review` or both to
`capture_to_quant` or `capture_batch_to_quant`. The SDK checks the supplied
reviews before resolving a reference or iterating the batch. A failure here
produces no host calls or receipts. Each row uses the same snapshot of the
batch reviews.

Keep review inputs on their respective hosts. Changing the collection review
changes the collection receipt and reference ID. Changing the Quant review
leaves the reference intact. Each use still checks any required entitlement
and stored file. Sharing an observation with a model requires separate permission.

### Choosing which producer versions to accept

To accept only observations from Quant 2 and 3, pass
`--evidence-from quant 2 --evidence-from quant 3` to `prompt-preview`, `planning-brief` and
`planning-verify`. This requires at least one observation. Every direct producer
must match an allowed domain and version exactly. The chain check still covers
earlier collection receipts without requiring them on this list. An incompatible
source stops planning before model calls or review resumption.

```python
from palamedes_sdk.modules import SourcePolicy

policy = SourcePolicy((("quant", "2"), ("quant", "3")))
```

In Python, pass `source_policy=policy` to `Module`, `preview_planning_prompt`, `generate_planning_brief` or
`verify_planning_generation`. Supply the trusted list again when verifying.
The planning summary includes `source_policy_checked` only when that run checked
the list. The host still verifies producer identity and permission to share.

Listing collection and Quant allows either to supply the evidence. To require a
direct observation from each, set `required_domains`.

```python
policy = SourcePolicy(
    (("collection", "storage-reconciliation/1"), ("quant", "2"), ("quant", "3")),
    required_domains=("collection", "quant"),
)
```

This policy requires a storage assessment and at least one observation from
Quant 2 or 3. The collection receipt behind a Quant row cannot satisfy the
storage requirement. Changing the required domains invalidates a saved preview
when using `--expect-preview`. During replay, the verifying host supplies its
own requirements, so it can apply stricter checks to an older plan.

The built-in Quant converter accepts collection version 1. Comparisons check
the recorded input checks against Quant version 2 for rows or version 3 for
verified stored files. Replay does not reopen those files.

### Requiring a check on every cited row

Quant 3 can verify a stored file without checking a JSON row. To require a
comparison of the registered fields at the recorded row index, preview the
observation with both options below.

```sh
python3 palamedes.py prompt-preview --mission mission.json --evidence row.json \
  --evidence-from quant 3 \
  --require-evidence-check quant registered_fields_at_stored_record_index
```

Pass both options to `planning-brief` and `planning-verify` as well. The policy
requires at least one direct Quant 3 observation. Every cited Quant receipt
must list this check in `input_checks`. A file integrity check alone fails.
Checks on another row or an earlier collection receipt cannot satisfy the rule.

```python
from palamedes_sdk.modules import SourcePolicy

policy = SourcePolicy(
    (("quant", "3"),),
    required_checks=(("quant", "registered_fields_at_stored_record_index"),),
)
```

Repeat the option for each distinct domain and check pair. Each domain needs
an allowed version in `--evidence-from`. Adding or removing a check changes
the policy ID, so generate a fresh preview. Policies without required checks
retain their existing IDs. Replay checks the saved receipts. To verify the
file as it exists today, run the check again at the source.

### Checking evidence before another module runs

Use `evidence-verify` to check incoming observations against their receipt
chains without a mission or a generated plan. This example requires a Quant 3
receipt that records a comparison with the original row.

```sh
python3 -m palamedes evidence-verify --evidence row.json --evidence-from quant 3 \
  --require-evidence-check quant registered_fields_at_stored_record_index
```

- Pass an observation, an observation set or a local module outcome with
  `--evidence`. Repeat it in file order. Observations within a set retain their
  order. Share only approved observations outside the producing host.
- To detect a substitution by another valid result from the same module,
  supply `--expect-receipt-id` once per direct observation, in order. Use
  `receipt_id` values from an independent trusted record. Copying IDs from the
  file being checked cannot detect a replacement.
- The default report gives direct and ancestor counts and check results.
  Omitting the policy or the IDs leaves `source_policy_checked` or
  `receipt_ids_checked` false, respectively. Add `--evidence-summary` for
  producer names, versions and check labels. The summary sets
  `supplied_evidence_checked` to false because there is no consumer result to compare.

In Python, pass an `Observation` or `ObservationSet` to
`palamedes_sdk.modules.verify_observations`. Use `source_policy` and
`expected_receipt_ids` to check the policy and trusted IDs. This step neither
authenticates the issuer nor repeats the producer's file checks.

When Planning uses the observations, pass the same `--evidence` files, policy
and ordered `--expect-receipt-id` list to `prompt-preview`, `planning-brief`
and `planning-verify`. Each command checks the copy it reads. This catches a
replacement after the first check. The IDs require evidence files and leave
the preview and receipt formats unchanged.

### Inspecting the checks behind a citation

Two receipts can support the same statement with different checks. Add
`--evidence-summary` to `planning-verify` to list each direct producer, version
and check in citation order under `evidence_summary.direct_sources`. If generation
used a preview, also supply the original file with `--expect-preview`.

```sh
python3 palamedes.py planning-verify --mission mission.json --generation generation.json \
  --receipt receipt.json --evidence row.json --evidence-from quant 3 \
  --require-evidence-check quant registered_fields_at_stored_record_index --evidence-summary
```

- `input_checks` lists checks the producer recorded. An empty list means the receipt names no checks.
- `required_checks` lists the checks this verification requires for that producer.
  The command above requires a row comparison. A file-only receipt fails verification and yields no summary.
- `ancestor_count` counts distinct upstream receipts after excluding direct citations.
  Shared ancestors count once.
- `supplied_evidence_checked` indicates whether the verifier compared separate evidence.
  `source_policy_checked` indicates whether it applied a source policy.
  `producer_checks_repeated` is `false` because replay does not run the producer's checks again.

In the core, `verify_parent_observations` returns the summary when called with
`include_evidence_summary=True`. Its default return value remains `None`.
With the same option, `verify_planning_generation` adds `evidence_summary` to its
report. The summary omits observation text and identifiers. Review the producer
names, versions and check labels before sharing the report.

### Replaying planning inputs and host decisions

If planning used a context file, supply the same file during verification.

```bash
python3 -m palamedes planning-verify --mission mission.json \
  --generation generation.json --receipt receipt.json --context-file context.txt
```

If the host retained the original evidence, pass it to `planning-verify --evidence`
or use `expected_evidence` in Python. Here `saved_observations` holds the storage
assessment and Quant observation in their original order. Read `summary` from
the planning receipt file. Use the policy above that requires both domains.

```python
from palamedes_planning_brief import verify_planning_generation
from palamedes_sdk.modules import ObservationSet

original = ObservationSet.from_dict(saved_observations)
report = verify_planning_generation(
    generation, summary["receipt"], summary["receipt_id"],
    parents=summary["parents"], mission_record=mission,
    expected_evidence=original, source_policy=policy,
)
assert report["evidence_checked"] and report["source_policy_checked"]
```

For one source, pass an `Observation` or a locally retained `Outcome`. Other
modules can pass the same argument to `verify_parent_observations`. A different
receipt or input order stops replay before host assessment, even when the text
and evidence ID match. The report omits `evidence_checked` if the caller supplied
no independent copy. Replay does not reopen files or recheck current licenses.

`valid` and `structurally_valid` concern the structure and consistency of the
stored result. New generations include `planning_inputs` with the context
fingerprint, stage, scale, review depth and call limit. `inputs_checked` is true
only when the verifier reconstructs the input fingerprint from the original
mission, context, settings and observations. An empty context needs no file.
Older generations without this record return `inputs_checked: false`.

A host decision adds `actionable`, `decision`, `reason_codes` and `overall_valid`.
A structurally valid plan can still have `decision: reject` and
`overall_valid: false`. The four fields are absent if the host did not assess
actionability. No result grants authority to execute.

Python hosts can pass the same trusted local function as `assess` to both
`generate_planning_brief` and `verify_planning_generation`. It receives a copy
of the validated final brief and the original context. An acceptance returns
`{"actionable": true, "decision": "accept", "reason_codes": []}`.
A rejection sets `actionable` to false and `decision` to `reject`, with at least
one reason code. Return only shareable details. The generation retains the
entire assessment in `reality_validation`.

Verification with the original inputs and callback reruns the assessment and
compares the entire result. Check `assessment_rechecked` to see whether the host
ran it again. The default CLI reads the recorded decision. Verify the identity
of external producers and the trustworthiness of their sources separately.

### Reviewing an existing workspace plan

Run `python3 -m palamedes prompt-preview --plan-file .palamedes/plan.json` to
read a current plan with a non-empty goal. The path is relative to the command's
working directory. The command leaves the workspace untouched, skips migration
and includes an `input_id` automatically. Use the same `--plan-file` with
`planning-brief --expect-preview` and `planning-verify`.

The adapter sends only populated planning fields to the model during generation.
Review their contents before sharing them. They are `goal`, `success_metric`,
`selected_option`, `constraints`, `non_goals`, `definition_of_done`, `deadline`,
`planning_horizon`, `review_cadence` and `phase_plan`. Supply verified observations
separately with `--evidence`. The local fingerprint covers the entire plan except
`updated_at`. If even a private note changes, preview again and start a fresh review.
Python hosts can use `planning_mission_from_plan(plan)` from `palamedes_sdk.plan_mission`.

Use `--mission` for a selected mission or a planner handoff containing required
exclusions absent from the plan. It can send the entire supplied object to the
model. Keep workspace snapshots out of that option. A plan alone establishes
neither approval nor permission to execute.

### Previewing techniques and call limits

Use `prompt-preview` to inspect a fresh request before contacting a provider.
Planning reads a mission JSON file. Other modules read the UTF-8 text the host
has chosen for review. The report lists actions, checks, sources and call limits.

```bash
run="$(mktemp -d)"
printf '%s' '{"mission":"Define a decision gate for source capture in a backtest."}' > "$run/mission.json"
python3 -m palamedes prompt-preview --mission "$run/mission.json" \
  --expert-domain collection --expert-domain quant --expert-depth 2 --max-calls 7

printf '%s' 'Review source capture in a backtest.' > "$run/request.txt"
python3 -m palamedes prompt-preview --module collection --request-file "$run/request.txt"
python3 -m palamedes prompt-preview --module quant --request-file "$run/request.txt" --expert-depth 3
```

The first example needs four review calls plus two for the draft and revision.
A limit of seven covers the minimum of six. A repair and recheck bring the total
to eight, so `calls.can_cover_repair` is false. It is null when there is no repair
stage. The command prints a report even if the limit is too low. Check
`calls.can_start` for the budget decision. Pass `--resume-review` to check
saved stages too. The preview makes no model requests.

The other two examples use only the selected module's techniques. For a custom
domain, pass its name to `--module` and its trusted TSV to `--expert-catalog`.
In Python, `palamedes_sdk.expert_review.preview_module_prompt` accepts a module
or a `palamedes_sdk.expert_prompt.PromptProfile`. Use `reserved_calls` to account
for any provider calls the host needs after review. Planning callers should use
`palamedes_planning_brief.preview_planning_prompt`, which reserves two.

Both functions work offline. Compare `request_id` and `guidance_id` with the
receipt after execution. The report omits the request text and includes actions,
checks and sources from the selected techniques.

### Planning with the evidence you previewed

If you exported `pair.json` with `quant-verify --export-evidence`, check it
alongside the mission. This example accepts Quant 2. If Quant 3 checked the
stored files, use version 3 in all three commands below.

```bash
python3 -m palamedes prompt-preview --mission "$run/mission.json" \
  --evidence pair.json --evidence-from quant 2 > "$run/preview.json"
```

The preview checks receipt chains, ordered observations, duplicate identifiers,
size limits and allowed versions. `source_count` counts observations. `input_id`
covers the mission, context, planning options and projected observations.
Compare `parent_id` or `parent_ids` to distinguish identical observations from
different producers. The preview omits observation text and input file paths.

For a mission without evidence or additional planning options, use
`prompt-preview --bind-inputs` or `preview_planning_prompt(mission, bind_inputs=True)`.
The default technique preview has no input fingerprint and cannot guard a run.

The next command calls a model. With `--expect-preview`, it first recomputes the
preview and stops if inputs, direct producers, the allowlist, selected guidance
or budget changed. Repeat any `--context-file`, `--plan-scale` and `--planning-stage`
options from the preview. The host remains responsible for checking the original
files and authenticating producers.

```bash
python3 -m palamedes planning-brief --mission "$run/mission.json" \
  --evidence pair.json --evidence-from quant 2 --expect-preview "$run/preview.json" \
  --output "$run/brief.json" > "$run/receipt.json"
```

With `--expect-preview`, the generation and CLI summary include
`planning_preview_id`, a fingerprint of the complete preview. The receiving
host can check its own trusted copy offline without the model or the catalog.

```bash
python3 -m palamedes planning-verify --mission "$run/mission.json" \
  --evidence pair.json --evidence-from quant 2 --expect-preview "$run/preview.json" \
  --generation "$run/brief.json" --receipt "$run/receipt.json" --review-summary
```

Use the original mission or plan and repeat any context, source policy and
`--expect-context-binding` options. The verifier sets `preview_checked` to true
after matching the preview fingerprint, inputs, guidance and direct sources.
With this flag it rejects older generations that lack the fingerprint. Without
the flag it runs the usual checks and omits `preview_checked`. This comparison
cannot authenticate the producer or show what the current catalog would select.

In Python, pass `expected_preview=preview` to `generate_planning_brief` and
`verify_planning_generation`. Verify against the receiving host's trusted copy.

### Combining shared and module catalogs

Run the `expert-catalog` command below to list the built-in techniques and counts by domain for your installation.
For instance, Planning can compare alternatives with [Decision Analysis](https://www.nasa.gov/reference/6-8-decision-analysis/).
Quant can check training and forecast windows with [Time Series Cross-Validation](https://otexts.com/fpp3/toolbox.html#sec-tscv).
For precision errors, use [Decimal Arithmetic](https://docs.python.org/3/library/decimal.html)
to check the difference and its sign.
Collection can compare file bytes with the original [fixity record](https://www.dpconline.org/handbook/technical-solutions-and-tools/fixity-and-checksums)
and [identify duplicate deliveries](https://spark.apache.org/docs/latest/streaming/apis-on-dataframes-and-datasets.html#streaming-deduplication)
without dropping corrections. The selected instructions describe what to check.
The host still runs each check.

Pass a trusted TSV for each catalog to `prompt-preview` or `planning-brief`.

```bash
python3 -m palamedes prompt-preview --mission mission.json \
  --expert-domain quant --expert-domain collection \
  --expert-catalog shared.tsv --expert-catalog research.tsv
```

Domain names and versions are case-sensitive and preserve internal spaces.
`Module` rejects leading and trailing whitespace at registration. Existing
receipts retain their original spelling. A policy with a trimmed name or
version will reject a receipt that includes surrounding whitespace.

In the [custom domain example](../tests/test_custom_module.py), the `audit`
host checks for duplicate IDs in each list and counts missing records.
Planning accepts the count only from `audit` version `1` with a recorded
`unique_ids` check. The individual IDs stay on the host. Run the example
offline from the repository root.

```sh
python3 -m unittest discover -s tests -p test_custom_module.py
```

Only selected domains participate. Technique names ignore case and spacing for collision
checks. Across catalogs, repeated entries must agree exactly on the domain,
term spelling, action, check and source. They may add cues. Each technique
then occupies one candidate slot. A conflict stops the request before any model
call. Keep each domain and term pair unique within a file. Depth 0 skips the files.

To use the same table on several hosts, export a new TSV with `expert-catalog`.

```bash
work="$(mktemp -d)"
python3 -m palamedes expert-catalog --domain planning --domain quant --domain collection \
  --output "$work/modules.tsv"
python3 -m palamedes prompt-preview --mission mission.json \
  --expert-domain quant --expert-domain collection --expert-catalog "$work/modules.tsv"
```

Add `--expert-catalog shared.tsv` to the export command to include trusted
techniques and aliases. Omit `--domain` to include every built-in and supplied
domain. The exporter reads the table back to check its entries and order,
creates the file exclusively and reports per-domain counts and the SHA-256
digest of the file. Review the contents and sources before sharing.

If your `expert-terminology` installation supports `--table`, run
`terms.py --table "$work/modules.tsv" --check` and use the same path for
lookup. The skill reads only that table. Include any shared techniques you
need at export time. Palamedes merges imported tables with module defaults.

To share these rules with a standalone skill, bundle
[term_matching.py](../palamedes_sdk/term_matching.py) and call
`select_techniques(request, rows)`. It uses only the Python standard library.
Pass rows from allowed domains with `domain`, `term` and `cues` attributes.
By default the matcher returns up to three rows, giving each domain a slot before repeats.
For example, `Skip scenario probabilities and verify the checksum` selects only
Fixity Check. To compare results, use the same matcher version, catalog, row
order and domains. Structured Planning fields and restrictions can also affect
selection. The SDK does not load local skills automatically.

### Checking a frozen scenario forecast

Quant uses the [full Brier score](https://scikit-learn.org/stable/modules/generated/sklearn.metrics.brier_score_loss.html)
over all scenarios, including a pair of complementary outcomes. When the observed
event had probability 0.8, its squared error is 0.04. The other event contributes
another 0.04. The full score is 0.08 on a scale of 0 to 2. Keep averages on the same scale.

Run this synthetic example in a host with the investment package installed.

```python
from investment_intelligence.evaluation import score_scenarios
from palamedes_sdk.modules import run_module
from palamedes_sdk.quant_predictions import scenario_score_module

inputs = {
    "hypothesis": {"hypothesis_id": "h1", "scenarios": [
        {"name": "up", "probability": 0.8}, {"name": "down", "probability": 0.2},
    ]},
    "decision": {"hypothesis_id": "h1", "decision_id": "d1"},
    "evaluation": {"hypothesis_id": "h1", "decision_id": "d1",
                   "realized_scenario": "up", "brier_score": 0.08},
}
receipts = []
result = run_module(scenario_score_module(score_scenarios), "Check scenario probabilities.",
                    inputs, record=receipts.append)
report = result.checked_output("quant")
assert round(report["brier_score"], 2) == 0.08
```

Supply the original hypothesis, decision and evaluation as dictionaries. Use
`evaluation=None` for pending forecasts. They get no score and skip the host scorer.
Quant requires two or more distinct scenario names and checks the sum of the
probabilities within 0.000001 of one. It checks both the recorded score and the
host calculation against the full sum before issuing a verified receipt.
The host owns record provenance and timing. This check cannot export a score as a
source observation or issue an order.

### Reviewing prediction decisions at a cutoff

The host supplies its investment `ledger`, a nonempty list of distinct `decision_ids`
and an ISO timestamp `cutoff` with a time zone. The report follows the supplied order.

```python
from investment_intelligence.evaluation import score_scenarios
from palamedes_sdk.modules import run_module
from palamedes_sdk.quant_scorecard import prediction_scorecard_module, verify_prediction_scorecard

module = prediction_scorecard_module(ledger, score_scenarios)
inputs = {"decision_ids": decision_ids, "cutoff": cutoff}
request = "Check scenario probabilities using Point-in-Time Analysis."
receipts = []
result = run_module(module, request, inputs, record=receipts.append)
verify_prediction_scorecard(result, ledger, request, inputs)
report = result.checked_output("quant")
print(report["counts"], report["mean_brier_score"])
```

The module checks the ledger count and head, reads the selected records and repeats
the check after scoring. Both event registration and the relevant observation or
evaluation time must fall at or before the cutoff. A later evaluation leaves an
earlier report unchanged. A missing decision, two terminal outcomes for one
decision or a change to selected records during scoring prevents publication.

Only `resolved` decisions count toward the mean. With none, the mean is `None`.
The report counts `pending`, `cancelled` and `unable` separately. The copper
commitment must match the hypothesis probabilities. Its specialized copy of
`prediction.evaluated` does not add a second score. A conflicting copy fails verification.

For a reviewed request, pass the same `prepared_prompt` to both calls. Offline
verification rereads the ledger without calling the host scorer or a model.
The host decides which records the caller may read. The report checks the
recorded classification and score for consistency. It does not establish that
the original outcome label is correct or the sample is representative.

### Reviewing a recurring failure

For duplicate deliveries, a diagnostic review can ask how to distinguish a retry
from a corrected record. Preview the stages and budget without calling a model.

```bash
printf '%s\n' 'Investigate duplicate ingestion after a retry' |
  python3 -m palamedes prompt-preview --module collection --request-file /dev/stdin \
    --expert-depth 3 --expert-diagnostic
```

Use `--expert-diagnostic` with depth 2, 3 or 4 on `planning-brief` as well.
The reviewer separates observations from hypotheses and asks for controls and
tests that could disprove each cause. For change requests, it distinguishes a
workaround from recovery and checks rollback and regression coverage. This
uses the same call budget as an ordinary review at that depth. A request
without matching techniques skips review.

Pass `diagnostic=True` to module preview and preparation, or
`expert_diagnostic=True` to planning. Resume with the same setting.
`diagnostic_reviewed` appears only when the planning prompt passed diagnostic
review. The host still needs to test the cause and verify recovery.

### Reviewing a second candidate

Use `--expert-full` with `--expert-depth` 2, 3 or 4 on `prompt-preview` and
`planning-brief` when you need to check both candidates. By default a passing
first prompt ends review. With this option, the model revises it at `D7` and
evaluates the revision at `D6b` even when `D6` passed. A candidate must pass
the evaluation and contain every selected term. Use the revision if it passes,
or keep the first prompt if only it passed. Two failures stop generation.
A missing or malformed evaluation leaves the review incomplete.

For a matching request at depth 2 without a shortlist step, full review takes
six calls. Planning needs eight in total, including the draft and revision.
The preview includes both rounds in `review_stages` and `calls.minimum`.
With no matching techniques the review is skipped. Resume with the same
setting. In Python pass `full=True` to the shared review functions or
`expert_full=True` to planning. Check `full_reviewed` and `selected_stage`
in the planning result summary. Model verdicts only assess the prompt.

### Limiting the number of techniques

`--expert-candidate-limit` caps the number of local matches. The default is
three. `--expert-term-limit` caps the final selection during model review.
Use positive integers. Widening the local search preserves exclusions and
the order of the original matches. It never fills unused slots.

```sh
work="$(mktemp -d)"
printf '%s' '백테스트와 시계열 교차 검증, 확률 예측과 수치 정밀도 오류를 검토해' > "$work/request.txt"
python3 -m palamedes prompt-preview --module quant --request-file "$work/request.txt" \
  --expert-candidate-limit 6 --expert-depth 2 --expert-term-limit 2
```

This request matches four Quant techniques. A review maps all four at `D2`
and keeps up to two at `D2b`, for five calls or seven with a repair. The
preview makes no model calls. Changing either limit invalidates a checkpoint
even if the same terms match.

Use the same `expert_candidate_limit` when previewing and generating a plan.
For other modules, pass `SelectionContext(candidate_limit=6)` as `selection`
through preview, review, execution and verification. For local matching,
call `select_techniques(request, rows, candidate_limit=6)`. If the installed
skill supports it, use `terms.py --candidate-limit 6` with the same table.

Add `--expert-term-limit 1` to the first preview example to select one of the
three candidates at `D2b`. At depth 2, planning then takes seven calls, or nine
with a repair. The preview lists the candidates and stages without running them.

Use the same option on `planning-brief` with a positive integer and depth 2–4.
Omitting the limit or matching at most that many candidates skips the selection
call. Local matching returns at most three techniques by default. In Python, use
`expert_term_limit` for planning and `term_limit` for the shared review functions.
A host should return a `D2b` response such as `{"terms": ["Point-in-Time Analysis"]}`.
Choose one or more distinct candidate names up to the limit, with exact spelling.
Subsequent stages use the original ranking and the selected terms' meanings from `D2`.

`receipt.terms` lists the initial candidates. For a review with a limit, check
`reviewed_terms` in the planning and verification summaries. After `D2b`, the
generation retains all candidates in `expert_candidates`. The draft and revision
use the shortlist in `expert_prompt.techniques`. Changing the limit requires a
fresh review. With `D2b` at depth 2, the first evaluation file is `05-D6.json`.

### Limiting attempts across retries

`--max-calls` counts completed review stages and the two planning calls.
To include failed attempts across restarts, set a separate limit. These
commands create a private file and inspect it without calling a provider.

```sh
python3 -m palamedes attempt-budget --file attempts.jsonl --create 7
python3 -m palamedes attempt-budget --file attempts.jsonl
```

Add `--attempt-budget attempts.jsonl` to `planning-brief`. Use the same file
when resuming. Suppose a plan needs four review stages and two planning calls.
If the connection drops during D2, two attempts have been spent. Reusing D1
leaves five calls to make. If D6 requests repairs, the host checks that it has
room for D7, D6b, drafting and revision before starting D7.

Collection, Quant and Planning can share a limit by using the same file.
The host supplies `module`, `request`, `invoke` and its approved `preview`.

```python
from palamedes_sdk.attempt_budget import open_attempt_budget
from palamedes_sdk.review_usage import prepare_metered_review

with open_attempt_budget("attempts.jsonl") as reserve:
    result = prepare_metered_review(
        module, request, invoke, expected_preview=preview, reserve_attempt=reserve,
    )
```

- `prepare_module_prompt`, `run_prompt_review` and `generate_planning_brief` also
  accept `reserve_attempt`. Reusing a saved stage costs no attempts.
- The host records each attempt before calling the provider. Invalid responses
  and rejected checkpoint writes leave that record in place. A process can
  stop after recording an attempt but before the request reaches the provider.
  Check provider records for billing and internal retries.
- Keep the file on a trusted local filesystem. The writer locks it throughout
  the operation. Manual edits or restoring an older copy can change the balance.
  Entries contain only the sequence number, domain, stage and required call
  count. The journal grants no execution authority.
- To coordinate multiple machines, supply a synchronous callback backed by the
  host's store. It receives a dictionary with `domain`, `stage` and `minimum_calls`.
  The minimum includes this attempt, remaining required stages and reserved calls.
  In one transaction, check that the remaining balance covers the minimum and
  debit **one** attempt. Return `True` or `None` on success and `False` to refuse.

### Resuming a planning review

Pass `--review-checkpoints <new-directory>` and `--expert-depth` 2, 3 or 4 to
`planning-brief`. The request must match a technique. If a depth 2 run stopped
after its first evaluation, pass `--resume-review <directory>/04-D6.json` with
the same inputs and model. To save later stages, choose a new directory.

Each private checkpoint contains validated responses and usage through that
stage. Responses may quote the mission. Start over if the mission, context,
sources, planning stage, scale, model, selected guidance or review instructions
change. Drafting and revision always run again. `call_count` includes the reused
calls. Check `review_resume.reused_calls` and `review_resume.new_calls` for the
breakdown. Check provider records for billed attempts that produced no response
or a malformed response.

Pass the checkpoint to `prompt-preview` to estimate the remaining calls. This
example assumes the default provider settings and a depth 2 review that stopped
after D6. Repeat any provider, model and endpoint options from the original run.

```sh
python3 -m palamedes prompt-preview --mission mission.json --expert-depth 2 \
  --resume-review review/04-D6.json --max-calls 7
```

| D6 result | Reused | Pending review | New calls including planning | Minimum total | Can resume with a cap of 7 |
| --- | ---: | --- | ---: | ---: | --- |
| Passed | 4 | None | 2 | 6 | Yes |
| Repair needed | 4 | D7, D6b | 4 | 8 | No |

`calls.minimum` and `calls.with_repair` include the reused calls. In
`review_resume`, check `reused_stages`, `pending_stages` and `optional_stages`
to see which review steps remain. The last group depends on the first verdict.
`minimum_new_calls` and `maximum_new_calls` include drafting and revision.
You can inspect the cost before raising the cap. Preview again if you change it.

When passing a resume preview to `planning-brief --expect-preview`, supply the
same `--resume-review` checkpoint. A different or missing checkpoint stops the
run. A fresh preview leaves checkpoint choice open. In Python, supply both
`resume_review` and `provider` to `preview_planning_prompt`. It compares the
provider settings and replays the saved stages locally.

### Reviewing a request for another module

To select a specific version for a fresh collection, Quant or custom review,
add `--module-version`. This example uses Quant 3 to check a stored file.
Use Quant 2 for curated rows.

```sh
python3 -m palamedes prompt-preview --module quant --module-version 3 --expert-depth 2 --request-file request.txt
```

The CLI records your choice in `module_version` without contacting the host.
Pass this preview as `expected_preview` when preparing and applying the review.
A host running a different version rejects the preview before the first review
call. Existing previews without a version still work. Use `--evidence-from`
to constrain the versions of incoming evidence in Planning.

To resume, specify `--resume-review` and the original `--module-version` in the CLI.
In the SDK, use `preview_module_prompt(module, request, depth=2, resume=saved[-1])`.
Resume previews still check the version through the saved checkpoint. Include
the exact request text, down to the final newline.

Supply a request the host can share. The host's `invoke(stage, payload)` must
use a fresh context for each stage and return a JSON object. The collection
host supplies `verify_link`, `capture` and `artifact`.

```python
from palamedes_sdk.evidence_modules import collection_module
from palamedes_sdk.expert_review import prepare_module_prompt, preview_module_prompt, verify_module_prompt
from palamedes_sdk.modules import run_module

module = collection_module(verify_link)
request = "Check the Source Capture."
saved, receipts = [], []
preview = preview_module_prompt(module, request, depth=2, max_calls=6, module_version="1")
packet = prepare_module_prompt(module, request, invoke, depth=2, max_calls=6,
                               expected_preview=preview, checkpoint=saved.append)
outcome = run_module(module, request, {"capture": capture, "artifact": artifact},
                     record=receipts.append, prepared_prompt=packet, expected_preview=preview)
verify_module_prompt(module, request, packet, expected_preview=preview, outcome=outcome)
```

Collection and Quant hosts keep their own copy of the agreed preview.
`prepare_module_prompt` checks the request, guidance and budget before review.
If the host reserves calls for later work, pass the same `reserved_calls` when
previewing and preparing the prompt.

Passing `expected_preview` to `run_module` requires a reviewed packet. The SDK
replays the stages before host input checks or file reads. With six calls
allowed and two reserved, a four-stage review fits. A repair and recheck
would exceed the limit. A resume preview also requires the exact inputs and
responses through the checkpoint. This check cannot establish retry costs
or when the host resumed.

A successful check adds `module_preview_id` to the receipt. Upgrade downstream
SDKs to accept this field before enabling the check. Older receipts still
verify without a preview. With just the preview and packet, `verify_module_prompt`
and `summarize_module_prompt` check compatibility. Pass `outcome` too to match
both fingerprints on the execution receipt. Look for both `preview_checked`
and `outcome_checked` in the summary.

Depth 0 or no matching technique returns `None` without provider calls. If the
host chose to skip review, omit both packet and preview from `run_module`.
To disable local guidance too, pass `enabled=False`. Review calls
receive only the request, guidance and required earlier responses. Collection
and Quant still apply their own checks. A host that retains checkpoints can pass
`resume=saved[-1]` to the same review. `review_call_budget(guidance, depth=2)`
reports the minimum calls and the total with one repair in `minimum` and
`with_repair`.

### Checking review records

Planning module version 2 stores the model's stage responses in `expert_stages`
and their input and output fingerprints in `expert_review.calls`. The common
request fingerprint is in `expert_review.request_id`. Pass `--mission` to check
the original input. `expert_review.candidates` lists missing terms for each
draft and `selected` identifies the accepted prompt. The verifier can also read
version 1 receipts, which lack per-stage fingerprints. Retaining a term alone
does not show that the plan applies it correctly.

To inspect a review while checking a saved plan, run the offline verifier.

```bash
python3 palamedes.py planning-verify --generation generation.json \
  --receipt receipt.json --mission mission.json --review-summary
```

The `review_summary` omits the text of the prompt and critiques.

* Compare `candidate_terms` with `selected_terms`. The shortlist dropped
  `omitted_terms` before writing. Check `candidates.D5.missing_terms` and,
  after a repair, `candidates.D7.missing_terms` for selected names missing
  from the text. A missing name triggers repair even if the reviewer passed
  the draft. `selected_stage` identifies the accepted prompt.
* `calls` lists the review steps, planning draft and revision in execution
  order. For example, a `call_count` of 9 with `reused.calls` of 7 means
  `new.calls` is 2. If `reviewed` is false, any guidance came from local
  selection alone.
* For each of `new` and `reused`, `known_tokens` sums calls with a known total.
  If the provider omits the total, the verifier adds input and output only
  when both counts belong to the same call. `unreported_calls` counts calls
  without a total. Any such call leaves the group's `total_tokens` at `null`.
  Attempts that failed before returning a response are outside this record.
* If any call reports only input or only output, `token_bounds.new` and
  `token_bounds.reused` give a lower bound for each group. `partial_calls`
  counts calls with one side, and `missing_calls` counts calls with neither
  side nor a total. Together they account for `unreported_calls`.
  `lower_bound_tokens` includes the counts from partial reports. It is zero
  for an empty group and `null` if the group has calls but no known counts.

Suppose four calls report a total of 7, input of 3, output of 4 and no usage,
respectively. The subtotal in `known_tokens` is 7 and `lower_bound_tokens` is
14. The group total stays `null` because the input and output came from
different calls.

Planning results and review checkpoints keep four usage fields at most.
They accept nonnegative integers, including zero, for `input_tokens`,
`output_tokens`, `cached_input_tokens` and `total_tokens`. Hosts can also use
`prompt_tokens` for input and `completion_tokens` for output. A reported total
takes precedence. Otherwise the SDK adds input and output when both are
available. It never adds cached tokens again. On resume, the SDK verifies the
original fingerprint before filtering extra usage fields from new records.
Keep existing files and response text private. They can still contain
sensitive information.

`watch` accumulates the known counts for each call. If any calls lack a
complete total, it records their number in `execution.incomplete_token_calls`
and omits `execution.token_usage.total_tokens` for that run.

Other hosts can call `summarize_module_prompt(module, request, packet, outcome=result)`
from `palamedes_sdk.review_summary`. Omit `outcome` to verify only the prompt.
Module packets record the stages without per-call usage or resume information.

### Recording review usage for collection and Quant

The host's `provider` returns a stage response and usage counts. The synchronous
`save_checkpoint` callback stores the private state and its fingerprint. It
returns `None` or `True` on success.

```python
from palamedes_observe import fingerprint
from palamedes_sdk.expert_review import preview_module_prompt
from palamedes_sdk.review_usage import (
    ReviewResponse, prepare_metered_review, summarize_metered_review,
)

def invoke_with_usage(stage, inputs):
    output, counts = provider(stage, inputs)
    return ReviewResponse(output, counts)

preview = preview_module_prompt(module, request, depth=2, max_calls=6)
item = prepare_metered_review(
    module, request, invoke_with_usage, expected_preview=preview, checkpoint=save_checkpoint,
)
usage_id = fingerprint(item.usage)
summary = summarize_metered_review(module, item, expected_usage_id=usage_id)
```

Pass `collection_review=item.review` or `quant_review=item.review` on the
respective host. Supply `outcome` to the summary function to check the result
as well. Keep `usage_id` in trusted storage for later verification. A matched
fingerprint confirms the saved counts. It cannot verify a provider's bill.

To resume a saved `state`, preview with `resume=state["checkpoint"]`, then pass
`resume=state, expected_resume_id=saved_id` to the review function. Use the
`fingerprint(state)` retained when saving. For an older native checkpoint,
pass it directly as `resume` to both calls and omit `expected_resume_id`.

`new` and `reused` count validated stage responses. Stages imported from native
checkpoints and plain responses without usage count as calls with unknown tokens.
If a batch uses the same review for several rows, count the review once.

The host writes `palamedes-review-usage/2` and
`palamedes-review-usage-checkpoint/2` for private records containing a
partial call. That call retains either `input_tokens` or `output_tokens`
alongside `total_tokens: null`. Records without partial calls retain version 1.
Earlier records cannot recover discarded counts. Update the SDK before
reading or resuming version 2 records. The review passed between modules
excludes the private usage record.

### Citing a storage reconciliation in a plan

On the DataGround host, include `airflow/dags/utils` on the Python path.
Use the inventory, manifest sets, database IDs, source ID, run ID and zoned
check time from the same run. The [host test](../tests/integration_storage_reconciliation.py)
uses temporary files.

```python
from pathlib import Path
from storage_contract import assess_storage_reconciliation
from palamedes_sdk.local_files import write_new_json
from palamedes_sdk.storage_reconciliation import storage_snapshot

assessment = assess_storage_reconciliation(
    inventory, delivered_manifest_ids=delivered, known_record_ids=known,
    corrupt_manifest_ids=corrupt, partial_file_count=partial,
)
snapshot = storage_snapshot(assessment, source_id=source_id, run_id=run_id, checked_at=checked_at)
write_new_json(Path("storage.json"), snapshot)
```

Keep `storage.json` private. The snapshot omits paths and anomaly samples.
A monitoring summary can omit required fields such as
`orphan_delivered_manifest_count`. Never substitute zero or a sample size.

The first command checks the counts, status and cutoff. Export a citation
only after the host approves sharing the aggregates. Use the original
snapshot and cutoff when checking a saved citation.

```bash
cutoff=2026-01-03T00:00:00Z
python3 -m palamedes storage-verify --input storage.json --cutoff "$cutoff"
python3 -m palamedes storage-verify --input storage.json --cutoff "$cutoff" \
  --export-evidence counts.json
python3 -m palamedes storage-verify --input storage.json --cutoff "$cutoff" \
  --evidence counts.json
python3 -m palamedes prompt-preview --mission mission.json --expert-domain collection \
  --evidence counts.json --evidence-from collection storage-reconciliation/1
```

While files await registration, the status is `reconciling` even if other
anomalies exist. Inspect missing, corrupt and duplicate counts separately.
`counts_checked` means the status and totals agree. The host must still verify
file contents and the source of the assessment. Add
`--evidence observation.json --evidence-from quant 2` to cite a Quant row as
well. For a stored-file check, use Quant version 3. The aggregate cannot
establish the provenance of an individual row.

This preview requires both sources. The same version and domain options work
with `planning-brief` and `planning-verify`.

```sh
python3 -m palamedes prompt-preview --mission mission.json \
  --evidence counts.json --evidence observation.json \
  --evidence-from collection storage-reconciliation/1 --evidence-from quant 2 \
  --require-evidence-domain collection --require-evidence-domain quant
```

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

When a reader report fails verification, `StoredArtifactCheck` raises a
[`StoredArtifactError`](../palamedes_sdk/dataground_artifacts.py), a subclass of
`ValueError`. The host can inspect the exception's `reason`. The rejected Quant
receipt records only the exception class in `error_type` for the failure.

| Exception | What to check |
| --- | --- |
| `StoredFileMissing` | Look for the file at the registered location. |
| `StorageUnavailable` | Check storage connectivity and access permissions. |
| `StoredReadLimitExceeded` | Check the remaining time, byte budget and JSON size limit. |
| `StoredBytesMismatch` | Compare the file size and checksum with the manifest and check for changes during the read. |
| `StoredJSONUnavailable` | Check the record index and reader environment. `resource_limits_unavailable` means the reader could not set its required resource limits. |
| `StoredJSONMismatch` | `json_field_missing` indicates an absent field. `json_value_mismatch` indicates a different value. |
| `InvalidStoredReport` | Check for missing metadata, an unknown status or fields in the wrong order. |

The reader can exhaust its time budget after setting `verified` to true for
the file. Conversion stops if the JSON check is incomplete. Once the problem
is resolved, resubmitting a reference or batch checks access, bytes and
registered fields again.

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

### Counting a shared review once

Use the metered provider from the usage example and the submission from the
batch example. Save the pair `(batch_id, usage_id)` with the host's private run
record. For later checks, read both IDs from that record.

```python
from palamedes_sdk.capture_batch import capture_batch_id, summarize_capture_review
from palamedes_sdk.evidence_modules import collection_module

collector = collection_module(verify_capture_artifact_link)
request = "Source Capture"
preview = preview_module_prompt(collector, request, depth=2, max_calls=6)
review = prepare_metered_review(collector, request, invoke_with_usage, expected_preview=preview)
usage_id = fingerprint(review.usage)
batch = capture_batch_to_quant(
    [item, item], cutoff=decision_time, verify_link=verify_capture_artifact_link,
    from_capture=DataGroundEvidenceAdapter.from_capture, record=receipts.append,
    stored_artifact=check, collection_review=review.review,
)
batch_id = capture_batch_id(batch)
report = summarize_capture_review(
    collector, review, batch, expected_batch_id=batch_id, expected_usage_id=usage_id,
)
assert (report["submissions"], report["unique_results"]) == (2, 1)
```

The batch ID covers submission order, retries and each distinct receipt chain.
The summary verifies the Quant outputs and compares the selected host's receipts
with the reviewed prompt and preview. The batch retains only the receipts for
collection, so its report sets `outcome_checked=False`. To check a Quant review,
pass it as `quant_review` and use its own module and usage ID.

Two runs can produce identical receipts and different usage records. The host
records which ones belong together. A replay cannot establish current file
access, license validity or provider charges. Count `new` once per review, even
if you reuse it across batches.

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

### Reopening a metric series without a lookup table

A host can keep the original collection and Quant receipts in its private
`InvestmentLedger`. For each new metric point with a new evidence ID, prepare
all three records and append them in one batch. Use the host's normal write
permissions and conflict handling. Only the host writes to the ledger.

```python
from palamedes_sdk.quant_research import MetricSample, metric_ledger_records, metric_samples_from_ledger

sample = MetricSample(point.to_dict(), quant_outcome, collection_receipt)
records = metric_ledger_records(sample)
ledger.append_many(records, expected_fingerprint=expected_head)

# In a fresh process, open the same ledger before querying it.
query = dict(metric="stock", subject="COPPER", baseline_at="2026-01-01T00:00:00Z",
             current_at="2026-01-02T00:00:00Z", cutoff="2026-01-03T00:00:00Z")
samples = metric_samples_from_ledger(ledger, use_recorded_receipts=True, **query)
```

The host sets registration times. Leave `recorded_at` unset. The extra
`palamedes.metric.receipt` event carries the two receipts and the point
fingerprint. The original `evidence.registered` payload may contain private
storage metadata. Keep it on the Quant host. This path requires evidence that
the producer approved for citation and rejects entitlement-only observations.
Check the current permissions before each use.

Every eligible point must have its own matching receipt by the cutoff.
A missing or late receipt stops the comparison, even if an earlier revision
is available. The latest of the three registration times determines when
a complete point is visible. Reopening the ledger checks the original record
chain and values. It does not read the source file again. To check the file's
current state, run the collection checks again. See the
[host tests](../tests/integration_metric_receipts.py) for corrections and retries.

### Comparing two observations

The [Quant comparison module](../palamedes_sdk/quant_research.py) accepts the
investment host's complete revision history for one metric and subject. If the
host stores the receipts separately, supply a `resolve(evidence_id)` function
that returns the original pair `(quant_outcome, collection_receipt)`. Choose
one source of receipts. Failed lookups never switch sources. The dates below match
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

The reader checks the series and date range before opening the ledger. It checks
both registration times and compares each eligible point with its registered
evidence before the first `resolve` call. A mismatch in the event, publication or
collection time, measured value, unit, revision, subject or evidence ID stops
the read. A point with a changed date cannot hide a conflicting record that was
visible at the cutoff. The reader then checks each resolved outcome against the
registration and its collection receipt.

For a host without a ledger, pass a sequence of `MetricSample(point.to_dict(), quant_outcome,
collection_receipt)` directly. Supply every revision for both dates. A latest-only
query can hide the earlier value that was actually available.

Each selected revision must have been published and collected by the cutoff.
The two measurements must share a source, unit and currency. `result.output`
contains both observations and the signed difference (current minus baseline)
as a decimal string in the source unit. `result.receipt` records the two evidence
IDs separately. The comparison cannot be exported as a direct observation.
It describes the supplied history and cannot establish that the source is complete.

Matching a point to its evidence, computing the difference and checking the
direction all use the decimal spelling of each parsed number. For example,
`1e23` matches the integer `100000000000000000000000`. Converting the float
with `int(1e23)` changes the value and fails that check. Supply exact integers
as integers. The comparison cannot recover digits lost when parsing the input.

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

To share just the claims, pass `pair.json` to `planning-brief --evidence`. To check an existing plan,
run `planning-verify` with its generation, receipt and `--evidence pair.json`.
The planner checks the source receipts in order. Different cutoffs can select
the same pair, so keep the Quant input and report to verify the cutoff.
All output paths must be new. Duplicate JSON keys are rejected.

### Binding a plan to the comparison cutoff and calculation

Two cutoffs can select the same claims. To distinguish them in Planning, first
confirm permission to share the metric, subject, unit, currency, two event times
and values, evidence IDs, cutoff, difference, direction, comparison receipt ID
and limitations with the planning model. Keep the private input and report on
the Quant host.

On the Quant host, replay the comparison and check both claims in order before
writing the context. The second command checks that file and returns a
`context_binding` for the text and the ordered receipts of the two direct Quant sources.

```sh
palamedes quant-verify --input input.json --report report.json --evidence pair.json \
  --export-context calculation.json
palamedes quant-verify --input input.json --report report.json --evidence pair.json \
  --context-file calculation.json > quant-check.json
```

Send `pair.json` and `calculation.json` to the planning host. Obtain `quant-check.json`
through a trusted channel. Someone able to replace all three files can also replace
the expected value. Read it before the first preview.

```sh
binding="$(python3 -c 'import json, sys; print(json.load(sys.stdin)["context_binding"])' < quant-check.json)"
```

```sh
palamedes prompt-preview --mission mission.json --evidence pair.json --context-file calculation.json \
  --expect-context-binding "$binding" --expert-domain quant --expert-depth 2 --planning-stage direction > preview.json
```

The first command below calls the model. It stops before that call if the
previewed inputs or options have changed. Planning verification checks the
original claims and context. To recheck the arithmetic, repeat the second
`quant-verify` command above on the Quant host.

```sh
palamedes planning-brief --mission mission.json --evidence pair.json --context-file calculation.json \
  --expect-context-binding "$binding" --expert-domain quant --expert-depth 2 --planning-stage direction \
  --expect-preview preview.json --output generation.json > receipt.json
palamedes planning-verify --mission mission.json --generation generation.json --receipt receipt.json \
  --evidence pair.json --context-file calculation.json --expect-context-binding "$binding"
```

Check `context_binding_checked` in the verification result. Replay requires the
original mission and context. Adding, dropping or reordering a direct Quant
observation fails this check. You can include direct observations from other
producers such as DataGround. Apply the source policy to their versions and
required domains, and use the preview to check the full set of inputs.
Supply the same binding when resuming a review.

With the SDK, call `palamedes_sdk.context_binding.context_binding("quant", context, pair)`
after the producer has verified its calculation. Pass that value as
`expected_context_binding` to Planning preview, generation and verification.

In Python, use `palamedes_sdk.quant_planning.comparison_context(result, samples,
evidence=pair, **query)` as the `context` for preview, generation and verification.
Keep `pair` as the evidence. Measurements are decimal strings. Export stops if
the context would exceed 50,000 characters. Check both `inputs_checked` and
`context_checked` in the verification result. Only the source claims count as
`observed`.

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
