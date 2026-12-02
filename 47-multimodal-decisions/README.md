# Lab 47 - Multimodal decisions with Decision 1.1

Use the native Microsoft Decision API to classify three synthetic PNGs: a
circle, a square and a blank image. Each request combines a typed `choice`
with a `noul` presence probability. The application validates every label and
probability, compares both decisions with ground truth and applies an explicit
review threshold.

This adds Decision 1.1's image contract to [lab 5's text classification](../5-decision-model/README.md).
It is not OCR, generative vision, a performance benchmark or evidence that the
probabilities are calibrated for real workloads. No real documents or personal
images are submitted.

## Prerequisites and costs

- Python 3.10+, Azure CLI/Bicep and `az login` as a user.
- Permission to create a Foundry account/project/model and account-scoped
  Cognitive Services OpenAI User assignment.
- Microsoft-Decision-1.1 version 1 and DataZoneStandard quota in your region.
  The template defaults to East US 2, capacity 10; this is a capacity setting,
  not ten paid dedicated GPU instances.
- Three image requests incur model charges; bounded 429 retries can add calls.
  Resources remain until cleanup. No older lab deployment is modified.

## Deploy and run

From the repository root:

```bash
python3 deploy.py --demo 47 --prefix rg-foundry-ignite2026
```

For infrastructure-only deployment, from this lab directory:

```bash
az group create --name rg-foundry-ignite2026-multimodal-decisions-demo --location eastus2 --tags SecurityControl=Ignore SecurityExemption=StorageAccountKeyAccess
az deployment group create --resource-group rg-foundry-ignite2026-multimodal-decisions-demo --name multimodal-decisions-demo --template-file infra/main.bicep --parameters principalId="$(az ad signed-in-user show --query id -o tsv)" location=eastus2
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export AZURE_OPENAI_ENDPOINT="$(az deployment group show --resource-group rg-foundry-ignite2026-multimodal-decisions-demo --name multimodal-decisions-demo --query properties.outputs.endpoint.value -o tsv)"
export AZURE_OPENAI_DEPLOYMENT="$(az deployment group show --resource-group rg-foundry-ignite2026-multimodal-decisions-demo --name multimodal-decisions-demo --query properties.outputs.deployment.value -o tsv)"
.venv/bin/python demo.py --threshold 0.8
```

Authentication is keyless through AzureCliCredential. Use the resource root,
not an `/openai/v1` or project URL. A newly assigned role can need propagation;
the shared runner visibly retries its recognized propagation errors.

## What to inspect

1. The request sends actual PNG bytes under `assets["sample.png"]` and refers
   to `image:sample.png`; filenames/prompts do not reveal the expected label.
   The native service requires at least 280 pixels on **each** side. This
   lab generates 336x336 images and checks that boundary before a paid call.
2. The response must identify Microsoft-Decision-1.1, cover exactly the three
   choice labels with normalized probabilities, and contain a typed `noul`.
3. Every visual label and presence decision must match fixed ground truth.
4. `REVIEW` means the predicted label is `unclear` or its top probability is
   **below** the configured threshold. Equality is accepted. A blank image
   can confidently be classified as unclear; this is not observed uncertainty.
5. `.azure/live-results.json` retains image hashes, request IDs, model, usage,
   native probabilities, expected/observed results, latency and overall status.
   Partial reports never acquire a passing status after an exception.

The threshold boundary is tested offline; no fabricated probability is
presented as a cloud result. No chat or local classification fallback exists.
Missing service evidence and incorrect visual decisions fail nonzero.

## Local verification

```bash
.venv/bin/python -m unittest -v test_demo
az bicep build --file infra/main.bicep --stdout > /dev/null
az bicep lint --file infra/main.bicep
```

## Cleanup

The demo creates no persistent agent or image file. To remove its dedicated
Azure resources:

```bash
az group delete --name rg-foundry-ignite2026-multimodal-decisions-demo --yes
```

Use your actual prefix if it differs. Do not remove another presenter's group.

## Sources

- [Ignite 2026 announcements](https://news.microsoft.com/events/ignite/2026/book-of-news/)
- [Decision 1.1 deployment and native image contract](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision)
- [Dated deployment and live status](../tests.md)
