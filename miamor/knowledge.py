"""Knowledge bases: documents, chunks, retrieval testing and metadata, through the Console API.

Request shapes were read from Dify 1.16.1 source. Reads are free; writes go through Ctx.guard (--yes).
"""
from __future__ import annotations
import json, re, time
from pathlib import Path
from .ops import clip, say, ts
from .store import MiamorError

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def paged(x, path, **params):
    out, page = [], 1
    while True:
        r = x.get(path, page=page, limit=100, **params)
        out += r["data"]
        if not r.get("has_more"):
            return out
        page += 1


def resolve_kb(x, ref: str) -> dict:
    """Id or exact name. Never a fuzzy match: these commands can delete data."""
    if UUID_RE.fullmatch(ref):
        return x.get(f"/datasets/{ref}")
    found = paged(x, "/datasets", keyword=ref)
    hits = [d for d in found if d["name"] == ref]
    if len(hits) != 1:
        near = "; ".join(f"{d['name']} ({d['id']})" for d in (hits or found)[:8])
        raise MiamorError(f"knowledge base '{ref}': {len(hits)} exact matches" + (f". Candidates: {near}" if near else ""))
    return x.get(f"/datasets/{hits[0]['id']}")


def slim_kb(d):
    return {"id": d["id"], "name": d["name"], "type": d.get("runtime_mode"), "provider": d.get("provider"),
            "indexing": d.get("indexing_technique"), "chunking": d.get("doc_form"), "documents": d.get("document_count"),
            "apps": d.get("app_count"), "pipeline_id": d.get("pipeline_id"), "updated_at": ts(d.get("updated_at"))}


def slim_doc(d):
    return {"id": d["id"], "name": d["name"], "status": d.get("display_status") or d.get("indexing_status"),
            "enabled": d.get("enabled"), "archived": d.get("archived"), "words": d.get("word_count"),
            "hits": d.get("hit_count"), "error": d.get("error"), "created_at": ts(d.get("created_at"))}


def slim_chunk(s, full=False):
    row = {"id": s["id"], "position": s.get("position"), "enabled": s.get("enabled"), "status": s.get("status"),
           "words": s.get("word_count"), "content": s["content"] if full else clip(s["content"], 300)}
    if s.get("answer"):
        row["answer"] = s["answer"] if full else clip(s["answer"], 300)
    if s.get("keywords"):
        row["keywords"] = s["keywords"]
    return row


def load_json(s):
    if not s:
        return None
    return json.loads(Path(s[1:]).read_text("utf-8") if s.startswith("@") else s)


def brief(d):
    return {"id": d["id"], "name": d["name"], "documents": d.get("document_count")}


# ---------- read ----------
def kb_list(x, a):
    rows = paged(x, "/datasets", **({"keyword": a.name} if a.name else {}))
    x.emit([slim_kb(d) for d in rows], count=len(rows))


def kb_show(x, a):
    d = resolve_kb(x, a.kb)
    x.emit(d if a.full else {**slim_kb(d), "description": d.get("description"), "permission": d.get("permission"),
                             "embedding_model": d.get("embedding_model"), "retrieval": d.get("retrieval_model_dict"),
                             "metadata_fields": d.get("doc_metadata")})


def kb_apps(x, a):
    d = resolve_kb(x, a.kb)
    r = x.get(f"/datasets/{d['id']}/related-apps")
    x.emit([{"id": i["id"], "name": i["name"], "mode": i.get("mode")} for i in r["data"]], knowledge_base=d["name"])


def kb_docs(x, a):
    d = resolve_kb(x, a.kb)
    rows = paged(x, f"/datasets/{d['id']}/documents", **({"keyword": a.keyword} if a.keyword else {}),
                 **({"status": a.status} if a.status else {}))
    x.emit([slim_doc(i) for i in rows], knowledge_base=d["name"], count=len(rows))


def kb_doc(x, a):
    d = resolve_kb(x, a.kb)
    x.emit(x.get(f"/datasets/{d['id']}/documents/{a.doc}", metadata="all"))


def kb_status(x, a):
    d = resolve_kb(x, a.kb)
    x.emit(x.get(f"/datasets/{d['id']}/indexing-status")["data"], knowledge_base=d["name"])


def kb_chunks(x, a):
    d = resolve_kb(x, a.kb)
    r = x.get(f"/datasets/{d['id']}/documents/{a.doc}/segments", page=a.page, limit=a.limit, keyword=a.keyword)
    x.emit([slim_chunk(s, a.full) for s in r["data"]], knowledge_base=d["name"], total=r.get("total"),
           page=a.page, total_pages=r.get("total_pages"))


