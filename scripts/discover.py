"""Inventory a Dataverse environment so the user can choose what to back up.

Usage: python scripts/dvbackup/discover.py [--out inventory.json] [--no-counts]
"""
import argparse
import json
import re
import sys

from dv import Dv

# Tables never backed up as data (system noise / regenerated / secrets / Power Pages metadata).
DENY_PREFIXES = ("mspp_", "adx_", "powerpage", "aadgroup")
DENY_EXACT = {
    "asyncoperation", "workflowlog", "bulkdeletefailure", "bulkdeleteoperation",
    "plugintracelog", "importdata", "importlog", "importfile", "import", "importmap",
    "audit", "userentityinstancedata", "traceregarding", "tracelog", "callbackregistration",
    "syncerror", "duplicaterecord", "principalobjectattributeaccess", "postfollow",
    "solutioncomponentsummary", "recyclebinentry", "organizationstatistic",
    "sdkmessageprocessingstepsecureconfig", "flowsession", "flowlog", "flowrun", "processsession",
    # seeded/regenerated platform tables (not user data); restorable manually via config include
    "importjob", "exportsolutionupload", "stagesolutionupload", "recyclebinconfig", "mailbox",
    "applicationuser", "systemuserauthorizationchangetracker", "sdkmessageprocessingstepimage",
    "customapirequestparameter", "customapiresponseproperty", "stagedmetadataasyncoperation",
    "solutioncomponentattributeconfiguration", "solutioncomponentbatchconfiguration",
    "solutioncomponentconfiguration", "solutioncomponentrelationshipconfiguration",
    "organizationdatasyncstate", "organizationdatasyncsubscription",
    "organizationdatasyncsubscriptionentity", "organizationdatasyncsubscriptionfnotable",
    "deleteditemreference", "roleeditorlayout", "serviceplan", "metadataforarchival",
    "activitypointer", "datalakefolder", "datalakefolderpermission", "managedidentity",
    "privilegesremovalsetting", "featurecontrolsetting", "entityclusterconfig",
    "attributeclusterconfig", "mainfewshot", "dvtablesearch", "dvtablesearchattribute",
    "dvtablesearchentity", "dvfilesearch", "dvfilesearchattribute", "dvfilesearchentity",
}


# Components owned by solutions rather than data.
SOLUTION_TABLES = {
    "savedquery", "systemform", "webresource", "workflow", "role", "roleprivileges", "report",
    "sitemap", "appmodule", "canvasapp", "connectionreference", "environmentvariabledefinition",
    "environmentvariablevalue", "customapi", "pluginassembly", "plugintype", "sdkmessageprocessingstep",
    "sdkmessage", "sdkmessagefilter", "solution", "publisher", "organization", "emailtemplate_deleted",
    "ribbonclientmetadata", "ribboncustomization", "displaystring", "msdyn_solutionhistory",
    "solutioncomponent", "package", "packagehistory", "appaction", "appactionrule", "complexcontrol",
    "customcontrol", "customcontrolresource", "customcontroldefaultconfig", "fieldsecurityprofile",
    "mailbox_deleted", "dependency", "invaliddependency", "fileattachment", "canvasappextendedmetadata",
}


def row_count(dv, entity_set):
    try:
        r = dv.request("GET", "%s?$count=true&$top=1" % entity_set)
        return r.json().get("@odata.count") if r.status_code == 200 else None
    except Exception:
        return None


CRM_SUFFIX_REGION = {"crm": "unitedstates", "crm2": "southamerica", "crm3": "canada", "crm4": "europe",
                     "crm5": "asia", "crm6": "australia", "crm7": "japan", "crm8": "india",
                     "crm10": "korea", "crm11": "unitedkingdom", "crm12": "france"}


