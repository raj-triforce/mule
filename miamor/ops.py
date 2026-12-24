"""All Console-API operations. Reads are free; writes go through guard() (profile+URL banner, summary, --yes)."""
from __future__ import annotations
import json, re, sys, time, random, uuid, datetime as dt
from pathlib import Path
from . import store, capabilities
from .client import Client, sse_events
from .store import MiamorError
from .dsl import diff as dsldiff

API = "/console/api"
HIDDEN = "[__HIDDEN__]"


def say(m=""):
    print(m, file=sys.stderr)


# ---------- context ----------
class Ctx:
    def __init__(self, server=None, pretty=False):
        self.p = store.resolve(server)
        self.c = Client(self.p)
        self.pretty = pretty
        say(f"[profile: {self.p['name']}  {self.p['base_url']}]")

    def emit(self, data, **extra):
        env = {"server": self.p["name"], "version_detected": self.c.version, "declared_version": self.p.get("declared_version"),
               "request_ids": self.c.request_ids, **extra, "data": data}
        if self.c.version and self.c.version != self.p.get("detected_version"):
            try:
                f = {k: v for k, v in self.p.items() if k != "name"}
                f["detected_version"] = self.c.version
                store.save_profile(self.p["name"], f)
            except Exception:
                pass
        print(json.dumps(env, indent=None if not self.pretty else 2, ensure_ascii=False, default=str))

    def get(self, path, **params):
        return self.c.get_json(f"{API}{path}", params={k: v for k, v in params.items() if v is not None})

    def post(self, path, body=None, files=None):
        r = self.c.api("POST", f"{API}{path}", json=body, files=files)
        return r

    def call(self, method, path, body=None, *, params=None, files=None, data=None):
        """Request that must succeed. Returns the JSON body, or {} when there is none (204)."""
        r = self.c.api(method, f"{API}{path}", json=body, params=params, files=files, data=data)
        if r.status_code >= 400:
            raise MiamorError(f"{method} {path}: HTTP {r.status_code} {clip(r.text, 400)}")
        return r.json() if r.content else {}

    def close(self):
        self.c.close()

    def need_version(self, minv: str, what: str):
        from .client import parse_version
        v = parse_version(self.c.version or self.p.get("declared_version"))
        if v and v < parse_version(minv):
            raise MiamorError(f"this server ({self.c.version or self.p.get('declared_version')}) has no '{what}' (needs >= {minv}).")

    def guard(self, args, summary: dict):
        say(f"\n=== WRITE on profile '{self.p['name']}' ({self.p['base_url']}) ===")
        text = json.dumps(summary, indent=2, ensure_ascii=False, default=str)
        say(text if len(text) <= 6000 else text[:6000] + f"\n... PREVIEW CUT: {len(text) - 6000} more characters not shown here")
        if not getattr(args, "yes", False):
            say("\nDry run only. Re-run with --yes to apply.")
            return False
        return True


def clip(v, n):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[:n] + f"…[+{len(s)-n} chars]"


def ts(t):
    return dt.datetime.fromtimestamp(t).isoformat(timespec="seconds") if isinstance(t, (int, float)) else t


# ---------- apps ----------
def all_apps(x: Ctx, **flt):
    out, page = [], 1
    while True:
        r = x.get("/apps", page=page, limit=100, **flt)
        out += r["data"]
        if not r.get("has_more"):
            return out
        page += 1


def resolve_app(x: Ctx, ref: str) -> dict:
    if re.fullmatch(r"[0-9a-f-]{36}", ref):
        return x.get(f"/apps/{ref}")
    apps = all_apps(x, name=ref)
    ex = [a for a in apps if a["name"] == ref]
    hits = ex or apps
    if len(hits) != 1:
        raise MiamorError(f"app '{ref}': {len(hits)} matches" + (": " + "; ".join(f"{a['name']} ({a['id']})" for a in hits[:8]) if hits else ""))
    return hits[0]


def slim(a):
    return {"id": a["id"], "name": a["name"], "mode": a["mode"], "updated_at": ts(a.get("updated_at")),
            "author": a.get("author_name") or a.get("create_user_name"), "tags": [t.get("name") for t in a.get("tags", [])]}


