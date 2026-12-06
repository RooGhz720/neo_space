"""GitHub self-updater for NeoSpace (https://github.com/RooGhz720/neo_space)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__
from .config import BASE_DIR, DATA_DIR

DEFAULT_REPO = os.environ.get("NEOSPACE_REPO", "RooGhz720/neo_space").strip() or "RooGhz720/neo_space"
DEFAULT_BRANCH = os.environ.get("NEOSPACE_BRANCH", "main").strip() or "main"
VERSION_FILE = DATA_DIR / "version.json"

_PRESERVED_TOP_ENTRIES = {"data", ".env", "venv", ".venv", ".git", "__pycache__"}


def get_installed_version_info() -> dict[str, Any]:
    """Read locally installed version and Git commit SHA if available."""
    info = {
        "version": __version__,
        "commit": "",
        "updated_at": "",
        "repo": DEFAULT_REPO,
        "branch": DEFAULT_BRANCH,
    }
    if VERSION_FILE.is_file():
        try:
            saved = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                info.update({k: v for k, v in saved.items() if v})
        except (OSError, json.JSONDecodeError):
            pass

    if not info["commit"] and (BASE_DIR / ".git").exists() and shutil.which("git"):
        try:
            res = subprocess.run(
                ["git", "-C", str(BASE_DIR), "rev-parse", "--short=7", "HEAD"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if res.returncode == 0:
                info["commit"] = res.stdout.strip()
        except Exception:
            pass
    return info


def save_installed_version_info(commit: str, message: str = "") -> None:
    """Persist installed commit metadata in data/version.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": __version__,
        "commit": commit,
        "message": message,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "repo": DEFAULT_REPO,
        "branch": DEFAULT_BRANCH,
    }
    VERSION_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def check_github_update() -> dict[str, Any]:
    """Query GitHub API for the latest commit on the configured repository branch."""
    local = get_installed_version_info()
    api_url = f"https://api.github.com/repos/{DEFAULT_REPO}/commits/{DEFAULT_BRANCH}"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "NeoSpace-Updater/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        sha = (data.get("sha") or "")[:7]
        commit_obj = data.get("commit", {})
        message = (commit_obj.get("message") or "").splitlines()[0]
        date_str = commit_obj.get("committer", {}).get("date", "")
        cur = local.get("commit", "")
        update_available = bool(sha and (not cur or cur != sha))
        return {
            "ok": True,
            "online": True,
            "repo": DEFAULT_REPO,
            "branch": DEFAULT_BRANCH,
            "repo_url": f"https://github.com/{DEFAULT_REPO}",
            "current_version": local["version"],
            "current_commit": cur or "unknown",
            "latest_commit": sha,
            "latest_message": message,
            "latest_date": date_str,
            "update_available": update_available,
            "can_apply": os.name != "nt",
        }
    except urllib.error.HTTPError as exc:
        return {
            "ok": True,
            "online": False,
            "error": f"GitHub API HTTP {exc.code}",
            "repo": DEFAULT_REPO,
            "branch": DEFAULT_BRANCH,
            "repo_url": f"https://github.com/{DEFAULT_REPO}",
            "current_version": local["version"],
            "current_commit": local.get("commit") or "unknown",
            "update_available": False,
            "can_apply": os.name != "nt",
        }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", None) or str(exc) or "Connection failed"
        return {
            "ok": True,
            "online": False,
            "error": f"Koneksi gagal: {reason}",
            "repo": DEFAULT_REPO,
            "branch": DEFAULT_BRANCH,
            "repo_url": f"https://github.com/{DEFAULT_REPO}",
            "current_version": local["version"],
            "current_commit": local.get("commit") or "unknown",
            "update_available": False,
            "can_apply": os.name != "nt",
        }
    except Exception as exc:
        return {
            "ok": True,
            "online": False,
            "error": str(exc) or "Fetch failed",
            "repo": DEFAULT_REPO,
            "branch": DEFAULT_BRANCH,
            "repo_url": f"https://github.com/{DEFAULT_REPO}",
            "current_version": local["version"],
            "current_commit": local.get("commit") or "unknown",
            "update_available": False,
            "can_apply": os.name != "nt",
        }


def _schedule_service_restart() -> None:
    """Restart NeoSpace cleanly in the background after HTTP response is flushed."""

    def _restart():
        time.sleep(1.2)
        if shutil.which("systemctl"):
            res = subprocess.run(["systemctl", "restart", "neospace"], capture_output=True, check=False)
            if res.returncode == 0:
                return
        os.execv(sys.executable, [sys.executable, *sys.argv])

    threading.Thread(target=_restart, daemon=True).start()


def apply_github_update() -> dict[str, Any]:
    """Download latest tarball from GitHub, update app files safely, and restart."""
    if os.name == "nt":
        return {
            "ok": False,
            "preview": True,
            "error": "Update otomatis hanya dijalankan di Linux/STB. Di Windows gunakan 'git pull'.",
        }

    status = check_github_update()
    if not status.get("online"):
        raise RuntimeError(status.get("error") or "Tidak dapat terhubung ke GitHub.")

    tar_url = f"https://github.com/{DEFAULT_REPO}/archive/refs/heads/{DEFAULT_BRANCH}.tar.gz"
    req = urllib.request.Request(tar_url, headers={"User-Agent": "NeoSpace-Updater/1.0"})

    with tempfile.TemporaryDirectory(prefix="neospace_upd_") as tmpdir:
        tmp_path = Path(tmpdir)
        archive_file = tmp_path / "repo.tar.gz"
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            archive_file.write_bytes(resp.read())

        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive_file, "r:gz") as tf:
            # Safe extraction inside temp dir
            for member in tf.getmembers():
                target = (extract_dir / member.name).resolve()
                if extract_dir.resolve() != target and extract_dir.resolve() not in target.parents:
                    raise PermissionError("Arsip update berisi path tidak valid.")
            tf.extractall(extract_dir)

        roots = [d for d in extract_dir.iterdir() if d.is_dir()]
        if not roots:
            raise RuntimeError("Struktur arsip GitHub tidak valid.")
        src_root = roots[0]

        if not (src_root / "app.py").is_file() or not (src_root / "requirements.txt").is_file():
            raise RuntimeError("Arsip tidak berisi file aplikasi NeoSpace yang lengkap.")

        for item in src_root.iterdir():
            if item.name in _PRESERVED_TOP_ENTRIES:
                continue
            dst = BASE_DIR / item.name
            if item.is_dir():
                shutil.copytree(item, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dst)

        # Refresh Python packages if needed (uses --prefer-binary so ARM STB stays fast)
        pip_bin = Path(sys.executable).parent / "pip"
        if pip_bin.exists():
            subprocess.run(
                [str(pip_bin), "install", "--prefer-binary", "--no-cache-dir", "-r", str(BASE_DIR / "requirements.txt")],
                capture_output=True,
                timeout=180,
                check=False,
            )

    latest_sha = status.get("latest_commit") or ""
    save_installed_version_info(latest_sha, status.get("latest_message", ""))
    _schedule_service_restart()
    return {
        "ok": True,
        "restarting": True,
        "commit": latest_sha,
        "message": status.get("latest_message", ""),
    }
