"""Back up a Dataverse environment into a (private) git repo.

Usage:
  python backup.py --out <backup-repo-dir> [--config backup.config.json]   [--steps solutions,settings,data,pages,charcheck]
                     [--fix-chars] [--push] [--repo owner/name]

Config (optional JSON):
  {"solutions": ["name", ...],        # default: all unmanaged, visible, non-system solutions
   "tables_include": ["x"], "tables_exclude": ["y"],   # data selection overrides
   "pages": true, "max_file_mb": 50}
"""
import argparse
import base64
import datetime
import json
import os
import re
import shutil
import subprocess
import sys

import charcheck
from dv import Dv, assert_pac_env
from discover import discover, summarize

SYSTEM_SOLUTIONS = {"Default", "Active", "Basic", "CRM", "Website"} | {"msdyn_PowerAppsChecker", "msdyn_PowerAppsCheckerAnchor",
                                                                      "msdyn_ContextualHelp", "msdyn_ContextualHelpAnchor"}
# Never restored as rows: users/BUs are handled by the users step.
SKIP_ROW_COLUMNS = {"versionnumber", "timezoneruleversionnumber", "utcconversiontimezonecode",
                    "importsequencenumber", "overriddencreatedon"}
SECRET_RE = re.compile(r"(client_?secret|password|accountkey|sharedaccesskey|-----BEGIN [A-Z ]*PRIVATE KEY)\s*[\"':=]\s*\S{8,}", re.I)
IS_WIN = os.name == "nt"


def run(cmd, check=True, **kw):
    print("  $", " ".join(cmd))
    return subprocess.run(cmd, check=check, shell=IS_WIN, **kw)


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")


# ---------------- solutions ----------------
BACKUP_SOLUTION = "DVBackupAll"


