from __future__ import annotations
import argparse, getpass, json, sys
from urllib.parse import urlparse
from . import store, capabilities, ops, knowledge, pipeline, context
from .client import Client, default_pw_encoding
from .store import MiamorError


def out(obj, pretty=False):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def say(msg=""):
    print(msg, file=sys.stderr)


def ask(label, default=None, required=False, secret=False):
    while True:
        suffix = f" [{default}]" if default and not secret else (" [keep current, Enter]" if default and secret else "")
        v = (getpass.getpass if secret else input)(f"{label}{suffix}: ").strip()
        if v:
            return v
        if default:
            return default if not secret else None
        if not required:
            return None
        say("  required.")


def banner(p):
    say(f"[profile: {p['name']}  {p['base_url']}]")


def norm_url(u: str) -> str:
    u = u.strip().rstrip("/")
    if "://" not in u:
        u = "https://" + u
    pr = urlparse(u)
    if not pr.netloc:
        raise MiamorError("Bad URL.")
    return f"{pr.scheme}://{pr.netloc}{pr.path}".rstrip("/")


# ---------------- profile commands ----------------
def prompt_profile(name=None, cur=None):
    cur = cur or {}
    editing = bool(cur)
    if not name:
        name = ask("Profile name (e.g. production, staging)", required=True)
    url = norm_url(ask("Base URL (the address you open Dify at)", cur.get("base_url"), required=True))
    email = ask("Console email", cur.get("email"), required=True)
    pw = ask("Password (hidden)", "set" if editing and store.get_secret(name, "password") else None,
             required=not editing, secret=True)
    ver = ask("Declared version, e.g. 1.11.1 (optional)", cur.get("declared_version"))
    enc_default = cur.get("password_encoding") or default_pw_encoding(ver)
    enc = ask("Login password encoding: plain | base64 (1.16.1 needs base64, 1.11.1 plain)", enc_default)
    if enc not in ("plain", "base64"):
        raise MiamorError("encoding must be plain or base64")
    say("Optional: paste browser console cookies (Enter to skip each).")
    cookies = {k: ask(f"  {k} (hidden)", None, secret=True) for k in ("access_token", "refresh_token", "csrf_token")}
    cprefix = cur.get("cookie_prefix", "")
    if any(cookies.values()):
        cprefix = "__Host-" if ask("Were those cookies named with the __Host- prefix (e.g. __Host-refresh_token)? y/n", "n").lower().startswith("y") else ""
    pat = ask("Optional MCP/PAT token (hidden)", None, secret=True)
    host = ask("Optional host-access command profile name (SSH/docker, read-only)", cur.get("host_profile"))
    fields = {**{k: v for k, v in cur.items() if k != "name"}, "base_url": url, "email": email,
              "declared_version": ver, "password_encoding": enc, "cookie_prefix": cprefix, "host_profile": host}
    store.save_profile(name, fields)
    if pw:
        store.set_secret(name, "password", pw)
    for k, v in cookies.items():
        if v:
            store.set_secret(name, k, v)
    if pat:
        store.set_secret(name, "pat", pat)
    return name


def cmd_profile(a):
    s = a.sub
    if s == "add":
        name = prompt_profile(a.name)
        say(f"Saved '{name}'. Secrets are in the OS credential store.")
        if not store.get_active() and ask("Make it the active profile? (y/n)", "y").lower().startswith("y"):
            store.set_active(name)
        if ask("Test it now? (y/n)", "y").lower().startswith("y"):
            return cmd_profile(argparse.Namespace(sub="test", name=name))
    elif s == "list":
        act = store.get_active()
        rows = [{"name": n, "active": n == act, "base_url": p.get("base_url"), "email": p.get("email"),
                 "declared_version": p.get("declared_version"), "detected_version": p.get("detected_version")}
                for n, p in store.load_profiles().items()]
        out({"active": act, "profiles": rows})
    elif s == "current":
        act = store.get_active()
        out({"active": act, **(store.get_profile(act) if act else {})})
    elif s == "show":
        p = store.resolve(a.name)
        out({**p, "secrets": {k: store.mask(store.get_secret(p["name"], k)) for k in store.SECRET_KEYS}})
    elif s == "use":
        store.set_active(a.name)
        p = store.get_profile(a.name)
        say(f"Active profile is now '{a.name}' ({p['base_url']}). It stays active across launches until you change it.")
    elif s == "clear":
        store.set_active(None)
        say("No active profile. Commands will refuse until you run: mule profile use <name>")
    elif s == "edit":
        p = store.resolve(a.name)
        prompt_profile(p["name"], p)
        say("Saved.")
    elif s == "remove":
        p = store.get_profile(a.name)
        say(f"This deletes profile '{p['name']}' ({p['base_url']}) and its stored secrets (not server data).")
        if input(f"Type the profile name to confirm: ").strip() != p["name"]:
            say("Cancelled.")
            return
        store.delete_profile(p["name"])
        say("Removed.")
    elif s == "test":
        profile_test(store.resolve(a.name))


