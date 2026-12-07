"""Samba (SMB) share manager with per-folder password/user and public RW support."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import DATA_DIR, load_config, update_config
from .filemanager import resolve_safe_path
from .system import get_primary_ip

SAMBA_MAIN_CONF = Path("/etc/samba/smb.conf")
SAMBA_INCLUDE_CONF = Path("/etc/samba/neospace.conf")
PREVIEW_CONF = DATA_DIR / "smb_neospace.conf"

_SHARE_NAME_RE = re.compile(r"^[A-Za-z0-9 _.-]{1,48}$")
_USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{1,30}$")
_NON_POSIX_FS = {"vfat", "msdos", "exfat", "ntfs", "ntfs3", "fuseblk"}


def _is_linux_root_with_samba() -> tuple[bool, str]:
    if os.name == "nt":
        return False, "Mode preview Windows (jalankan di Armbian/Linux untuk mengaktifkan Samba)."
    if not shutil.which("smbd"):
        return False, "Paket 'samba' belum terpasang (sudo apt install samba)."
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        return False, "Layanan perlu dijalankan sebagai root/sudo untuk mengelola /etc/samba."
    return True, "Samba siap."


def _detect_fs_type(path: Path) -> str:
    """Detect filesystem type (ext4, vfat, exfat, ntfs, etc.) on Linux."""
    if os.name == "nt" or not shutil.which("stat"):
        return ""
    res = subprocess.run(["stat", "-f", "-c", "%T", str(path)], capture_output=True, text=True, check=False)
    if res.returncode == 0:
        return res.stdout.strip().lower()
    return ""


def _guest_group_name() -> str:
    """Return 'nogroup' on Debian/Ubuntu or 'nobody' on RHEL/Arch."""
    if os.name == "nt":
        return "nogroup"
    try:
        import grp

        for candidate in ("nogroup", "nobody"):
            try:
                grp.getgrnam(candidate)
                return candidate
            except KeyError:
                continue
    except ImportError:
        pass
    return "nogroup"


def _ensure_parent_traversal(path: Path) -> None:
    """Ensure parent directories up to known roots have o+rx so Samba users can traverse."""
    if os.name == "nt":
        return
    for parent in reversed(path.parents):
        if str(parent) in {"/", "/opt", "/mnt", "/media", "/srv"}:
            continue
        if any(str(parent).startswith(prefix) for prefix in ("/opt/neospace", "/mnt/", "/media/", "/srv/")):
            try:
                mode = parent.stat().st_mode
                if (mode & 0o005) != 0o005:
                    os.chmod(parent, mode | 0o005)
            except OSError:
                pass


def _apply_share_fs_permissions(path: Path, access_mode: str, username: str, read_only: bool) -> str:
    """Apply Linux filesystem ownership & permissions for Samba RW access; return effective force_user."""
    if os.name == "nt":
        return "nobody"

    _ensure_parent_traversal(path)
    fs_type = _detect_fs_type(path)
    is_non_posix = fs_type in _NON_POSIX_FS

    if access_mode == "password" and username:
        if is_non_posix:
            return "root"
        if not read_only:
            subprocess.run(["chown", "-R", f"{username}:{username}", str(path)], capture_output=True, check=False)
            subprocess.run(["chmod", "-R", "u+rwX,g+rwX,o+rX", str(path)], capture_output=True, check=False)
        return username

    # Public (guest) share
    if is_non_posix:
        # FAT32/exFAT/NTFS mounts ignore chown/chmod and are typically owned by root
        return "root"

    guest_grp = _guest_group_name()
    if not read_only:
        subprocess.run(["chown", "-R", f"nobody:{guest_grp}", str(path)], capture_output=True, check=False)
        subprocess.run(["chmod", "-R", "a+rwX", str(path)], capture_output=True, check=False)
    else:
        subprocess.run(["chmod", "-R", "a+rX", str(path)], capture_output=True, check=False)
    return "nobody"


def get_smb_service_status() -> dict[str, Any]:
    """Return Samba availability and runtime status."""
    ready, message = _is_linux_root_with_samba()
    running = False
    if os.name != "nt" and shutil.which("systemctl"):
        res = subprocess.run(
            ["systemctl", "is-active", "smbd"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        running = res.stdout.strip() == "active"

    cfg = load_config()
    smb_cfg = cfg.get("smb", {})
    return {
        "supported": os.name != "nt",
        "ready": ready,
        "running": running,
        "message": message,
        "ip_address": get_primary_ip(),
        "workgroup": smb_cfg.get("workgroup", "WORKGROUP"),
        "server_string": smb_cfg.get("server_string", "NeoSpace NAS"),
        "config_preview_path": str(SAMBA_INCLUDE_CONF if ready else PREVIEW_CONF),
    }


def _sanitize_share_name(name: str) -> str:
    clean = name.strip()
    if not _SHARE_NAME_RE.match(clean):
        raise ValueError("Nama share hanya boleh berisi huruf, angka, spasi, '-', '_', atau '.'.")
    if clean.lower() in {"global", "homes", "printers", "print$"}:
        raise ValueError("Nama share tersebut dicadangkan oleh sistem Samba.")
    return clean


def _sanitize_username(username: str) -> str:
    clean = username.strip().lower()
    if not _USERNAME_RE.match(clean):
        raise ValueError(
            "Username SMB harus diawali huruf kecil/underscore dan hanya berisi a-z, 0-9, '-', '_' (2-31 karakter)."
        )
    return clean


def render_samba_config(shares: list[dict[str, Any]]) -> str:
    """Generate the managed Samba include configuration text."""
    lines = [
        "# Managed automatically by NeoSpace - DO NOT EDIT MANUALLY",
        "",
    ]
    for share in shares:
        if not share.get("enabled", True):
            continue
        name = share["name"]
        path = share["path"]
        read_only = bool(share.get("read_only", False))
        browseable = "yes" if share.get("browseable", True) else "no"
        comment = (share.get("comment") or f"NeoSpace Share - {name}").replace("\n", " ")

        lines.append(f"[{name}]")
        lines.append(f"   comment = {comment}")
        lines.append(f"   path = {path}")
        lines.append(f"   browseable = {browseable}")
        lines.append(f"   read only = {'yes' if read_only else 'no'}")

        if share.get("access_mode") == "password" and share.get("username"):
            user = share["username"]
            force_user = share.get("force_user") or user
            lines.append("   guest ok = no")
            lines.append(f"   valid users = {user}")
            if not read_only:
                lines.append("   writable = yes")
                lines.append(f"   write list = {user}")
            lines.append(f"   force user = {force_user}")
            lines.append("   create mask = 0664")
            lines.append("   directory mask = 0775")
        else:
            force_user = share.get("force_user") or "nobody"
            lines.append("   guest ok = yes")
            lines.append("   guest only = yes")
            lines.append(f"   force user = {force_user}")
            if not read_only:
                lines.append("   writable = yes")
                lines.append("   create mask = 0666")
                lines.append("   directory mask = 0777")
                lines.append("   force create mode = 0666")
                lines.append("   force directory mode = 0777")
        lines.append("")
    return "\n".join(lines)


def _ensure_linux_smb_user(username: str, password: str | None) -> None:
    """Create Linux nologin user (if needed) and set Samba password."""
    id_res = subprocess.run(["id", "-u", username], capture_output=True, text=True, check=False)
    if id_res.returncode != 0:
        add_res = subprocess.run(
            ["useradd", "-M", "-s", "/usr/sbin/nologin", username],
            capture_output=True,
            text=True,
            check=False,
        )
        if add_res.returncode != 0:
            raise RuntimeError(f"Gagal membuat user Linux '{username}': {add_res.stderr.strip()}")

    if password:
        proc = subprocess.run(
            ["smbpasswd", "-a", "-s", username],
            input=f"{password}\n{password}\n",
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Gagal mengatur password Samba: {proc.stderr.strip()}")
        subprocess.run(["smbpasswd", "-e", username], capture_output=True, text=True, check=False)


def _ensure_include_in_main_smb_conf() -> None:
    """Ensure /etc/samba/smb.conf configures guest mapping and includes /etc/samba/neospace.conf."""
    include_line = f"include = {SAMBA_INCLUDE_CONF}"
    if not SAMBA_MAIN_CONF.exists():
        default_main = (
            "[global]\n"
            "   workgroup = WORKGROUP\n"
            "   server string = NeoSpace NAS\n"
            "   server role = standalone server\n"
            "   map to guest = Bad User\n"
            "   guest account = nobody\n"
            "   server min protocol = SMB2\n"
            f"   {include_line}\n"
        )
        SAMBA_MAIN_CONF.parent.mkdir(parents=True, exist_ok=True)
        SAMBA_MAIN_CONF.write_text(default_main, encoding="utf-8")
        return

    content = SAMBA_MAIN_CONF.read_text(encoding="utf-8", errors="replace")
    updated = content.replace("include = /etc/samba/casalite.conf\n", "").replace("include = /etc/samba/casalite.conf", "")
    if "map to guest" not in updated.lower():
        updated = updated.replace("[global]", "[global]\n   map to guest = Bad User", 1)
    if "guest account" not in updated.lower():
        updated = updated.replace("[global]", "[global]\n   guest account = nobody", 1)
    if "server min protocol" not in updated.lower():
        updated = updated.replace("[global]", "[global]\n   server min protocol = SMB2", 1)
    if str(SAMBA_INCLUDE_CONF) not in updated:
        updated = updated.rstrip() + f"\n\n{include_line}\n"
    if updated != content:
        SAMBA_MAIN_CONF.write_text(updated, encoding="utf-8")


def apply_samba_config(shares: list[dict[str, Any]]) -> dict[str, Any]:
    """Write Samba config and reload smbd if running on Linux as root."""
    rendered = render_samba_config(shares)
    PREVIEW_CONF.parent.mkdir(parents=True, exist_ok=True)
    PREVIEW_CONF.write_text(rendered, encoding="utf-8")

    ready, msg = _is_linux_root_with_samba()
    if not ready:
        return {"applied": False, "preview_only": True, "message": msg, "config": rendered}

    _ensure_include_in_main_smb_conf()
    SAMBA_INCLUDE_CONF.write_text(rendered, encoding="utf-8")

    if shutil.which("testparm"):
        check = subprocess.run(["testparm", "-s"], capture_output=True, text=True, check=False)
        if check.returncode != 0:
            raise RuntimeError(f"Konfigurasi Samba tidak valid: {check.stderr.strip()}")

    if shutil.which("systemctl"):
        active_res = subprocess.run(["systemctl", "is-active", "--quiet", "smbd"], capture_output=True, check=False)
        if active_res.returncode == 0:
            res = subprocess.run(["systemctl", "reload", "smbd"], capture_output=True, text=True, check=False)
            if res.returncode != 0 and shutil.which("smbcontrol"):
                res = subprocess.run(["smbcontrol", "all", "reload-config"], capture_output=True, text=True, check=False)
            if res.returncode != 0:
                res = subprocess.run(["systemctl", "restart", "smbd", "nmbd"], capture_output=True, text=True, check=False)
                if res.returncode != 0:
                    raise RuntimeError(f"Gagal me-reload smbd: {res.stderr.strip()}")
        else:
            subprocess.run(["systemctl", "enable", "--now", "smbd", "nmbd"], capture_output=True, check=False)
            res = subprocess.run(["systemctl", "restart", "smbd", "nmbd"], capture_output=True, text=True, check=False)
            if res.returncode != 0:
                raise RuntimeError(f"Gagal menjalankan smbd: {res.stderr.strip()}")

    return {"applied": True, "preview_only": False, "message": "Konfigurasi Samba diterapkan.", "config": rendered}


def list_shares() -> dict[str, Any]:
    """Return all configured SMB shares (never exposing passwords)."""
    cfg = load_config()
    shares = cfg.get("smb", {}).get("shares", [])
    ip = get_primary_ip()
    enriched = []
    for s in shares:
        item = {
            "id": s["id"],
            "name": s["name"],
            "path": s["path"],
            "access_mode": s.get("access_mode", "public"),
            "username": s.get("username", ""),
            "has_password": bool(s.get("has_password", False)),
            "read_only": bool(s.get("read_only", False)),
            "browseable": bool(s.get("browseable", True)),
            "enabled": bool(s.get("enabled", True)),
            "comment": s.get("comment", ""),
            "unc_path": f"\\\\{ip}\\{s['name']}",
            "smb_url": f"smb://{ip}/{s['name']}",
        }
        enriched.append(item)
    return {
        "status": get_smb_service_status(),
        "shares": enriched,
        "generated_conf": render_samba_config(shares),
    }


def upsert_share(payload: dict[str, Any], share_id: str | None = None) -> dict[str, Any]:
    """Create or update an SMB share, configuring Linux permissions for RW access."""
    name = _sanitize_share_name(payload.get("name", ""))
    raw_path = (payload.get("path") or "").strip()
    if not raw_path:
        raise ValueError("Path folder wajib diisi.")

    resolved_path = resolve_safe_path(raw_path)
    if not resolved_path.exists():
        if payload.get("create_dir", True):
            resolved_path.mkdir(parents=True, exist_ok=True)
        else:
            raise FileNotFoundError(f"Folder tidak ditemukan: {raw_path}")
    if not resolved_path.is_dir():
        raise NotADirectoryError("Path share harus berupa folder.")

    access_mode = "password" if payload.get("access_mode") == "password" else "public"
    read_only = bool(payload.get("read_only", False))
    username = ""
    password = payload.get("password") or ""

    cfg = load_config()
    existing_shares = cfg.get("smb", {}).get("shares", [])
    existing_item = next((s for s in existing_shares if s["id"] == share_id), None) if share_id else None

    if access_mode == "password":
        default_user = f"smb_{re.sub(r'[^a-z0-9_]', '_', name.lower())}"[:24]
        username = _sanitize_username(payload.get("username") or (existing_item or {}).get("username") or default_user)
        if not existing_item and len(password) < 4:
            raise ValueError("Password folder minimal 4 karakter.")
        if existing_item and not existing_item.get("has_password") and len(password) < 4:
            raise ValueError("Password folder minimal 4 karakter.")
        if password and len(password) < 4:
            raise ValueError("Password folder minimal 4 karakter.")

    for other in existing_shares:
        if other["id"] != share_id and other["name"].lower() == name.lower():
            raise ValueError(f"Nama share '{name}' sudah digunakan.")

    ready, _ = _is_linux_root_with_samba()
    force_user = "nobody" if access_mode == "public" else username
    if ready:
        if access_mode == "password":
            _ensure_linux_smb_user(username, password or None)
        force_user = _apply_share_fs_permissions(resolved_path, access_mode, username, read_only)

    sid = share_id or f"share-{abs(hash(name.lower())) % 1000000}"
    record = {
        "id": sid,
        "name": name,
        "path": str(resolved_path),
        "access_mode": access_mode,
        "username": username,
        "force_user": force_user,
        "has_password": (access_mode == "password") and (bool(password) or bool((existing_item or {}).get("has_password"))),
        "read_only": read_only,
        "browseable": bool(payload.get("browseable", True)),
        "enabled": bool(payload.get("enabled", True)),
        "comment": (payload.get("comment") or "").strip(),
    }

    def _mutate(c: dict[str, Any]) -> None:
        shares_list = c.setdefault("smb", {}).setdefault("shares", [])
        for i, item in enumerate(shares_list):
            if item["id"] == sid:
                shares_list[i] = record
                return
        shares_list.append(record)

    updated_cfg = update_config(_mutate)
    apply_res = apply_samba_config(updated_cfg["smb"]["shares"])
    return {"share": record, "apply": apply_res}


def delete_share(share_id: str) -> dict[str, Any]:
    """Remove an SMB share configuration (does not delete actual files on disk)."""

    def _mutate(c: dict[str, Any]) -> None:
        shares_list = c.setdefault("smb", {}).setdefault("shares", [])
        c["smb"]["shares"] = [s for s in shares_list if s["id"] != share_id]

    updated_cfg = update_config(_mutate)
    apply_res = apply_samba_config(updated_cfg["smb"]["shares"])
    return {"deleted": True, "apply": apply_res}


def relocate_shares_for_path(old_path: Path, new_path: Path) -> bool:
    """Update any SMB shares at or inside old_path when a folder is moved or renamed."""
    old_res = old_path.resolve()
    new_res = new_path.resolve()
    changed = False

    def _mutate(c: dict[str, Any]) -> None:
        nonlocal changed
        for share in c.setdefault("smb", {}).setdefault("shares", []):
            raw = share.get("path")
            if not raw:
                continue
            sp = Path(raw).resolve()
            if sp == old_res:
                share["path"] = str(new_res)
                changed = True
            elif old_res in sp.parents:
                rel = sp.relative_to(old_res)
                share["path"] = str((new_res / rel).resolve())
                changed = True

    updated_cfg = update_config(_mutate)
    if changed:
        apply_samba_config(updated_cfg["smb"]["shares"])
    return changed


def remove_shares_for_path(deleted_path: Path) -> bool:
    """Remove orphaned SMB shares when their underlying folder is deleted."""
    del_res = deleted_path.resolve()
    changed = False

    def _mutate(c: dict[str, Any]) -> None:
        nonlocal changed
        shares = c.setdefault("smb", {}).setdefault("shares", [])
        kept = []
        for share in shares:
            raw = share.get("path")
            if not raw:
                kept.append(share)
                continue
            sp = Path(raw).resolve()
            if sp == del_res or del_res in sp.parents:
                changed = True
            else:
                kept.append(share)
        c["smb"]["shares"] = kept

    updated_cfg = update_config(_mutate)
    if changed:
        apply_samba_config(updated_cfg["smb"]["shares"])
    return changed
