# mule — agent instructions
Inspect/modify self-hosted Dify via the Console API. Output is JSON (`--pretty` to indent); every command prints `[profile: name url]` on stderr.

## Always
1. `mule profile current` — never switch profile unless told; use `--server <name>` for one-off calls.
2. Start with `mule context -o context.json`: version, apps, knowledge bases, plugins, models, tools, node types and every command (with `writes: true/false`). `mule <group> <cmd> -h` shows arguments.
3. Writes only preview until `--yes`. Show the preview to the user and add `--yes` only with their approval. Deletes cannot be undone.
4. Never print/store secrets. On 401/403/429 report to the user; do not loop. Server `.env`/container logs are NOT available.
5. An error on a write does not prove nothing changed: read the current state before retrying.

## Workflows
- Before editing: `workflow get <app>` (`--published` too), `runs list <app> --status failed [--triggered-from app-run]`, `runs trace <app> <run|latest>`.
- Change: `workflow export` → edit YAML → `workflow check` → `workflow import <app> file` (preview) → approval → `--yes` (auto-backup in ~/.miamor/backups) → `workflow run --draft --inputs @in.json --yes` → ask before `workflow publish --yes`.
- Env vars: `workflow set-env <app> NAME=VAL` (draft only; the value lands in shell history). Plugins: `plugins install|upgrade|uninstall`.
- Import through `mule`, not by hand: exports blank secret values and `mule` keeps the stored ones.

## Knowledge bases (`mule kb ...`)
`<kb>` is an id or the exact name.
- Read: `list`, `show`, `apps`, `docs`, `doc`, `status`, `chunks`, `children`, `meta`, `search <kb> "query"` (retrieval test; recorded in query history).
- Write: `create`, `edit`, `delete`, `add <kb> files...`, `doc-action`, `rename-doc`, `delete-docs`, `chunk-add|chunk-edit|chunk-action`, `child`, `import-chunks`, `meta-add|meta-rename|meta-delete|meta-set`.
- Check `kb apps <kb>` before changing or deleting a knowledge base that apps may depend on.
- Indexing runs in the background: poll `kb status` until `completed` or `error`.
- `high_quality` indexing calls the embedding model (cost). `economy` is keyword only.

## Knowledge pipelines (`mule pipeline ...`)
A pipeline belongs to a knowledge base; address it by the knowledge base.
- Read: `templates`, `template <id>`, `list`, `get`, `nodes`, `params <kb> <node>`, `datasources`, `export`, `check`, `runs`, `trace <kb> latest`.
- New: `create --template <id> --name X` (or `--file x.yml`, or empty).
- Change: `export` → edit → `check` → `import` (preview) → `--yes` → `run <kb> --file f` (draft test) → `trace` → ask before `publish`.
- The chunk structure cannot change after the first publish.
- `run --published` adds real documents. Files go with `--file`; other sources need `--datasource-info` JSON.

## Nodes and extending
`nodes list` explains each node type and how to extend Dify. `nodes show <type> --app <app>` (or `--kb <kb>`) gives the server's default config. Copy an existing node from an export for a full working example.
