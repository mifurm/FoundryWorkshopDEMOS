# Lab 49 - Actual Web IQ Search and Browse

Provision a dedicated Web IQ billing resource, search for public Microsoft
documentation through `api.microsoft.ai/v3/search/web`, then extract a passage
from an actual returned Microsoft Learn URL through `/v3/browse`.

This is the separate **Web IQ service**, not the built-in agent Web Search
tool in [lab 3](../3-webiq-agent/README.md). No Foundry model, browser, local
HTTP page fetch or Bing Search substitutes for missing native Web IQ access.
The lab inspects retrieval evidence; it does not generate an LLM answer.

## Mandatory prerequisites

- Python 3.10+, Azure CLI/Bicep and permission to create
  `Microsoft.WebIQ/accounts`.
- An **enabled paid Azure subscription**. Web IQ documentation explicitly
  states that Azure credits do not work. An ARM deployment can still be
  insufficient for runtime access.
- Connect the deployed resource ID in the [Web IQ Developer Portal](https://webiq.microsoft.ai/profiles),
  review the service terms, and obtain a runtime key for that profile.
- Supply `WEBIQ_API_KEY` through your shell/secret manager; never put it in a
  command-line option, committed file, Bicep output or shared transcript.

This first exercise uses the documented API-key quickstart. Production
app-only Entra authentication requires a separately bound Entra client ID;
an Azure CLI user's token is not that identity. No directory app or credential
is created automatically. Search access also does not grant Customer
Management API permission.

## Deployment

From this lab directory, for infrastructure only:

```bash
az group create --name rg-foundry-ignite2026-native-web-iq-demo --location eastus2 --tags SecurityControl=Ignore SecurityExemption=StorageAccountKeyAccess
az deployment group create --resource-group rg-foundry-ignite2026-native-web-iq-demo --name native-web-iq-demo --template-file infra/main.bicep --parameters principalId="$(az ad signed-in-user show --query id -o tsv)" location=eastus2
az deployment group show --resource-group rg-foundry-ignite2026-native-web-iq-demo --name native-web-iq-demo --query properties.outputs.webIqResourceId.value -o tsv
```

The resource uses global location, `WebIQ.Grounding`, G3 and provider API
`2026-06-01-preview`, matching the official CLI guide. The resource group's
location is independent. `workshopLocation` only reports that deployment
context; runtime calls always use the documented global service endpoint.
The Reader role is ARM visibility, **not** runtime authorization.

The installed Bicep catalog lacks this provider's types. The single BCP081
suppression is intentional: the type/API version was checked against ARM
provider discovery and the official deployment guide. Bicep compilation alone
cannot validate its runtime properties; ARM deployment remains a separate gate.
The provider also normalizes tag names to `securityControl` and
`securityExemption` on readback. [Azure tag names are case-insensitive](https://learn.microsoft.com/en-us/azure/azure-resource-manager/management/tag-resources);
their values were verified with exact casing. The template supplies the
repository's canonical tag names, without changing unrelated resources.

After connecting the resource/profile and securely setting the runtime key:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python demo.py --preflight
.venv/bin/python demo.py
```

The configuration-only preflight makes no network calls and never claims
that billing, profile binding or API permission passed. The root deployment
runner performs this check **before Azure resource changes**:

```bash
python3 deploy.py --demo 49 --prefix rg-foundry-ignite2026
```

Run that command from the repository root, not this directory. For a first
profile bootstrap, use infrastructure-only deployment above.

## Evidence, limits and failure behavior

- At most **two native HTTP requests** per live invocation: Search and Browse.
  Search requests three results and 1,200-character passages; Browse requests
  a 1,200-character passage. Both calls have a 30-second HTTP timeout.
- Validate native `webResults`, nonempty titles/URLs/passages and trace IDs.
  Browse only an actual `https://learn.microsoft.com` result, and require
  the returned provenance URL to match the requested URL.
- `site:` is a query hint, not a configured native Scope or an authorization
  policy. The application separately validates the selected result host.
- A Browse HTTP 202 remains pending and fails nonzero with its `retryAfter`
  and trace ID. There is no automatic paid resubmission or local-fetch fallback.
- `.azure/live-results.json` retains real sources, passages and diagnostic
  IDs, never the runtime key. It reports a supplied Azure resource ID as
  **declared**, not as independently verified profile-to-resource binding.
- Missing credentials produce a persisted **BLOCKED** result. ARM success,
  configuration-only checks and mocked tests are not native live passes.

Auto, Places, named Scopes and Bring Your Own License are not exercised.
Scope creation needs separate app-only CustomerApiAccess on the intended
Web IQ billing account and must not be inferred from a working search key.
AppID, Entra client ID, Azure subscription ID and resource ID are different.

## Local verification

```bash
.venv/bin/python -m unittest -v test_demo
az bicep build --file infra/main.bicep --stdout > /dev/null
az bicep lint --file infra/main.bicep
```

## Costs and cleanup

Native Search/Browse calls incur the current Web IQ service charges; quota
and pricing depend on the profile. No GPU, VM, training or recurring trigger
is created. Review actual pricing and the portal's usage meter.

Remove this dedicated lab resource group when finished:

```bash
az group delete --name rg-foundry-ignite2026-native-web-iq-demo --yes
```

Revoke its dedicated profile key and remove the associated Developer Portal
profile/binding through the portal when no longer needed. Azure deletion is
not independent proof of external profile/key revocation.

## Sources

- [Microsoft IQ / Ignite announcement](https://azure.microsoft.com/en-us/blog/introducing-the-new-microsoft-iq-putting-your-organizations-intelligence-to-work-in-every-agent/)
- [Official Web IQ Azure CLI deployment](https://learn.microsoft.com/en-us/web-iq/get-started/deploy-azure-cli)
- [Authentication and profile prerequisites](https://learn.microsoft.com/en-us/web-iq/get-started/authentication)
- [Native Search/Browse quickstart](https://learn.microsoft.com/en-us/web-iq/get-started/quickstart)
- [Dated deployment and live status](../tests.md)
