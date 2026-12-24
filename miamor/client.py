"""Thin Dify Console API client: one request at a time, jittered gaps, CSRF, __Host- cookies, redaction."""
from __future__ import annotations
import base64, random, re, time
import httpx
from . import store
from .store import MiamorError

COOKIES = ("access_token", "refresh_token", "csrf_token")


def parse_version(v: str | None):
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", v or "")
    return tuple(int(x) for x in m.groups()) if m else None


def default_pw_encoding(version: str | None) -> str:
    """Source-verified: 1.11.1 takes plain password, 1.16.1 base64-decodes it (libs/encryption.py).
    Cut-over version between them is UNVERIFIED -> profile can override with password_encoding."""
    v = parse_version(version)
    return "base64" if v and v >= (1, 12, 0) else "plain"


class Client:
    def __init__(self, profile: dict, min_gap: float = 0.3, timeout: float = 30):
        self.p = profile
        self.name = profile["name"]
        self.base = profile["base_url"].rstrip("/")
        self.min_gap, self._last = min_gap, 0.0
        self.http = httpx.Client(base_url=self.base, timeout=timeout, follow_redirects=False,
                                 headers={"User-Agent": "miamor-cli"})
        self.request_ids: list[str] = []
        self.csrf: str | None = None
        self.access: str | None = None
        self.version: str | None = None  # from x-version response header (verified on 1.11.1)

    # -- low level -----------------------------------------------------
    def _gap(self):
        wait = self.min_gap + random.uniform(0, self.min_gap) - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()

    def raw(self, method: str, path: str, **kw) -> httpx.Response:
        self._gap()
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise MiamorError(f"{method} {path}: {type(e).__name__}: {e}") from None
        rid = r.headers.get("x-request-id") or r.headers.get("x-trace-id")
        if rid:
            self.request_ids.append(rid)
        self.version = r.headers.get("x-version") or self.version
        return r

    def _cookie(self, base: str) -> str | None:
        for c in self.http.cookies.jar:
            if c.name in (base, f"__Host-{base}"):
                return c.value
        return None

    # -- session ---------------------------------------------------------
    def _detect_prefix(self):
        names = {c.name for c in self.http.cookies.jar}
        pre = "__Host-" if any(n.startswith("__Host-") for n in names) else ""
        if pre != (self.p.get("cookie_prefix") or ""):
            self.p["cookie_prefix"] = pre
            try:
                store.save_profile(self.name, {k: v for k, v in self.p.items() if k != "name"} | {"cookie_prefix": pre})
            except Exception:
                pass
        return pre

    def _harvest(self):
        self._detect_prefix()
        self.access = self._cookie("access_token") or self.access
        self.csrf = self._cookie("csrf_token") or self.csrf
        for k, v in (("access_token", self.access), ("refresh_token", self._cookie("refresh_token")),
                     ("csrf_token", self.csrf)):
            if v:
                try:
                    store.set_secret(self.name, k, v)
                except MiamorError:
                    pass

    def _load_saved(self) -> bool:
        a = store.get_secret(self.name, "access_token")
        if not a:
            return False
        self.access = a
        self.csrf = store.get_secret(self.name, "csrf_token")
        pre = self.p.get("cookie_prefix") or ""   # '__Host-' on servers like the 1.16.1 staging one
        self.http.cookies.set(pre + "access_token", a)
        if self.csrf:
            self.http.cookies.set(pre + "csrf_token", self.csrf)
        rt = store.get_secret(self.name, "refresh_token")
        if rt:
            self.http.cookies.set(pre + "refresh_token", rt)
        return True

    def login(self) -> dict:
        pw = store.get_secret(self.name, "password")
        if not pw:
            raise MiamorError(f"No password stored for '{self.name}'. Run: mule profile edit {self.name}")
        self.http.cookies.clear()  # drop stale saved cookies so they don't duplicate the new ones
        self.access = self.csrf = None
        enc = self.p.get("password_encoding") or default_pw_encoding(self.p.get("detected_version") or self.p.get("declared_version"))
        body_pw = base64.b64encode(pw.encode()).decode() if enc == "base64" else pw
        r = self.raw("POST", "/console/api/login",
                     json={"email": self.p["email"], "password": body_pw, "remember_me": True, "language": "en-US"})
        info = {"status": r.status_code, "password_encoding": enc}
        if r.status_code != 200:
            info["error"] = _short(r)
            raise MiamorError(f"login failed: HTTP {r.status_code} {info['error']} (encoding={enc}; "
                              f"no automatic retry — change with `mule profile edit {self.name}` if wrong)")
        self._harvest()
        info["cookies"] = sorted({c.name for c in self.http.cookies.jar})
        return info

    def refresh(self) -> bool:
        if not self._cookie("refresh_token"):
            rt = store.get_secret(self.name, "refresh_token")
            if not rt:
                return False
            self.http.cookies.set((self.p.get("cookie_prefix") or "") + "refresh_token", rt)
        r = self.raw("POST", "/console/api/refresh-token", headers=self._h(True))
        if r.status_code in (403, 429):
            raise MiamorError(f"token refresh: HTTP {r.status_code} (rate limited/blocked, not retrying or logging in)")
        if r.status_code != 200:
            return False
        rotated = {cookie.name.removeprefix("__Host-"): cookie for cookie in r.cookies.jar}
        # Restored cookies lack the domain/path of the server's Set-Cookie.
        # Remove superseded copies before choosing tokens for the retry and keyring.
        jar = self.http.cookies.jar
        for cookie in list(jar):
            name = cookie.name.removeprefix("__Host-")
            if name in COOKIES and name in rotated:
                new = rotated[name]
                if (cookie.domain, cookie.path, cookie.name) != (new.domain, new.path, new.name):
                    jar.clear(cookie.domain, cookie.path, cookie.name)
        self._harvest()
        return "access_token" in rotated and bool(rotated["access_token"].value)

    def ensure_session(self):
        if self.access:
            return
        if self._load_saved():
            return
        self.login()

    def _h(self, write: bool) -> dict:
        h = {}
        if self.access:
            h["Authorization"] = f"Bearer {self.access}"
        if self.csrf:  # verified on 1.11.1: CSRF header required even on GET
            h["X-CSRF-Token"] = self.csrf
        return h

    def api(self, method: str, path: str, *, params=None, json=None, files=None, data=None) -> httpx.Response:
        """Authenticated call. On 401: ONE refresh (or re-login) then replay once; never on 403/429."""
        self.ensure_session()
        write = method.upper() not in ("GET", "HEAD")
        r = self.raw(method, path, params=params, json=json, files=files, data=data, headers=self._h(write))
        if r.status_code == 401:
            if self.refresh() or self._relogin():
                r = self.raw(method, path, params=params, json=json, files=files, data=data, headers=self._h(write))
        return r

    def _relogin(self) -> bool:
        try:
            self.login()
            return True
        except MiamorError:
            return False

    def get_json(self, path: str, **kw):
        r = self.api("GET", path, **kw)
        if r.status_code >= 400:
            raise MiamorError(f"GET {path}: HTTP {r.status_code} {_short(r)}"
                              + (" (rate limited/blocked — not retrying)" if r.status_code in (403, 429) else ""))
        return r.json()

    def close(self):
        self.http.close()


def _short(r: httpx.Response) -> str:
    try:
        j = r.json()
        return str(j.get("code") or j.get("message") or j)[:200]
    except Exception:
        return r.text[:120].replace("\n", " ")


def sse_events(client: "Client", path: str, body: dict):
    """Stream a POST SSE endpoint; yields parsed JSON events. Uses a fresh session check, no retries."""
    import json as _j
    client.ensure_session()
    client._gap()
    with client.http.stream("POST", path, json=body, headers=client._h(True), timeout=None) as r:
        if r.status_code != 200:
            r.read()
            raise MiamorError(f"POST {path}: HTTP {r.status_code} {_short(r)}")
        for line in r.iter_lines():
            if line.startswith("data:"):
                try:
                    yield _j.loads(line[5:].strip())
                except ValueError:
                    continue
