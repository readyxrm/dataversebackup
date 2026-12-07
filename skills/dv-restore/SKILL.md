---
name: dv-restore
description: Restore a dvbackup backup repo into a new or empty Dataverse environment, including environment creation, user mapping, solutions, data, and Power Pages, across tenants or geographies. Use when the user wants to recreate, restore, migrate, or clone a Dataverse environment from a git backup.
---

# Dataverse environment restore

The backup repo contains `RESTORE.md` (full runbook) and `tools/dvbackup/restore.py`. Read `RESTORE.md` and `manifest.json` first and follow them in order.

## Questions to ask the user before acting
- Same tenant or different? Same or different region/geo? New environment or an existing empty one? Environment type, name, domain, and which currency/language (must match the source `settings/organization.json`).
- Service principal or interactive sign-in? (Secrets only via env vars, never written to files.)
- Cross-tenant: who maps to whom (fill `settings/user-map.json`)? Same tenant: create missing users (`users --create --same-tenant`).
- Connections for connection references and values for secret env vars (the user must provide; never invent).

## Steps (from the backup repo root)
`check-chars` (no illegal characters in any file/asset) -> `create-env` -> authenticate to target (`pac auth create`) -> `users` -> fill `settings-filled/*.settings.json` -> `solutions` -> `data --dry-run` then `data` -> `pages` -> `verify`.
Stop if `pac org who` is not the intended target. Report failures from `restore-failures.json`, then list manual follow-ups (Power Pages activation, URLs, identity providers, DNS, re-auth of flows).