def profile_test(p):
    banner(p)
    c = Client(p)
    res = {"profile": p["name"], "base_url": p["base_url"], "steps": {}, "could_not": []}
    S = res["steps"]
    try:
        r = c.raw("GET", "/console/api/system-features")
        S["reachable"] = {"status": r.status_code, "x_request_id": r.headers.get("x-request-id")}
        S["server_headers"] = {k: v for k, v in r.headers.items() if k.lower() in ("server", "via", "cf-ray", "x-powered-by")}
        if r.status_code == 200:
            S["system_features"] = r.json()
        elif r.status_code in (403, 429):
            res["could_not"].append(f"{r.status_code} on first request: WAF/rate limit; stopping, not bypassing")
            return out(res)
        r = c.raw("GET", "/console/api/setup")
        S["setup"] = {"status": r.status_code, "body": r.json() if r.status_code == 200 else None}
        r = c.raw("GET", "/console/api/version", params={"current_version": p.get("declared_version") or "0.0.0"})
        S["version_endpoint (LATEST release, not installed)"] = {"status": r.status_code, "body": r.json() if r.status_code == 200 else None}
        try:
            S["login"] = c.login()
        except MiamorError as e:
            S["login"] = {"error": str(e)}
            res["could_not"].append("login: " + str(e))
            return out(res)
        S["csrf_cookie_present"] = bool(c.csrf)
        S["refresh"] = c.refresh()
        r = c.api("GET", "/console/api/apps", params={"page": 1, "limit": 1})
        S["authenticated_read(/apps?limit=1)"] = {"status": r.status_code,
                                                   "total": (r.json().get("total") if r.status_code == 200 else None)}
        caps = capabilities.probe(c)
        S["capability_file"] = capabilities.save(p["name"], caps)
        S["capabilities"] = {k: v["verdict"] for k, v in caps.items() if isinstance(v, dict)}
        S["version_detected"] = c.version  # from the x-version response header
        if c.version:
            store.save_profile(p["name"], {**{k: v for k, v in p.items() if k != "name"}, "detected_version": c.version})
            if p.get("declared_version") and p["declared_version"] != c.version:
                res["could_not"].append(f"declared {p['declared_version']} differs from detected {c.version}")
        else:
            res["could_not"].append("installed version: no x-version header on this server; declared version is used")
    except MiamorError as e:
        res["could_not"].append(str(e))
    finally:
        res["request_ids"] = c.request_ids
        c.close()
    out(res)


def cmd_probe(a):
    p = store.resolve(a.server)
    banner(p)
    c = Client(p)
    try:
        caps = capabilities.probe(c)
        out({"profile": p["name"], "file": capabilities.save(p["name"], caps), "routes": caps})
    finally:
        c.close()


# ---------------- interactive menu ----------------
def menu():
    while True:
        act = store.get_active()
        say(f"\nmule — active profile: {act or '(none)'}")
        say("  1) List profiles\n  2) Add profile\n  3) Switch active profile\n  4) Test a profile\n"
            "  5) Edit a profile\n  6) Remove a profile\n  7) Show current\n  q) Quit")
        ch = input("> ").strip().lower()
        try:
            if ch == "1": cmd_profile(argparse.Namespace(sub="list"))
            elif ch == "2": cmd_profile(argparse.Namespace(sub="add", name=None))
            elif ch in ("3", "4", "5", "6"):
                names = list(store.load_profiles())
                if not names:
                    say("No profiles yet."); continue
                for i, n in enumerate(names, 1): say(f"   {i}. {n}")
                n = names[int(ask("Number", required=True)) - 1]
                sub = {"3": "use", "4": "test", "5": "edit", "6": "remove"}[ch]
                cmd_profile(argparse.Namespace(sub=sub, name=n))
            elif ch == "7": cmd_profile(argparse.Namespace(sub="current"))
            elif ch in ("q", ""): return
        except (MiamorError, ValueError, IndexError) as e:
            say(f"error: {e}")


