# Restore runbook (for an AI agent or human)

This backup repo is self-contained: `solutions/` (unpacked unmanaged), `data/` (per-table JSON + `_schema.json`),
`settings/`, `security/`, `pages/` (Power Pages), `files/` (file columns, Git LFS), and `tools/` (the restore scripts).
Never commit secrets. Secrets are NOT in this backup and must be re-entered (see step 6).

Tools: `pac` CLI, Python 3.9+ (`pip install requests azure-identity msal`), `git`, `git lfs`.
Run commands from the repo root. Replace `<URL>` with the new environment URL.

## 0. Read first
- `manifest.json` – source environment, version, date.
- `settings/inventory-summary.json` – what existed (apps, flows, connectors, Power Pages, ...).
- Ask the user: same tenant or different? Same or different region/geo? New environment or existing empty one?
  Then confirm everything below that depends on the answer.

## 1. Authenticate to the TARGET tenant
- Interactive: `pac auth create --name target --tenant <TENANT_ID> --environment <URL>`
- Service principal: `pac auth create --name target --applicationId <ID> --clientSecret $env:CLIENT_SECRET --tenant <TENANT_ID> --environment <URL>`
  (the app registration needs System Administrator in the target environment).
- For the Python scripts set `TENANT_ID`, `DATAVERSE_URL` (and `CLIENT_ID`/`CLIENT_SECRET` for a service principal) as env vars, or pass `--tenant`/`--url`.
- Verify with `pac org who`. STOP if it is not the intended environment.

## 2. Create the environment (skip if one exists)
`python tools/dvbackup/restore.py create-env --name "<NAME>" --domain <subdomain>` – type, region (geo), currency and language default to the source environment recorded in `manifest.json` (`environment_info`); override with `--type`, `--region <unitedstates|europe|...>`, `--currency <ISO>`, `--language <LCID>`.
- Requires Power Platform admin rights and Dataverse capacity. Use `pac admin list-regions`/`pac admin list` to check names.
- **Currency and base language cannot be changed later; match the source** (`settings/organization.json`: `languagecode`, base currency).
- Different geo: some features (AI/Copilot, certain connectors) may be unavailable; note and continue.
- Install the same Dynamics/first-party apps if the source used them (e.g. Sales, Service) before importing solutions that depend on them.

## 3. Users
- Same tenant: `python tools/dvbackup/restore.py users --url <URL> --create --same-tenant` creates the users that are missing (they must exist in Entra ID and have a license).
- Different tenant: copy `settings/user-map.template.json` to `settings/user-map.json`, fill `target_upn` for each user to keep, then run `users --url <URL> --tenant <TENANT>`. Unmapped users' records fall back to the running user as owner.
- Re-assign security roles/teams afterwards (role definitions are inside the solutions; membership is in `security/`).

## 4. Settings files
- For each solution, copy `settings/<solution>.settings.template.json` to `settings-filled/<solution>.settings.json` and fill:
  - `EnvironmentVariables[].Value` (secret-type variables must be entered by the user),
  - `ConnectionReferences[].ConnectionId` – the user must create the connections in the target first (Power Automate > Connections) and give you their IDs. Never invent IDs.
- Different tenant: update tenant-specific values (SharePoint URLs, Azure resource URLs, app registration IDs).

## 5. Solutions
`python tools/dvbackup/restore.py solutions --url <URL>` (packs and imports each folder in `solutions/` as unmanaged, alphabetical or by `solution-order.json` – list dependencies first if import fails). Resume after a failure with `--only A,B`; large imports can take long, so tune `--max-wait <minutes>` (default 120). File-column names that unpack stored URL-decoded (e.g. a comma vs `%2C`) are fixed automatically before packing (`packfix.py`).
Then publish all customizations (`pac solution publish`) and re-activate cloud flows if needed.

## 6. Data
- Dry run: `python tools/dvbackup/restore.py data --url <URL> --dry-run`
- Real run: `python tools/dvbackup/restore.py data --url <URL>` – tables are imported in dependency order, GUIDs preserved (PATCH upsert), circular/self lookups set in a second pass, N:N associated, file columns uploaded.
- Review `restore-failures.json`; fix and rerun (idempotent).
- Excluded on purpose: users, business units, queues, mailboxes, audit, system noise, Power Pages `mspp_*` tables (they come with `pages/` and the Website solution).

## 7. Power Pages
`python tools/dvbackup/restore.py pages --url <URL>` (runs `pac pages upload`). Then:
- Activate the site (Power Platform admin center > Power Pages) – URL/website name will differ; update `mspp_` site settings that contain the old URL, custom domain, and DNS.
- Re-create identity providers/app registrations (client secrets are not backed up) and update redirect URLs.
- Re-link web roles/contacts for site users; re-configure CDN, WAF and custom certificates.

## 7b. Check for illegal characters
`python tools/dvbackup/restore.py check-chars` – scans every file name and text file in the backup for illegal characters (Windows-reserved name characters, control chars, invalid UTF-8, U+FFFD, mojibake). Add `--fix` to rename/strip the safe cases. `backup.py` runs the same check (step `charcheck`, `--fix-chars` to auto-fix) before committing and aborts on errors.

## 8. Verify
`python tools/dvbackup/restore.py verify --url <URL>` – compares per-table row counts. Also open each app, run each flow, browse the site.

## Known limitations
Secrets (env var secrets, connection credentials, plug-in secure config, identity provider secrets), audit history, email/activity history in
excluded tables, user passwords/licenses, Power BI/Dataflows outside Dataverse, flow run history, and Azure/Entra configuration are not restorable from this backup.
