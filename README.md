# Dataverse backup (`dvbackup`)

Skills to back up a Power Platform **Dataverse developer or sandbox environment** into a **private** git repo and restore
it into a new environment (same or different tenant/geography).

> **NOT for backing up production.** Backups contain your data; always use a private repo. Review the limitations below.

Two skills: **`dv-backup`** and **`dv-restore`**.

## What is captured
Unmanaged solutions (unpacked, diff-friendly), an auto-created `DVBackupAll` solution holding customizations that live only
in the Default solution, deployment-settings templates (env vars, connection references), organization settings, security
(business units, teams, roles, users), per-table JSON data with GUIDs/lookups/N:N, file columns (Git LFS), and Power Pages
sites. Secrets and credentials are never exported; a user map and connection template are generated instead.

## Prerequisites
| Need | Notes |
|---|---|
| Python 3.9+ | `pip install requests azure-identity` |
| Power Platform CLI `pac` | `pac auth create --environment <url>` for source and target |
| `git` + `git lfs` | `gh` (GitHub CLI) only if using `--push` |
| Auth | `az login`, or service principal env vars `TENANT_ID`, `CLIENT_ID`, `CLIENT_SECRET`; else interactive browser |
| Permissions | System Administrator in source and target; Power Platform admin to create environments |
| A **private** GitHub repo per environment | Never back up into a public repo |

## Install
**Copilot CLI**
```
copilot plugin marketplace add readyxrm/dataversebackup
copilot plugin install dvbackup@dataversebackup
```
**Manual:** `git clone https://github.com/readyxrm/dataversebackup` and run the scripts directly, or copy `skills/*` into
your agent's skills folder.

## Use
Ask your agent: *"Back up my Dataverse environment https://org.crm.dynamics.com"* (`dv-backup`), or
*"Restore this backup into https://new.crm.dynamics.com"* (`dv-restore`). Or run directly:
```
python scripts/backup.py --url <URL> --out ../dvbackup-<env> --repo <owner>/dvbackup-<env> --push
cd ../dvbackup-<env>
python tools/dvbackup/restore.py <create-env|users|solutions|data|pages|verify> --url <NEW_URL>
```
Full walkthrough: [GUIDE.md](GUIDE.md). Agent runbook: [scripts/RESTORE.md](scripts/RESTORE.md).

## Gotchas
- `pac solution`/`pac pages` use the **active** pac profile, not `--url`; run `pac auth select --name <profile>` first (the tools abort on mismatch).
- Backup creates an unmanaged solution `DVBackupAll` in the source environment.
- Connection references need connections created manually in the target.
- Power Pages sites need activating, and URLs/identity providers fixed, after restore.

## Limitations
Secrets, audit history, flow run history, user licenses, Entra configuration and external (guest) users are not restorable.
Platform-managed tables (bots, AI config, queue/team memberships, etc.) are skipped. Validated with a round trip into a
fresh same-tenant sandbox; test a restore before relying on a backup.

License: MIT
