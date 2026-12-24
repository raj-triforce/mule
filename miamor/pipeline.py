"""Knowledge pipelines (RAG pipelines). A pipeline is addressed by its knowledge base: <kb> = id or exact name."""
from __future__ import annotations
import json, time
from pathlib import Path
import yaml
from . import knowledge as kbm, ops
from .client import sse_events
from .dsl import diff as dsldiff
from .ops import clip, say, ts
from .store import MiamorError

EMPTY = {"workflow": {"graph": {"nodes": [], "edges": []}}}


def resolve(x, ref):
    d = kbm.resolve_kb(x, ref)
    if not d.get("pipeline_id"):
        raise MiamorError(f"knowledge base '{d['name']}' has no pipeline (type {d.get('runtime_mode')})")
    return d, f"/rag/pipelines/{d['pipeline_id']}"


def published(x, base):
    """The published workflow, or None when never published."""
    r = x.c.api("GET", f"{ops.API}{base}/workflows/publish")
    if r.status_code == 404:
        return None
    if r.status_code >= 400:
        raise MiamorError(f"GET {base}/workflows/publish: HTTP {r.status_code} {clip(r.text, 200)}")
    return r.json() or None


def export_text(x, base, include_secret=False):
    return x.get(f"{base}/exports", include_secret="true" if include_secret else "false")["data"]


def backup(x, pipeline_id, text, tag=""):
    d = ops.store.HOME / "backups" / x.p["name"] / f"pipeline-{pipeline_id}"
    d.mkdir(parents=True, exist_ok=True)
    p = d / (time.strftime("%Y%m%dT%H%M%S") + tag + ".yml")
    p.write_text(text, "utf-8")
    say(f"backup written: {p}")
    return str(p)


def check_local(text):
    try:
        d = dsldiff.load(text)
    except yaml.YAMLError as e:
        return [f"YAML does not parse: {e}"], None
    if not isinstance(d, dict):
        return ["root is not a mapping"], None
    probs = []
    if d.get("kind") != "rag_pipeline":
        probs.append(f"kind is {d.get('kind')!r}, expected 'rag_pipeline'")
    g = (d.get("workflow") or {}).get("graph") or {}
    nodes = g.get("nodes") or []
    ids = [n.get("id") for n in nodes]
    if len(ids) != len(set(ids)):
        probs.append("duplicate node ids")
    for e in g.get("edges") or []:
        for end in ("source", "target"):
            if e.get(end) not in ids:
                probs.append(f"edge {e.get('id')} {end} {e.get(end)!r} is not a node")
    types = [(n.get("data") or {}).get("type") for n in nodes]
    if "datasource" not in types:
        probs.append("no datasource node")
    if "knowledge-index" not in types:
        probs.append("no knowledge-index (Knowledge Base) node")
    return probs, d


# ---------- read ----------
def templates(x, a):
    out = []
    for t in ("built-in", "customized"):
        r = x.get("/rag/pipeline/templates", type=t, language="en-US")
        out += [{"id": i["id"], "type": t, "name": i["name"], "chunking": i.get("chunk_structure"),
                 "description": i.get("description")} for i in r.get("pipeline_templates", [])]
    x.emit(out)


def template_show(x, a):
    x.emit(x.get(f"/rag/pipeline/templates/{a.id}", type=a.type))


def list_(x, a):
    rows = [d for d in kbm.paged(x, "/datasets") if d.get("pipeline_id")]
    x.emit([{**kbm.slim_kb(d), "published": d.get("is_published")} for d in rows], count=len(rows))


def get(x, a):
    d, base = resolve(x, a.kb)
    w = published(x, base) if a.published else x.get(f"{base}/workflows/draft")
    if w is None:
        raise MiamorError("no published version yet" if a.published else "no draft yet")
    x.emit(w if a.full else {"knowledge_base": d["name"], "pipeline_id": d["pipeline_id"], "hash": w.get("hash"),
                             "updated_at": ts(w.get("updated_at")), "graph": w["graph"],
                             "input_variables": w.get("rag_pipeline_variables"),
                             "environment_variables": ops.envvars_of(w)})


def nodes(x, a):
    d, base = resolve(x, a.kb)
    w = x.get(f"{base}/workflows/draft")
    x.emit(ops.graph_summary(w["graph"]), knowledge_base=d["name"])


def params(x, a):
    _, base = resolve(x, a.kb)
    which = "published" if a.published else "draft"
    x.emit({k: x.get(f"{base}/workflows/{which}/{k}/parameters", node_id=a.node).get("variables")
            for k in ("pre-processing", "processing")}, node=a.node)


def datasources(x, a):
    x.emit(x.get("/rag/pipelines/datasource-plugins"))


def export(x, a):
    _, base = resolve(x, a.kb)
    text = export_text(x, base, a.include_secret)
    Path(a.output).write_text(text, "utf-8")
    x.emit({"file": a.output, "bytes": len(text), "include_secret": a.include_secret})


