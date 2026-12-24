# Verified findings (read-only checks)

Legend: **LIVE** = observed on a real server (profile `prod`, declared 1.11.1). **SOURCE** = read from Dify source at the tag, not run.
Only one server (1.11.1) has been available. **Nothing about 1.16.1 has been observed live yet** — add a profile for it and run `mule profile test`.

| # | Question | Result |
|---|---|---|
| 1 | Exact version | **LIVE**: every authenticated console response carries header `x-version: 1.11.1` (also `x-env: PRODUCTION`). `/console/api/version` returns the LATEST release (1.20.0, can_auto_update) — not the install. Client reads `x-version` and stores it as `detected_version`. Matches declared 1.11.1. |
| 2 | Login | **LIVE**: `POST /console/api/login` body `{email,password,remember_me,language}` → 200, cookies `access_token`, `csrf_token`, `refresh_token` (**no `__Host-` prefix**, not Secure-flagged on this server). **CSRF header `X-CSRF-Token` is required on GET too** (without it: 401 "CSRF token is missing or invalid") — the original doc said writes only. Bearer works only together with the CSRF header. `POST /refresh-token` works (200). **SOURCE**: 1.11.1 takes the password plain; **1.16.1 base64-decodes `password` (`@decrypt_password_field`)** → profile field `password_encoding` (plain\|base64). The cut-over version is unverified. |
| 3 | `/setup`, `/init` on 1.16.1 | **SOURCE**: both still exist in 1.16.1 but moved to a FastAPI-style `console_router` (`controllers/console/setup.py`, `init_validate.py`); only the old `console_ns.route` scan misses them. **LIVE** on 1.11.1: `/setup` → `{"step":"finished","setup_at":...}`. |
| 4 | `workflow-runs/{run}/node-executions` | **LIVE**: `{"data":[...]}`, **no pagination** (16 nodes ≈ 200 KB). Fields: id, index, predecessor_node_id, node_id, node_type, title, inputs, process_data, outputs, status, error, elapsed_time, execution_metadata (has total_tokens), extras, created_at, finished_at, created_by_*, `inputs_truncated`/`outputs_truncated`/`process_data_truncated` (all false in samples). Failing node shows `status:"failed"` + `error`. Run **list** defaults to `triggered_from=debugging`; published/API runs need `triggered_from=app-run` (list uses `last_id`+`limit≤100`, `has_more`). Advanced-chat apps use `/advanced-chat/workflow-runs`. |
| 5 | `POST /apps/imports` | **SOURCE** (1.11.1; 1.16.1 differs in imports/Redis pending data): body `{mode: "yaml-content"\|"yaml-url", yaml_content, app_id, name, ...}`; `app_id` overwrites that app's draft. Status `completed`/`completed-with-warnings`/`pending`(HTTP 202, newer/older-major DSL)/`failed`(400). Confirm: `POST /apps/imports/{id}/confirm`. Deps: `GET /apps/imports/{app_id}/check-dependencies`. **LIVE**: route exists (GET → 405). **Not executed live** (needs a throw-away app; no writes were sent). Flow is covered by mocked tests. |
| 6 | Plugin install | **SOURCE**: multipart `pkg` to `upload/pkg` → `unique_identifier`; `install/pkg` `{plugin_unique_identifiers:[…]}` → `{all_installed, task_id}`; poll `tasks/{id}` → `task.status`. Install scope check uses `plugin_installation_permission` (live: scope `all`, marketplace-only false) and `max_plugin_package_size` (live: 52 428 800). Not executed live. |
| 7 | `/openapi/v1/mcp` | **LIVE**: 404 → absent on 1.11.1. |
| 8 | Personal Access Tokens | **LIVE**: `/console/api/personal-access-tokens` 404 → absent on 1.11.1. |
| 9 | WAF / rate limit | **LIVE**: nginx/1.29.3 in front; no 403/429 seen in ~150 requests at 0.3–0.6 s gaps. Client halts probing and does not retry on 403/429. |

## Wrong or incomplete in the original document
- CSRF is needed on GET as well (1.11.1).
- Cookies have no `__Host-` prefix on this server.
- Password encoding differs between 1.11.1 (plain) and 1.16.1 (base64).
- "`/setup`/`/init` only 1.11" is a scanning artefact; they exist in 1.16.1.
- **`workflows/draft/environment-variables` exists in both versions** (GET in 1.11.1; 1.16.1 adds update payload models). `set-env` therefore uses `POST workflows/draft` (graph+features+hash+environment_variables) for both, which also gives a hash-based concurrency guard.
- `/version`, `/ping` appear only in 1.11.1's route scan; not important.
- `snippets`, `workflows/draft/features`, `published/runs/*`, `node-outputs`, `workflow-runs/{id}/export` are 1.16-only (SOURCE; `diff-versions 1.11.1 1.16.1`: 424 common, 12 only-1.11, 224 only-1.16). LIVE: `workspaces/current/permission`, `features/vector-space`, `snippets` absent on 1.11.1; `plugin/preferences/fetch` present.
- Console API cannot show server `.env`; the host module is NOT implemented (status command only).