def apps_list(x, a):
    apps = all_apps(x, **({"mode": a.mode} if a.mode else {}), **({"name": a.name} if a.name else {}))
    x.emit([slim(i) for i in apps], count=len(apps))


def apps_show(x, a):
    app = resolve_app(x, a.app)
    x.emit(app if a.full else {**slim(app), "description": app.get("description"), "site": app.get("site"),
                               "enable_api": app.get("enable_api"), "workflow": app.get("workflow")})


# ---------- workflow ----------
def wf_path(app, published=False):
    return f"/apps/{app['id']}/workflows/" + ("publish" if published else "draft")


def workflow_get(x, a):
    app = resolve_app(x, a.app)
    w = x.get(wf_path(app, a.published))
    x.emit(w if a.full else {"app": slim(app), "hash": w.get("hash"), "version": w.get("version"), "updated_at": ts(w.get("updated_at")),
                              "graph": w["graph"], "features": w.get("features"),
                              "environment_variables": envvars_of(w), "conversation_variables": w.get("conversation_variables")})


def envvars_of(w):
    return [{"name": e["name"], "value_type": e["value_type"], "description": e.get("description"),
             "value": "(secret)" if e["value_type"] == "secret" else e["value"]} for e in w.get("environment_variables", [])]


def workflow_envvars(x, a):
    app = resolve_app(x, a.app)
    x.emit(envvars_of(x.get(wf_path(app))))


def graph_summary(g):
    nodes = {n["id"]: n for n in g["nodes"]}
    out = []
    for n in g["nodes"]:
        d = n["data"]
        if not d.get("type"):  # canvas notes
            continue
        row = {"id": n["id"], "type": d.get("type"), "title": d.get("title"),
               "next": [e["target"] for e in g["edges"] if e["source"] == n["id"]]}
        if d.get("type") == "llm":
            row["model"] = (d.get("model") or {}).get("name")
        if d.get("type") in ("tool",):
            row["tool"] = d.get("tool_name")
        out.append(row)
    return out


def workflow_nodes(x, a):
    app = resolve_app(x, a.app)
    w = x.get(wf_path(app, a.published))
    x.emit(graph_summary(w["graph"]), app=app["name"], edges=len(w["graph"]["edges"]))


def runs_base(app):
    return f"/apps/{app['id']}/" + ("advanced-chat/" if app["mode"] == "advanced-chat" else "") + "workflow-runs"


def runs_list(x, a):
    app = resolve_app(x, a.app)
    rows = []
    for tf in (["debugging", "app-run"] if a.triggered_from == "all" else [a.triggered_from]):
        r = x.get(runs_base(app), limit=min(a.limit, 100), status=a.status, triggered_from=tf)
        for i in r["data"]:
            rows.append({"id": i["id"], "triggered_from": tf, "version": i.get("version"), "status": i["status"],
                         "created_at": ts(i.get("created_at")), "elapsed": round(i.get("elapsed_time") or 0, 2),
                         "tokens": i.get("total_tokens"), "steps": i.get("total_steps"), "error": clip(i.get("error") or "", 200) or None})
    rows.sort(key=lambda r: r["created_at"] or "", reverse=True)
    x.emit(rows[: a.limit], app=app["name"])


def runs_show(x, a):
    app = resolve_app(x, a.app)
    r = x.get(f"/apps/{app['id']}/workflow-runs/{a.run}")
    if not a.full:
        r.pop("graph", None)
        for k in ("inputs", "outputs"):
            if k in r:
                r[k] = clip(r[k], a.max_chars)
    x.emit(r)


def runs_trace(x, a):
    app = resolve_app(x, a.app)
    run = a.run
    if run == "latest":
        rr = x.get(runs_base(app), limit=1, status=a.status, triggered_from=a.triggered_from)["data"]
        if not rr:
            raise MiamorError("no runs found (try --triggered-from app-run)")
        run = rr[0]["id"]
    info = x.get(f"/apps/{app['id']}/workflow-runs/{run}")
    ex = x.get(f"/apps/{app['id']}/workflow-runs/{run}/node-executions")["data"]
    nodes = []
    for n in ex:
        md = n.get("execution_metadata") or {}
        row = {"index": n.get("index"), "node_id": n["node_id"], "type": n["node_type"], "title": n["title"], "status": n["status"],
               "error": n.get("error"), "elapsed": round(n.get("elapsed_time") or 0, 3), "tokens": md.get("total_tokens"),
               "inputs_truncated": n.get("inputs_truncated"), "outputs_truncated": n.get("outputs_truncated")}
        if not a.brief:
            row["inputs"] = n.get("inputs") if a.full else clip(n.get("inputs"), a.max_chars)
            row["outputs"] = n.get("outputs") if a.full else clip(n.get("outputs"), a.max_chars)
        nodes.append(row)
    failing = [n for n in nodes if n["status"] not in ("succeeded", "running")]
    x.emit({"run": {k: info.get(k) for k in ("id", "status", "error", "elapsed_time", "total_tokens", "total_steps", "version")},
            "failing_nodes": [f["node_id"] for f in failing], "nodes": nodes}, app=app["name"])


