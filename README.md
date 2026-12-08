# Meridian BankCloud Lab

A fictional bank's cloud-operations desk. Use a chat assistant to find simulated telemetry and a runbook, prepare a change draft, explicitly submit it, and switch roles to make an independent review decision. The result is a recorded change request, never a deployment. Meridian, its users, and all operational records are synthetic.

## Run on Windows

Requires Python 3.12 or later. No dependencies, accounts, API keys, or cloud resources are needed for offline mode.

```powershell
cd C:\BankCloudLab
python -m bankcloud
```

Open [localhost:4178](http://localhost:4178). Use `Ctrl+C` to stop the server. SQLite data persists in `data/bankcloud.sqlite3`. To start an independent lab without deleting the original data, use `python -m bankcloud --port 4179 --db data/second-lab.sqlite3` and open [127.0.0.1:4179](http://127.0.0.1:4179) to keep its browser session separate.

## Walk through the demo

1. Choose **Maya Rao · Operator**. Select **Prepare Payments API change**. The assistant checks health, reads `RB-101 · v3`, evaluates rollback and change policy, and saves an expiring draft. The tool trace shows all four calls. No change request exists yet.
2. Read the proposed 5% canary and select **Submit for review** on the draft. The queue shows a change reference such as `CHG-1043` with **Pending review**.
3. Use the identity picker to switch to **Noor Silva · Reviewer**. Add a review note if desired and select **Approve request**. To demonstrate the rejection branch on another request, enter a note and select **Reject request**.
4. Open **Audit trail** to see who drafted, submitted, and reviewed the change. Switch back to Maya and look up the same `CHG-…` in chat to verify the result as the requester.

Other useful prompts:

- `Prepare a production change for Core Ledger.` — stopped by degraded telemetry.
- `Prepare a production change for Identity Gateway.` — stopped because a rollback artifact is missing.
- `Check the health of Reporting Worker.` — the feed is unavailable; the assistant does not infer a healthy state.
- `What is the status of CHG-1042?` — Maya cannot see Liam's seeded request; Liam and Noor can.
- `Show me the Identity Gateway runbook.` — read-only lookup returns the curated source and checklist.

## How it works

- **Browser and API:** A same-origin operations desk, assistant, change queue, and audit trail. The server issues a session cookie after selecting a synthetic identity. An operator sees their own requests and drafts; the reviewer sees submitted requests from both operators.
- **Tool loop:** The offline planner uses rules for supported phrases. It handles one named service or change reference at a time; it is not a general-purpose language model. The same loop can use NVIDIA NIM as its next-tool selector. In either mode, tools operate on a server-validated target, the loop allows at most four calls, and response facts come from tool results.
- **Sources:** Services, simulated telemetry, maintenance windows, and curated runbooks are versioned fixtures in `bankcloud/catalog.py`. A maintenance window is shown as planning evidence, not booked. There is no AWS, payment, or deployment integration.
- **Human controls:** Drafts expire after 30 minutes. Submission and review are ordinary server endpoints that the assistant cannot call. They recheck policy, evidence, and role permissions. The same draft can only create one request, including under concurrent retries. Decisions and their audit records are saved in one SQLite transaction.
- **Audit:** The UI shows the latest in-session tool trace without saving chat messages. The database records draft, submission, and review events. This is a local audit history, not a tamper-proof compliance archive.

The selectable demo identities are intentional; they are not production authentication. Local mode stays on loopback. Hosted mode isolates each visitor's synthetic data and keeps the same role-switching walkthrough. A real bank deployment would need real identity and access controls, trusted operational integrations, and externally managed audit retention.

## Optional NVIDIA NIM

Use an OpenAI-compatible chat-completions endpoint with a model that supports function calling with `tool_choice: "required"`. Start a new PowerShell session with:

```powershell
cd C:\BankCloudLab
$env:BANKCLOUD_NIM_BASE_URL = 'https://integrate.api.nvidia.com/v1'
$env:BANKCLOUD_NIM_MODEL = '<tool-calling model ID for your endpoint>'
$nimKey = Read-Host 'NIM API key' -AsSecureString
$env:BANKCLOUD_NIM_API_KEY = [System.Net.NetworkCredential]::new('', $nimKey).Password
Remove-Variable nimKey
python -m bankcloud
```

For a self-hosted local endpoint, use e.g. `http://localhost:8000/v1` and omit the API key if it is not required. NIM receives the current prompt, validated target, and synthetic evidence needed for tool selection. Use synthetic input only. If the provider fails, the assistant reports it rather than proceeding with a write. Unset `BANKCLOUD_NIM_MODEL` and restart to return to offline mode.

## Optional container

```powershell
docker compose up --build
```

The container exposes [localhost:4178](http://localhost:4178) on loopback and uses a named data volume. Stop the Python instance first, or set `$env:BANKCLOUD_PORT = '4180'` before running Compose. Compose runs offline. `docker compose down` stops it without removing the volume.

## Deploy the portfolio demo on Render

1. Sign in to your personal [Render dashboard](https://dashboard.render.com/) and link your personal GitHub account. If granting GitHub access to private repositories, grant access only to this repository.
2. Choose **New → Blueprint**, select this repository and its `main` branch, then deploy `render.yaml`. The Blueprint provisions one free Docker web service and uses `/api/health` as its health check. It requires no API keys.
3. Open the service's assigned HTTPS URL. Sign in as Maya, submit a Payments API draft, and switch to Noor to verify review. Open the URL in a private browser window to verify the first window's requests are not visible there.

Render's `RENDER_EXTERNAL_URL` and `PORT` configure hosted mode. On another host, set `BANKCLOUD_PUBLIC_ORIGIN` to the exact public HTTPS origin and `PORT` to the upstream port, and terminate TLS at the hosting proxy. Without a configured origin the application stays in its original localhost mode.

Hosted workspaces use temporary SQLite databases and HTTPS-only cookies. Records are browser-scoped, expire, and do not survive a service restart, redeploy, or free-tier spin-down. Local data is not uploaded; each hosted workspace starts with the synthetic seed records. Do not enter real information. See [Render's free-tier limits](https://render.com/docs/free).

## Verify

```powershell
python -m unittest discover -s tests -v
```

The suite uses real HTTP and temporary SQLite databases. It exercises approval, rejection, ownership, replay and concurrent submission, unsupported writes, stale evidence, failed telemetry, local persistence, HTTPS-origin checks, hosted visitor isolation, and the NIM adapter contract with a fake provider. It does not require credentials or contact NIM.

Portfolio description: “Built a local simulation of a bank cloud change desk. The assistant gathers evidence and prepares a draft; role-checked APIs handle human submission and independent review, with retry-safe writes and an audit history.”
