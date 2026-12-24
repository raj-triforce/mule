"""One-call server summary for an agent, plus the node type catalog."""
from __future__ import annotations
import argparse, json
from pathlib import Path
from . import knowledge as kbm, ops
from .store import MiamorError

# Static descriptions. "since" = first version whose editor source lists the type (checked: 1.11.1, 1.16.1, 1.21.0).
NODES = {
    "start": ("workflow, chatflow", "Entry point; declares the input fields."),
    "end": ("workflow", "Returns output variables."),
    "answer": ("chatflow", "Streams a reply to the user."),
    "llm": ("any", "Calls a language model with a prompt."),
    "knowledge-retrieval": ("workflow, chatflow", "Searches knowledge bases."),
    "question-classifier": ("workflow, chatflow", "Routes by classifying text with a model."),
    "parameter-extractor": ("workflow, chatflow", "Pulls structured fields out of text with a model."),
    "if-else": ("any", "Conditional branches."),
    "code": ("any", "Runs Python or JavaScript in the sandbox."),
    "template-transform": ("any", "Formats text with Jinja2."),
    "http-request": ("any", "Calls an HTTP API."),
    "tool": ("any", "Calls a plugin, custom API, MCP or workflow tool."),
    "agent": ("workflow, chatflow", "Model loop that chooses tools itself (agent strategy plugin)."),
    "variable-aggregator": ("any", "Merges variables from different branches."),
    "assigner": ("workflow, chatflow", "Writes conversation or loop variables."),
    "document-extractor": ("any", "Extracts text from files."),
    "list-operator": ("any", "Filters, sorts or slices a list."),
    "iteration": ("any", "Runs a sub-graph for each list item."),
    "loop": ("any", "Repeats a sub-graph until a condition."),
    "human-input": ("workflow, chatflow", "Pauses for a person. Since 1.16."),
    "datasource": ("knowledge pipeline", "Where documents come from (datasource plugin)."),
    "knowledge-index": ("knowledge pipeline", "The Knowledge Base node: chunk structure, indexing, retrieval."),
    "trigger-schedule": ("workflow", "Starts on a schedule."),
    "trigger-webhook": ("workflow", "Starts from a webhook call."),
    "trigger-plugin": ("workflow", "Starts from a plugin event."),
    "agent-v2": ("workflow, chatflow", "Newer agent node. 1.21."),
    "human-input-v2": ("workflow, chatflow", "Newer human input node. 1.21."),
    "knowledge-retrieval-v2": ("workflow, chatflow", "Newer retrieval node. 1.21."),
}
EXTEND = ["plugins: tool, model, datasource, trigger, agent-strategy, extension (scaffold with `dify plugin init`)",
          "custom API tools (OpenAPI schema)", "MCP servers added as tools", "workflows published as tools", "code nodes",
          "a brand-new node type needs a change to Dify itself"]


def node_list(x, a):
    x.emit([{"type": k, "used_in": v[0], "does": v[1]} for k, v in NODES.items()], extend=EXTEND)


def node_show(x, a):
    """Default config the server reports for a block type (needs any workflow app, or a pipeline knowledge base)."""
    if a.kb:
        from . import pipeline
        _, base = pipeline.resolve(x, a.kb)
    elif a.app:
        base = f"/apps/{ops.resolve_app(x, a.app)['id']}"
    else:
        raise MiamorError("give --app <app> or --kb <knowledge base>; the server serves node defaults per app/pipeline")
    cfg = x.get(f"{base}/workflows/default-workflow-block-configs/{a.type}")
    used_in, does = NODES.get(a.type, ("?", "not in the local catalog"))
    x.emit({"type": a.type, "used_in": used_in, "does": does, "server_default_config": cfg or None})


def commands(parser: argparse.ArgumentParser, prefix="mule"):
    """Every leaf command with its help, taken from argparse so it cannot go stale."""
    out = []
    for act in parser._actions:
        if isinstance(act, argparse._SubParsersAction):
            helps = {c.dest: c.help for c in act._choices_actions}
            for name, sub in act.choices.items():
                if any(isinstance(s, argparse._SubParsersAction) for s in sub._actions):
                    out += commands(sub, f"{prefix} {name}")
                    continue
                args = [(s.option_strings[0] if s.option_strings else f"<{s.dest}>")
                        for s in sub._actions if s.dest != "help"]
                out.append({"cmd": " ".join([prefix, name, *args]), "does": helps.get(name),
                            "writes": "--yes" in args})
    return out


def context(x, a):
    from .cli import build
    problems = []

    def part(name, fn):
        try:
            return fn()
        except MiamorError as e:
            problems.append(f"{name}: {e}")
            return None

    def plugins():
        r = x.get("/workspaces/current/plugin/list", page=1, page_size=100)
        return {"total": r.get("total"), "installed": [f"{p['plugin_id']}@{p.get('version')}" for p in r["plugins"]]}

    def models():
        out = {}
        for t in ("llm", "text-embedding", "rerank"):
            out[t] = [f"{p['provider']}: {m['model']}" for p in x.get(f"/workspaces/current/models/model-types/{t}")["data"]
                      for m in p.get("models", [])]
        return out

    data = {
        "how_to_use": "Reads are free. Commands marked writes=true only preview until --yes is added: show the preview "
                      "to the user and get approval first. `mule agent-guide` has the full rules.",
        "apps": part("apps", lambda: [{"id": i["id"], "name": i["name"], "mode": i["mode"]} for i in ops.all_apps(x)]),
        "knowledge_bases": part("knowledge", lambda: [kbm.slim_kb(d) for d in kbm.paged(x, "/datasets")]),
        "datasource_plugins": part("datasources", lambda: [p.get("plugin_id") for p in x.get("/rag/pipelines/datasource-plugins")]),
        "plugins": part("plugins", plugins),
        "tool_providers": part("tools", lambda: [p["name"] for p in x.get("/workspaces/current/tool-providers")]),
        "models": part("models", models),
        "node_types": {k: v[1] for k, v in NODES.items()},
        "extend": EXTEND,
        "commands": commands(build()),
        "could_not_read": problems,
    }
    if a.output:
        Path(a.output).write_text(json.dumps({"server": x.p["name"], "version": x.c.version, **data}, indent=2,
                                             ensure_ascii=False), "utf-8")
        return x.emit({"file": a.output, "apps": len(data["apps"] or []), "knowledge_bases": len(data["knowledge_bases"] or []),
                       "commands": len(data["commands"]), "could_not_read": problems})
    x.emit(data)
