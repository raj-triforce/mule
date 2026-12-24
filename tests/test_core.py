import base64, json, httpx, pytest
from conftest import Server, make_ctx, login_route, ns
from miamor import store, ops
from miamor.client import default_pw_encoding, Client
from miamor.dsl import diff as dd
from miamor.store import MiamorError

APP = {"id": "11111111-1111-1111-1111-111111111111", "name": "A", "mode": "workflow"}


def test_profiles_active_persists_and_no_default():
    with pytest.raises(MiamorError): store.resolve(None)
    store.save_profile("a", {"base_url": "https://a", "email": "e"}); store.save_profile("b", {"base_url": "https://b", "email": "e"})
    store.set_active("b")
    assert store.resolve(None)["name"] == "b" and store.resolve("a")["name"] == "a"
    assert store.get_active() == "b"          # --server override doesn't change it
    store.delete_profile("b"); assert store.get_active() is None


def test_secrets_never_in_files(home):
    store.save_profile("a", {"base_url": "https://a", "email": "e"}); store.set_secret("a", "password", "TOPSECRET")
    assert all("TOPSECRET" not in p.read_text() for p in home.glob("*.toml"))
    assert store.mask("TOPSECRET") == "********"


def test_pw_encoding_default():
    assert default_pw_encoding("1.11.1") == "plain" and default_pw_encoding("1.16.1") == "base64" and default_pw_encoding(None) == "plain"


@pytest.mark.parametrize("enc", ["plain", "base64"])
def test_login_body_and_csrf_on_get(enc):
    s = Server(); login_route(s)
    s.routes[("GET", "/console/api/apps")] = (200, {"data": [], "has_more": False})
    x = make_ctx(s, pw_enc=enc)
    x.get("/apps")
    want = "s3cret!" if enc == "plain" else base64.b64encode(b"s3cret!").decode()
    assert s.last_login["password"] == want
    req = s.calls("GET", "/console/api/apps")[0]
    assert req.headers["x-csrf-token"] == "CS1" and req.headers["authorization"] == "Bearer AT1"
    assert store.get_secret("t", "access_token") == "AT1"


def test_401_refresh_once_then_replay():
    s = Server(); login_route(s); n = {"i": 0}
    def apps(req):
        n["i"] += 1
        return (401, {"code": "unauthorized"}) if n["i"] == 1 else (200, {"ok": 1})
    s.routes[("GET", "/console/api/apps")] = apps
    s.routes[("POST", "/console/api/refresh-token")] = httpx.Response(200, json={}, headers=[("set-cookie", "access_token=AT2; Path=/")])
    x = make_ctx(s); assert x.get("/apps") == {"ok": 1} and n["i"] == 2


@pytest.mark.parametrize("code", [403, 429])
def test_no_retry_on_403_429(code):
    s = Server(); login_route(s); s.routes[("GET", "/console/api/apps")] = (code, {"message": "blocked"})
    x = make_ctx(s)
    with pytest.raises(MiamorError, match="not retrying"): x.get("/apps")
    assert len(s.calls("GET", "/console/api/apps")) == 1


def test_login_failure_no_auto_retry():
    s = Server(); s.routes[("POST", "/console/api/login")] = (401, {"code": "authentication_failed"})
    x = make_ctx(s)
    with pytest.raises(MiamorError, match="no automatic retry"): x.c.login()
    assert len(s.calls("POST", "/console/api/login")) == 1


def test_diff_and_local_check():
    a = dd.load(open(__file__.replace("test_core.py", "sample.yml"), encoding="utf-8").read())
    b = json.loads(json.dumps(a)); b["workflow"]["graph"]["nodes"][1]["data"]["title"] = "New"
    d = dd.diff(a, b); assert d["nodes_changed"][0]["id"] == "n2" and not d["identical"]
    assert dd.diff(a, a)["identical"]
    probs, _ = ops.check_local(dd.dump(a)); assert probs == []
    b["workflow"]["graph"]["nodes"].pop(); probs, _ = ops.check_local(dd.dump(b)); assert any("not a node" in p for p in probs)


def wf_server(s):
    login_route(s)
    s.routes[("GET", f"/console/api/apps/{APP['id']}")] = (200, APP)
    return s


def test_write_guard_dry_run_makes_no_write():
    s = wf_server(Server())
    s.routes[("GET", f"/console/api/apps/{APP['id']}/workflows/draft")] = (200, {"graph": {"nodes": [], "edges": []}, "features": {}, "hash": "h", "environment_variables": []})
    x = make_ctx(s)
    ops.workflow_set_env(x, ns(app=APP["id"], assignments=["A=1"], type="string", yes=False))
    assert not [r for (m, _, r) in s.log if m == "POST" and "login" not in str(r.url)]