def check(x, a):
    probs, _ = check_local(Path(a.file).read_text("utf-8"))
    x.emit({"file": a.file, "ok": not probs, "problems": probs})


def runs(x, a):
    d, base = resolve(x, a.kb)
    r = x.get(f"{base}/workflow-runs", limit=min(a.limit, 100))
    x.emit([{"id": i["id"], "status": i.get("status"), "created_at": ts(i.get("created_at")),
             "elapsed": i.get("elapsed_time"), "steps": i.get("total_steps"), "error": i.get("error")} for i in r["data"]],
           knowledge_base=d["name"])


def trace(x, a):
    d, base = resolve(x, a.kb)
    run = a.run
    if run == "latest":
        rr = x.get(f"{base}/workflow-runs", limit=1)["data"]
        if not rr:
            raise MiamorError("no runs found")
        run = rr[0]["id"]
    ex = x.get(f"{base}/workflow-runs/{run}/node-executions")["data"]
    x.emit([{"node_id": n["node_id"], "type": n["node_type"], "title": n["title"], "status": n["status"],
             "error": n.get("error"), "elapsed": n.get("elapsed_time"),
             "inputs": n.get("inputs") if a.full else clip(n.get("inputs"), a.max_chars),
             "outputs": n.get("outputs") if a.full else clip(n.get("outputs"), a.max_chars)} for n in ex],
           knowledge_base=d["name"], run=run)


def input_values(x, base, which, node_id, given):
    """The UI pre-fills the pipeline's input form; do the same, and name required fields that have no default."""
    values, fields = {}, []
    for k in ("pre-processing", "processing"):
        fields += x.get(f"{base}/workflows/{which}/{k}/parameters", node_id=node_id).get("variables") or []
    for f in fields:
        if f.get("default_value") not in (None, ""):
            values[f["variable"]] = f["default_value"]
    values.update(given)
    missing = [f["variable"] for f in fields if f.get("required") and f["variable"] not in values]
    if missing:
        raise MiamorError("pass these required inputs with --inputs: " + ", ".join(missing) + " (see `pipeline params`)")
    return values


# ---------- write ----------
def create(x, a):
    if a.file and a.template:
        raise MiamorError("give --file or --template, not both")
    text = None
    if a.file:
        text = Path(a.file).read_text("utf-8")
    elif a.template:
        text = x.get(f"/rag/pipeline/templates/{a.template}", type=a.template_type)["export_data"]
    if text:
        probs, doc = check_local(text)
        if probs:
            raise MiamorError("local check failed: " + "; ".join(probs))
        if a.name:
            doc.setdefault("rag_pipeline", {})["name"] = a.name
            text = dsldiff.dump(doc)
    source = a.file or (f"template {a.template}" if a.template else "empty")
    if not x.guard(a, {"action": "create a knowledge base with a pipeline", "from": source, "name": a.name or "(from source)"}):
        return x.emit({"created": False})
    if text:
        r = x.call("POST", "/rag/pipeline/dataset", {"yaml_content": text})
        return x.emit({"created": r.get("status") != "failed", "knowledge_base_id": r.get("dataset_id"),
                       "name": x.get(f"/datasets/{r['dataset_id']}")["name"] if r.get("dataset_id") else None,
                       "pipeline_id": r.get("pipeline_id"), "status": r.get("status"), "error": r.get("error")})
    r = x.call("POST", "/rag/pipeline/empty-dataset")
    if a.name:
        x.call("PATCH", f"/datasets/{r['id']}", {"name": a.name})
    x.emit({"created": True, "knowledge_base_id": r["id"], "pipeline_id": r.get("pipeline_id")})


def import_(x, a):
    d, base = resolve(x, a.kb)
    probs, new = check_local(Path(a.file).read_text("utf-8"))
    if probs:
        raise MiamorError("local check failed: " + "; ".join(probs))
    r = x.c.api("GET", f"{ops.API}{base}/workflows/draft")
    draft = r.json() if r.status_code == 200 else None
    if draft is None and r.status_code != 404:
        raise MiamorError(f"cannot read the current draft: HTTP {r.status_code}")
    old_text = export_text(x, base) if draft else None
    kept = ops.keep_secrets(new, draft)
    df = dsldiff.diff(dsldiff.load(old_text) if old_text else EMPTY, new)
    if df["identical"]:
        say("No differences; nothing to import.")
        return x.emit({"changed": False})
    if not x.guard(a, {"action": "import (overwrites the pipeline DRAFT)", "knowledge_base": d["name"], "file": a.file,
                       "secrets_kept_from_server": kept, "diff": df}):
        return x.emit({"applied": False, "diff": df})
    bk = backup(x, d["pipeline_id"], old_text) if old_text else None
    res = x.call("POST", "/rag/pipelines/imports",
                 {"mode": "yaml-content", "yaml_content": dsldiff.dump(new), "pipeline_id": d["pipeline_id"]})
    if res.get("status") == "pending":
        res = x.call("POST", f"/rag/pipelines/imports/{res['id']}/confirm")
    if res.get("status") == "failed":
        raise MiamorError(f"import failed: {clip(res, 400)}; backup at {bk}")
    x.emit({"applied": True, "status": res.get("status"), "backup": bk, "next": "draft only; run `pipeline publish`"})