def kb_children(x, a):
    d = resolve_kb(x, a.kb)
    r = x.get(f"/datasets/{d['id']}/documents/{a.doc}/segments/{a.chunk}/child_chunks", page=1, limit=100)
    x.emit([{"id": c["id"], "position": c.get("position"), "content": c["content"]} for c in r["data"]], total=r.get("total"))


def kb_search(x, a):
    """Retrieval test. It creates no content; the server records the query in the knowledge base's history."""
    d = resolve_kb(x, a.kb)
    body = {"query": a.query}
    if d.get("provider") == "external":
        path = f"/datasets/{d['id']}/external-hit-testing"
        if a.top_k or a.score is not None:
            body["external_retrieval_model"] = {"top_k": a.top_k or 4, "score_threshold": a.score or 0.0,
                                                "score_threshold_enabled": a.score is not None}
    else:
        path = f"/datasets/{d['id']}/hit-testing"
        economy = d.get("indexing_technique") == "economy"  # no embeddings: the stored semantic default cannot run
        if economy or a.method or a.top_k or a.score is not None:
            base = dict(d.get("retrieval_model_dict") or {})
            base.setdefault("reranking_enable", False)
            base["search_method"] = a.method or ("keyword_search" if economy else base.get("search_method") or "semantic_search")
            base["top_k"] = a.top_k or base.get("top_k") or 4
            base["score_threshold_enabled"] = a.score is not None
            base["score_threshold"] = a.score
            body["retrieval_model"] = base
    r = x.call("POST", path, body)
    out = []
    for rec in r.get("records", []):
        seg = rec.get("segment") or rec
        out.append({"score": rec.get("score"), "document": (seg.get("document") or {}).get("name") or rec.get("title"),
                    "chunk_id": seg.get("id"), "content": clip(seg.get("content") or "", 2000 if a.full else 300)})
    x.emit(out, knowledge_base=d["name"], query=a.query, retrieval=body.get("retrieval_model") or "knowledge base default")


# ---------- write: knowledge base ----------
def kb_create(x, a):
    body = {"name": a.name, "description": a.description or "", "permission": "only_me"}
    if a.indexing:
        body["indexing_technique"] = a.indexing
    if not x.guard(a, {"action": "create empty knowledge base", **body}):
        return x.emit({"created": False})
    r = x.call("POST", "/datasets", body)
    x.emit({"created": True, "id": r["id"], "name": r["name"]})


def kb_edit(x, a):
    d = resolve_kb(x, a.kb)
    body = load_json(a.set_json) or {}
    if a.name:
        body["name"] = a.name
    if a.description is not None:
        body["description"] = a.description
    if not body:
        raise MiamorError("nothing to change: give --name, --description or --set-json")
    before = {k: d.get("retrieval_model_dict" if k == "retrieval_model" else k) for k in body}
    if not x.guard(a, {"action": "edit knowledge base", "knowledge_base": brief(d), "before": before, "after": body}):
        return x.emit({"applied": False})
    x.call("PATCH", f"/datasets/{d['id']}", body)
    x.emit({"applied": True, "before": before, "after": body})


def kb_delete(x, a):
    d = resolve_kb(x, a.kb)
    apps = x.get(f"/datasets/{d['id']}/related-apps")["data"]
    if not x.guard(a, {"action": "DELETE knowledge base, all its documents and chunks. Cannot be undone.",
                       "knowledge_base": brief(d), "used_by_apps": [i["name"] for i in apps]}):
        return x.emit({"deleted": False})
    x.call("DELETE", f"/datasets/{d['id']}")
    x.emit({"deleted": True, "id": d["id"], "name": d["name"]})


# ---------- write: documents ----------
def upload_file(x, path: Path) -> dict:
    with open(path, "rb") as f:
        return x.call("POST", "/files/upload", files={"file": (path.name, f, "application/octet-stream")},
                      params={"source": "datasets"}, data={"source": "datasets"})


def checked_files(paths):
    files = [Path(p) for p in paths]
    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        raise MiamorError("not a file: " + ", ".join(missing))
    return files


