# dvbackup: step-by-step guide

All commands are run from `plugins\dvbackup\scripts` unless noted. Windows PowerShell 5.1 is fine.

## A. One-time setup
1. Install prerequisites: Python 3.9+, `pac` CLI, `git`, `git lfs` (`git lfs install`), `gh` (`gh auth login`), optional Azure CLI.
2. `pip install requests azure-identity`
3. Sign in to the SOURCE environment:
   - `pac auth create --name source --environment https://<org>.crm.dynamics.com`
   - `pac org who` -> confirm it is the right environment.
   - Token for the Python scripts: `az login --tenant <TENANT_ID>` (or set `TENANT_ID`, `CLIENT_ID`, `CLIENT_SECRET` for a service principal; otherwise a browser prompt opens).
4. `$env:DATAVERSE_URL = "https://<org>.crm.dynamics.com"` (or pass `--url`).

## B. Back up
1. **Discover**: `python discover.py --out inventory.json`. Review the summary and `inventory.json` (solutions, apps, flows, connection references, env vars, Power Pages sites, tables with row counts).
2. **Choose scope** (optional): create `backup.config.json`
   ```json
   {"solutions": ["MySolution"], "tables_include": [], "tables_exclude": ["mailmergetemplate"], "pages": true, "max_file_mb": 50}
   ```
   Defaults: all unmanaged non-system solutions; all data tables with rows except system noise and `mspp_*`.
   Anything not in an unmanaged solution is NOT exported: add it to a solution in the maker portal first.
3. **Run a local test**: `python backup.py --url $env:DATAVERSE_URL --out C:\Dev\dvbackup-<env> --config backup.config.json`
4. **Review**: `data\_skipped.json`, any "possible secrets" warning, `manifest.json`, `settings\*.template.json`.
5. **Push to a private repo**: add `--repo <owner>/dvbackup-<env> --push` (creates the private repo if missing; refuses public ones). Each run = one commit on `main`.
6. Repeat step 3/5 to take a new backup; git history is the version history.

## C. Restore (new environment, possibly new tenant/geo)
Work from a clone of the backup repo (`git clone ...; git lfs pull`); it contains `RESTORE.md` and `tools\dvbackup\restore.py`. Let `$R = "python tools\dvbackup\restore.py"`.
1. **Authenticate to the target**: `pac auth create --name target --tenant <TARGET_TENANT> --environment <URL>`; `az login --tenant <TARGET_TENANT>` (or SP env vars). `pac org who` must show the target.
2. **Create environment** (skip if it exists): `$R create-env --name "<name>" --type Sandbox --region <region> --currency <ISO> --language <LCID> --domain <sub>`. Currency/language must match `settings\organization.json`. Then `pac admin list` for the URL and re-run step 1.
3. **Users**:
   - Same tenant: `$R users --url <URL> --create --same-tenant`.
   - Different tenant: copy `settings\user-map.template.json` to `settings\user-map.json`, fill `target_upn`, run `$R users --url <URL> --tenant <TENANT>`; then assign security roles.
4. **Connections and variables**: create the needed connections in the target (Power Automate > Connections). For each solution, copy `settings\<sol>.settings.template.json` to `settings-filled\<sol>.settings.json` and fill env var values and connection IDs (secret values come from you).
5. **Solutions**: `$R solutions --url <URL>` (order dependencies via `solution-order.json`, a JSON list of folder names, if an import fails). Then `pac solution publish`.
6. **Data**: `$R data --url <URL> --dry-run`, then `$R data --url <URL>`. Check `restore-failures.json`; the step is idempotent, so fix and re-run.
7. **Power Pages**: `$R pages --url <URL>`; activate the site in the Power Platform admin center; update site settings/URLs, identity providers, custom domain/DNS.
8. **Verify**: `$R verify --url <URL>` (row counts); open each app, test flows (re-enable/re-auth), browse the site.

## D. Using the agent
Point a Copilot agent at the backup repo and say: "Follow RESTORE.md to restore this into <URL> on tenant <ID>". The `dv-backup` and `dv-restore` skills prompt for the choices above.

## Troubleshooting
- Wrong environment: stop; re-run `pac org who` and check `DATAVERSE_URL`.
- 401 errors: re-run `az login --tenant ...`.
- Data failures on lookups: restore the referenced table/user first or add it to the user map.
- Not restorable: secrets, audit history, flow run history, licenses, Entra config.