def logs_tail(x, a):
    app = resolve_app(x, a.app)
    seen, first = set(), True
    say(f"tailing {app['name']} (Ctrl+C to stop; interval ~{a.interval}s)")
    while True:
        rows = []
        for tf in ("debugging", "app-run"):
            rows += [(tf, i) for i in x.get(runs_base(app), limit=20, triggered_from=tf)["data"]]
        rows.sort(key=lambda t: t[1].get("created_at") or 0)
        for tf, i in rows:
            if i["id"] in seen:
                continue
            seen.add(i["id"])
            if first and not a.backfill:
                continue
            line = {"time": ts(i.get("created_at")), "run": i["id"], "from": tf, "status": i["status"],
                    "elapsed": round(i.get("elapsed_time") or 0, 1), "tokens": i.get("total_tokens")}
            if i["status"] in ("failed", "stopped", "partial-succeeded"):
                ex = x.get(f"/apps/{app['id']}/workflow-runs/{i['id']}/node-executions")["data"]
                bad = [n for n in ex if n["status"] not in ("succeeded", "running")]
                line["failing_node"] = [{"id": n["node_id"], "title": n["title"], "error": clip(n.get("error") or "", 300)} for n in bad]
            print(json.dumps(line, ensure_ascii=False), flush=True)
        first = False
        if a.once:
            return
        time.sleep(a.interval * random.uniform(0.8, 1.3))


# ---------- plugins / models / tools / config ----------
def plugins_list(x, a):
    r = x.get("/workspaces/current/plugin/list", page=1, page_size=100)
    out = [{"plugin_id": p["plugin_id"], "name": p.get("name"), "version": p.get("version"), "source": p.get("source"),
            "installation_id": p.get("installation_id"), "unique_identifier": p.get("plugin_unique_identifier"),
            "endpoints": p.get("endpoints_active")} for p in r["plugins"]]
    x.emit(out, total=r.get("total"))


def plugins_show(x, a):
    r = x.get("/workspaces/current/plugin/list", page=1, page_size=100)["plugins"]
    hit = [p for p in r if a.plugin in (p["plugin_id"], p.get("name"), p.get("installation_id"))]
    if not hit:
        raise MiamorError(f"plugin '{a.plugin}' not found")
    x.emit(hit[0])


def plugins_tasks(x, a):
    x.emit(x.get("/workspaces/current/plugin/tasks", page=1, page_size=a.limit)["tasks"])


def models_list(x, a):
    out = {}
    for t in ("llm", "text-embedding", "rerank", "speech2text", "tts", "moderation"):
        try:
            r = x.get(f"/workspaces/current/models/model-types/{t}")["data"]
        except MiamorError as e:
            out[t] = {"error": str(e)}
            continue
        out[t] = [{"provider": p["provider"], "models": [m["model"] for m in p.get("models", [])]} for p in r]
    x.emit(out)


def tools_list(x, a):
    r = x.get("/workspaces/current/tool-providers")
    x.emit([{"name": p["name"], "type": p.get("type"), "plugin_id": p.get("plugin_id"), "is_team_authorization": p.get("is_team_authorization")}
            for p in r])


