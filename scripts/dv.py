"""Minimal Dataverse Web API client with retry/paging and self-contained auth.

Auth order: service principal (CLIENT_ID + CLIENT_SECRET + TENANT_ID) -> Azure CLI (`az`) -> interactive browser.
Env vars: DATAVERSE_URL, TENANT_ID, CLIENT_ID, CLIENT_SECRET (a .env in the cwd is read without overriding).
"""
import json
import os
import subprocess
import time

import requests

API = "/api/data/v9.2/"


def _load_dotenv(path=".env"):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8").read().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip())


def get_token(url):
    scope = url.rstrip("/") + "/.default"
    tenant = os.environ.get("TENANT_ID")
    cid, secret = os.environ.get("CLIENT_ID"), os.environ.get("CLIENT_SECRET")
    if cid and secret and tenant:
        from azure.identity import ClientSecretCredential
        return ClientSecretCredential(tenant, cid, secret).get_token(scope).token
    try:
        cmd = ["az", "account", "get-access-token", "--resource", url.rstrip("/"), "-o", "json"]
        if tenant:
            cmd += ["--tenant", tenant]
        r = subprocess.run(cmd, capture_output=True, text=True, shell=os.name == "nt")
        if r.returncode == 0:
            return json.loads(r.stdout)["accessToken"]
    except OSError:
        pass
    from azure.identity import InteractiveBrowserCredential
    return InteractiveBrowserCredential(tenant_id=tenant).get_token(scope).token


def assert_pac_env(url):
    """Abort unless the active pac auth profile targets `url` (pac steps use the active profile, not --url)."""
    r = subprocess.run(["pac", "org", "who"], capture_output=True, text=True, shell=os.name == "nt")
    m = [l for l in r.stdout.splitlines() if "Org URL" in l]
    active = m[0].split(":", 1)[1].strip().rstrip("/").lower() if m else ""
    if active != url.rstrip("/").lower():
        raise SystemExit("pac is connected to '%s' but the target is '%s'. Run `pac auth select` / `pac auth create` first."
                         % (active or "unknown", url))


class Dv:
    def __init__(self, url=None):
        _load_dotenv()
        self.url = (url or os.environ["DATAVERSE_URL"]).rstrip("/")
        self.s = requests.Session()
        self._token()

    def _token(self):
        self.s.headers.update({
            "Authorization": "Bearer " + get_token(self.url),
            "OData-MaxVersion": "4.0",
            "OData-Version": "4.0",
            "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8",
        })

    def request(self, method, path, retries=6, **kw):
        url = path if path.startswith("http") else self.url + API + path
        r = None
        for attempt in range(retries):
            r = self.s.request(method, url, timeout=300, **kw)
            if r.status_code == 401 and attempt == 0:
                self._token()
                continue
            if r.status_code in (429, 503, 504):
                time.sleep(float(r.headers.get("Retry-After", 2 ** attempt)))
                continue
            return r
        return r

    def get(self, path, **kw):
        r = self.request("GET", path, **kw)
        r.raise_for_status()
        return r.json()

    def pages(self, path, page_size=5000):
        """Yield every record, following @odata.nextLink."""
        hdr = {"Prefer": "odata.maxpagesize=%d" % page_size}
        url = path
        while url:
            r = self.request("GET", url, headers=hdr)
            r.raise_for_status()
            j = r.json()
            for row in j.get("value", []):
                yield row
            url = j.get("@odata.nextLink")

    def try_pages(self, path):
        """Like pages() but returns [] when the table/feature is absent; falls back to a plain GET when
        the table rejects paging preferences (e.g. webresourceset)."""
        try:
            return list(self.pages(path))
        except requests.HTTPError:
            try:
                return self.get(path).get("value", [])
            except requests.HTTPError:
                return []
