# Personal FHIR Explorer

Explore one patient’s health records in a local, read-only web app. Browse a timeline, read clinical notes, and compare lab results over time. Open any record to see the underlying FHIR R4 data and inspect the requests that loaded it.

**Start with the [offline demo](#run-locally).** It runs on your computer with synthetic records and requires no Epic account.

| To explore | Use | What you need |
| --- | --- | --- |
| A sample chart and simulated sign-in | [Offline Simulation](#try-the-offline-demo) | Conda and a desktop browser |
| SMART on FHIR authorization and live API responses | [Epic Sandbox](#connect-to-epic-sandbox) | A sandbox client ID and a synthetic patient account |
| Your own MyChart records | [Production Server](#connect-to-a-production-server) | A production registration accepted by the supported health system |
| A previously saved chart | [Saved Exports](#export-and-deletion) | An export in the app's local folder |

Review the [disclaimer](#disclaimer) and [Terms of Use and Privacy Policy](TERMS.md) before using the viewer.

## Run locally

Clone the repository and create the Python 3.12 environment once with Conda.

```sh
git clone https://github.com/sslou/personal-FHIR-explorer.git
cd personal-FHIR-explorer
conda env create --prefix ./.conda -f environment.yml
```

From the repository root, activate the environment and launch the viewer.

```sh
conda activate ./.conda
python -m app
```

The launcher opens [localhost:8765](http://localhost:8765/) by default. A fresh checkout starts in **Offline Simulation**. If you configure a sandbox client ID, the viewer starts in **Epic Sandbox**. It makes no requests to Epic at startup.

Press **Ctrl+C** in the terminal to stop the server. Restart it after changing settings.

### Try the offline demo

1. Choose **Offline Simulation** and click **Select labs and notes only**.
2. Click **Run synthetic OAuth demo**, then **Authorize synthetic patient**.
3. Check the patient name and ID in **Chart review**. Confirm the patient and click **Load selected records**.
4. Open **Notes** to read a surgical planning note. In **Labs**, select **Trends** to compare two hemoglobin results.
5. Open **FHIR details** on a result to inspect its JSON. Return to **Chart review** to resume browsing.

## Browse records

| Task | How to do it |
| --- | --- |
| Find a record | Search the **Timeline** or a category tab. Search filters records already loaded, including note text. |
| Read a document | Open **Notes** and expand a copy or load an attachment. A document may have several formats. |
| Compare results | In **Labs**, choose **View trend**. A graph needs numeric results at two or more distinct times with matching test codes, coding systems and units. |
| Inspect a request | Open **FHIR details** for permissions, query controls, request history, response status and raw JSON. |

### Load more records

**Load selected records** fetches one page per enabled search group and checks the first five distinct attachment links. Choose **Load more** to follow a single page link. **Retrieve all authorized records** follows available pages and requests linked attachments within the [retrieval limits](#retrieval-limits).

During **Retrieve all authorized records**, keep the tab open. Browse and search the chart as records arrive. The progress bar tracks search groups processed. Groups vary in size, and more attachment links may appear on later pages. The viewer shows elapsed time and data received because the total size and time remaining are unknown.

Select **Stop retrieval** to finish the current request and keep the records loaded so far. When retrieval ends, use **FHIR details** to inspect responses or export the partial chart.

Open **Retrieval status** to check for more pages, missing permissions, exclusions and errors. Even a successful response can omit records. Select a search to inspect its response and any `OperationOutcome` messages. **Collected patient overview** counts each resource once by type and ID across overlapping searches.

## Connect to Epic Sandbox

Use Epic’s sandbox to try the same workflow against a remote server with synthetic data.

### Register a test client

In [Epic on FHIR](https://fhir.epic.com/Developer), open **Build Apps** and create or edit a patient-facing app. For a first lab query, select **Patient.Read (Demographics)** and **Observation.Search (Labs)**. For broader testing, use the [48-API checklist](#selected-r4-apis).

| Registration field | Setting |
| --- | --- |
| Application Audience | Patients |
| Automatic Client Distribution | USCDI v3. Select this before choosing APIs to filter the list. |
| Incoming APIs | Move the desired R4 variants into **Selected**. |
| Launch and authorization | Standalone patient launch with OAuth 2.0 and PKCE S256 |
| SMART Scope Version | SMART v2 |
| Endpoint URI | `https://127.0.0.1:8765/oauth/callback` |
| Confidential client, dynamic client registration and refresh tokens | Leave disabled for this public client. |

Save for sandbox testing. Verify the callback and copy the **non-production client ID**. See Epic’s [Developer Testing Guide](https://fhir.epic.com/Documentation?docId=testingguide) for registration help.

### Configure the app

Create `.env.sandbox` in the repository root. Replace the client ID and both paths. Use a browser-trusted PEM certificate valid for `127.0.0.1`. Keep the private key outside the repository. Never put passwords, tokens or patient information in this file.

```dotenv
APP_ENV=sandbox
FHIR_BASE_URL=https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4
EPIC_CLIENT_ID=REPLACE_WITH_SANDBOX_CLIENT_ID
OAUTH_REDIRECT_URI=https://127.0.0.1:8765/oauth/callback
OAUTH_CLIENT_TYPE=public
APP_TLS_CERTFILE=/absolute/path/to/loopback-cert.pem
APP_TLS_KEYFILE=/absolute/path/to/loopback-key.pem
```

For a sandbox-only setup without a certificate, register `http://localhost:8765/oauth/callback` in Epic, use the identical value for `OAUTH_REDIRECT_URI`, and omit the two TLS settings.

Restart the viewer. Use the exact address the launcher opens throughout sign-in. Verify the **Epic Sandbox** banner and client ID suffix. Shell variables override `.env.sandbox`, which overrides `config.toml`. The viewer uses [config.example.toml](config.example.toml) when no local TOML file exists.

### Repeat the live lab test

1. Click **Discover SMART metadata**. Check for HTTP 200 and validated endpoints.
2. Choose **Camila Lopez**. Expand **Choose the read/search APIs to request**, click **Clear all API variants**, then select **Observation.Search (Labs)**. The viewer always requests Patient read.
3. Click **Connect to Epic sandbox**. Sign in on Epic’s page with the matching account from [Sandbox Test Data](https://fhir.epic.com/Documentation?docId=testpatients). For this test, share **Demographic Information** and **Results**.
4. Verify that **Patient.read** succeeded and that the name and ID match the test profile. Confirm the patient.
5. In **FHIR details**, select **Laboratory observations**, set **Page size** to 5 and click **Send FHIR GET**. Compare the returned observations with the **Labs** tab. Sandbox data can change.
6. Click **Disconnect and clear this session** when finished.

## Connect to a production server

**Production support is limited to one configured Epic service.** The viewer validates a fixed FHIR base URL and authorization endpoints. Changing an environment variable alone cannot add another health system. End-to-end production sign-in has not been verified.

Before using real records, test your chosen APIs in the sandbox. Confirm that your health system accepts the production registration and the exact [HTTPS callback](#configure-the-app). Review Epic’s [distribution criteria](https://fhir.epic.com/Documentation?docId=patientfacingfhirapps) and [registration rules](https://fhir.epic.com/Documentation?docId=epiconfhirrequestprocess) before activation. Automatic distribution can reach multiple organizations.

1. Start the viewer with HTTPS at `https://127.0.0.1:8765`. Production requires explicit selection after startup.
2. Create the separate production settings file at the path specified in [the configuration module](app/config.py). Use the following template. Replace both placeholders before connecting.

   ```dotenv
   APP_ENV=production
   FHIR_BASE_URL=REPLACE_WITH_EXACT_R4_URL_FROM_APP_CONFIG
   EPIC_CLIENT_ID=REPLACE_WITH_PRODUCTION_CLIENT_ID
   OAUTH_REDIRECT_URI=https://127.0.0.1:8765/oauth/callback
   OAUTH_CLIENT_TYPE=public
   SMART_SCOPE_VERSION=2
   ```

3. Select **Production Server**. Check the banner and client ID suffix, then click **Discover SMART metadata**. Continue only after endpoint validation succeeds.
4. Start with Patient read and lab results. Review the terms in the viewer. If you agree, check the box to accept them and confirm access to real records. Sign in only on your health system’s MyChart page and review the requested permissions.
5. Verify your name, date of birth and patient ID. Disconnect if they do not match. Otherwise, confirm the patient and click **Load selected records**. Compare the results with MyChart.

## Export and deletion

**Exports contain unencrypted health information and identifiers.** Review the destination and backup settings before saving. Production exports require separate confirmation.

In **FHIR details**, choose **Save raw responses to private local data folder**. This saves only the data already loaded. The export includes raw JSON, request metadata and a manifest with counts, remaining pages, attachment coverage and errors.

| Platform | Export root |
| --- | --- |
| macOS | `~/Library/Application Support/PersonalFHIRExplorer/exports/` |
| Linux | `$XDG_DATA_HOME/PersonalFHIRExplorer/exports/`, defaulting to `~/.local/share/PersonalFHIRExplorer/exports/` |
| Windows | `%LOCALAPPDATA%/PersonalFHIRExplorer/exports/` |

Select **Saved Exports** in the top bar. Switching from an active connection clears unsaved records. Choose **Open export** by source and modification time. Keep the original folder structure and files together in the app's export directory.

**Anyone who can access the running local viewer can open saved exports without a MyChart sign-in.** Use it on a private device. **Chart review** shows saved records and attachments. **FHIR details** shows saved responses, requests and the export manifest. Neither tab fetches missing pages or new records. **Close export** clears the view and keeps the files.

To remove a saved copy, use **Confirm deletion** and **Delete this export** in a connected session for that patient. Backups and synchronized folders may retain copies.

**Disconnect** clears the local connection and in-memory results. Saved exports remain on disk. MyChart sign-out and consent revocation are separate actions. Local sessions expire after one hour. The viewer keeps access tokens in memory and does not request refresh tokens.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `ModuleNotFoundError: httpx` | The shell may be using Conda base. Start with `./.conda/bin/python -m app` from the project root on macOS or Linux. |
| Port 8765 in use | Check for an existing copy. If you change the port, update the listener, callback settings and Epic registration together. |
| Invalid client or redirect | Verify the client ID for the selected environment and the exact callback on the same Epic registration. Restart after edits. |
| Discovery fails | Check the R4 base and network access. A fallback CapabilityStatement is available for inspection only. The app ignores environment proxies by default. |
| Patient mismatch | Check the selected profile against the current Epic test account. A mismatch stops the flow before Patient read. |
| Disabled query | Compare selected APIs and granted scopes. For a lab-only grant, use **Laboratory observations** without a code. |
| HTTP 400 or 422 | Inspect the query and OperationOutcome for unsupported parameters. |
| HTTP 401 or 403 | Reconnect after a 401. For a 403, check consent, scopes, registration and organization access. |
| HTTP 429 | Inspect the server’s Retry-After value before retrying. |

## Development

Run the test suite from the repository root. It uses synthetic fixtures and mocked network responses.

```sh
conda run -p "$PWD/.conda" python -m unittest discover -s tests -v
```

See [environment.yml](environment.yml) for the Python environment, [requirements.txt](requirements.txt) for direct dependencies and [requirements.lock](requirements.lock) for pinned versions.

## Sandbox API reference

The default selection includes **48 read-only API variants across 19 resource types**. Patient read is automatic. The other 47 variants map to 22 search groups in [the query presets](app/presets.py).

- **Restore default APIs** resets the sandbox checklist. **Select all API variants** includes additional APIs beyond the checklist. Disconnect and reconnect to request different permissions.
- **Granted scopes** determine which searches can run. A lab-only grant permits laboratory observations but can exclude other categories and code-only searches.
- **Documents** require DocumentReference search for metadata and Binary read for linked content. Structured lab values use Observation.Search (Labs).
- **Specimens** use IDs from loaded observations, diagnostic reports and orders. If the viewer skips this search, load the related records first.

### Retrieval limits

By default, paging stops at 20 pages or 2,000 records per query. Adjust `max_pages` (up to 100) and `max_records` (up to 10,000) under `[app]` in `config.toml`, then restart. Each Epic response is limited to 8 MiB. A connection can retain up to 48 MiB of FHIR response data across 500 GET attempts.

### Selected R4 APIs

Use these names when choosing incoming APIs in Epic. Several variants can share a request or permission. A successful search alone cannot confirm access to each variant.

<details>
<summary>Show all 48 R4 API variants</summary>

1. AllergyIntolerance.Search (Outside Record) (R4)
2. AllergyIntolerance.Search (Patient Chart) (R4)
3. Binary.Read (Clinical Notes) (R4)
4. Binary.Read (Outside Record - Clinical Notes) (R4)
5. CarePlan.Search (Longitudinal) (R4)
6. CarePlan.Search (Outside Record) (R4)
7. CareTeam.Search (Longitudinal CareTeam) (R4)
8. CareTeam.Search (Outside Record) (R4)
9. Condition.Search (Encounter Diagnosis) (R4)
10. Condition.Search (Outside Record Encounter Diagnosis) (R4)
11. Condition.Search (Outside Record Health Concern) (R4)
12. Condition.Search (Outside Record Problems) (R4)
13. Condition.Search (Problems) (R4)
14. Coverage.Search (Outside Record) (R4)
15. Coverage.Search (Patient Insurance Information) (R4)
16. Device.Search (Implants) (R4)
17. Device.Search (Outside Record) (R4)
18. DiagnosticReport.Search (Outside Record Results) (R4)
19. DiagnosticReport.Search (Results) (R4)
20. DocumentReference.Search (Clinical Notes) (R4)
21. DocumentReference.Search (Outside Record - Clinical Notes) (R4)
22. Encounter.Search (Outside Record) (R4)
23. Encounter.Search (Patient Chart) (R4)
24. Goal.Search (Outside Record) (R4)
25. Goal.Search (Patient) (R4)
26. Immunization.Search (Outside Record) (R4)
27. Immunization.Search (Patient Chart) (R4)
28. MedicationDispense.Search (Outside Record) (R4)
29. MedicationRequest.Search (Outside Record) (R4)
30. MedicationRequest.Search (Signed Medication Order) (R4)
31. Observation.Search (Assessments) (R4)
32. Observation.Search (Labs) (R4)
33. Observation.Search (Outside Record Results) (R4)
34. Observation.Search (Outside Record Screening Assessment) (R4)
35. Observation.Search (Outside Record Smoking Status) (R4)
36. Observation.Search (Outside Record Vital Signs) (R4)
37. Observation.Search (SmartData Elements) (R4)
38. Observation.Search (Social History) (R4)
39. Observation.Search (Vital Signs) (R4)
40. Patient.Read (Demographics) (R4)
41. Procedure.Search (Outside Record) (R4)
42. Procedure.Search (Surgeries) (R4)
43. ServiceRequest.Search (Orders) (R4)
44. Specimen.Search (Outside Record) (R4)
45. Specimen.Search (Patient Chart) (R4)
46. MedicationDispense.Search (Fill Status) (R4)
47. DocumentReference.Search (Labs) (R4)
48. Binary.Read (Labs) (R4)

</details>

## Disclaimer

Personal FHIR Explorer is an independent project for personal and educational use. It is provided as is, without warranty. Use it at your own risk.

Records may be incomplete, outdated or displayed incorrectly. Do not rely on the viewer for diagnosis, treatment or emergency care. Protect your device and any exported health information.

This project has no affiliation with or endorsement from Epic or any healthcare organization. Use your own developer registration and follow the applicable [Epic terms](https://fhir.epic.com/Resources/Terms).