def config_show(x, a):
    sf = x.c.raw("GET", f"{API}/system-features").json()
    ft = x.get("/features")
    out = {"declared_version": x.p.get("declared_version"), "detected_version": x.c.version, "system_features": sf, "features": ft}
    try:
        out["plugin_preferences"] = x.get("/workspaces/current/plugin/preferences/fetch")
    except MiamorError as e:
        out["plugin_preferences"] = f"unavailable: {e}"
    try:
        out["default_llm"] = x.get("/workspaces/current/default-model", model_type="llm")
    except MiamorError:
        pass
    caps = Path(store.profile_dir(x.p["name"]) / "capabilities.json")
    out["capabilities_file"] = str(caps) if caps.exists() else "(run: mule probe)"
    out["not_available_via_console_api"] = ["server .env / docker-compose values", "plugin daemon internals", "container logs",
                                            "(use the optional host module: mule host status)"]
    x.emit(out)


def probe(x, a):
    caps = capabilities.probe(x.c)
    x.emit({"file": capabilities.save(x.p["name"], caps), "routes": caps})


# ---------- export / check / import / publish / run / set-env ----------
def backup_dir(x, app):
    d = store.HOME / "backups" / x.p["name"] / app["id"]
    d.mkdir(parents=True, exist_ok=True)
    return d


def export_text(x, app, include_secret=False):
    return x.get(f"/apps/{app['id']}/export", include_secret="true" if include_secret else "false")["data"]


def try_export(x, app):
    """Current DSL, or None when the app has no draft yet (fresh app: draft 404 / export 500)."""
    r = x.c.api("GET", f"{API}/apps/{app['id']}/workflows/draft")
    if r.status_code == 404:
        return None
    return export_text(x, app, False)


def workflow_export(x, a):
    app = resolve_app(x, a.app)
    text = export_text(x, app, a.include_secret)
    Path(a.output).write_text(text, "utf-8")
    x.emit({"file": a.output, "bytes": len(text), "include_secret": a.include_secret}, app=app["name"])


def check_local(text):
    probs = []
    try:
        d = dsldiff.load(text)
    except Exception as e:
        return ["YAML does not parse: %s" % e], None
    if not isinstance(d, dict):
        return ["root is not a mapping"], None
    for k in ("app", "kind", "version"):
        if k not in d:
            probs.append(f"missing top-level '{k}'")
    if d.get("kind") not in (None, "app"):
        probs.append(f"kind is {d.get('kind')!r}, expected 'app'")
    mode = (d.get("app") or {}).get("mode")
    if mode in ("workflow", "advanced-chat"):
        g = (d.get("workflow") or {}).get("graph")
        if not g:
            probs.append("workflow.graph missing")
        else:
            ids = [n.get("id") for n in g.get("nodes", [])]
            if len(ids) != len(set(ids)):
                probs.append("duplicate node ids")
            for e in g.get("edges", []):
                for end in ("source", "target"):
                    if e.get(end) not in ids:
                        probs.append(f"edge {e.get('id')} {end} {e.get(end)!r} is not a node")
            types = [n.get("data", {}).get("type") for n in g.get("nodes", [])]
            if "start" not in types and "trigger-webhook" not in types and not any(str(t).startswith("trigger") for t in types):
                probs.append("no start node")
            if mode == "workflow" and "end" not in types:
                probs.append("workflow has no end node")
            if mode == "advanced-chat" and "answer" not in types:
                probs.append("advanced-chat has no answer node")
    else:
        probs.append(f"app.mode {mode!r} is not workflow/advanced-chat (only those are supported here)")
    return probs, d


def workflow_check(x, a):
    probs, _ = check_local(Path(a.file).read_text("utf-8"))
    x.emit({"file": a.file, "ok": not probs, "problems": probs,
            "note": "local schema checks only; server-side validation happens at import (use a throw-away app yourself if you need it)"})


def keep_secrets(new: dict, draft: dict | None) -> list[str]:
    """Exports blank secret env values and the server stores what it is given, so a plain re-import wipes them.
    For secrets that are blank in the file but exist on the server, send Dify's 'keep the stored value' marker."""
    have = {e.get("id") for e in (draft or {}).get("environment_variables", []) if e.get("value_type") == "secret"}
    kept = []
    for e in (new.get("workflow") or {}).get("environment_variables") or []:
        if e.get("value_type") == "secret" and not e.get("value") and e.get("id") in have:
            e["value"] = HIDDEN
            kept.append(e.get("name"))
    return kept


