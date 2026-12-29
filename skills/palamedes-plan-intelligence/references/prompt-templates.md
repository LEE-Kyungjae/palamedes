# Planning prompts and commands

## Existing plan

Use `$palamedes-plan-intelligence` to review this workspace's direction, success metric, horizon and risks. Compare at least one alternative under the same constraints. Check which of the eight insight areas lack support. Show what changed since the last review and which decision needs evidence. Keep the plan unchanged unless I request edits.

## Selected mission

Use `$palamedes-plan-intelligence` to preview this mission with the approved Quant comparison and DataGround inventory. Preserve the cutoff and source order. Show which techniques match, how to test them and what an additional review would cost. Stop at the offline preview.

## Workspace examples

Use the intended workspace. Replace placeholders with supported values. These two commands preview changes in an initialized workspace.

```sh
python3 -m palamedes insight --topic "<topic>" --references "<verified reference>,<counterexample>"
python3 -m palamedes review --period "<period>" --signals "<first signal>,<second signal>"
```

Append `--apply` to the corresponding command when the user wants to save its results. The commands below write plan data or events. Choose only the relevant commands. Use a supported integer confidence from 0 to 100. The horizon and phase names illustrate the format.

```sh
python3 -m palamedes ideate --profile "<profile>" --interests "<a>,<b>" --count 5
python3 -m palamedes plan --goal "<goal>" --success-metric "<metric>" --deadline "YYYY-MM-DD"
python3 -m palamedes plan --planning-horizon "12 weeks" --review-cadence weekly \
  --phase-plan "framing,validation,refinement"
python3 -m palamedes evidence --claim "<observation>" --source "<source>" --axis market --confidence "<confidence>"
python3 -m palamedes hypothesis --hypothesis "<claim>" --metric "<metric>" --target "<target>" --window "<period>" --confidence "<confidence>"
python3 -m palamedes replan --evidence "<observed change>" --direction-insight "<implication>"
```

Use `python3 -m palamedes plan --help` and `python3 -m palamedes replan --help` for field names. Confirm the updated values and any remaining QA failures.
