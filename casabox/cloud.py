"""Cloud & Network Storage connector (Google Drive API, WebDAV, & Rclone mount)."""

from __future__ import annotations

import base64
import json
import secrets
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .config import load_config, update_config


def _basic_auth_header(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def list_cloud_remotes() -> list[dict[str, Any]]:
    """Return configured cloud storage entries without leaking secrets."""
    cfg = load_config()
    out: list[dict[str, Any]] = []
    for item in cfg.get("cloud_remotes", []):
        out.append(
            {
                "id": item["id"],
                "name": item["name"],
                "provider": item["provider"],
                "endpoint": item.get("endpoint", ""),
                "mount_path": item.get("mount_path", ""),
                "username": item.get("username", ""),
                "has_token": bool(item.get("token") or item.get("password")),
            }
        )
    return out


def add_cloud_remote(payload: dict[str, Any]) -> dict[str, Any]:
    """Register a Cloud Storage connection (Google Drive, WebDAV, or Rclone mount)."""
    provider = (payload.get("provider") or "").strip().lower()
    if provider not in {"gdrive", "webdav", "rclone"}:
        raise ValueError("Provider harus gdrive, webdav, atau rclone.")

    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("Nama Cloud Storage wajib diisi.")

    endpoint = (payload.get("endpoint") or "").strip()
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    token = (payload.get("token") or "").strip()
    mount_path = (payload.get("mount_path") or "").strip()

    if provider == "webdav":
        if not endpoint.startswith(("http://", "https://")):
            raise ValueError("URL WebDAV harus diawali http:// atau https://.")
    elif provider == "gdrive":
        if not token and not mount_path:
            raise ValueError("Masukkan Google Drive Access Token atau Path Mount Rclone lokal.")
    elif provider == "rclone":
        if not mount_path or not Path(mount_path).exists():
            raise ValueError("Path folder mount Rclone tidak ditemukan di sistem.")

    rid = f"cloud-{secrets.token_hex(4)}"
    record = {
        "id": rid,
        "name": name,
        "provider": provider,
        "endpoint": endpoint.rstrip("/"),
        "username": username,
        "password": password,
        "token": token,
        "mount_path": mount_path,
    }

    def _mutate(cfg: dict[str, Any]) -> None:
        cfg.setdefault("cloud_remotes", []).append(record)

    update_config(_mutate)
    return {
        "id": rid,
        "name": name,
        "provider": provider,
        "endpoint": record["endpoint"],
        "mount_path": mount_path,
        "has_token": bool(token or password),
    }


def delete_cloud_remote(remote_id: str) -> None:
    """Remove a configured cloud storage remote."""

    def _mutate(cfg: dict[str, Any]) -> None:
        cfg["cloud_remotes"] = [r for r in cfg.get("cloud_remotes", []) if r.get("id") != remote_id]

    update_config(_mutate)


def _get_remote_record(remote_id: str) -> dict[str, Any]:
    cfg = load_config()
    rec = next((r for r in cfg.get("cloud_remotes", []) if r.get("id") == remote_id), None)
    if not rec:
        raise FileNotFoundError("Cloud Storage tidak ditemukan.")
    return rec


def list_cloud_directory(remote_id: str, sub_path: str = "") -> dict[str, Any]:
    """List files inside a Google Drive or WebDAV cloud remote."""
    rec = _get_remote_record(remote_id)
    provider = rec["provider"]

    if provider == "gdrive":
        return _list_gdrive(rec, sub_path)
    if provider == "webdav":
        return _list_webdav(rec, sub_path)
    raise ValueError("Remote bertipe mount lokal; buka langsung melalui folder Storage.")


def _list_gdrive(rec: dict[str, Any], folder_id: str) -> dict[str, Any]:
    token = rec.get("token", "")
    if not token:
        raise ValueError("Access Token Google Drive belum diisi.")
    parent_id = folder_id.strip() or "root"
    params = urllib.parse.urlencode(
        {
            "q": f"'{parent_id}' in parents and trashed = false",
            "fields": "files(id,name,mimeType,size,modifiedTime)",
            "orderBy": "folder,name",
            "pageSize": 100,
        }
    )
    req = urllib.request.Request(
        f"https://www.googleapis.com/drive/v3/files?{params}",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Google Drive API error ({exc.code}): token mungkin kedaluwarsa.") from exc

    items = []
    for f in data.get("files", []):
        is_dir = f.get("mimeType") == "application/vnd.google-apps.folder"
        items.append(
            {
                "id": f["id"],
                "name": f["name"],
                "is_dir": is_dir,
                "size": int(f.get("size") or 0),
                "mime": f.get("mimeType", ""),
                "mtime": f.get("modifiedTime", ""),
            }
        )
    return {"remote": rec["name"], "provider": "gdrive", "path": parent_id, "items": items}


def _list_webdav(rec: dict[str, Any], sub_path: str) -> dict[str, Any]:
    base = rec["endpoint"].rstrip("/")
    rel = "/" + sub_path.strip("/") if sub_path.strip("/") else ""
    url = f"{base}{urllib.parse.quote(rel)}/"

    headers = {"Depth": "1"}
    if rec.get("username"):
        headers["Authorization"] = _basic_auth_header(rec["username"], rec.get("password", ""))

    req = urllib.request.Request(url, method="PROPFIND", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            xml_bytes = resp.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"WebDAV error ({exc.code})") from exc

    root = ET.fromstring(xml_bytes)
    ns = {"d": "DAV:"}
    items = []
    base_path_part = urllib.parse.urlparse(url).path.rstrip("/")

    for resp_el in root.findall("d:response", ns):
        href_el = resp_el.find("d:href", ns)
        if href_el is None or not href_el.text:
            continue
        href_path = urllib.parse.unquote(urllib.parse.urlparse(href_el.text).path).rstrip("/")
        if href_path == base_path_part:
            continue
        name = Path(href_path).name
        if not name:
            continue
        prop = resp_el.find(".//d:prop", ns)
        is_dir = prop is not None and prop.find("d:resourcetype/d:collection", ns) is not None
        size_el = prop.find("d:getcontentlength", ns) if prop is not None else None
        size = int(size_el.text) if (size_el is not None and size_el.text and size_el.text.isdigit()) else 0
        items.append(
            {
                "id": f"{rel}/{name}".lstrip("/"),
                "name": name,
                "is_dir": is_dir,
                "size": size,
                "mime": "inode/directory" if is_dir else "application/octet-stream",
                "mtime": "",
            }
        )

    items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
    return {"remote": rec["name"], "provider": "webdav", "path": rel.lstrip("/"), "items": items}


def download_cloud_file(remote_id: str, item_id: str) -> tuple[bytes, str, str]:
    """Download a file's bytes from Google Drive or WebDAV."""
    rec = _get_remote_record(remote_id)
    if rec["provider"] == "gdrive":
        token = rec.get("token", "")
        meta_req = urllib.request.Request(
            f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(item_id)}?fields=name,mimeType",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(meta_req, timeout=8) as mresp:
            meta = json.loads(mresp.read().decode("utf-8"))
        dl_req = urllib.request.Request(
            f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(item_id)}?alt=media",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(dl_req, timeout=30) as dresp:
            return dresp.read(), meta.get("name", "download"), meta.get("mimeType", "application/octet-stream")

    if rec["provider"] == "webdav":
        base = rec["endpoint"].rstrip("/")
        url = f"{base}/{urllib.parse.quote(item_id.lstrip('/'))}"
        headers = {}
        if rec.get("username"):
            headers["Authorization"] = _basic_auth_header(rec["username"], rec.get("password", ""))
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read(), Path(item_id).name, resp.headers.get("Content-Type", "application/octet-stream")

    raise ValueError("Download langsung hanya untuk Google Drive API / WebDAV.")


def rclone_available() -> bool:
    """Check whether rclone CLI is installed on the host."""
    return bool(shutil.which("rclone"))