def kb_add(x, a):
    d = resolve_kb(x, a.kb)
    if d.get("runtime_mode") == "rag_pipeline":
        raise MiamorError("this knowledge base uses a pipeline; add files with `mule pipeline run`")
    if d.get("provider") == "external":
        raise MiamorError("external knowledge base: documents are managed in the external system")
    files = checked_files(a.files)
    indexing = a.indexing or d.get("indexing_technique")
    if not indexing:
        raise MiamorError("first document in this knowledge base: pass --indexing high_quality|economy")
    form = a.doc_form or d.get("doc_form") or "text_model"
    rule = load_json(a.process_rule) or (
        {"mode": "hierarchical", "rules": {"pre_processing_rules": [{"id": "remove_extra_spaces", "enabled": True}],
                                           "segmentation": {"separator": "\n\n", "max_tokens": 1024},
                                           "parent_mode": "paragraph",
                                           "subchunk_segmentation": {"separator": "\n", "max_tokens": 512}}}
        if form == "hierarchical_model" else {"mode": "automatic"})
    if not x.guard(a, {"action": "add documents", "knowledge_base": brief(d), "files": [str(p) for p in files],
                       "indexing": indexing, "chunking": form, "process_rule": rule,
                       "note": "high_quality indexing calls the embedding model (may cost money)"}):
        return x.emit({"added": False})
    ids = [upload_file(x, p)["id"] for p in files]
    r = x.call("POST", f"/datasets/{d['id']}/documents", {
        "indexing_technique": indexing, "doc_form": form, "doc_language": a.language, "process_rule": rule,
        "data_source": {"info_list": {"data_source_type": "upload_file", "file_info_list": {"file_ids": ids}}}})
    x.emit({"added": True, "batch": r.get("batch"), "documents": [slim_doc(i) for i in r.get("documents", [])],
            "next": "indexing runs in the background; check with `mule kb status`"})


def kb_doc_action(x, a):
    d = resolve_kb(x, a.kb)
    base = f"/datasets/{d['id']}"
    if not x.guard(a, {"action": f"{a.action} documents", "knowledge_base": brief(d), "documents": a.docs}):
        return x.emit({"applied": False})
    if a.action == "retry":
        x.call("POST", f"{base}/retry", {"document_ids": a.docs})
    elif a.action in ("pause", "resume"):
        for i in a.docs:
            x.call("PATCH", f"{base}/documents/{i}/processing/{a.action}")
    else:
        x.call("PATCH", f"{base}/documents/status/{a.action}/batch", params={"document_id": a.docs})
    x.emit({"applied": True, "action": a.action, "documents": a.docs})


def kb_rename_doc(x, a):
    d = resolve_kb(x, a.kb)
    old = x.get(f"/datasets/{d['id']}/documents/{a.doc}", metadata="without")
    if not x.guard(a, {"action": "rename document", "from": old.get("name"), "to": a.name}):
        return x.emit({"applied": False})
    x.call("POST", f"/datasets/{d['id']}/documents/{a.doc}/rename", {"name": a.name})
    x.emit({"applied": True, "from": old.get("name"), "to": a.name})


def kb_delete_docs(x, a):
    d = resolve_kb(x, a.kb)
    if not x.guard(a, {"action": "DELETE documents and their chunks. Cannot be undone.",
                       "knowledge_base": brief(d), "documents": a.docs}):
        return x.emit({"deleted": False})
    x.call("DELETE", f"/datasets/{d['id']}/documents", params={"document_id": a.docs})
    x.emit({"deleted": True, "documents": a.docs})


# ---------- write: chunks ----------
def seg_base(d, doc):
    return f"/datasets/{d['id']}/documents/{doc}"


def chunk_body(a):
    body = {"content": a.content}
    if a.answer:
        body["answer"] = a.answer
    if a.keywords:
        body["keywords"] = a.keywords.split(",")
    return body


def kb_chunk_add(x, a):
    d = resolve_kb(x, a.kb)
    body = chunk_body(a)
    if not x.guard(a, {"action": "add chunk", "knowledge_base": brief(d), "document": a.doc, "chunk": body}):
        return x.emit({"applied": False})
    path = f"{seg_base(d, a.doc)}/segment"
    r = x.c.api("POST", f"/console/api{path}", json=body)
    if r.status_code < 400:
        return x.emit({"applied": True, "chunk": slim_chunk(r.json()["data"])})
    if r.status_code >= 500:  # seen on 1.16.1: the chunk is saved and the server still answers 500
        found = x.get(f"{path}s", page=1, limit=100, keyword=body["content"][:100])["data"]
        hit = [s for s in found if s["content"] == body["content"]]
        if hit:
            return x.emit({"applied": True, "chunk": slim_chunk(hit[-1]),
                           "warning": f"server answered HTTP {r.status_code} but the chunk exists; do not retry"})
    raise MiamorError(f"POST {path}: HTTP {r.status_code} {clip(r.text, 400)}")


def kb_chunk_edit(x, a):
    d = resolve_kb(x, a.kb)
    body = chunk_body(a)
    if not x.guard(a, {"action": "replace chunk content", "knowledge_base": brief(d), "chunk_id": a.chunk, "new": body}):
        return x.emit({"applied": False})
    r = x.call("PATCH", f"{seg_base(d, a.doc)}/segments/{a.chunk}", body)
    x.emit({"applied": True, "chunk": slim_chunk(r["data"])})


