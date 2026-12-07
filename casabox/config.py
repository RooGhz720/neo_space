"""Persistent configuration management for NeoSpace."""

from __future__ import annotations

import json
import os
import secrets
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

import bcrypt

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(
    os.environ.get("NEOSPACE_DATA_DIR") or os.environ.get("CASALITE_DATA_DIR") or (BASE_DIR / "data")
).resolve()
STACKS_DIR = DATA_DIR / "stacks"
WALLPAPERS_DIR = DATA_DIR / "wallpapers"
AVATARS_DIR = DATA_DIR / "avatars"
DEFAULT_STORAGE_DIR = DATA_DIR / "storage"
CONFIG_PATH = DATA_DIR / "config.json"

_CONFIG_LOCK = threading.RLock()
_DIRS_READY_FOR: str = ""
_CONFIG_CACHE: dict[str, Any] = {"path": "", "sig": None, "data": None}

BUILTIN_WALLPAPERS = [
    {
        "id": "aurora-glass",
        "name": "Mountain Horizon",
        "url": "/static/wallpapers/aurora-glass.svg",
        "type": "builtin",
    },
]


def _default_storage_roots() -> list[dict[str, str]]:
    """Determine sensible default file-manager root directories per OS."""
    env_roots = (
        os.environ.get("NEOSPACE_STORAGE_ROOTS") or os.environ.get("CASALITE_STORAGE_ROOTS") or ""
    ).strip()
    if env_roots:
        roots = []
        for idx, item in enumerate(env_roots.split(os.pathsep)):
            p = Path(item.strip())
            if item.strip():
                roots.append({"id": f"root-{idx}", "name": p.name or str(p), "path": str(p)})
        if roots:
            return roots

    if os.name == "nt":
        return [
            {"id": "nas-storage", "name": "Local Storage", "path": str(DEFAULT_STORAGE_DIR)},
        ]

    roots = [
        {"id": "nas-storage", "name": "Local Storage", "path": str(DEFAULT_STORAGE_DIR)},
    ]
    for candidate in ("/mnt", "/media", "/srv"):
        if os.path.isdir(candidate):
            roots.append({"id": candidate.strip("/"), "name": candidate, "path": candidate})
    return roots


def default_config(include_default_password: bool = True) -> dict[str, Any]:
    """Return a fresh default configuration dictionary."""
    pw_hash = (
        bcrypt.hashpw(b"24434", bcrypt.gensalt()).decode("utf-8")
        if include_default_password
        else ""
    )
    return {
        "secret_key": secrets.token_hex(32),
        "auth": {
            "enabled": True,
            "username": "Majalengka",
            "display_name": "Aghisna",
            "avatar_url": "",
            "password_hash": pw_hash,
            "setup_completed": True,
        },
        "ui": {
            "device_name": "HG680P Home NAS",
            "wallpaper_mode": "bing",
            "wallpaper": "/static/wallpapers/aurora-glass.svg",
            "wallpaper_blur": 0,
            "wallpaper_dim": 12,
            "card_blur": 24,
            "auto_mount_usb": False,
            "clock_24h": True,
            "clock_seconds": False,
            "show_clock_widget": True,
            "show_system_widget": True,
            "show_smb_widget": True,
            "show_weather": True,
            "weather_city": "Jakarta",
            "weather_lat": -6.2088,
            "weather_lon": 106.8456,
            "language": "id",
        },
        "storage_roots": _default_storage_roots(),
        "starred_paths": [],
        "cloud_remotes": [],
        "apps": [],
        "smb": {
            "workgroup": "WORKGROUP",
            "server_string": "NeoSpace NAS",
            "shares": [],
        },
    }


def ensure_directories() -> None:
    """Create required runtime directories if missing (cached per DATA_DIR)."""
    global _DIRS_READY_FOR
    key = str(DATA_DIR)
    if _DIRS_READY_FOR == key and CONFIG_PATH.parent.is_dir():
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STACKS_DIR.mkdir(parents=True, exist_ok=True)
    WALLPAPERS_DIR.mkdir(parents=True, exist_ok=True)
    AVATARS_DIR.mkdir(parents=True, exist_ok=True)
    DEFAULT_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    _DIRS_READY_FOR = key


def _deep_merge(defaults: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(defaults)
    for key, val in current.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


def load_config() -> dict[str, Any]:
    """Load configuration from disk with fast mtime cache, creating defaults on first run."""
    with _CONFIG_LOCK:
        ensure_directories()
        if not CONFIG_PATH.exists():
            cfg = default_config(include_default_password=True)
            save_config(cfg)
            return deepcopy(cfg)
        try:
            st = CONFIG_PATH.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if (
            sig is not None
            and _CONFIG_CACHE["path"] == str(CONFIG_PATH)
            and _CONFIG_CACHE["sig"] == sig
            and _CONFIG_CACHE["data"] is not None
        ):
            return deepcopy(_CONFIG_CACHE["data"])
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, dict):
                raw = {}
        except (json.JSONDecodeError, OSError):
            raw = {}
        cfg = _deep_merge(default_config(include_default_password=False), raw)
        _CONFIG_CACHE["path"] = str(CONFIG_PATH)
        _CONFIG_CACHE["sig"] = sig
        _CONFIG_CACHE["data"] = cfg
        return deepcopy(cfg)


def save_config(cfg: dict[str, Any]) -> None:
    """Persist configuration atomically to disk and refresh memory cache."""
    with _CONFIG_LOCK:
        ensure_directories()
        tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, ensure_ascii=False)
        tmp_path.replace(CONFIG_PATH)
        try:
            st = CONFIG_PATH.stat()
            _CONFIG_CACHE["path"] = str(CONFIG_PATH)
            _CONFIG_CACHE["sig"] = (st.st_mtime_ns, st.st_size)
            _CONFIG_CACHE["data"] = deepcopy(cfg)
        except OSError:
            _CONFIG_CACHE["data"] = None


def update_config(mutator) -> dict[str, Any]:
    """Thread-safe read-modify-write helper for config."""
    with _CONFIG_LOCK:
        cfg = load_config()
        updated = mutator(cfg)
        if updated is not None:
            cfg = updated
        save_config(cfg)
        return cfg