def build():
    ap = argparse.ArgumentParser(prog="mule", description="Adaptive CLI for self-hosted Dify servers (read-only by default; writes need --yes).")
    ap.add_argument("--server", help="use this profile for one command only (does not change the active profile)")
    ap.add_argument("--pretty", action="store_true", help="indented JSON")
    sp = ap.add_subparsers(dest="cmd")
    sp.add_parser("agent-guide", help="print the bundled instructions for AI assistants")
    pr = sp.add_parser("profile", help="manage profiles").add_subparsers(dest="sub", required=True)
    for s, h in [("add", "add a profile interactively"), ("list", "list profiles"), ("current", "show active profile"),
                 ("show", "show a profile (secrets masked)"), ("use", "set the persistent active profile"),
                 ("clear", "unset the active profile"), ("edit", "edit a profile"), ("remove", "delete a profile + its secrets"),
                 ("test", "login/refresh/read/probe check")]:
        q = pr.add_parser(s, help=h)
        if s in ("add", "show", "edit", "test"):
            q.add_argument("name", nargs="?")
        if s in ("use", "remove"):
            q.add_argument("name")

    def cmd(parent, name, fn, help, args=(), write=False):
        q = parent.add_parser(name, help=help)
        for a in args:
            flags, kw = a
            q.add_argument(*flags, **kw)
        if write:
            q.add_argument("--yes", action="store_true", help="apply the change (otherwise dry-run)")
        q.set_defaults(fn=fn)
        return q
    A = lambda *f, **k: (f, k)
    app = A("app", help="app id or (unique) name")
    full = A("--full", action="store_true")
    mc = A("--max-chars", type=int, default=500)
    pub = A("--published", action="store_true")

    cmd(sp, "probe", ops.probe, "probe routes, cache capabilities")
    g = sp.add_parser("config").add_subparsers(dest="sub", required=True)
    cmd(g, "show", ops.config_show, "system-features, features, plugin prefs, versions")
    g = sp.add_parser("apps").add_subparsers(dest="sub", required=True)
    cmd(g, "list", ops.apps_list, "list apps", [A("--mode"), A("--name")])
    cmd(g, "show", ops.apps_show, "show one app", [app, full])
    g = sp.add_parser("workflow").add_subparsers(dest="sub", required=True)
    cmd(g, "get", ops.workflow_get, "draft (or --published) workflow", [app, pub, full])
    cmd(g, "envvars", ops.workflow_envvars, "environment variables (secrets masked)", [app])
    cmd(g, "nodes", ops.workflow_nodes, "graph summary", [app, pub])
    cmd(g, "export", ops.workflow_export, "export DSL to file", [app, A("-o", "--output", required=True), A("--include-secret", action="store_true")])
    cmd(g, "check", ops.workflow_check, "local DSL checks", [A("file")])
    cmd(g, "import", ops.workflow_import, "import DSL over an app's draft (backup first)", [app, A("file")], write=True)
    cmd(g, "publish", ops.workflow_publish, "publish the draft", [app, A("--name"), A("--comment")], write=True)
    cmd(g, "run", ops.workflow_run, "run the draft", [app, A("--inputs", help="JSON or @file.json"), A("--query"), A("--draft", action="store_true")], write=True)
    cmd(g, "set-env", ops.workflow_set_env, "set env vars on the draft", [app, A("assignments", nargs="+"), A("--type", default="string", choices=["string", "number", "secret"])], write=True)
    g = sp.add_parser("runs").add_subparsers(dest="sub", required=True)
    tf = A("--triggered-from", default="all", choices=["debugging", "app-run", "all"])
    cmd(g, "list", ops.runs_list, "list runs", [app, A("--status", choices=["running", "succeeded", "failed", "stopped", "partial-succeeded"]), A("--limit", type=int, default=20), tf])
    cmd(g, "show", ops.runs_show, "run detail", [app, A("run"), full, mc])
    q = cmd(g, "trace", ops.runs_trace, "per-node inputs/outputs/errors/timing/tokens ('latest' allowed)",
            [app, A("run"), full, mc, A("--brief", action="store_true"), A("--status"), A("--triggered-from", default="debugging", choices=["debugging", "app-run"])])
    g = sp.add_parser("logs").add_subparsers(dest="sub", required=True)
    cmd(g, "tail", ops.logs_tail, "poll for new runs and their failing node", [app, A("--interval", type=float, default=5), A("--once", action="store_true"), A("--backfill", action="store_true")])
    g = sp.add_parser("plugins").add_subparsers(dest="sub", required=True)
    cmd(g, "list", ops.plugins_list, "installed plugins")
    cmd(g, "show", ops.plugins_show, "one plugin", [A("plugin")])
    cmd(g, "tasks", ops.plugins_tasks, "install tasks", [A("--limit", type=int, default=20)])
    cmd(g, "install", ops.plugins_install, "install a .difypkg", [A("file")], write=True)
    cmd(g, "upgrade", ops.plugins_upgrade, "upgrade from marketplace", [A("old"), A("new")], write=True)
    cmd(g, "uninstall", ops.plugins_uninstall, "uninstall a plugin", [A("plugin")], write=True)
    g = sp.add_parser("models").add_subparsers(dest="sub", required=True)
    cmd(g, "list", ops.models_list, "models by type")
    g = sp.add_parser("tools").add_subparsers(dest="sub", required=True)
    cmd(g, "list", ops.tools_list, "tool providers")
    g = sp.add_parser("host").add_subparsers(dest="sub", required=True)
    cmd(g, "status", ops.host_status, "optional host-access module status")
    kbarg = A("kb", help="knowledge base id or exact name")
    doc = A("doc", help="document id")
    chunk = A("chunk", help="chunk id")
    content = [A("--content", required=True), A("--answer"), A("--keywords", help="comma separated")]
    cmd(sp, "context", context.context, "everything an agent needs about this server, in one call", [A("-o", "--output")])
    g = sp.add_parser("nodes", help="node type catalog").add_subparsers(dest="sub", required=True)
    cmd(g, "list", context.node_list, "all node types and how to extend")
    cmd(g, "show", context.node_show, "server default config for a node type", [A("type"), A("--app"), A("--kb")])

    g = sp.add_parser("kb", help="knowledge bases").add_subparsers(dest="sub", required=True)
    k = knowledge
    cmd(g, "list", k.kb_list, "list knowledge bases", [A("--name")])
    cmd(g, "show", k.kb_show, "settings, retrieval, metadata fields", [kbarg, full])
    cmd(g, "apps", k.kb_apps, "apps using it", [kbarg])
    cmd(g, "docs", k.kb_docs, "list documents", [kbarg, A("--keyword"), A("--status")])
    cmd(g, "doc", k.kb_doc, "one document in detail", [kbarg, doc])
    cmd(g, "status", k.kb_status, "indexing status", [kbarg])
    cmd(g, "chunks", k.kb_chunks, "chunks of a document", [kbarg, doc, full, A("--keyword"), A("--page", type=int, default=1), A("--limit", type=int, default=20)])
    cmd(g, "children", k.kb_children, "child chunks (parent-child)", [kbarg, doc, chunk])
    cmd(g, "search", k.kb_search, "retrieval test", [kbarg, A("query"), full, A("--method", choices=["semantic_search", "full_text_search", "hybrid_search", "keyword_search"]), A("--top-k", type=int), A("--score", type=float)])
    cmd(g, "create", k.kb_create, "create an empty knowledge base", [A("name"), A("--description"), A("--indexing", choices=["high_quality", "economy"])], write=True)
    cmd(g, "edit", k.kb_edit, "change name, description or any setting", [kbarg, A("--name"), A("--description"), A("--set-json", help="JSON or @file with dataset fields")], write=True)
    cmd(g, "delete", k.kb_delete, "delete a knowledge base", [kbarg], write=True)
    cmd(g, "add", k.kb_add, "upload files as documents", [kbarg, A("files", nargs="+"), A("--indexing", choices=["high_quality", "economy"]), A("--doc-form", choices=["text_model", "qa_model", "hierarchical_model"]), A("--process-rule", help="JSON or @file"), A("--language", default="English")], write=True)
    cmd(g, "doc-action", k.kb_doc_action, "enable, disable, archive, pause, resume, retry", [kbarg, A("action", choices=["enable", "disable", "archive", "un_archive", "pause", "resume", "retry"]), A("docs", nargs="+")], write=True)
    cmd(g, "rename-doc", k.kb_rename_doc, "rename a document", [kbarg, doc, A("name")], write=True)
    cmd(g, "delete-docs", k.kb_delete_docs, "delete documents", [kbarg, A("docs", nargs="+")], write=True)
    cmd(g, "chunk-add", k.kb_chunk_add, "add a chunk", [kbarg, doc, *content], write=True)
    cmd(g, "chunk-edit", k.kb_chunk_edit, "replace a chunk", [kbarg, doc, chunk, *content], write=True)
    cmd(g, "chunk-action", k.kb_chunk_action, "enable, disable or delete chunks", [kbarg, doc, A("action", choices=["enable", "disable", "delete"]), A("chunks", nargs="+")], write=True)
    cmd(g, "child", k.kb_child, "add, edit or delete a child chunk", [kbarg, doc, chunk, A("action", choices=["add", "edit", "delete"]), A("--child"), A("--content")], write=True)
    cmd(g, "import-chunks", k.kb_import_chunks, "bulk add chunks from CSV", [kbarg, doc, A("file")], write=True)
    cmd(g, "meta", k.kb_meta, "list metadata fields", [kbarg])
    cmd(g, "meta-add", k.kb_meta_add, "add a metadata field", [kbarg, A("name"), A("--type", default="string", choices=["string", "number", "time"])], write=True)
    cmd(g, "meta-rename", k.kb_meta_edit, "rename a metadata field", [kbarg, A("field"), A("rename")], write=True)
    q = cmd(g, "meta-delete", k.kb_meta_edit, "delete a metadata field", [kbarg, A("field")], write=True)
    q.set_defaults(rename=None)
    cmd(g, "meta-set", k.kb_meta_set, "set metadata on a document", [kbarg, doc, A("assignments", nargs="+")], write=True)

    g = sp.add_parser("pipeline", help="knowledge pipelines").add_subparsers(dest="sub", required=True)
    P = pipeline
    node = A("node", help="node id")
    cmd(g, "templates", P.templates, "pipeline templates")
    cmd(g, "template", P.template_show, "one template with its DSL", [A("id"), A("--type", default="built-in", choices=["built-in", "customized"])])
    cmd(g, "list", P.list_, "knowledge bases that use a pipeline")
    cmd(g, "get", P.get, "draft (or --published) pipeline", [kbarg, pub, full])
    cmd(g, "nodes", P.nodes, "graph summary", [kbarg])
    cmd(g, "params", P.params, "user input fields for a data source node", [kbarg, node, pub])
    cmd(g, "datasources", P.datasources, "installed datasource plugins")
    cmd(g, "export", P.export, "export DSL to file", [kbarg, A("-o", "--output", required=True), A("--include-secret", action="store_true")])
    cmd(g, "check", P.check, "local DSL checks", [A("file")])
    cmd(g, "runs", P.runs, "list runs", [kbarg, A("--limit", type=int, default=20)])
    cmd(g, "trace", P.trace, "per-node inputs/outputs of a run ('latest' allowed)", [kbarg, A("run"), full, mc])
    cmd(g, "create", P.create, "new pipeline knowledge base (empty, template or file)", [A("--name"), A("--template"), A("--template-type", default="built-in", choices=["built-in", "customized"]), A("--file")], write=True)
    cmd(g, "import", P.import_, "import DSL over the draft (backup first)", [kbarg, A("file")], write=True)
    cmd(g, "publish", P.publish, "publish the draft", [kbarg], write=True)
    cmd(g, "run", P.run, "process files through the pipeline", [kbarg, A("--file", dest="files", action="append"), A("--datasource-info", help="JSON or @file, for non-file sources"), A("--node"), A("--inputs", help="JSON or @file"), A("--published", action="store_true")], write=True)
    cmd(g, "node-run", P.node_run, "test one draft node", [kbarg, node, A("--inputs", help="JSON or @file")], write=True)

    q = sp.add_parser("diff-versions", help="compare console route tables of two Dify tags (downloads source once)")
    q.add_argument("a"); q.add_argument("b"); q.set_defaults(fn="diff")
    return ap


