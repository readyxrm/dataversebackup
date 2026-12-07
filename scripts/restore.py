"""Restore a dvbackup backup repo into a (new) Dataverse environment.

Run from the backup repo (or pass --src). Steps are independent and re-runnable:
  python restore.py create-env --name X --type Sandbox --region unitedstates --currency USD --language 1033 --domain xyz
  python restore.py users     --url https://new.crm.dynamics.com [--tenant <guid>] [--src .]
  python restore.py solutions --url ... [--settings-dir settings-filled]
  python restore.py data      --url ... [--dry-run]
  python restore.py pages     --url ...
  python restore.py verify    --url ...
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys

IS_WIN = os.name == "nt"
HERE = os.path.dirname(os.path.abspath(__file__))
# Rows that must not be recreated (the target has its own, or handled by the users step).
SKIP_TABLES = {"systemuser", "applicationuser", "businessunit", "mailbox", "queue", "transactioncurrency",
               "organization", "teammembership", "queuemembership",
               # platform- or solution-managed content that is recreated by the solution import itself
               "botcomponent", "bot", "theme", "msdyn_aiconfiguration", "msdyn_aimodel", "msdyn_aitemplate",
               "msdyn_aibdataset", "msdyn_aibdatasetscontainer", "flowmachinegroup", "flowmachineimage",
               "flowmachineimageversion", "keyvaultreference", "synapselinkprofile", "synapselinkprofileentity",
               "synapselinkprofileentitystate", "synapselinkschedule", "emailserverprofile"}
READONLY = {"createdon", "modifiedon", "createdby", "modifiedby", "createdonbehalfby", "modifiedonbehalfby",
            "owningbusinessunit", "owninguser", "owningteam"}


def run(cmd, check=True):
    print("  $", " ".join(cmd))
    return subprocess.run(cmd, check=check, shell=IS_WIN)


def load(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def connect(a):
    if a.tenant:
        os.environ["TENANT_ID"] = a.tenant
    os.environ["DATAVERSE_URL"] = a.url.rstrip("/")
    sys.path.insert(0, HERE)
    from dv import Dv, assert_pac_env
    globals()["assert_pac_env"] = assert_pac_env
    return Dv(a.url)


# ---------------- environment ----------------
def create_env(a):
    # Defaults come from the source environment recorded in manifest.json; explicit flags win.
    info = (load(os.path.join(a.src, "manifest.json"), {}) or {}).get("environment_info", {})
    cur = (info.get("currency") or {}).get("code") or info.get("currency_code")
    a.name = a.name or info.get("name") or info.get("organization_name")
    a.type = a.type or info.get("type") or "Sandbox"
    a.region = a.region or info.get("region") or "unitedstates"
    a.currency = a.currency or cur or "USD"
    a.language = a.language or str(info.get("language_code") or "1033")
    if not a.name:
        sys.exit("--name is required (no source environment name in manifest.json)")
    print("Creating environment: name=%s type=%s region=%s currency=%s language=%s" %
          (a.name, a.type, a.region, a.currency, a.language))
    cmd = ["pac", "admin", "create", "--name", a.name, "--type", a.type, "--region", a.region,
           "--currency", a.currency, "--language", a.language]
    if a.domain:
        cmd += ["--domain", a.domain]
    run(cmd)
    print("Now run: pac admin list  (copy the Environment URL) and pac auth create --environment <url> [--tenant <guid>]")


# ---------------- users ----------------
def load_user_map(src, dv):
    """source systemuserid -> target systemuserid, via explicit map file then UPN match."""
    users = load(os.path.join(src, "security", "users.json"), [])
    umap_file = load(os.path.join(src, "settings", "user-map.json"), [])
    explicit = {m["source_upn"].lower(): m["target_upn"] for m in umap_file if m.get("target_upn")}
    target = {u["domainname"].lower(): u["systemuserid"] for u in
              dv.pages("systemusers?$select=systemuserid,domainname")}
    mapping, missing = {}, []
    for u in users:
        upn = explicit.get(u["domainname"].lower(), u["domainname"]).lower()
        if upn in target:
            mapping[u["systemuserid"]] = target[upn]
        else:
            missing.append((u, upn))
    return mapping, missing


def restore_users(a):
    dv = connect(a)
    mapping, missing = load_user_map(a.src, dv)
    print("%d users mapped, %d missing in target" % (len(mapping), len(missing)))
    root_bu = dv.get("businessunits?$select=businessunitid&$filter=_parentbusinessunitid_value eq null")["value"][0]["businessunitid"]
    for u, upn in missing:
        if not a.create:
            print("  missing:", upn)
            continue
        body = {"domainname": upn, "internalemailaddress": upn, "fullname": u.get("fullname"),
                "azureactivedirectoryobjectid": u.get("azureactivedirectoryobjectid"),
                "businessunitid@odata.bind": "/businessunits(%s)" % root_bu}
        if not a.same_tenant:
            body.pop("azureactivedirectoryobjectid", None)
        r = dv.request("POST", "systemusers", json={k: v for k, v in body.items() if v})
        print("  create %s -> %s" % (upn, r.status_code), "" if r.ok else r.text[:200])
    print("Cross-tenant? Copy settings/user-map.template.json to settings/user-map.json and fill target_upn, then rerun.")
    print("Assign security roles afterwards (roles come from the solution / security/roles.json).")


# ---------------- solutions ----------------
def restore_solutions(a):
    connect(a)
    assert_pac_env(a.url)
    sdir = os.path.join(a.src, "solutions")
    names = sorted(os.listdir(sdir)) if os.path.isdir(sdir) else []
    order = load(os.path.join(a.src, "solution-order.json"), names)
    tmp = os.path.join(a.src, ".tmp")
    os.makedirs(tmp, exist_ok=True)
    if a.only:
        order = [n for n in order if n in a.only.split(",")]
    for n in order:
        zp = os.path.join(tmp, n + ".zip")
        # type 401 roots are listed in Solution.xml but never serialised; importing them fails, so strip them from a temp copy
        pk = os.path.join(tmp, "pack-" + n)
        shutil.rmtree(pk, ignore_errors=True)
        shutil.copytree(os.path.join(sdir, n), pk)
        sx = os.path.join(pk, "Other", "Solution.xml")
        with open(sx, encoding="utf-8") as f:
            xml = f.read()
        with open(sx, "w", encoding="utf-8", newline="") as f:
            f.write(re.sub(r'[ \t]*<RootComponent type="401"[^>]*/>\r?\n?', "", xml))
        from packfix import fix_filecontent_refs
        fix_filecontent_refs(pk)
        run(["pac", "solution", "pack", "--zipfile", zp, "--folder", pk, "--packagetype", "Unmanaged"])
        cmd = ["pac", "solution", "import", "--path", zp, "--publish-changes", "--async", "--force-overwrite",
               "--activate-plugins", "--max-async-wait-time", str(a.max_wait)]
        sf = os.path.join(a.settings_dir, n + ".settings.json")
        if os.path.exists(sf):
            cmd += ["--settings-file", sf]
        else:
            print("  note: no filled settings file %s (connection refs / env vars will need manual values)" % sf)
        run(cmd)


# ---------------- data ----------------
def order_tables(schema, tables):
    """Topological order on lookup dependencies; cycles are broken (deferred lookups patched in pass 2)."""
    deps = {t: {l["target"] for lk in schema[t]["lookups"].values() for l in lk
                if l["target"] in tables and l["target"] != t} for t in tables}
    out, done = [], set()
    remaining = set(tables)
    while remaining:
        ready = sorted(t for t in remaining if deps[t] <= done)
        if not ready:  # cycle: take the table with the fewest unmet deps
            ready = [min(sorted(remaining), key=lambda t: len(deps[t] - done))]
        for t in ready:
            out.append(t); done.add(t); remaining.discard(t)
    return out


def restore_data(a):
    dv = connect(a)
    ddir = os.path.join(a.src, "data")
    schema = load(os.path.join(ddir, "_schema.json"), {})
    tables = [t for t in schema if t not in SKIP_TABLES and os.path.exists(os.path.join(ddir, t + ".json"))]
    umap, _ = load_user_map(a.src, dv)
    me = dv.get("WhoAmI()")["UserId"]  # fallback owner when a source user has no mapping
    teams = {t["teamid"] for t in load(os.path.join(a.src, "security", "teams.json"), [])}
    # source GUID -> target GUID for platform-seeded rows (root business unit, currencies) matched by name / ISO code
    idmap = {}
    tbu = {b["name"]: b["businessunitid"] for b in dv.try_pages("businessunits?$select=name,businessunitid")}
    troot = [b["businessunitid"] for b in dv.try_pages("businessunits?$select=businessunitid&$filter=parentbusinessunitid eq null")]
    for b in load(os.path.join(a.src, "security", "business-units.json"), []):
        if b["name"] in tbu:
            idmap[b["businessunitid"]] = tbu[b["name"]]
        elif not b.get("_parentbusinessunitid_value") and troot:
            idmap[b["businessunitid"]] = troot[0]  # root BU is named after the environment
    tcur = {c["isocurrencycode"]: c["transactioncurrencyid"] for c in dv.try_pages("transactioncurrencies?$select=transactioncurrencyid,isocurrencycode")}
    tbase = dv.get("organizations?$select=_basecurrencyid_value")["value"][0]["_basecurrencyid_value"]
    for c in load(os.path.join(a.src, "settings", "currencies.json"), []):
        idmap[c["transactioncurrencyid"]] = tcur.get(c["isocurrencycode"], tbase)  # fall back to the target base currency
    seen, deferred, failures = set(), [], []
    for t in order_tables(schema, set(tables)):
        sc = schema[t]
        rows = load(os.path.join(ddir, t + ".json"), [])
        ok = 0
        for r in rows:
            pid = r[sc["primaryid"]]
            body = {c: r[c] for c in sc["columns"] if c in r and c not in READONLY
                    and c not in ("statecode", "statuscode")}
            later = {}
            for lk, targets in sc["lookups"].items():
                gid = r.get("_%s_value" % lk)
                if not gid or lk in READONLY:
                    continue
                if lk == "ownerid":
                    if gid in teams:
                        body["ownerid@odata.bind"] = "/teams(%s)" % gid
                    else:
                        body["ownerid@odata.bind"] = "/systemusers(%s)" % umap.get(gid, me)
                    continue
                if lk == "owninguser" or lk == "owningteam":
                    continue
                # pick the nav property whose target table is restored; others are skipped
                tgt = None
                for tg in targets:
                    if tg["target"] in tables or tg["target"] in ("systemuser", "businessunit", "transactioncurrency"):
                        tgt = tg
                        if tg["target"] in seen or tg["target"] in ("systemuser",):
                            break
                if not tgt:
                    continue
                ref_id = umap.get(gid, gid) if tgt["target"] == "systemuser" else idmap.get(gid, gid)
                es = tgt["target"]
                bind = "/%s(%s)" % (schema[es]["entityset"] if es in schema else es + "s", ref_id)
                if tgt["target"] == t or (tgt["target"] not in seen and tgt["target"] in tables):
                    later[tgt["nav"] + "@odata.bind"] = bind
                else:
                    body[tgt["nav"] + "@odata.bind"] = bind
            if a.dry_run:
                ok += 1
                continue
            resp = dv.request("PATCH", "%s(%s)" % (sc["entityset"], pid), json=body)
            if not resp.ok:
                failures.append({"table": t, "id": pid, "error": resp.text[:300]})
                continue
            ok += 1
            if later:
                deferred.append((sc["entityset"], pid, later))
            if r.get("statecode"):
                dv.request("PATCH", "%s(%s)" % (sc["entityset"], pid),
                           json={k: r[k] for k in ("statecode", "statuscode") if k in r})
        seen.add(t)
        print("  %-40s %d/%d" % (t, ok, len(rows)))
    for es, pid, body in deferred:
        resp = dv.request("PATCH", "%s(%s)" % (es, pid), json=body)
        if not resp.ok:
            failures.append({"table": es, "id": pid, "error": "pass2: " + resp.text[:300]})
    # N:N associations
    for rel in load(os.path.join(ddir, "_nn.json"), []):
        if a.dry_run:
            continue
        es1 = schema[rel["entity1"]]["entityset"]
        es2 = schema[rel["entity2"]]["entityset"]
        for id1, id2 in rel["pairs"]:
            resp = dv.request("POST", "%s(%s)/%s/$ref" % (es1, id1, rel["nav1"]),
                              json={"@odata.id": "%s/api/data/v9.2/%s(%s)" % (dv.url, es2, id2)})
            if not resp.ok and "already exists" not in resp.text.lower() and "duplicate" not in resp.text.lower():
                failures.append({"table": rel["schema"], "id": id1, "error": resp.text[:200]})
    # file columns
    for fp in glob.glob(os.path.join(a.src, "files", "*", "*", "*")):
        col = os.path.basename(fp); rid = os.path.basename(os.path.dirname(fp))
        t = os.path.basename(os.path.dirname(os.path.dirname(fp)))
        if t in schema and not a.dry_run:
            with open(fp, "rb") as f:
                dv.request("PATCH", "%s(%s)/%s" % (schema[t]["entityset"], rid, col), data=f.read(),
                           headers={"Content-Type": "application/octet-stream", "x-ms-file-name": col})
    if failures:
        with open(os.path.join(a.src, "restore-failures.json"), "w") as f:
            json.dump(failures, f, indent=1)
        print("%d failures -> restore-failures.json" % len(failures))


# ---------------- pages ----------------
def restore_pages(a):
    connect(a)
    assert_pac_env(a.url)
    for info in glob.glob(os.path.join(a.src, "pages", "*", "_site-info.json")):
        d = os.path.dirname(info)
        for root, _, files in os.walk(d):  # pac pages download nests the site folder inside the target dir
            if "website.yml" in files:
                d = root
                break
        model = load(info)["modelVersion"]
        run(["pac", "pages", "upload", "--path", d, "--modelVersion", model])
    print("Next: activate the site (Power Platform admin center > Power Pages > Activate), then fix "
          "site settings/URLs/identity providers listed in RESTORE.md.")


# ---------------- verify ----------------
def verify(a):
    dv = connect(a)
    counts = load(os.path.join(a.src, "data", "_counts.json"), {})
    schema = load(os.path.join(a.src, "data", "_schema.json"), {})
    bad = 0
    for t, n in sorted(counts.items()):
        if t in SKIP_TABLES:
            continue
        r = dv.request("GET", "%s?$count=true&$top=1" % schema[t]["entityset"])
        got = r.json().get("@odata.count") if r.ok else None
        flag = "OK " if got is not None and got >= n else "DIFF"
        bad += flag == "DIFF"
        print("  %s %-40s backup=%d target=%s" % (flag, t, n, got))
    print("%d tables differ" % bad)
    sys.exit(1 if bad else 0)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-env")
    c.add_argument("--name"); c.add_argument("--type")
    c.add_argument("--region"); c.add_argument("--currency")
    c.add_argument("--language"); c.add_argument("--domain")
    c.add_argument("--src", default=os.getcwd(), help="backup repo (its manifest.json supplies defaults)")
    k = sub.add_parser("check-chars", help="scan the backup for illegal characters in file names and text files")
    k.add_argument("--src", default=os.getcwd()); k.add_argument("--fix", action="store_true")
    for n in ("users", "solutions", "data", "pages", "verify"):
        p = sub.add_parser(n)
        p.add_argument("--url", required=True); p.add_argument("--tenant")
        p.add_argument("--src", default=os.getcwd()); p.add_argument("--dry-run", action="store_true")
        if n == "users":
            p.add_argument("--create", action="store_true", help="create missing users from the backup")
            p.add_argument("--same-tenant", dest="same_tenant", action="store_true",
                           help="link created users to their AAD object ids (same tenant only)")
        if n == "solutions":
            p.add_argument("--settings-dir", default="settings-filled")
            p.add_argument("--only", help="comma-separated solution names (resume after a failure)")
            p.add_argument("--max-wait", type=int, default=120, help="max minutes to wait per solution import")
    a = ap.parse_args()
    if a.cmd == "check-chars":
        import charcheck
        sys.exit(0 if charcheck.report(a.src, a.fix) else 1)
    {"create-env": create_env, "users": restore_users, "solutions": restore_solutions,
     "data": restore_data, "pages": restore_pages, "verify": verify}[a.cmd](a)


if __name__ == "__main__":
    main()