def workflow_import(x, a):
    app = resolve_app(x, a.app)
    text = Path(a.file).read_text("utf-8")
    probs, new = check_local(text)
    if probs:
        raise MiamorError("local check failed: " + "; ".join(probs))
    if new["app"]["mode"] != app["mode"]:
        raise MiamorError(f"mode mismatch: file is {new['app']['mode']}, app is {app['mode']}")
    old_text = try_export(x, app)
    kept = []
    if old_text is not None:
        secrets = [e for e in (new.get("workflow") or {}).get("environment_variables") or []
                   if e.get("value_type") == "secret" and not e.get("value")]
        if secrets:
            kept = keep_secrets(new, x.get(wf_path(app)))
            if kept:
                text = dsldiff.dump(new)
    if old_text is None:
        say("note: app has no draft workflow yet; importing into an empty app (no backup possible)")
    d = dsldiff.diff(dsldiff.load(old_text) if old_text else {"workflow": {"graph": {"nodes": [], "edges": []}}}, new)
    summary = {"action": "import (overwrites the app's DRAFT workflow)", "app": slim(app), "file": a.file, "diff": d}
    if kept:
        # the marker is transport only; do not report it as a change
        d["workflow_settings_changes"] = [c for c in d["workflow_settings_changes"] if c["new"] != HIDDEN]
        d["identical"] = not any(d[k] for k in d if k != "identical")
        summary["secrets_kept_from_server"] = kept
    if d["identical"]:
        say("No differences; nothing to import.")
        return x.emit({"changed": False})
    if not x.guard(a, summary):
        return x.emit({"applied": False, "diff": d})
    bk = None
    if old_text:
        bk = backup_dir(x, app) / (time.strftime("%Y%m%dT%H%M%S") + ".yml")
        bk.write_text(old_text, "utf-8")  # include_secret=false
        say(f"backup written: {bk}")
    r = x.post("/apps/imports", {"mode": "yaml-content", "yaml_content": text, "app_id": app["id"]})
    res = r.json() if r.content else {}
    if r.status_code == 202 and res.get("status") == "pending":
        say(f"import is pending (DSL version differs): {res.get('imported_dsl_version')} -> {res.get('current_dsl_version')}; confirming (--yes given)")
        r = x.post(f"/apps/imports/{res['id']}/confirm")
        res = r.json()
    if r.status_code >= 400 or res.get("status") == "failed":
        raise MiamorError(f"import failed: HTTP {r.status_code} {clip(res, 400)}; backup at {bk}")
    deps = x.c.api("GET", f"{API}/apps/imports/{app['id']}/check-dependencies")
    x.emit({"applied": True, "status": res.get("status"), "backup": str(bk) if bk else None, "error": res.get("error"),
            "leaked_dependencies": deps.json().get("leaked_dependencies") if deps.status_code == 200 else f"check failed {deps.status_code}",
            "next": "draft updated, NOT published; run `workflow publish` after review"})


def workflow_publish(x, a):
    app = resolve_app(x, a.app)
    d = x.get(wf_path(app))
    try:
        pub = x.get(wf_path(app, True))
    except MiamorError:
        pub = None
    if pub is None:
        say("note: this app has never been published; diff is draft vs empty")
    wrap = lambda w: {"workflow": {"graph": w["graph"]}} if w else {"workflow": {"graph": {"nodes": [], "edges": []}}}
    df = dsldiff.diff(wrap(pub), wrap(d))
    if not x.guard(a, {"action": "publish draft", "app": slim(app), "draft_hash": d.get("hash"), "diff_vs_published": df}):
        return x.emit({"published": False, "diff": df})
    bk = None
    if pub is not None:  # back up the live version being replaced (the draft is what replaces it)
        bk = backup_dir(x, app) / (time.strftime("%Y%m%dT%H%M%S") + "-prepublish-published.yml")
        bk.write_text(x.get(f"/apps/{app['id']}/export", include_secret="false", workflow_id=pub["id"])["data"], "utf-8")
    body = {k: v for k, v in (("marked_name", a.name), ("marked_comment", a.comment)) if v}
    r = x.post(f"/apps/{app['id']}/workflows/publish", body)
    if r.status_code >= 400:
        raise MiamorError(f"publish failed: HTTP {r.status_code} {clip(r.text, 300)}")
    x.emit({"published": True, "result": r.json(), "previous_published_backup": str(bk) if bk else None})


