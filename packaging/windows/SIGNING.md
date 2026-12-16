# Code signing the Windows app

Release builds of `SubUsage.exe`, the portable `.exe` and the `.msi` are signed with
[Azure Artifact Signing](https://learn.microsoft.com/azure/artifact-signing/overview) (formerly Trusted Signing)
by `.github/workflows/windows-app.yml`. Until the settings below exist, the workflow builds unsigned, exactly as before.

## What signing does and doesn't do

- Windows shows a verified publisher name instead of "Unknown publisher", and nobody can alter the files
  without breaking the signature.
- **SmartScreen can still warn on the first releases.** Since 2024 no certificate, EV included, skips
  SmartScreen outright. Reputation builds as people download files signed by the same publisher, and
  later releases inherit it.
- An individual's certificate shows **your legal name** as the publisher. To show "Delrey Productions" instead,
  validate it as an organization; Microsoft needs to verify the business, which needs a registered entity.

## Eligibility and cost

- Individuals in the USA and Canada, and organizations in the USA, Canada, the EU and the UK.
- Basic tier: about $9.99 a month on an Azure subscription, 5,000 signatures a month. One release uses 3.
- Identity validation takes a few business days.

## One-time setup in Azure

1. **Azure subscription:** sign in at portal.azure.com and create a pay-as-you-go subscription if you don't have one.
2. **Register the provider:** Subscriptions → your subscription → Resource providers → `Microsoft.CodeSigning` → Register.
3. **Create an Artifact Signing account:** search "Artifact Signing", Create, Basic tier. Pick a region and note its
   endpoint, e.g. East US = `https://eus.codesigning.azure.net/` (the account's Overview page shows it).
4. **Verify your identity:** on the account, Access control (IAM) → give yourself the
   *Artifact Signing Identity Verifier* role. Then Identity validations → New → **Public** → Individual
   (or Organization), and finish the verification Microsoft emails you.
5. **Certificate profile:** once validation shows Completed, Certificate profiles → Create →
   **Public Trust**, using that validation. Note the profile name.
6. **An identity for GitHub:** Microsoft Entra ID → App registrations → New registration (e.g. `subusage-signing`).
   Note the Application (client) ID and Directory (tenant) ID. Under Certificates & secrets, create a client secret
   and copy its value. Put a reminder in your calendar a week before it expires.
7. **Let it sign:** on the Artifact Signing account, Access control (IAM) → Add role assignment →
   *Artifact Signing Certificate Profile Signer* → the app registration from step 6.

## One-time setup in GitHub

Repository → Settings → Secrets and variables → Actions.

| Kind | Name | Value |
|---|---|---|
| Secret | `AZURE_TENANT_ID` | Directory (tenant) ID from step 6 |
| Secret | `AZURE_CLIENT_ID` | Application (client) ID from step 6 |
| Secret | `AZURE_CLIENT_SECRET` | The client secret value from step 6 |
| Variable | `AZURE_SIGNING_ENDPOINT` | The endpoint from step 3 |
| Variable | `AZURE_SIGNING_ACCOUNT` | The Artifact Signing account name |
| Variable | `AZURE_CERT_PROFILE` | The certificate profile name from step 5 |

## Check it

Actions → windows-app → Run workflow (on `main`). Manual runs sign too. The **Check signatures** step prints each
file's signer and fails if any file isn't validly signed. Download the artifact, right-click the `.msi` →
Properties → Digital Signatures to see it. After that, every `v*` tag publishes signed files.

Signing runs only on tags and manual runs, never on pull requests, so the secrets are never exposed to fork PRs.