def test_set_env_payload_masks_and_posts(home):
    s = wf_server(Server())
    env = [{"id": "1", "name": "K", "value": "old", "value_type": "string", "description": ""}, {"id": "2", "name": "S", "value": "[__HIDDEN__]", "value_type": "secret", "description": ""}]
    g = {"nodes": [], "edges": []}
    s.routes[("GET", f"/console/api/apps/{APP['id']}/workflows/draft")] = (200, {"graph": g, "features": {}, "hash": "H1", "environment_variables": env, "conversation_variables": []})
    s.routes[("GET", f"/console/api/apps/{APP['id']}/export")] = (200, {"data": "app: {}\n"})
    s.routes[("POST", f"/console/api/apps/{APP['id']}/workflows/draft")] = (200, {"result": "success", "hash": "H2"})
    x = make_ctx(s)
    ops.workflow_set_env(x, ns(app=APP["id"], assignments=["K=new", "S=topsecret"], type="string", yes=True))
    body = json.loads(s.calls("POST", f"/console/api/apps/{APP['id']}/workflows/draft")[0].content)
    assert body["hash"] == "H1" and {e["name"]: e["value"] for e in body["environment_variables"]} == {"K": "new", "S": "topsecret"}
    assert list((home / "backups" / "t" / APP["id"]).glob("*-preenv.yml"))
    ops.workflow_set_env(x, ns(app=APP["id"], assignments=["NEWVAR=1"], type="string", yes=True))
    body = json.loads(s.calls("POST", f"/console/api/apps/{APP['id']}/workflows/draft")[-1].content)
    assert len(next(e for e in body["environment_variables"] if e["name"] == "NEWVAR")["id"]) == 36   # server demands a unique id


def test_import_backup_pending_confirm(home, capsys):
    s = wf_server(Server())
    sample = open(__file__.replace("test_core.py", "sample.yml"), encoding="utf-8").read()
    old = dd.load(sample); new = json.loads(json.dumps(old)); new["workflow"]["graph"]["nodes"][1]["data"]["title"] = "Edited"
    f = home / "new.yml"; f.write_text(dd.dump(new), "utf-8")
    s.routes[("GET", f"/console/api/apps/{APP['id']}/export")] = (200, {"data": sample})
    s.routes[("GET", f"/console/api/apps/{APP['id']}/workflows/draft")] = (200, {"graph": {}})
    s.routes[("POST", "/console/api/apps/imports")] = (202, {"id": "imp1", "status": "pending", "imported_dsl_version": "0.6.0", "current_dsl_version": "0.5.0"})
    s.routes[("POST", "/console/api/apps/imports/imp1/confirm")] = (200, {"id": "imp1", "status": "completed", "app_id": APP["id"]})
    s.routes[("GET", f"/console/api/apps/imports/{APP['id']}/check-dependencies")] = (200, {"leaked_dependencies": []})
    x = make_ctx(s)
    ops.workflow_import(x, ns(app=APP["id"], file=str(f), yes=False))
    assert not s.calls("POST", "/console/api/apps/imports") and not (home / "backups").exists()   # dry run
    ops.workflow_import(x, ns(app=APP["id"], file=str(f), yes=True))
    body = json.loads(s.calls("POST", "/console/api/apps/imports")[0].content)
    assert body["mode"] == "yaml-content" and body["app_id"] == APP["id"]
    assert s.calls("POST", "/console/api/apps/imports/imp1/confirm")
    bk = list((home / "backups" / "t" / APP["id"]).glob("*.yml")); assert len(bk) == 1 and bk[0].read_text("utf-8") == sample


def test_import_mode_mismatch_refused(home):
    s = wf_server(Server()); s.routes[("GET", f"/console/api/apps/{APP['id']}/export")] = (200, {"data": "x"})
    sample = dd.load(open(__file__.replace("test_core.py", "sample.yml"), encoding="utf-8").read()); sample["app"]["mode"] = "advanced-chat"
    f = home / "m.yml"; f.write_text(dd.dump(sample), "utf-8")
    with pytest.raises(MiamorError): ops.workflow_import(make_ctx(s), ns(app=APP["id"], file=str(f), yes=True))