def environment_info(dv):
    """Settings needed to recreate an equivalent environment (best effort; every part may be missing)."""
    info = {}
    try:
        org = dv.get("organizations?$select=name,languagecode,localeid,_basecurrencyid_value,        basecurrencyprecision")["value"][0]
        info.update({"organization_name": org.get("name"),
                     "language_code": org.get("languagecode"), "locale_id": org.get("localeid")})
        cid = org.get("_basecurrencyid_value")
        if cid:
            c = dv.get("transactioncurrencies(%s)?$select=isocurrencycode,currencyname,currencysymbol,currencyprecision" % cid)
            info["currency"] = {"code": c.get("isocurrencycode"), "name": c.get("currencyname"),
                                "symbol": c.get("currencysymbol"), "precision": c.get("currencyprecision")}
    except Exception as e:
        info["organization_error"] = str(e)[:200]
    m = re.match(r"https://([^.]+)\.(crm\d*)\.dynamics\.com", dv.url, re.I)
    if m:
        info["domain"] = m.group(1)
        info["region"] = CRM_SUFFIX_REGION.get(m.group(2).lower())  # fallback; overridden by the admin API below
    try:
        from dv import get_token
        import requests
        r = requests.get("https://api.bap.microsoft.com/providers/Microsoft.BusinessAppPlatform/scopes/admin/environments"
                         "?api-version=2021-04-01&$expand=properties.linkedEnvironmentMetadata",
                         headers={"Authorization": "Bearer " + get_token("https://api.bap.microsoft.com")}, timeout=120)
        r.raise_for_status()
        for e in r.json().get("value", []):
            p = e.get("properties", {})
            lm = p.get("linkedEnvironmentMetadata") or {}
            if (lm.get("instanceUrl") or "").rstrip("/").lower() == dv.url.lower():
                info.update({"name": p.get("displayName"), "type": p.get("environmentSku"), "region": e.get("location"),
                             "azure_region": p.get("azureRegion"), "environment_id": e.get("name"),
                             "domain": lm.get("domainName") or info.get("domain"),
                             "security_group_id": lm.get("securityGroupId"),
                             "currency_code": (lm.get("currency") or {}).get("code"),
                             "language_code": lm.get("baseLanguage") or info.get("language_code")})
                break
    except Exception as e:
        info["admin_api_error"] = str(e)[:200]
    return info