def publish(x, a):
    d, base = resolve(x, a.kb)
    draft = x.get(f"{base}/workflows/draft")
    live = published(x, base)
    wrap = lambda w: {"workflow": {"graph": w["graph"]}} if w else EMPTY
    df = dsldiff.diff(wrap(live), wrap(draft))
    if not x.guard(a, {"action": "publish pipeline draft (the chunk structure cannot be changed after first publish)",
                       "knowledge_base": d["name"], "diff_vs_published": df}):
        return x.emit({"published": False, "diff": df})
    bk = None
    if live:  # the published graph itself, so a bad publish can be re-imported
        bk = backup(x, d["pipeline_id"], json.dumps(live, ensure_ascii=False), "-prepublish-published")
    r = x.call("POST", f"{base}/workflows/publish")
    x.emit({"published": True, "result": r, "previous_published_backup": bk})


def run(x, a):
    d, base = resolve(x, a.kb)
    which = "published" if a.published else "draft"
    files = kbm.checked_files(a.files or [])
    info = kbm.load_json(a.datasource_info)
    if bool(files) == bool(info):
        raise MiamorError("give --file (local files) or --datasource-info JSON (other sources), one of the two")
    w = published(x, base) if a.published else x.get(f"{base}/workflows/draft")
    if w is None:
        raise MiamorError("no published version yet; run `pipeline publish` first")
    sources = [n for n in w["graph"]["nodes"] if n["data"].get("type") == "datasource"]
    if a.node:
        sources = [n for n in sources if n["id"] == a.node]
    if files:
        sources = [n for n in sources if n["data"].get("provider_type") == "local_file"] or sources
    if len(sources) != 1:
        raise MiamorError("pick the data source node with --node: " +
                          ", ".join(f"{n['id']} ({n['data'].get('title')})" for n in sources))
    node = sources[0]
    dstype = node["data"].get("provider_type")
    effect = ("adds documents to the knowledge base (may cost embedding tokens)" if a.published
              else "test run of the draft; executes the nodes and may call models or tools")
    inputs = input_values(x, base, which, node["id"], kbm.load_json(a.inputs) or {})
    if not x.guard(a, {"action": f"run {which} pipeline: {effect}", "knowledge_base": d["name"],
                       "datasource": node["data"].get("title"), "files": [str(f) for f in files], "info": info,
                       "inputs": inputs}):
        return x.emit({"ran": False})
    if files:
        info = []
        for f in files:
            up = kbm.upload_file(x, f)
            info.append({"related_id": up["id"], "id": up["id"], "name": up["name"], "extension": up.get("extension"),
                         "size": up.get("size"), "mime_type": up.get("mime_type"), "transfer_method": "local_file"})
    info = info if isinstance(info, list) else [info]
    body = {"inputs": inputs, "start_node_id": node["id"], "datasource_type": dstype,
            "datasource_info_list": info}
    if a.published:
        r = x.call("POST", f"{base}/workflows/published/run", {**body, "response_mode": "blocking", "is_preview": False})
        return x.emit({"ran": True, "batch": r.get("batch"), "documents": r.get("documents"),
                       "next": "indexing runs in the background; check with `mule kb status`"})
    final = None
    for ev in sse_events(x.c, f"{ops.API}{base}/workflows/draft/run", body):
        e, data = ev.get("event"), ev.get("data") or {}
        if e in ("node_finished", "workflow_finished", "error"):
            line = {"event": e, "node": data.get("title"), "status": data.get("status"),
                    "error": data.get("error") or ev.get("message")}
            print(json.dumps({k: v for k, v in line.items() if v is not None}, ensure_ascii=False), flush=True)
        if e == "workflow_finished":
            final = data
    x.emit({"ran": True, "status": (final or {}).get("status"), "error": (final or {}).get("error"),
            "next": "`mule pipeline trace <kb> latest` shows each node's inputs and outputs"})


def node_run(x, a):
    d, base = resolve(x, a.kb)
    inputs = kbm.load_json(a.inputs) or {}
    if not x.guard(a, {"action": "run ONE draft node", "knowledge_base": d["name"], "node": a.node, "inputs": clip(inputs, 800)}):
        return x.emit({"ran": False})
    x.emit(x.call("POST", f"{base}/workflows/draft/nodes/{a.node}/run", {"inputs": inputs}))