def main():
    for st in (sys.stdout, sys.stderr):
        try: st.reconfigure(encoding="utf-8", errors="replace")
        except Exception: pass
    ap = build()
    argv, srv, pretty, i = [], None, False, 0
    raw = sys.argv[1:]
    while i < len(raw):
        if raw[i] == "--pretty": pretty = True
        elif raw[i] == "--server" and i + 1 < len(raw): srv = raw[i + 1]; i += 1
        elif raw[i].startswith("--server="): srv = raw[i].split("=", 1)[1]
        else: argv.append(raw[i])
        i += 1
    a = ap.parse_args(argv)
    a.server, a.pretty = srv, pretty
    try:
        if a.cmd is None:
            return menu()
        if a.cmd == "agent-guide":
            from importlib.resources import files
            print(files("miamor").joinpath("SKILL.md").read_text(encoding="utf-8"), end="")
            return
        if a.cmd == "profile":
            if getattr(a, "name", None) is None and a.sub in ("show", "edit", "test") and a.server:
                a.name = a.server
            return cmd_profile(a)
        if a.fn == "diff":
            return ops.diff_versions(a)
        x = ops.Ctx(a.server, a.pretty)
        try:
            a.fn(x, a)
        finally:
            x.close()
    except MiamorError as e:
        say(f"error: {e}")
        sys.exit(2)
    except (KeyboardInterrupt, EOFError):
        say("\ncancelled")
        sys.exit(130)
    except BrokenPipeError:
        sys.exit(0)
