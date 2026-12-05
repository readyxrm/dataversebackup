---
name: dv-backup
description: Back up an entire Dataverse environment (unmanaged solutions, settings, security, all table data, file columns, Power Pages) into a private git repository so it can be recreated later in a new environment or tenant. Use when the user asks to back up, snapshot, archive, or export a Dataverse / Power Platform environment to git.
---

# Dataverse environment backup

Scripts live in `${PLUGIN_ROOT}/scripts` (Python 3.9+, `pip install requests azure-identity`, `pac` CLI, `git`, `git lfs`, `gh`).

## Workflow
1. **Preflight** (stop and ask if any check fails): `pac auth list` / `pac org who` show the intended environment; `DATAVERSE_URL` matches it.
2. **Discover**: `python scripts/discover.py --out inventory.json`. Present the summary (solutions, apps, flows, connectors, connection references, env vars, plug-ins, PCF, roles/BUs/teams/users, Power Pages sites, tables with row counts) and ask the user what to include. Record the choice in a `backup.config.json`:
   `{"solutions": [...], "tables_include": [...], "tables_exclude": [...], "pages": true, "max_file_mb": 50}`.
   Warn that components not in any unmanaged solution are NOT captured by solution export; offer to add them to a new "backup" solution first.
3. **Backup repo**: one PRIVATE repo per environment (e.g. `<org>/dvbackup-<env>`). Never push to a public repo.
4. **Run**: `python scripts/backup.py --out <repo-dir> --config backup.config.json --repo <owner/name> --push`
   (steps: `solutions,settings,data,pages`; omit `--push` to commit locally). One commit per run on `main`; large files use Git LFS.
5. **Review** warnings: `data/_skipped.json` (unreadable/over-cap items) and possible-secret hits. Secrets are never exported; credential columns are skipped.
6. Report: tables/rows backed up, solutions exported, Power Pages sites, skipped items, and what must be re-entered on restore (connections, secrets).

Never commit secrets (`.env`, client secrets, tokens). Update `CHANGELOG.md` for repo changes.
