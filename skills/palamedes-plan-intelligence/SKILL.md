---
name: palamedes-plan-intelligence
description: Use for planning in Palamedes, from comparing early ideas to reviewing a selected mission with Quant or DataGround evidence. Covers planning horizons, QA, expert technique selection, review budgets and offline verification. Stay within planning when the request is for a plan.
---

# Palamedes Plan Intelligence

Identify the decision, the user's wording and constraints, what evidence is available, and what may change. Keep each unverified claim separate from observations. A planning result gives no authority to implement, trade, collect data or deploy.

## Choose the entry point

Run `python3 -m palamedes --help` in the trusted checkout or its installed environment. For a source checkout you can also use `python3 palamedes.py`. Check the selected subcommand's help before relying on optional flags.

- For a selected mission, prompt preview, supplied observations, or a saved brief, follow [Mission review](references/module-planning.md). Start with the offline check that fits the request. Skip workspace setup and unrelated plan updates.
- To review an existing workspace plan offline, use `prompt-preview --plan-file .palamedes/plan.json` as described in [Mission review](references/module-planning.md). Keep the full plan out of `--mission`.
- For workspace QA or updates, use the workflow below. The default workspace is the current directory. To target another project, put `--workspace "$project"` **before** the subcommand. File arguments still use the command's working directory.
- Older copies may have `planning-brief` without `prompt-preview` or `planning-verify`. Use a trusted installation that supports the requested checks. If none is available, keep the original inputs intact, perform the available planning work and state which checks remain. Never substitute a model call for a preview or remove an evidence requirement to make a command run.

## Work with the workspace plan

1. Check the target's `.palamedes/plan.json` first. Both `show` and `qa` can initialize missing files. When writes are out of scope, inspect existing files directly or check a disposable private copy. For a workspace the user wants to maintain, run `python3 -m palamedes show` and `python3 -m palamedes qa`.
2. For idea discovery, compare options against the same success metric and constraints. `ideate` logs an event even without `--apply`. Treat a generated idea or suggested reference as a lead until it is checked.
3. For long-term plans, establish the planning horizon, review cadence and phase plan. Use actual commitments. Identify missing dates, resources or owners explicitly.
4. Review direction, market, timing, differentiation, monetization, constraints, early risk signals and evolution. Tie each relevant insight to evidence, a counterexample or a test. Record a hypothesis with a measurable target and a time window. Do not invent evidence, confidence or deadlines to increase the QA score.
5. Preview an insight or cycle review before applying it. Use `plan`, `replan`, `evidence`, `hypothesis` and `--apply` only for requested updates. Recheck `show` and `qa` after changes. In a recurring review, compare new signals with prior expectations and carry forward unresolved decisions.

See [Planning prompts and commands](references/prompt-templates.md) for examples.

## Report the decision

Answer in the user's language. Give the direction, supporting and conflicting observations, the main uncertainty, and the next discriminating check. For long-term work include the horizon, cadence and signals that should trigger a review. Ask only questions that affect the decision. Distinguish proposed changes from saved changes and structural checks from a host's assessment.