def kb_chunk_action(x, a):
    d = resolve_kb(x, a.kb)
    note = "DELETE chunks. Cannot be undone." if a.action == "delete" else f"{a.action} chunks"
    if not x.guard(a, {"action": note, "knowledge_base": brief(d), "document": a.doc, "chunks": a.chunks}):
        return x.emit({"applied": False})
    if a.action == "delete":
        x.call("DELETE", f"{seg_base(d, a.doc)}/segments", params={"segment_id": a.chunks})
    else:
        x.call("PATCH", f"{seg_base(d, a.doc)}/segment/{a.action}", params={"segment_id": a.chunks})
    x.emit({"applied": True, "action": a.action, "chunks": a.chunks})


def kb_child(x, a):
    d = resolve_kb(x, a.kb)
    base = f"{seg_base(d, a.doc)}/segments/{a.chunk}/child_chunks"
    if a.action != "add" and not a.child:
        raise MiamorError("--child <id> is required")
    if a.action != "delete" and not a.content:
        raise MiamorError("--content is required")
    if not x.guard(a, {"action": f"{a.action} child chunk", "knowledge_base": brief(d), "parent": a.chunk,
                       "child": a.child, "content": a.content}):
        return x.emit({"applied": False})
    if a.action == "add":
        r = x.call("POST", base, {"content": a.content})
    else:
        r = x.call("PATCH" if a.action == "edit" else "DELETE", f"{base}/{a.child}",
                   {"content": a.content} if a.action == "edit" else None)
    x.emit({"applied": True, "result": r})


def kb_import_chunks(x, a):
    d = resolve_kb(x, a.kb)
    [path] = checked_files([a.file])
    if path.suffix.lower() != ".csv":
        raise MiamorError("give a .csv file (column 'content', or 'question','answer' for Q&A knowledge bases)")
    if not x.guard(a, {"action": "bulk add chunks from CSV", "knowledge_base": brief(d), "document": a.doc, "file": str(path)}):
        return x.emit({"applied": False})
    r = x.call("POST", f"{seg_base(d, a.doc)}/segments/batch_import", {"upload_file_id": upload_file(x, path)["id"]})
    job = r.get("job_id")
    for _ in range(30):
        if r.get("job_status") not in ("waiting", "processing"):
            break
        time.sleep(2)
        r = x.get(f"/datasets/batch_import_status/{job}")
    x.emit({"applied": r.get("job_status") != "error", "job_id": job, "job_status": r.get("job_status")})


# ---------- metadata ----------
def fields(x, d):
    return x.get(f"/datasets/{d['id']}/metadata")


def field_named(x, d, name):
    hit = [f for f in fields(x, d).get("doc_metadata", []) if f["name"] == name and f.get("id") != "built-in"]
    if len(hit) != 1:
        raise MiamorError(f"no metadata field '{name}' (see `mule kb meta`)")
    return hit[0]


def kb_meta(x, a):
    d = resolve_kb(x, a.kb)
    x.emit(fields(x, d), knowledge_base=d["name"])


def kb_meta_add(x, a):
    d = resolve_kb(x, a.kb)
    if not x.guard(a, {"action": "add metadata field", "knowledge_base": brief(d), "name": a.name, "type": a.type}):
        return x.emit({"applied": False})
    x.emit({"applied": True, "field": x.call("POST", f"/datasets/{d['id']}/metadata", {"name": a.name, "type": a.type})})


def kb_meta_edit(x, a):
    d = resolve_kb(x, a.kb)
    f = field_named(x, d, a.field)
    what = f"rename field to {a.rename}" if a.rename else "DELETE field and its values on every document"
    if not x.guard(a, {"action": what, "knowledge_base": brief(d), "field": f["name"]}):
        return x.emit({"applied": False})
    path = f"/datasets/{d['id']}/metadata/{f['id']}"
    if a.rename:
        x.call("PATCH", path, {"name": a.rename})
    else:
        x.call("DELETE", path)
    x.emit({"applied": True})


def kb_meta_set(x, a):
    d = resolve_kb(x, a.kb)
    values = []
    for kv in a.assignments:
        if "=" not in kv:
            raise MiamorError(f"bad assignment {kv!r}; use NAME=VALUE")
        name, val = kv.split("=", 1)
        f = field_named(x, d, name)
        if f["type"] in ("number", "time"):
            val = float(val) if "." in val else int(val)
        values.append({"id": f["id"], "name": name, "value": val})
    if not x.guard(a, {"action": "set document metadata", "knowledge_base": brief(d), "document": a.doc, "values": values}):
        return x.emit({"applied": False})
    x.call("POST", f"/datasets/{d['id']}/documents/metadata",
           {"operation_data": [{"document_id": a.doc, "metadata_list": values, "partial_update": True}]})
    x.emit({"applied": True, "values": values})
