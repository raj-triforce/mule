# mule — agent instructions
Inspect/modify self-hosted Dify via the Console API. Output is JSON (`--pretty` to indent); every command prints `[profile: name url]` on stderr.
1. `mule profile current` — never switch profile unless told; use `--server <name>` for one-off calls.
2. First: `mule probe`, `mule config show` (version, features, plugin prefs).
3. Before editing a workflow: `workflow get <app>` (`--published` too), `runs list <app> --status failed [--triggered-from app-run]`, `runs trace <app> <run|latest>`.
4. Change: `workflow export` → edit YAML → `workflow check` → `workflow import <app> file` (dry-run diff) → show the diff to the user → only with approval re-run with `--yes` (auto-backup in ~/.miamor/backups) → `workflow run --draft --inputs @in.json --yes` → ask before `workflow publish --yes`.
5. Env vars: `workflow set-env <app> NAME=VAL` (draft only). Plugins: `plugins install|upgrade|uninstall` need `--yes`.
6. Never print/store secrets. On 401/403/429 report to the user; do not loop. Server `.env`/container logs are NOT available.
