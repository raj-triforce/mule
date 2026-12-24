import json, httpx, pytest
from conftest import Server, make_ctx, login_route, ns
from miamor import ops, knowledge, pipeline, context, store
from miamor.cli import build
from miamor.client import Client
from miamor.dsl import diff as dd
from miamor.store import MiamorError

K = "22222222-2222-2222-2222-222222222222"
KB = {"id": K, "name": "kb", "indexing_technique": "economy", "provider": "vendor", "document_count": 1,
      "pipeline_id": "p1", "runtime_mode": "rag_pipeline", "retrieval_model_dict": {"search_method": "semantic_search"}}


def server():
    s = Server(); login_route(s)
    s.routes[("GET", f"/console/api/datasets/{K}")] = (200, KB)
    return s


def writes(s):
    return [p for m, p, _ in s.log if m != "GET" and not p.endswith("/login")]


def test_kb_resolve_is_exact_only():
    s = server()
    s.routes[("GET", "/console/api/datasets")] = (200, {"data": [{"id": K, "name": "kb-old"}], "has_more": False})
    with pytest.raises(MiamorError, match="0 exact matches"):
        knowledge.resolve_kb(make_ctx(s), "kb")


def test_kb_delete_dry_run_writes_nothing():
    s = server()
    s.routes[("GET", f"/console/api/datasets/{K}/related-apps")] = (200, {"data": []})
    knowledge.kb_delete(make_ctx(s), ns(kb=K, yes=False))
    assert not writes(s)


def test_economy_search_uses_keyword_method():
    s = server()
    s.routes[("POST", f"/console/api/datasets/{K}/hit-testing")] = (200, {"records": []})
    knowledge.kb_search(make_ctx(s), ns(kb=K, query="q", method=None, top_k=None, score=None, full=False))
    body = json.loads(s.calls("POST", f"/console/api/datasets/{K}/hit-testing")[0].content)
    assert body["retrieval_model"]["search_method"] == "keyword_search"


def test_chunk_add_500_after_save_is_not_reported_as_failure(capsys):
    s = server()
    base = f"/console/api/datasets/{K}/documents/d/segment"
    s.routes[("POST", base)] = (500, {"message": "Internal Server Error"})
    s.routes[("GET", base + "s")] = (200, {"data": [{"id": "c1", "content": "hello"}]})
    knowledge.kb_chunk_add(make_ctx(s), ns(kb=K, doc="d", content="hello", answer=None, keywords=None, yes=True))
    out = json.loads(capsys.readouterr().out)["data"]
    assert out["applied"] and "do not retry" in out["warning"]


def test_pipeline_inputs_take_server_defaults_and_report_missing():
    s = server()
    for k, v in (("pre-processing", []), ("processing", [{"variable": "sep", "default_value": "\n", "required": True},
                                                         {"variable": "must", "required": True}])):
        s.routes[("GET", f"/console/api/rag/pipelines/p1/workflows/draft/{k}/parameters")] = (200, {"variables": v})
    x = make_ctx(s)
    with pytest.raises(MiamorError, match="must"):
        pipeline.input_values(x, "/rag/pipelines/p1", "draft", "n", {})
    assert pipeline.input_values(x, "/rag/pipelines/p1", "draft", "n", {"must": 1}) == {"sep": "\n", "must": 1}


def test_blank_secrets_are_replaced_by_keep_marker():
    new = {"workflow": {"environment_variables": [{"id": "1", "name": "S", "value_type": "secret", "value": ""},
                                                  {"id": "2", "name": "N", "value_type": "secret", "value": ""},
                                                  {"id": "3", "name": "T", "value_type": "secret", "value": "typed"}]}}
    draft = {"environment_variables": [{"id": "1", "value_type": "secret"}, {"id": "3", "value_type": "secret"}]}
    assert ops.keep_secrets(new, draft) == ["S"]
    assert [e["value"] for e in new["workflow"]["environment_variables"]] == ["[__HIDDEN__]", "", "typed"]


def test_diff_shows_every_change_and_data_width():
    node = lambda data: {"workflow": {"graph": {"nodes": [{"id": "n", "data": data}], "edges": []}}}
    d = dd.diff(node({f"k{i}": 0 for i in range(60)}), node({f"k{i}": 1 for i in range(60)}))
    assert len(d["nodes_changed"][0]["changes"]) == 60
    assert not dd.diff(node({"max_width": 100}), node({"max_width": 9}))["identical"]


@pytest.mark.parametrize("code", [403, 429])
def test_blocked_refresh_never_falls_back_to_password_login(code):
    s = Server(); login_route(s)
    s.routes[("GET", "/console/api/apps")] = (401, {})
    s.routes[("POST", "/console/api/refresh-token")] = (code, {})
    x = make_ctx(s)
    with pytest.raises(MiamorError, match="not retrying"):
        x.get("/apps")
    assert len(s.calls("POST", "/console/api/login")) == 1  # only the first, pre-401 login


def test_changing_profile_url_drops_tokens():
    store.save_profile("a", {"base_url": "https://one", "email": "e"})
    store.set_secret("a", "access_token", "tok")
    store.save_profile("a", {"base_url": "https://two", "email": "e"})
    assert store.get_secret("a", "access_token") is None


def test_command_listing_marks_writes():
    cmds = context.commands(build())
    by = {c["cmd"].split(" --")[0].split(" <")[0]: c for c in cmds}
    assert by["mule kb delete"]["writes"] and not by["mule kb list"]["writes"]
    assert "mule pipeline run" in by