def ensure_backup_solution(dv, inv):
    """Create/refresh an unmanaged solution holding every custom component that lives only in the Default solution,
    so a solution export captures all unmanaged customizations."""
    custom = [s for s in inv["solutions"] if not s["ismanaged"] and s["uniquename"] not in SYSTEM_SOLUTIONS
              and s["uniquename"] != BACKUP_SOLUTION]
    prefixes = sorted({s["prefix"] for s in custom if s["prefix"]})
    if not prefixes:
        return None
    pub_id = dv.get("publishers?$select=publisherid&$filter=customizationprefix eq '%s'" % prefixes[0])["value"][0]["publisherid"]
    if not dv.get("solutions?$select=solutionid&$filter=uniquename eq '%s'" % BACKUP_SOLUTION)["value"]:
        r = dv.request("POST", "solutions", json={
            "uniquename": BACKUP_SOLUTION, "friendlyname": "DV Backup (all unmanaged customizations)",
            "version": "1.0.0.0", "publisherid@odata.bind": "/publishers(%s)" % pub_id})
        r.raise_for_status()
    allp = {p["customizationprefix"] for p in dv.get("publishers?$select=customizationprefix&$filter=isreadonly eq false")["value"]
            if p["customizationprefix"]}
    pre = tuple(p + "_" for p in sorted(allp | set(prefixes)))
    comps = []  # (type, id)
    for e in dv.get("EntityDefinitions?$select=LogicalName,MetadataId&$filter=IsCustomEntity eq true and IsManaged eq false")["value"]:
        comps.append((1, e["MetadataId"]))
    for g in dv.get("GlobalOptionSetDefinitions?$select=Name,MetadataId,IsCustomOptionSet,IsManaged")["value"]:
        if g["IsCustomOptionSet"] and not g["IsManaged"] and g["Name"].startswith(pre):
            comps.append((9, g["MetadataId"]))
    for p in pre:
        for w in dv.get("webresourceset?$select=webresourceid&$filter=startswith(name,'%s')" % p)["value"]:
            comps.append((61, w["webresourceid"]))
    # everything already in the user's own solutions, so the backup solution is self-contained
    for s in custom:
        sid = dv.get("solutions?$select=solutionid&$filter=uniquename eq '%s'" % s["uniquename"])["value"][0]["solutionid"]
        for c in dv.get("solutioncomponents?$select=componenttype,objectid&$filter=_solutionid_value eq %s" % sid)["value"]:
            if c["componenttype"] != 401:  # 401 roots are not serialised into the export and break import
                comps.append((c["componenttype"], c["objectid"]))
    r = dv.request("GET", "EntityDefinitions?$select=LogicalName&$filter=IsCustomEntity eq false&$expand=Attributes("
                   "$select=LogicalName,MetadataId;$filter=IsCustomAttribute eq true and AttributeOf eq null)")
    for e in r.json().get("value", []):
        for a in e.get("Attributes", []):
            if a["LogicalName"].startswith(pre):
                comps.append((2, a["MetadataId"]))
    for ctype, path, key, col in (
            (29, "workflows?$select=workflowid,name&$filter=ismanaged eq false and type eq 1", "workflowid", "name"),
            (80, "appmodules?$select=appmoduleid,uniquename&$filter=ismanaged eq false", "appmoduleid", "uniquename"),
            (380, "environmentvariabledefinitions?$select=environmentvariabledefinitionid,schemaname&$filter=ismanaged eq false",
             "environmentvariabledefinitionid", "schemaname"),
            (300, "canvasapps?$select=canvasappid,name&$filter=ismanaged eq false", "canvasappid", "name"),
            (20, "roles?$select=roleid,name&$filter=ismanaged eq false", "roleid", "name"),
            (91, "pluginassemblies?$select=pluginassemblyid,name&$filter=ismanaged eq false", "pluginassemblyid", "name"),
            (66, "customcontrols?$select=customcontrolid,name&$filter=ismanaged eq false", "customcontrolid", "name")):
        for x in dv.try_pages(path):
            # web resources/env vars are filtered by custom prefix to skip platform content such as cc_shared/*
            if ctype in (61, 380) and not x[col].startswith(pre):
                continue
            comps.append((ctype, x[key]))
    comps = list(dict.fromkeys(comps))
    added = 0
    for ctype, cid in comps:
        r = dv.request("POST", "AddSolutionComponent", json={
            "ComponentId": cid, "ComponentType": ctype, "SolutionUniqueName": BACKUP_SOLUTION,
            "AddRequiredComponents": ctype in (80, 29), "DoNotIncludeSubcomponents": False})
        added += r.ok
        if not r.ok:
            print("    could not add type %s %s: %s" % (ctype, cid, r.text[:120]))
    print("  %s: %d/%d components added" % (BACKUP_SOLUTION, added, len(comps)))
    dv.request("POST", "PublishAllXml")
    return BACKUP_SOLUTION


def backup_solutions(dv, inv, out, cfg):
    names = cfg.get("solutions")
    if not names:
        names = [s["uniquename"] for s in inv["solutions"]
                 if not s["ismanaged"] and s["uniquename"] not in SYSTEM_SOLUTIONS]
        if cfg.get("backup_solution", True) and ensure_backup_solution(dv, inv) and BACKUP_SOLUTION not in names:
            names.append(BACKUP_SOLUTION)
    names = sorted(names, key=lambda n: (n != BACKUP_SOLUTION, n))  # base components import first
    write_json(os.path.join(out, "solution-order.json"), names)
    for n in names:
        zp = os.path.join(out, ".tmp", n + ".zip")
        os.makedirs(os.path.dirname(zp), exist_ok=True)
        folder = os.path.join(out, "solutions", n)
        shutil.rmtree(folder, ignore_errors=True)
        run(["pac", "solution", "export", "--name", n, "--path", zp, "--managed", "false", "--overwrite"])
        run(["pac", "solution", "unpack", "--zipfile", zp, "--folder", folder, "--packagetype", "Unmanaged",
             "--allowDelete", "true", "--allowWrite", "true", "--clobber"])
        from packfix import fix_filecontent_refs
        _, missing = fix_filecontent_refs(folder)
        if missing:
            print("  WARNING: %d filecontent file(s) referenced but absent from the unpacked %s" % (len(missing), n))
        # deployment settings template: env var values + connection reference ids to fill in on restore
        sp = os.path.join(out, "settings", n + ".settings.template.json")
        os.makedirs(os.path.dirname(sp), exist_ok=True)
        run(["pac", "solution", "create-settings", "--solution-zip", zp, "--settings-file", sp])
    shutil.rmtree(os.path.join(out, ".tmp"), ignore_errors=True)
    return names


