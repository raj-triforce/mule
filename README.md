# Mule CLI for Dify

Inspect and change self-hosted Dify: apps, workflows, runs, plugins, knowledge bases and knowledge pipelines.

Share `dist/miamor-0.2.0-py3-none-any.whl`. The wheel contains the CLI and its agent guide. Each recipient configures their own Dify login.

## Install on a laptop

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), open a terminal in the folder containing the wheel, then run these commands on Windows, macOS, or Linux.

```sh
uv tool install --python 3.12 ./miamor-0.2.0-py3-none-any.whl
uv tool update-shell
```

The first installation needs internet access to fetch dependencies and, if needed, Python. Reopen your terminal and restart your AI coding app so both inherit the updated PATH. From any project folder, run:

```sh
mule --help
mule profile list
```

If you already have a `mule` command installed, check which one your shell finds with `where.exe mule` on Windows or `type -a mule` on macOS/Linux. To select this installation, put the directory printed by `uv tool dir --bin` first on PATH.

## Connect to Dify

Run `mule profile add` yourself in an interactive terminal. Choose a profile name, enter the Dify console URL and credentials, and accept the prompts to activate and test it. Mule uses the existing app's profile directory (`~/.miamor`) and OS credential store. On Linux, the desktop session needs a working keyring backend to save credentials. If the laptop already has a profile, use `mule profile current` to check it.

## Use from an AI assistant

In a shell-enabled coding assistant, ask “Run `mule agent-guide`, then `mule context` to learn what is on my Dify server.” The assistant needs access to the executable, profile and credentials under your OS account. Assistants running inside containers or on remote hosts need their own installation and profile.

## Rebuild or uninstall

From this source folder run `python -m pip wheel --no-deps --wheel-dir dist .` with Python 3.12 or newer. To remove the tool installed by uv, run `uv tool uninstall miamor`.
