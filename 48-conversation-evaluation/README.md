# Lab 48 - Evaluate complete conversations

Submit two hand-authored synthetic workbook-support conversations to Foundry's
native coherence, task-completion and customer-satisfaction evaluators. Compare
explicit `turn` and `conversation` evaluation levels over the **same messages**.
One conversation resolves access; the other repeatedly emails an unavailable
link despite the user's request for an alternative.

These are test fixtures, not production traces or newly generated agent answers.
Only the evaluator execution and its returned results are live Azure evidence.
This adds conversation outcomes to [lab 8](../8-agent-evaluation/README.md),
not another single-answer coherence test or optimizer run.

## Prerequisites and costs

- Python 3.10+, Azure CLI/Bicep and `az login` as a user.
- Permission to create Foundry resources, assign account-scoped inference roles,
  submit cloud evaluations and read their reports.
- GPT-4.1-mini GlobalStandard capacity and the selected native evaluators in
  the target region; the default is East US 2.
- Two paid evaluation runs, each with two transcripts and three evaluators.
  Judges can make multiple internal model calls. No training, recurring
  monitoring, persistent agent or production traffic is created.

The multi-turn evaluation announcement is GA; individual evaluators and
specific SDK/service surfaces can retain preview labels. Verify the current
regional/tenant availability rather than treating the announcement as access.

## Deploy and run

From the repository root, for a **new** evaluation:

```bash
python3 deploy.py --demo 48 --prefix rg-foundry-ignite2026
```

For infrastructure only, from this lab directory:

```bash
az group create --name rg-foundry-ignite2026-conversation-evaluation-demo --location eastus2 --tags SecurityControl=Ignore SecurityExemption=StorageAccountKeyAccess
az deployment group create --resource-group rg-foundry-ignite2026-conversation-evaluation-demo --name conversation-evaluation-demo --template-file infra/main.bicep --parameters principalId="$(az ad signed-in-user show --query id -o tsv)" location=eastus2
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export FOUNDRY_PROJECT_ENDPOINT="$(az deployment group show --resource-group rg-foundry-ignite2026-conversation-evaluation-demo --name conversation-evaluation-demo --query properties.outputs.projectEndpoint.value -o tsv)"
export AZURE_OPENAI_DEPLOYMENT="$(az deployment group show --resource-group rg-foundry-ignite2026-conversation-evaluation-demo --name conversation-evaluation-demo --query properties.outputs.deployment.value -o tsv)"
.venv/bin/python demo.py
```

Authentication is keyless. The project's managed identity receives inference
access for the cloud judges; a caller's permission alone does not grant it.

## Results and resumption

The default `.azure/live-results.json` records dataset SHA-256, exact
transcripts, requested evaluation levels, model deployment, native evaluation
and run IDs, report URLs, aggregate counts and every native score/verdict.
Reports are checkpointed before polling and after each result retrieval.

An existing report is **not overwritten by another paid submission**. To
re-read/resume its saved runs:

```bash
.venv/bin/python demo.py --resume
```

Keep the same project/model and dataset. To intentionally create another paid
comparison, choose a new report:

```bash
.venv/bin/python demo.py --report .azure/repeat-results.json
```

For a recognized access-propagation/DNS retry within one shared-runner
invocation, the runner adds `--resume` when a report has been saved. A fresh
runner invocation still requires the explicit resumption path above.

Polling is bounded to 600 seconds per run by default (`--timeout`, at most
900). A timeout requests native cancellation and fails; a cancellation request
is not proof that cancellation has finished. Inspect the saved run in Foundry.
If run submission failed without returning an ID, inspect the saved
evaluation's run history before deciding whether a new submission is safe.

### Strict live gate

- Both levels must complete and return the submitted source rows. The
  service's equivalent single `{"type":"text","text":...}` content wrapper
  is normalized for comparison only; every character, role, message order
  and other field must still match. Extra parts/fields are not discarded,
  and the raw native response remains in the evidence report.
- Every required evaluator must return a completed, finite score, nonempty
  reason and Boolean verdict. Skipped/not-applicable/missing results fail.
- Per-item verdicts must agree with the aggregate result counts.
- Conversation task completion must pass the resolved case and fail the
  unresolved case; satisfaction must rank the resolved case higher.

An intentionally low score for the unresolved conversation is **expected
evidence**, not an infrastructure failure. Turn-level scores are displayed as
observed; the script does not force a claim that every polite last turn passes.
Judge disagreement fails the demonstration rather than rewriting the fixture
or replacing its verdict locally.

## Local verification

```bash
.venv/bin/python -m unittest -v test_demo
az bicep build --file infra/main.bicep --stdout > /dev/null
az bicep lint --file infra/main.bicep
```

## Cleanup

Evaluation definitions/reports are retained in the lab project for inspection;
there is no recurring evaluation rule. Remove this lab's isolated resources:

```bash
az group delete --name rg-foundry-ignite2026-conversation-evaluation-demo --yes
```

Use your actual resource-group prefix. Local evidence remains under `.azure/`.

## Sources

- [Ignite continuous-improvement announcements](https://news.microsoft.com/events/ignite/2026/book-of-news/)
- [Conversation dataset evaluation and level compatibility](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/cloud-evaluation-conversations)
- [Native evaluation results](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/cloud-evaluation-results)
- [Agent evaluator inputs and preview boundaries](https://learn.microsoft.com/en-us/azure/foundry/concepts/evaluation-evaluators/agent-evaluators)
- [Dated deployment and live status](../tests.md)