# ---------------- settings / security ----------------
def backup_settings(dv, inv, out):
    org = dv.get("organizations?$top=1")["value"][0]
    org = {k: v for k, v in org.items() if not k.startswith("@") and not k.startswith("_") and v is not None
           and not isinstance(v, (dict, list)) and "key" not in k.lower() and "secret" not in k.lower()}
    write_json(os.path.join(out, "settings", "organization.json"), org)
    envdefs = dv.try_pages("environmentvariabledefinitions?$select=schemaname,displayname,type,defaultvalue,description")
    for d in envdefs:
        d.pop("@odata.etag", None)
        if d["type"] == 100000005:  # Secret: value never exported
            d["defaultvalue"] = None
    write_json(os.path.join(out, "settings", "environment-variables.json"),
               sorted(envdefs, key=lambda d: d["schemaname"]))
    write_json(os.path.join(out, "settings", "connection-references.template.json"),
               [{"logicalname": c["logicalname"], "connector": c["connector"], "connectionid": ""}
                for c in inv["connection_references"]])
    write_json(os.path.join(out, "settings", "currencies.json"),
               dv.try_pages("transactioncurrencies?$select=transactioncurrencyid,isocurrencycode,currencyname,exchangerate"))
    write_json(os.path.join(out, "security", "business-units.json"),
               dv.try_pages("businessunits?$select=name,businessunitid,_parentbusinessunitid_value"))
    write_json(os.path.join(out, "security", "teams.json"),
               dv.try_pages("teams?$select=name,teamid,teamtype,description,_businessunitid_value,azureactivedirectoryobjectid"))
    write_json(os.path.join(out, "security", "roles.json"),
               dv.try_pages("roles?$select=name,roleid,_businessunitid_value&$filter=ismanaged eq false"))
    users = dv.try_pages("systemusers?$select=systemuserid,fullname,domainname,internalemailaddress,isdisabled,"
                         "azureactivedirectoryobjectid,_businessunitid_value&$filter=accessmode ne 4 and accessmode ne 5")
    write_json(os.path.join(out, "security", "users.json"), users)
    ids_by_upn = [{"source_upn": u["domainname"], "source_id": u["systemuserid"], "target_upn": "",
                   "target_id": ""} for u in users]
    write_json(os.path.join(out, "settings", "user-map.template.json"), ids_by_upn)
    write_json(os.path.join(out, "settings", "inventory-summary.json"),
               {k: v for k, v in inv.items() if k not in ("tables",)})


