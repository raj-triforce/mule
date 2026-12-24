"""Node-id aware DSL diff for Dify workflow YAML (loaded dicts)."""
from __future__ import annotations
import yaml


def load(text: str) -> dict:
    return yaml.safe_load(text)


def dump(d: dict) -> str:
    return yaml.safe_dump(d, sort_keys=False, allow_unicode=True, width=120)


def _nodes(d):
    return {n["id"]: n for n in (d.get("workflow", {}).get("graph", {}).get("nodes") or [])}


def _flat(o, pre=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from _flat(v, f"{pre}.{k}" if pre else str(k))
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from _flat(v, f"{pre}[{i}]")
    else:
        yield pre, o


# canvas-only keys of a node; exact names so data fields such as max_width are still compared
LAYOUT = {"position.x", "position.y", "positionAbsolute.x", "positionAbsolute.y", "width", "height", "selected", "data.selected"}


def _changes(a, b):
    fa, fb = dict(_flat(a)), dict(_flat(b))
    ch = []
    for k in sorted(set(fa) | set(fb)):
        if fa.get(k, "<absent>") != fb.get(k, "<absent>"):
            if k in LAYOUT:
                continue
            ch.append({"path": k, "old": _clip(fa.get(k, "<absent>")), "new": _clip(fb.get(k, "<absent>"))})
    return ch  # never truncated: people approve writes from this list


def _clip(v, n=160):
    s = str(v)
    return s if len(s) <= n else s[:n] + f"…(+{len(s)-n})"


def diff(old: dict, new: dict) -> dict:
    on, nn = _nodes(old), _nodes(new)
    res = {"nodes_added": [{"id": i, "title": nn[i].get("data", {}).get("title")} for i in nn if i not in on],
           "nodes_removed": [{"id": i, "title": on[i].get("data", {}).get("title")} for i in on if i not in nn],
           "nodes_changed": []}
    for i in on.keys() & nn.keys():
        c = _changes(on[i], nn[i])
        if c:
            res["nodes_changed"].append({"id": i, "title": nn[i].get("data", {}).get("title"), "changes": c})
    eo = {(e.get("source"), e.get("target"), e.get("sourceHandle")) for e in old.get("workflow", {}).get("graph", {}).get("edges", [])}
    en = {(e.get("source"), e.get("target"), e.get("sourceHandle")) for e in new.get("workflow", {}).get("graph", {}).get("edges", [])}
    res["edges_added"], res["edges_removed"] = sorted(map(str, en - eo)), sorted(map(str, eo - en))
    rest_o = {k: v for k, v in old.items() if k != "workflow"}
    rest_n = {k: v for k, v in new.items() if k != "workflow"}
    res["other_changes"] = _changes(rest_o, rest_n)
    wo = {k: v for k, v in old.get("workflow", {}).items() if k != "graph"}
    wn = {k: v for k, v in new.get("workflow", {}).items() if k != "graph"}
    res["workflow_settings_changes"] = _changes(wo, wn)
    res["identical"] = not any(res[k] for k in res if k != "identical")
    return res