## Not verified
Anything on 1.16.1 at runtime; real import/publish/plugin-install/run against a server (only dry-runs and mocks); WAF behaviour under heavy load (deliberately not tested).

---
# Addendum: LIVE results on profile `staging` (1.16.1)
- **Version**: header `x-version: 1.16.1` (matches declared). `/version` again reports latest 1.20.0.
- **Login**: password must be **base64** (accepted); cookies are `__Host-access_token`, `__Host-csrf_token`, `__Host-refresh_token`; refresh OK; CSRF header required. Client now detects `cookie_prefix` and stores it in the profile. Behind nginx/1.29.3, no 403/429.
- **`/setup`, `/init`**: both respond 200/public on 1.16.1 (confirms the SOURCE finding).
- **node-executions**: identical shape to 1.11.1 (`{"data":[...]}`, same field list, truncation flags, no pagination).
- **1.16-only routes present (LIVE)**: `features/vector-space`, `workflows/draft/runs/{run}/node-outputs`, `customized-snippets`, `workflows/draft/environment-variables` (GET), `conversation-variables`. `workflows/draft/features` → 405 on GET (POST-only). `workflow-runs/{id}/export` → 404 `archive_log_not_found` (only for archived runs). `workspaces/current/permission` → unauthenticated probe says present but authenticated GET returned 404 — route/method not understood yet. `plugin/preferences/fetch` absent (1.11-only, confirmed).
- **Absent on both**: `/openapi/v1/mcp`, personal-access-tokens.
- Probe fix: the snippets route is `/workspaces/current/customized-snippets` (was probing the wrong path).
- Still not executed on any server: import, publish, set-env, draft run, plugin install/upgrade/uninstall (dry-run + mocked tests only).

---
# Addendum 2: LIVE write tests on `staging` (1.16.1), throw-away app (created and deleted; app count back to 178)
- `POST /apps/imports` with `mode=yaml-content` + `app_id` onto a fresh app: **works**, status `completed-with-warnings` (DSL 0.5.0 older than server's), HTTP 200, no `pending`/confirm needed. `check-dependencies` returned no leaked deps.
- **Fresh workflow apps have no draft**: `GET workflows/draft` → 404 `draft_workflow_not_exist`, `GET export` → **500**. `import` now detects this and imports into an empty baseline (no backup possible).
- Second import over an existing draft: backup written first (`~/.miamor/backups/<profile>/<app>/<ts>.yml`), edit applied (verified by run output).
- `set-env` via `POST workflows/draft`: **works**, but **new env vars need a unique id** (`400 environment variable require a unique id`) — fixed (client generates uuid4). Secret type is returned masked, shown as `(secret)`.
- Draft run over SSE (`POST workflows/draft/run`): events `workflow_started`, `node_started/finished`, `workflow_finished` parsed; `runs trace latest` then shows per-node inputs/outputs.
- `publish` works (`{"result":"success"}`), draft-vs-published diff shows identical afterwards; never-published apps show diff vs empty.
- Not run live: `import` with a `pending` DSL (newer/older-major version), plugin install/upgrade/uninstall, anything on `prod` (1.11.1).

---
# Addendum 3: knowledge base and pipeline commands on `staging` (1.16.1), throw-away items (all deleted)
Request shapes come from 1.16.1 source. Run live:
- **Knowledge base** (economy): create, edit, delete; add file; status; chunks add/edit/enable/disable/delete; CSV chunk import; keyword search; metadata add/set/rename/delete; document rename/disable/enable/delete.
- **Pipeline** (built-in ECO template): create, export, check, import, publish, draft run with a local file, trace, published run (3 chunks indexed), search.
- `POST .../segment` answered **HTTP 500 although the chunk was saved** (seen twice). `kb chunk-add` checks before reporting failure.
- Economy knowledge bases default to `semantic_search`, which failed (`Model text-embedding-3-large is disabled`). `kb search` uses keyword search for them.
- Pipeline runs need the input form values; `pipeline run` fills the server defaults.
- **Secrets:** re-importing an export as-is blanked a secret env var (length 8 -> 0). `workflow import` kept it (8). Verified.
- **Publish backup** contains the previously published version. Verified.

**Not run live:** `doc-action` archive/pause/resume/retry, `child` add/edit/delete, high_quality indexing, external knowledge base search, non-file data sources, `pipeline node-run`, empty `pipeline create`, secret keeping on `pipeline import`, anything on `prod` or on 1.21.0.