def discover(dv, count_rows=True):
    inv = {"environment": dv.url}
    inv["environment_info"] = environment_info(dv)
    org = dv.get("organizations?$select=name,languagecode,organizationid")["value"][0]
    inv["organization"] = {k: v for k, v in org.items() if not k.startswith("@")}
    try:
        inv["version"] = dv.get("RetrieveVersion()")["Version"]
    except Exception:
        inv["version"] = None

    inv["solutions"] = [
        {"uniquename": s["uniquename"], "friendlyname": s["friendlyname"], "version": s["version"],
         "ismanaged": s["ismanaged"], "publisher": s["publisherid"]["uniquename"],
         "prefix": s["publisherid"]["customizationprefix"]}
        for s in dv.pages("solutions?$select=uniquename,friendlyname,version,ismanaged,isvisible"
                          "&$expand=publisherid($select=uniquename,customizationprefix)"
                          "&$filter=isvisible eq true")
    ]
    inv["cloud_flows"] = [{"name": w["name"], "state": w["statecode"]} for w in
                          dv.try_pages("workflows?$select=name,statecode&$filter=category eq 5")]
    inv["classic_workflows"] = [{"name": w["name"]} for w in
                                dv.try_pages("workflows?$select=name&$filter=category eq 0 and ismanaged eq false")]
    inv["canvas_apps"] = [{"name": a["displayname"], "unique": a["name"]}
                          for a in dv.try_pages("canvasapps?$select=name,displayname")]
    inv["model_driven_apps"] = [{"name": a["name"], "unique": a["uniquename"]}
                                for a in dv.try_pages("appmodules?$select=name,uniquename")]
    inv["custom_connectors"] = [{"name": c["name"]} for c in
                                dv.try_pages("connectors?$select=name&$filter=ismanaged eq false")]
    inv["connection_references"] = [
        {"logicalname": c["connectionreferencelogicalname"], "connector": c.get("connectorid")}
        for c in dv.try_pages("connectionreferences?$select=connectionreferencelogicalname,connectorid")]
    inv["environment_variables"] = [
        {"schemaname": e["schemaname"], "type": e["type"]}
        for e in dv.try_pages("environmentvariabledefinitions?$select=schemaname,type")]
    inv["plugin_assemblies"] = [{"name": p["name"]} for p in
                                dv.try_pages("pluginassemblies?$select=name&$filter=ismanaged eq false")]
    inv["pcf_controls"] = [{"name": c["name"]} for c in
                           dv.try_pages("customcontrols?$select=name&$filter=ismanaged eq false")]
    inv["business_units"] = [b["name"] for b in dv.pages("businessunits?$select=name")]
    inv["security_roles"] = [r["name"] for r in dv.pages("roles?$select=name&$filter=ismanaged eq false")]
    inv["teams"] = [t["name"] for t in dv.pages("teams?$select=name")]
    inv["users"] = [{"name": u["fullname"], "upn": u["domainname"], "disabled": u["isdisabled"]}
                    for u in dv.pages("systemusers?$select=fullname,domainname,isdisabled,accessmode"
                                      "&$filter=accessmode ne 4 and accessmode ne 5")]

    sites = dv.try_pages("powerpagesites?$select=name,powerpagesiteid,datamodel")
    if not sites:
        sites = [{"name": w["mspp_name"], "id": w["mspp_websiteid"]} for w in
                 dv.try_pages("mspp_websites?$select=mspp_name,mspp_websiteid")]
    inv["power_pages_sites"] = [{k: v for k, v in s.items() if not k.startswith("@")} for s in sites]

    tables = []
    for e in dv.pages("EntityDefinitions?$select=LogicalName,EntitySetName,PrimaryIdAttribute,"
                      "IsCustomEntity,IsIntersect,IsPrivate,TableType,ExternalName,"
                      "IsValidForAdvancedFind,OwnershipType"
                      "&$filter=IsPrivate eq false"):
        ln = e["LogicalName"]
        if not e["EntitySetName"] or e.get("TableType") == "Virtual" or e.get("ExternalName"):
            continue
        # Metadata/solution-component tables (attribute, savedquery, ...) are not valid for
        # advanced find and are carried by solutions, not by data backup.
        denied = (ln in DENY_EXACT or ln.startswith(DENY_PREFIXES)
                  or not e["IsValidForAdvancedFind"] or ln in SOLUTION_TABLES)
        tables.append({
            "logicalname": ln, "entityset": e["EntitySetName"], "primaryid": e["PrimaryIdAttribute"],
            "custom": e["IsCustomEntity"], "intersect": e["IsIntersect"],
            "ownership": e["OwnershipType"], "denied": denied, "rows": None,
        })
    tables.sort(key=lambda t: t["logicalname"])
    if count_rows:
        for i, t in enumerate(tables, 1):
            if not t["denied"]:
                t["rows"] = row_count(dv, t["entityset"])
            if i % 100 == 0:
                print("  counted %d/%d tables" % (i, len(tables)), file=sys.stderr)
    inv["tables"] = tables
    return inv


def summarize(inv):
    print("Environment:", inv["environment"], "| version", inv.get("version"))
    for k, v in inv.items():
        if isinstance(v, list) and k != "tables":
            print("  %-24s %d" % (k, len(v)))
    with_data = [t for t in inv["tables"] if not t["denied"] and t.get("rows")]
    print("  tables total:            %d" % len(inv["tables"]))
    print("  tables with data:        %d (%d rows)" % (len(with_data), sum(t["rows"] for t in with_data)))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="inventory.json")
    ap.add_argument("--no-counts", action="store_true")
    a = ap.parse_args()
    inv = discover(Dv(), not a.no_counts)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(inv, f, indent=2, sort_keys=True)
    summarize(inv)
    print("Wrote", a.out)
