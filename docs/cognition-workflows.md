# Cognition Workflows

<p align="center">
  <strong>English</strong> · <a href="cognition-workflows.ko.md">한국어</a>
</p>

Palamedes exposes separate workflows because discovery, evaluation, commitment,
and execution authority are different operations.

## Cognition cycle

```text
/cycle <context>
/cycle --mode product <context>
```

Component and audit cycles run context governor, interpreter, inventor, adversary,
and selector roles. Product mode uses a stricter v3 protocol: an unasked product
opportunity inventor, a cross-domain architecture analogist, and a failure-experienced
operator generate independently; one origin-blinded adversary reviews each frozen
candidate; a sanitized selector can choose but cannot rewrite it. The host alone
issues a draft from the selected frozen substance. `/approve` and delivery authority
remain separate.

The frozen evidence bundle has a host-derived mission claim ledger. Only direct
observations and host-verified records enter it, preserving the bounded source
wording, confidence, and custody. An inventor can cite an ID but cannot replace that
source wording with its own demand or revenue claim. Advisory interpretations,
hypotheses, unknowns, and reference code remain useful context but are not
mission-citable. When a frozen v1 cycle is resumed, the host verifies its original v1
fingerprint before deriving the v2 ledger; legacy transfer mappings that predate the
source-support contract are excluded rather than silently upgraded.

Before a product cycle, Palamedes can query other GitNexus-indexed repositories by
operational pressure rather than feature name. Every accepted source is tied to a
repository path, full revision, symbol range, committed-file hash, and excerpt hash.
A persisted packet is re-read with `git show <revision>:<path>` at bundle ingestion;
self-consistent packet hashes alone are not repository proof. Source-claim anchors
must be exact bounded excerpt members, but that check proves citation membership—not
that the excerpt semantically entails the model's interpretation. Git re-verification
proves the committed file and range, not the historical GitNexus ranking or semantic
symbol classification.
A transfer must explain `source pressure → causal mechanism/invariant → target pressure
→ adaptation → limits`, cite both source and local target evidence, state material
differences, and deny design, selection, delivery, and code-reuse authority. If this
evidence is missing or degraded, the architecture role abstains instead of inventing a
predecessor. Raw GitNexus excerpts alone never enter the v3 analogist partition: only
a `palamedes-architecture-transfer/2` mapping that passes source, target, difference,
limitation, and authority validation is eligible. Stale indexes, unavailable
repositories, partial
queries, and revision drift are recorded as degradations; one bad repository does not
authorize fabrication or erase independently verified sources.

Architecture query/design calls occur before the visible product roles, but they are
still paid cycle work. Their provider identity, attempts, and token usage are stored as
precycle artifacts and consume the same cycle budget. Provider exceptions and invalid
JSON/schema attempts are retained as rejected paid artifacts instead of disappearing
from usage accounting. Resume keeps the original provider/model identity and frozen
budget rather than relabelling the cycle.

Ordinary, product and `micro` cycles check attempts and observed token counts before
starting another call. A failed attempt counts once. Replaying a saved response adds
no attempts. Reopening the same cycle keeps its saved ceilings. Older records with
no saved ceilings cannot tell us what the original limits were.

A call has a known total if the provider reports one or supplies both input and
output counts. A single side counts toward the limit. Cached input never adds a
second charge. With a 50-token ceiling, an initial report of 80 input tokens alone
blocks the next call. Observatory shows `≥80` in this case, `—` for an unknown
amount and `0` for a confirmed zero. A call already in progress can exceed the ceiling.

`provider_usage.totals` keeps the legacy column sums. Use
`provider_usage.token_accounting.total_tokens` for the cycle total. It is `null`
if any call lacks a total. `known_tokens` gives the observed amount and
`incomplete_token_calls` counts calls without a total.

Candidate-required approvals and probe authority preconditions compile into sealed,
unresolved specialized authority gates. A selected bounded probe may become a reviewable
draft, but generic `/approve` cannot satisfy those specialized gates or authorize price,
rewards, launch, implementation, or delivery.

## Opportunity Scout

```text
/opportunity <product context>
/opportunities
```

The scout rotates through user desire, repeat behavior, monetization, content
economy, social dynamics, live operations, distribution, platform expansion,
and risk. It then applies senior architecture lenses for coupling and invariants,
failure precedent, second-order feedback, operating cost, migration and rollback,
authority and incentives, changed constraints, and unused capability. A lens can
explicitly report `no_signal`; coverage never grants permission to manufacture an
insight.

Each opportunity must trace the perspective findings and reframes that changed
its conclusion. It records a computed two-hop consequence path, a design response
to a downstream effect, migration and operating reality, and a reversible action
probe that reaches an observable response. A review document cannot masquerade as
validation. A known product archetype remains valid when the product-specific causal
fit is present, but the prompt does not supply a catalog of solution names: the model
must infer the opportunity from the bounded signals.

Mission outcomes are supplied as a bounded experience archive. Immutable observed
results remain separate from later interpretation. A direct failure lesson must
cite an available adverse, mixed, failed, or blocked outcome; analogies and
inferences cannot claim direct experience. Every lesson includes a guardrail and
transfer limit.

The initial product-structure map is still a model extraction from bounded context,
not a host-attested claim ledger. The record marks that boundary explicitly; any
decision-relevant repository or market claim still requires host or human
verification before commitment.

## Product Invention

```text
/invent <context>
/inventions
/invent-commit <candidate-id> <human rationale>
```

Product Invention maps the conventional baseline, explores structural changes,
and attacks cosmetic novelty. It preserves a frontier rather than choosing or
implementing a winner. Observation gaps can be listed with
`/invent-observations` and resolved with `/invent-observe`.

## Vision Genesis and Vision Scout

```text
/vision <context>
/vision-scout <context>
/visions
```

Vision Genesis explores desire, distant analogy, mechanism fusion, product
worlds, and critique. Vision Scout is a lower-cost path that originates and
filters founder prompts before full Genesis. Promotion requires bounded human
or behavioral evidence and never grants delivery authority.

Benchmark commands include:

```text
/vision-benchmark collection
/vision-benchmark-suite all 3
/vision-scout-benchmark fusion
```

## Domain-general pursuits

```text
/pursue <objective>
/pursuits
```

Pursuits compose an evidence-producing knowledge-work graph for research,
analysis, or writing. External action, publication, and financial authority
remain separate.

## Observation and watch

```bash
palamedes observe
palamedes watch --once
```

Observation collects bounded workspace facts. Watch evaluates whether a change
justifies cognition under configured call and token budgets. Neither repository
presence nor model confidence proves user value.

## Outcome learning

Approved missions can receive outcome records. Outcome analysis separates
reported results, attribution hypotheses, causal signatures, and follow-up
gates. Ambiguous or adverse outcomes constrain later approval instead of being
silently overwritten.

Use `/help` in the chat terminal for the complete command list.
