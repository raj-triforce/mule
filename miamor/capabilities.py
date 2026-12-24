"""Route probing (unauthenticated GET: 401/405 = route exists, 404 = absent) + per-profile cache."""
from __future__ import annotations
import json, time
from . import store

# (key, path). Extend as routes are verified; version-only routes are the interesting ones.
PROBES = [
    ("system-features", "/console/api/system-features"),
    ("setup", "/console/api/setup"),
    ("init", "/console/api/init"),
    ("version", "/console/api/version?current_version=0"),
    ("apps", "/console/api/apps"),
    ("workspaces.permission (1.16 only)", "/console/api/workspaces/current/permission"),
    ("plugin.preferences.fetch (1.11 only)", "/console/api/workspaces/current/plugin/preferences/fetch"),
    ("features.vector-space (1.16 only)", "/console/api/features/vector-space"),
    ("snippets (1.16 only)", "/console/api/workspaces/current/customized-snippets"),
    ("draft node-outputs (1.16 only)", "/console/api/apps/00000000-0000-0000-0000-000000000000/workflows/draft/runs/00000000-0000-0000-0000-000000000000/node-outputs"),
    ("plugin.list", "/console/api/workspaces/current/plugin/list"),
    ("plugin.tasks", "/console/api/workspaces/current/plugin/tasks"),
    ("tool-providers", "/console/api/workspaces/current/tool-providers"),
    ("openapi.v1.mcp", "/openapi/v1/mcp"),
    ("personal-access-token?", "/console/api/account/personal-access-tokens"),
]


def verdict(code: int) -> str:
    return {401: "present", 405: "present", 200: "present(public)", 404: "absent",
            403: "BLOCKED(403)", 429: "RATE-LIMITED(429)"}.get(code, f"other({code})")


def probe(client) -> dict:
    out = {}
    for key, path in PROBES:
        r = client.raw("GET", path)
        out[key] = {"path": path, "status": r.status_code, "verdict": verdict(r.status_code)}
        if r.status_code in (403, 429):
            out["_stopped"] = f"{r.status_code} at {path}; probing halted, not bypassing"
            break
    return out


def save(name: str, data: dict) -> str:
    p = store.profile_dir(name) / "capabilities.json"
    p.write_text(json.dumps({"probed_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "routes": data}, indent=2), "utf-8")
    return str(p)