# ---------------- data ----------------
def table_schema(dv, t):
    ln = t["logicalname"]
    attrs = dv.get("EntityDefinitions(LogicalName='%s')/Attributes?$select=LogicalName,AttributeType,"
                   "IsValidForCreate,IsValidForUpdate,AttributeOf,IsPrimaryId" % ln)["value"]
    rels = dv.get("EntityDefinitions(LogicalName='%s')/ManyToOneRelationships?$select=ReferencingAttribute,"
                  "ReferencedEntity,ReferencingEntityNavigationPropertyName" % ln)["value"]
    lookups = {}
    for r in rels:
        lookups.setdefault(r["ReferencingAttribute"], []).append(
            {"target": r["ReferencedEntity"], "nav": r["ReferencingEntityNavigationPropertyName"]})
    lookups_set = set(lookups)
    createable = {a["LogicalName"] for a in attrs if a["IsValidForCreate"]}
    # only writable lookups are backed up (audit/read-only lookups such as createdby are not restorable)
    lookups = {k: v for k, v in lookups.items() if k in createable and k not in ("createdby", "modifiedby")}
    cols = sorted(a["LogicalName"] for a in attrs
                  if (a["IsValidForCreate"] or a["LogicalName"] in ("statecode", "statuscode"))
                  and not a["AttributeOf"] and a["AttributeType"] not in ("Virtual", "Uniqueidentifier", "File", "Image")
                  and a["LogicalName"] not in SKIP_ROW_COLUMNS and a["LogicalName"] not in lookups_set)
    filecols = sorted(a["LogicalName"] for a in attrs if a["AttributeType"] in ("File",))
    return {"logicalname": ln, "entityset": t["entityset"], "primaryid": t["primaryid"], "columns": cols,
            "lookups": lookups, "filecolumns": filecols}


def backup_data(dv, inv, out, cfg):
    inc, exc = set(cfg.get("tables_include", [])), set(cfg.get("tables_exclude", []))
    tabs = [t for t in inv["tables"]
            if (t["logicalname"] in inc or (not t["denied"] and (t["rows"] or 0) > 0)) and t["logicalname"] not in exc]
    data_dir = os.path.join(out, "data")
    shutil.rmtree(data_dir, ignore_errors=True)
    schema, counts, skipped = {}, {}, []
    max_bytes = cfg.get("max_file_mb", 50) * 1024 * 1024
    for t in tabs:
        ln = t["logicalname"]
        try:
            sc = table_schema(dv, t)
        except Exception as e:
            skipped.append({"table": ln, "reason": str(e)[:200]})
            continue
        select = list(sc["columns"]) + [sc["primaryid"]] + ["_%s_value" % l for l in sc["lookups"]]
        select = sorted(set(select))
        rows = None
        for _ in range(20):  # drop columns the API rejects as unknown properties, then retry
            try:
                rows = list(dv.pages("%s?$select=%s" % (t["entityset"], ",".join(select))))
                break
            except Exception as e:
                txt = getattr(getattr(e, "response", None), "text", "") or ""
                m = re.search(r"property named '(\w+)'|Column : (\w+)", txt)
                col = (m.group(1) or m.group(2)) if m else None
                if col and col in select:
                    select.remove(col)
                    sc["columns"] = [c for c in sc["columns"] if c != col]
                    continue
                skipped.append({"table": ln, "reason": str(e)[:200] + " " + txt[:200]})
                break
        if rows is None:
            continue
        clean = []
        for r in rows:
            clean.append({k: v for k, v in sorted(r.items()) if "@" not in k and v is not None})
        clean.sort(key=lambda r: r[sc["primaryid"]])
        write_json(os.path.join(data_dir, ln + ".json"), clean)
        for col in sc["filecolumns"]:
            for r in clean:
                rid = r[sc["primaryid"]]
                resp = dv.request("GET", "%s(%s)/%s/$value" % (t["entityset"], rid, col))
                if resp.status_code != 200 or not resp.content:
                    continue
                if len(resp.content) > max_bytes:
                    skipped.append({"table": ln, "id": rid, "column": col, "reason": "file > cap (%d bytes)" % len(resp.content)})
                    continue
                fp = os.path.join(out, "files", ln, rid, col)
                os.makedirs(os.path.dirname(fp), exist_ok=True)
                with open(fp, "wb") as f:
                    f.write(resp.content)
        schema[ln] = sc
        counts[ln] = len(clean)
        print("  %-40s %6d rows" % (ln, len(clean)))
    write_json(os.path.join(out, "data", "_schema.json"), schema)
    write_json(os.path.join(out, "data", "_counts.json"), counts)
    if skipped:
        write_json(os.path.join(out, "data", "_skipped.json"), skipped)
        print("  WARNING: %d items skipped (see data/_skipped.json)" % len(skipped))
    # N:N relationships: store id pairs so restore can associate them
    inter = {t["logicalname"]: t["entityset"] for t in inv["tables"] if t["intersect"]}
    nn = []
    sel = ("SchemaName,Entity1LogicalName,Entity2LogicalName,Entity1IntersectAttribute,Entity2IntersectAttribute,"
           "IntersectEntityName,Entity1NavigationPropertyName,Entity2NavigationPropertyName")
    for r in dv.try_pages("RelationshipDefinitions/Microsoft.Dynamics.CRM.ManyToManyRelationshipMetadata?$select=" + sel):
        if r["Entity1LogicalName"] not in counts or r["Entity2LogicalName"] not in counts:
            continue
        eset = inter.get(r["IntersectEntityName"])
        if not eset:
            continue
        pairs = [[x[r["Entity1IntersectAttribute"]], x[r["Entity2IntersectAttribute"]]]
                 for x in dv.try_pages(eset) if r["Entity1IntersectAttribute"] in x]
        if pairs:
            nn.append({"schema": r["SchemaName"], "entity1": r["Entity1LogicalName"], "entity2": r["Entity2LogicalName"],
                       "nav1": r["Entity1NavigationPropertyName"], "pairs": sorted(pairs)})
    if nn:
        write_json(os.path.join(out, "data", "_nn.json"), nn)
    return counts