def load_inputs(s):
    if not s:
        return {}
    return json.loads(Path(s[1:]).read_text("utf-8") if s.startswith("@") else s)


def workflow_run(x, a):
    app = resolve_app(x, a.app)
    inputs = load_inputs(a.inputs)
    if not a.draft:
        raise MiamorError("only --draft runs go through the console API; published runs need the app's service API key (app-...).")
    if app["mode"] == "advanced-chat":
        path, body = f"/apps/{app['id']}/advanced-chat/workflows/draft/run", {"inputs": inputs, "query": a.query or ""}
    else:
        path, body = f"/apps/{app['id']}/workflows/draft/run", {"inputs": inputs}
    if not x.guard(a, {"action": "run DRAFT workflow (executes nodes, may consume model tokens / call tools)", "app": slim(app), "inputs": clip(inputs, 800)}):
        return x.emit({"ran": False})
    final = None
    for ev in sse_events(x.c, f"{API}{path}", body):
        e = ev.get("event")
        d = ev.get("data") or {}
        if e in ("node_started", "node_finished", "workflow_started", "workflow_finished", "error"):
            line = {"event": e, "node": d.get("title"), "type": d.get("node_type"), "status": d.get("status"), "error": d.get("error") or ev.get("message")}
            print(json.dumps({k: v for k, v in line.items() if v is not None}, ensure_ascii=False), flush=True)
        if e == "workflow_finished":
            final = d
    x.emit({"ran": True, "status": (final or {}).get("status"), "outputs": clip((final or {}).get("outputs"), 3000),
            "error": (final or {}).get("error"), "workflow_run_id": ev.get("workflow_run_id") if final else None})


def workflow_set_env(x, a):
    app = resolve_app(x, a.app)
    w = x.get(wf_path(app))
    envs = [dict(e) for e in w.get("environment_variables", [])]
    changes = []
    for kv in a.assignments:
        if "=" not in kv:
            raise MiamorError(f"bad assignment {kv!r}; use NAME=VALUE")
        name, val = kv.split("=", 1)
        cur = next((e for e in envs if e["name"] == name), None)
        if cur:
            changes.append({"name": name, "type": cur["value_type"], "old": "(secret)" if cur["value_type"] == "secret" else cur["value"],
                            "new": "(secret)" if cur["value_type"] == "secret" else val})
            cur["value"] = val
        else:
            changes.append({"name": name, "type": a.type, "old": None, "new": "(secret)" if a.type == "secret" else val, "created": True})
            envs.append({"name": name, "value": val, "value_type": a.type, "description": "", "id": str(uuid.uuid4())})
    via = "POST workflows/draft (graph+features+hash; works on all versions, hash guards against concurrent edits)"
    if not x.guard(a, {"action": "set env vars on DRAFT", "app": slim(app), "via": via, "changes": changes}):
        return x.emit({"applied": False})
    bk = backup_dir(x, app) / (time.strftime("%Y%m%dT%H%M%S") + "-preenv.yml")
    bk.write_text(export_text(x, app, False), "utf-8")
    body = {"graph": w["graph"], "features": w["features"], "hash": w["hash"], "environment_variables": envs,
            "conversation_variables": w.get("conversation_variables", [])}
    r = x.post(f"/apps/{app['id']}/workflows/draft", body)
    if r.status_code >= 400:
        raise MiamorError(f"set-env failed: HTTP {r.status_code} {clip(r.text, 300)}")
    x.emit({"applied": True, "new_hash": r.json().get("hash"), "backup": str(bk), "changes": changes, "note": "draft only; publish separately"})


# ---------- plugin writes ----------
def wait_task(x, task_id, timeout=300):
    end = time.time() + timeout
    while time.time() < end:
        t = x.get(f"/workspaces/current/plugin/tasks/{task_id}")["task"]
        say(f"  task {t['status']} {t.get('completed_plugins')}/{t.get('total_plugins')}")
        if t["status"] in ("success", "failed"):
            return t
        time.sleep(2 + random.random())
    return {"status": "timeout", "task_id": task_id}


