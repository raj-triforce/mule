import json, pytest, httpx, argparse
from miamor import store, ops
from miamor.client import Client


class MemKR:
    d = {}
    @classmethod
    def get_password(cls, s, k): return cls.d.get((s, k))
    @classmethod
    def set_password(cls, s, k, v): cls.d[(s, k)] = v
    @classmethod
    def delete_password(cls, s, k): cls.d.pop((s, k), None)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for n in ("HOME", "PROFILES", "STATE"):
        pass
    monkeypatch.setattr(store, "HOME", tmp_path)
    monkeypatch.setattr(store, "PROFILES", tmp_path / "profiles.toml")
    monkeypatch.setattr(store, "STATE", tmp_path / "state.toml")
    MemKR.d = {}
    monkeypatch.setattr(store, "_kr", lambda: MemKR)
    return tmp_path


class Server:
    """Scripted fake Dify. routes: {(METHOD, path): callable(request)->Response | (status, json)}"""
    def __init__(self): self.routes, self.log = {}, []
    def handler(self, req: httpx.Request):
        self.log.append((req.method, req.url.path, req))
        r = self.routes.get((req.method, req.url.path))
        if r is None: return httpx.Response(404, json={"code": "nf"})
        out = r(req) if callable(r) else r
        if isinstance(out, tuple): return httpx.Response(out[0], json=out[1], headers=out[2] if len(out) > 2 else None)
        return out
    def calls(self, m, p): return [q for (mm, pp, q) in self.log if (mm, pp) == (m, p)]


def make_ctx(server: Server, version="1.11.1", pw_enc="plain", name="t"):
    store.save_profile(name, {"base_url": "https://dify.test", "email": "me@x", "declared_version": version, "password_encoding": pw_enc})
    store.set_secret(name, "password", "s3cret!")
    store.set_active(name)
    ctx = ops.Ctx()
    ctx.c.min_gap = 0
    ctx.c.http = httpx.Client(base_url="https://dify.test", transport=httpx.MockTransport(server.handler))
    return ctx


def login_route(server, enc=None):
    def h(req):
        body = json.loads(req.content)
        server.last_login = body
        return httpx.Response(200, json={"result": "success"}, headers=[("set-cookie", "access_token=AT1; Path=/"), ("set-cookie", "csrf_token=CS1; Path=/"),
                                                                       ("set-cookie", "refresh_token=RT1; Path=/")])
    server.routes[("POST", "/console/api/login")] = h


def ns(**k): return argparse.Namespace(**k)