# ---------------- Power Pages ----------------
def backup_pages(dv, inv, out):
    for s in inv["power_pages_sites"]:
        sid = s.get("powerpagesiteid") or s.get("id")
        name = re.sub(r"[^\w\-]", "_", s["name"])
        dest = os.path.join(out, "pages", name)
        shutil.rmtree(dest, ignore_errors=True)
        model = None
        for m in ("Enhanced", "Standard"):
            shutil.rmtree(dest, ignore_errors=True)
            if run(["pac", "pages", "download", "--path", dest, "--webSiteId", sid, "--modelVersion", m, "--overwrite"],
                   check=False).returncode == 0:
                model = m
                break
        if not model:
            print("  WARNING: could not download site %s" % s["name"])
            continue
        write_json(os.path.join(dest, "_site-info.json"), {"name": s["name"], "id": sid, "modelVersion": model})


# ---------------- git ----------------
def git_commit(out, push, repo, message):
    def g(*a, **kw):
        return subprocess.run(["git", "-C", out] + list(a), check=True, **kw)
    if not os.path.isdir(os.path.join(out, ".git")):
        g("init", "-b", "main")
    # Large data files go to LFS; small ones stay plain text for diff-friendliness.
    with open(os.path.join(out, ".gitattributes"), "w", newline="\n") as f:
        f.write("files/** filter=lfs diff=lfs merge=lfs -text\n*.zip filter=lfs diff=lfs merge=lfs -text\n")
        for fn in sorted(os.listdir(os.path.join(out, "data"))) if os.path.isdir(os.path.join(out, "data")) else []:
            if os.path.getsize(os.path.join(out, "data", fn)) > 20 * 1024 * 1024:
                f.write("data/%s filter=lfs diff=lfs merge=lfs -text\n" % fn)
    with open(os.path.join(out, ".gitignore"), "w", newline="\n") as f:
        f.write(".tmp/\n.env\n*.pfx\n.token_cache.bin\n")
    # secret scan before anything is committed
    hits = []
    for root, dirs, files in os.walk(out):
        dirs[:] = [d for d in dirs if d not in (".git", "files")]
        for fn in files:
            p = os.path.join(root, fn)
            if os.path.getsize(p) > 50 * 1024 * 1024:
                continue
            try:
                txt = open(p, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            if SECRET_RE.search(txt):
                hits.append(os.path.relpath(p, out))
    if hits:
        print("WARNING: possible secrets found; review before pushing:", *hits[:20], sep="\n  ")
        if push:
            sys.exit("Refusing to push with possible secrets. Fix or remove the files listed above.")
    g("add", "-A")
    st = subprocess.run(["git", "-C", out, "status", "--porcelain"], capture_output=True, text=True).stdout
    if not st.strip():
        print("No changes since last backup.")
        return
    g("commit", "-m", message + "\n\nCo-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>")
    if push:
        if repo:
            vis = subprocess.run(["gh", "repo", "view", repo, "--json", "isPrivate", "-q", ".isPrivate"],
                                 capture_output=True, text=True, shell=IS_WIN)
            if vis.returncode != 0:
                run(["gh", "repo", "create", repo, "--private", "--source", out, "--remote", "origin"])
            elif vis.stdout.strip() != "true":
                sys.exit("Refusing to push: %s is not private." % repo)
            elif subprocess.run(["git", "-C", out, "remote"], capture_output=True, text=True).stdout.strip() == "":
                g("remote", "add", "origin", "https://github.com/%s.git" % repo)
        g("push", "-u", "origin", "main")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--config")
    ap.add_argument("--steps", default="solutions,settings,data,pages,charcheck")
    ap.add_argument("--fix-chars", action="store_true",
                    help="auto-fix illegal file-name characters and control characters found by the charcheck step")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--repo", help="owner/name of the PRIVATE backup repo (created if missing)")
    ap.add_argument("--no-commit", action="store_true")
    ap.add_argument("--url", help="Dataverse URL (default: DATAVERSE_URL env var or .env)")
    a = ap.parse_args()
    cfg = json.load(open(a.config)) if a.config else {}
    steps = set(a.steps.split(","))
    os.makedirs(a.out, exist_ok=True)
    dv = Dv(a.url)
    if steps & {"solutions", "pages"}:
        assert_pac_env(dv.url)
    print("Discovering...")
    inv = discover(dv, count_rows="data" in steps)
    summarize(inv)
    write_json(os.path.join(a.out, "manifest.json"), {
        "environment": inv["environment"], "organization": inv["organization"], "version": inv["version"],
                "environment_info": inv.get("environment_info", {}),
        "backed_up_at": datetime.datetime.now().astimezone().isoformat(), "steps": sorted(steps),
        "tool": "dvbackup/1"})
    counts = {}
    if "solutions" in steps:
        print("Solutions"); backup_solutions(dv, inv, a.out, cfg)
    if "settings" in steps:
        print("Settings"); backup_settings(dv, inv, a.out)
    if "data" in steps:
        print("Data"); counts = backup_data(dv, inv, a.out, cfg)
    if "pages" in steps and cfg.get("pages", True) and inv["power_pages_sites"]:
        print("Power Pages"); backup_pages(dv, inv, a.out)
    shutil.copy(os.path.join(os.path.dirname(__file__), "RESTORE.md"), os.path.join(a.out, "RESTORE.md"))
    tools = os.path.join(a.out, "tools")
    os.makedirs(os.path.join(tools, "dvbackup"), exist_ok=True)
    here = os.path.dirname(os.path.abspath(__file__))
    for fn in ("dv.py", "discover.py", "backup.py", "restore.py", "charcheck.py"):
        shutil.copy(os.path.join(here, fn), os.path.join(tools, "dvbackup", fn))
    if "charcheck" in steps:
        print("Character check")
        if not charcheck.report(a.out, fix=a.fix_chars):
            sys.exit("Illegal characters found; fix them (or rerun with --fix-chars) before committing. Nothing was committed.")
    if not a.no_commit:
        msg = "Backup %s %s: %d tables, %d rows" % (inv["environment"], datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                                                   len(counts), sum(counts.values()))
        git_commit(a.out, a.push, a.repo, msg)


if __name__ == "__main__":
    main()