def plugins_install(x, a):
    path = Path(a.file)
    if not path.is_file() or path.suffix != ".difypkg":
        raise MiamorError("give a .difypkg file")
    maxsz = x.c.http.get(f"{API}/system-features").json().get("max_plugin_package_size")
    if maxsz and path.stat().st_size > maxsz:
        raise MiamorError(f"package is {path.stat().st_size} bytes; server limit is {maxsz}")
    if not x.guard(a, {"action": "install plugin package", "file": a.file, "bytes": path.stat().st_size, "server_limit": maxsz}):
        return x.emit({"installed": False})
    with open(path, "rb") as f:
        r = x.post("/workspaces/current/plugin/upload/pkg", files={"pkg": (path.name, f, "application/octet-stream")})
    if r.status_code >= 400:
        raise MiamorError(f"upload failed: HTTP {r.status_code} {clip(r.text, 400)} (signature enforcement may reject unsigned plugins)")
    up = r.json()
    uid = up["unique_identifier"]
    r = x.post("/workspaces/current/plugin/install/pkg", {"plugin_unique_identifiers": [uid]})
    if r.status_code >= 400:
        raise MiamorError(f"install failed: HTTP {r.status_code} {clip(r.text, 400)}")
    st = r.json()
    task = None if st.get("all_installed") else wait_task(x, st["task_id"])
    x.emit({"unique_identifier": uid, "verification": up.get("verification"), "all_installed": st.get("all_installed"), "task": task})


def plugins_upgrade(x, a):
    if not x.guard(a, {"action": "upgrade plugin from marketplace", "from": a.old, "to": a.new}):
        return x.emit({"upgraded": False})
    r = x.post("/workspaces/current/plugin/upgrade/marketplace",
               {"original_plugin_unique_identifier": a.old, "new_plugin_unique_identifier": a.new})
    if r.status_code >= 400:
        raise MiamorError(f"upgrade failed: HTTP {r.status_code} {clip(r.text, 400)}")
    st = r.json()
    x.emit({"result": st, "task": None if st.get("all_installed") else wait_task(x, st["task_id"])})


def plugins_uninstall(x, a):
    r = x.get("/workspaces/current/plugin/list", page=1, page_size=100)["plugins"]
    hit = [p for p in r if a.plugin in (p["plugin_id"], p.get("name"), p.get("installation_id"))]
    if len(hit) != 1:
        raise MiamorError(f"plugin '{a.plugin}': {len(hit)} matches")
    p = hit[0]
    if not x.guard(a, {"action": "UNINSTALL plugin (apps using it will break)", "plugin": p["plugin_id"], "version": p.get("version"),
                       "installation_id": p["installation_id"]}):
        return x.emit({"uninstalled": False})
    r = x.post("/workspaces/current/plugin/uninstall", {"plugin_installation_id": p["installation_id"]})
    if r.status_code >= 400:
        raise MiamorError(f"uninstall failed: HTTP {r.status_code} {clip(r.text, 300)}")
    x.emit(r.json())


# ---------- diff-versions ----------
def routes_for(version: str) -> list[str]:
    import tarfile, io, httpx
    cache = store.HOME / "routes" / f"{version}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    say(f"downloading dify {version} source (one-time, cached)...")
    r = httpx.get(f"https://codeload.github.com/langgenius/dify/tar.gz/refs/tags/{version}", timeout=300, follow_redirects=True)
    r.raise_for_status()
    routes = set()
    with tarfile.open(fileobj=io.BytesIO(r.content), mode="r:gz") as t:
        for m in t:
            if "/api/controllers/console/" in m.name and m.name.endswith(".py"):
                txt = t.extractfile(m).read().decode("utf-8", "ignore")
                for mm in re.finditer(r'(?:console_ns|api)\.route\(\s*"([^"]+)"', txt):
                    routes.add(mm.group(1))
    out = sorted(routes)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out))
    return out


def diff_versions(a):
    ra, rb = set(routes_for(a.a)), set(routes_for(a.b))
    print(json.dumps({"a": a.a, "b": a.b, "only_in_a": sorted(ra - rb), "only_in_b": sorted(rb - ra),
                      "common": len(ra & rb)}, indent=2))


def host_status(x, a):
    hp = x.p.get("host_profile")
    x.emit({"configured": bool(hp), "host_profile": hp,
            "note": "Host module is disabled: no SSH/docker command profile is implemented yet, so no server env values are available. "
                    "The Console API never exposes server .env; values are never guessed."})