def test_plugin_install_flow(home):
    s = Server(); login_route(s)
    s.routes[("GET", "/console/api/system-features")] = (200, {"max_plugin_package_size": 1000})
    s.routes[("POST", "/console/api/workspaces/current/plugin/upload/pkg")] = (200, {"unique_identifier": "a/b:1@h", "verification": None})
    s.routes[("POST", "/console/api/workspaces/current/plugin/install/pkg")] = (200, {"all_installed": False, "task_id": "T"})
    seq = iter(["running", "success"])
    s.routes[("GET", "/console/api/workspaces/current/plugin/tasks/T")] = lambda r: (200, {"task": {"status": next(seq), "total_plugins": 1, "completed_plugins": 1}})
    f = home / "p.difypkg"; f.write_bytes(b"PK123")
    x = make_ctx(s)
    import time; time.sleep = lambda *_: None
    ops.plugins_install(x, ns(file=str(f), yes=True))
    up = s.calls("POST", "/console/api/workspaces/current/plugin/upload/pkg")[0]
    assert b'name="pkg"' in up.content
    assert json.loads(s.calls("POST", "/console/api/workspaces/current/plugin/install/pkg")[0].content) == {"plugin_unique_identifiers": ["a/b:1@h"]}
    big = home / "big.difypkg"; big.write_bytes(b"0" * 2000)
    with pytest.raises(MiamorError, match="server limit"): ops.plugins_install(x, ns(file=str(big), yes=True))


def test_version_gate():
    s = Server(); x = make_ctx(s, version="1.11.1")
    with pytest.raises(MiamorError, match="no 'snippets'"): x.need_version("1.16.0", "snippets")


def test_run_draft_streams_events(capsys):
    s = wf_server(Server())
    sse = 'data: {"event":"workflow_started","data":{}}\n\ndata: {"event":"node_finished","data":{"title":"C","node_type":"code","status":"succeeded"}}\n\ndata: {"event":"workflow_finished","workflow_run_id":"R","data":{"status":"succeeded","outputs":{"a":1}}}\n\n'
    s.routes[("POST", f"/console/api/apps/{APP['id']}/workflows/draft/run")] = httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
    x = make_ctx(s)
    ops.workflow_run(x, ns(app=APP["id"], inputs='{"q":1}', query=None, draft=True, yes=True))
    out = capsys.readouterr().out
    assert '"node": "C"' in out and '"status": "succeeded"' in out and '"workflow_run_id": "R"' in out
    with pytest.raises(MiamorError): ops.workflow_run(x, ns(app=APP["id"], inputs=None, query=None, draft=False, yes=True))


def test_host_prefix_cookies_saved_and_restored():
    s = Server()
    s.routes[("POST", "/console/api/login")] = httpx.Response(200, json={}, headers=[("set-cookie", "__Host-access_token=A; Path=/; Secure"), ("set-cookie", "__Host-csrf_token=C; Path=/; Secure"), ("set-cookie", "__Host-refresh_token=R; Path=/; Secure")])
    s.routes[("GET", "/console/api/apps")] = (200, {})
    x = make_ctx(s); x.get("/apps")
    assert store.get_profile("t")["cookie_prefix"] == "__Host-"
    x2 = ops.Ctx(); x2.c.min_gap = 0
    x2.c.http = httpx.Client(base_url="https://dify.test", transport=httpx.MockTransport(s.handler)); x2.get("/apps")  # restored, no new login
    assert len(s.calls("POST", "/console/api/login")) == 1
    cookie = s.calls("GET", "/console/api/apps")[-1].headers.get("cookie", "")
    assert "__Host-csrf_token=C" in cookie and "__Host-access_token=A" in cookie


def test_relogin_clears_stale_cookies():
    s = Server(); login_route(s)
    s.routes[("GET", "/console/api/apps")] = lambda r: (200, {}) if "AT1" in r.headers.get("cookie", "") and "OLD" not in r.headers.get("cookie", "") else (401, {})
    s.routes[("POST", "/console/api/refresh-token")] = (401, {"message": "Invalid refresh token"})
    store.save_profile("t", {"base_url": "https://dify.test", "email": "e"}); store.set_secret("t", "password", "p")
    for k in ("access_token", "refresh_token", "csrf_token"): store.set_secret("t", k, "OLD")
    store.set_active("t"); x = ops.Ctx(); x.c.min_gap = 0
    x.c.http = httpx.Client(base_url="https://dify.test", transport=httpx.MockTransport(s.handler))
    assert x.get("/apps") == {}


def test_import_into_fresh_app_without_draft(home):
    s = wf_server(Server())   # draft GET -> 404 (draft_workflow_not_exist), export would 500
    s.routes[("GET", f"/console/api/apps/{APP['id']}/workflows/draft")] = (404, {"code": "draft_workflow_not_exist"})
    s.routes[("POST", "/console/api/apps/imports")] = (200, {"id": "i", "status": "completed"})
    s.routes[("GET", f"/console/api/apps/imports/{APP['id']}/check-dependencies")] = (200, {"leaked_dependencies": []})
    f = home / "n.yml"; f.write_text(open(__file__.replace("test_core.py", "sample.yml"), encoding="utf-8").read(), "utf-8")
    ops.workflow_import(make_ctx(s), ns(app=APP["id"], file=str(f), yes=True))
    assert s.calls("POST", "/console/api/apps/imports") and not s.calls("GET", f"/console/api/apps/{APP['id']}/export")
