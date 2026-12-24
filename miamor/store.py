"""Profiles (non-secret, TOML), persistent active profile, and secrets (OS keychain only)."""
from __future__ import annotations
import os, re, tomllib
from pathlib import Path
import tomli_w

HOME = Path(os.environ.get("MIAMOR_HOME", Path.home() / ".miamor"))
PROFILES = HOME / "profiles.toml"
STATE = HOME / "state.toml"
SERVICE = "miamor"
SECRET_KEYS = ("password", "access_token", "refresh_token", "csrf_token", "pat")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")


class MiamorError(Exception):
    pass


def _read(p: Path) -> dict:
    return tomllib.loads(p.read_text("utf-8")) if p.exists() else {}


def _write(p: Path, data: dict) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    p.write_text(tomli_w.dumps(data), "utf-8")


# ---- profiles -------------------------------------------------------
def load_profiles() -> dict[str, dict]:
    return _read(PROFILES).get("profiles", {})


def get_profile(name: str) -> dict:
    p = load_profiles()
    if name not in p:
        raise MiamorError(f"No profile '{name}'. Known: {', '.join(p) or '(none)'}. Add one with: mule profile add")
    return {"name": name, **p[name]}


def save_profile(name: str, fields: dict) -> None:
    if not NAME_RE.match(name):
        raise MiamorError("Profile name: letters, digits, _ . - only (max 32).")
    data = _read(PROFILES)
    old_url = data.get("profiles", {}).get(name, {}).get("base_url")
    if old_url and fields.get("base_url") != old_url:
        for k in ("access_token", "refresh_token", "csrf_token", "pat"):
            del_secret(name, k)  # never send one server's tokens to another
    data.setdefault("profiles", {})[name] = {k: v for k, v in fields.items() if k != "name" and v not in (None, "")}
    _write(PROFILES, data)


def delete_profile(name: str) -> None:
    data = _read(PROFILES)
    data.get("profiles", {}).pop(name, None)
    _write(PROFILES, data)
    for k in SECRET_KEYS:
        del_secret(name, k)
    if get_active() == name:
        set_active(None)


# ---- active profile (persists across launches) ------------------------
def get_active() -> str | None:
    return _read(STATE).get("active")


def set_active(name: str | None) -> None:
    data = _read(STATE)
    if name is None:
        data.pop("active", None)
    else:
        get_profile(name)
        data["active"] = name
    _write(STATE, data)


def resolve(override: str | None) -> dict:
    """--server wins for one call; otherwise the persisted active profile. No implicit default."""
    name = override or get_active()
    if not name:
        raise MiamorError("No active profile. Run `mule profile list` then `mule profile use <name>` "
                          "(or `mule profile add`).")
    return get_profile(name)


def profile_dir(name: str) -> Path:
    d = HOME / "data" / name
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---- secrets ----------------------------------------------------------
def _kr():
    import keyring
    return keyring


def _env(name: str, key: str) -> str:
    return f"MIAMOR_{re.sub(r'[^A-Za-z0-9]', '_', name).upper()}_{key.upper()}"


def get_secret(name: str, key: str) -> str | None:
    try:
        v = _kr().get_password(f"{SERVICE}:{name}", key)
        if v:
            return v
    except Exception:
        pass
    return os.environ.get(_env(name, key))  # fallback only


def set_secret(name: str, key: str, value: str) -> None:
    try:
        _kr().set_password(f"{SERVICE}:{name}", key, value)
    except Exception as e:
        raise MiamorError(f"OS credential store unavailable ({type(e).__name__}); "
                          f"set env var {_env(name, key)} instead.") from None


def del_secret(name: str, key: str) -> None:
    try:
        _kr().delete_password(f"{SERVICE}:{name}", key)
    except Exception:
        pass


def mask(s: str | None) -> str:
    return "(not set)" if not s else "*" * 8
