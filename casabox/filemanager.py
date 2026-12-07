"""Safe, full-featured File Manager backend operations."""

from __future__ import annotations

import json
import mimetypes
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import psutil
from werkzeug.utils import secure_filename

from .config import DEFAULT_STORAGE_DIR, load_config, update_config
from .system import list_storage_disks

TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".json",
    ".yml",
    ".yaml",
    ".conf",
    ".cfg",
    ".ini",
    ".env",
    ".sh",
    ".bash",
    ".py",
    ".js",
    ".ts",
    ".css",
    ".html",
    ".xml",
    ".log",
    ".service",
    ".toml",
    ".dockerfile",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".flac", ".aac", ".m4a"}
ARCHIVE_EXTENSIONS = {".zip", ".tar", ".gz", ".tgz", ".rar", ".7z"}
MAX_TEXT_EDIT_BYTES = 2 * 1024 * 1024


USER_SUBFOLDERS = ("Documents", "Downloads", "Gallery", "Media")


def _get_unmounted_autofs_paths() -> set[str]:
    """Return unmounted autofs/x-systemd.automount paths from /proc/mounts without triggering stat()."""
    if os.name == "nt":
        return set()
    proc_mounts = Path("/proc/mounts")
    if not proc_mounts.is_file():
        return set()
    autofs_pts: set[str] = set()
    real_pts: set[str] = set()
    try:
        for line in proc_mounts.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            mp = parts[1].replace("\\040", " ")
            fstype = parts[2].lower()
            if fstype == "autofs":
                autofs_pts.add(os.path.abspath(mp))
            else:
                real_pts.add(os.path.abspath(mp))
    except OSError:
        return set()
    return autofs_pts - real_pts


def _is_blocked_by_autofs(path_str: str, autofs_pts: set[str]) -> bool:
    if not autofs_pts:
        return False
    ap = os.path.abspath(path_str).rstrip("\\/") or os.path.abspath(path_str)
    for mp in autofs_pts:
        amp = os.path.abspath(mp).rstrip("\\/") or os.path.abspath(mp)
        if ap == amp or ap.startswith(amp + os.sep):
            return True
    return False


def ensure_user_folders() -> list[dict[str, Any]]:
    """Ensure safe default user folders exist inside DEFAULT_STORAGE_DIR and return them."""
    DEFAULT_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    root_resolved = DEFAULT_STORAGE_DIR.resolve()
    strict_roots = (
        os.environ.get("NEOSPACE_STRICT_ROOTS") == "1"
        or os.environ.get("CASALITE_STRICT_ROOTS") == "1"
    )
    os_root_path = "/" if (os.name != "nt" and not strict_roots) else str(root_resolved)
    shared_usage = _safe_usage(root_resolved)
    root_usage = _safe_usage(Path(os_root_path)) if os_root_path != str(root_resolved) else shared_usage
    folders: list[dict[str, Any]] = [
        {
            "id": "user-root",
            "key": "root",
            "name": "Root",
            "path": os_root_path,
            **root_usage,
        }
    ]
    for sub in USER_SUBFOLDERS:
        sub_path = (root_resolved / sub).resolve()
        sub_path.mkdir(parents=True, exist_ok=True)
        folders.append(
            {
                "id": f"user-{sub.lower()}",
                "key": sub.lower(),
                "name": sub,
                "path": str(sub_path),
                **shared_usage,
            }
        )
    return folders


def get_allowed_roots() -> list[dict[str, Any]]:
    """Return all allowed storage directories (used for security checks and detachable storage list)."""
    cfg = load_config()
    roots: list[dict[str, Any]] = []
    seen: set[str] = set()
    autofs_pts = _get_unmounted_autofs_paths()
    strict_roots = (
        os.environ.get("NEOSPACE_STRICT_ROOTS") == "1"
        or os.environ.get("CASALITE_STRICT_ROOTS") == "1"
    )

    if not strict_roots:
        for uf in ensure_user_folders():
            key = uf["path"]
            if key not in seen:
                seen.add(key)
                roots.append({**uf, "kind": "user"})

    for item in cfg.get("storage_roots", []):
        raw_p = str(item.get("path") or "").strip()
        if not raw_p or _is_blocked_by_autofs(raw_p, autofs_pts):
            continue
        p = Path(raw_p).resolve()
        if not p.exists() and str(p) == str(DEFAULT_STORAGE_DIR):
            p.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.is_dir():
            key = str(p)
            if key not in seen:
                seen.add(key)
                usage_info = _safe_usage(p)
                roots.append(
                    {
                        "id": item.get("id") or p.name or key,
                        "name": item.get("name") or p.name or key,
                        "path": key,
                        "kind": "local",
                        **usage_info,
                    }
                )

    if not strict_roots:
        # Include ONLY real mounted external/detachable/USB drives (never unmounted autofs stubs)
        for disk in list_storage_disks():
            if disk.get("kind") != "external":
                continue
            mp_str = str(disk.get("mountpoint") or "")
            if not mp_str or _is_blocked_by_autofs(mp_str, autofs_pts):
                continue
            mp = Path(mp_str).resolve()
            if mp.exists() and mp.is_dir():
                key = str(mp)
                if key not in seen:
                    seen.add(key)
                    roots.append(
                        {
                            "id": f"part-{abs(hash(key)) % 100000}",
                            "name": disk["name"],
                            "path": key,
                            "kind": "external",
                            "fstype": disk.get("fstype", ""),
                            "total": disk["total"],
                            "used": disk["used"],
                            "free": disk["free"],
                        }
                    )

        # Include cloud Rclone mount paths if configured
        for cloud in cfg.get("cloud_remotes", []):
            mp_str = (cloud.get("mount_path") or "").strip()
            if mp_str and not _is_blocked_by_autofs(mp_str, autofs_pts):
                mp = Path(mp_str).resolve()
                if mp.exists() and mp.is_dir():
                    key = str(mp)
                    if key not in seen:
                        seen.add(key)
                        roots.append(
                            {
                                "id": cloud["id"],
                                "name": cloud["name"],
                                "path": key,
                                "kind": "cloud",
                                **_safe_usage(mp),
                            }
                        )

    if not roots:
        DEFAULT_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        key = str(DEFAULT_STORAGE_DIR.resolve())
        roots.append(
            {
                "id": "nas-storage",
                "name": "Root",
                "path": key,
                "kind": "user",
                **_safe_usage(DEFAULT_STORAGE_DIR),
            }
        )
    return roots


def get_detachable_storage_roots() -> list[dict[str, Any]]:
    """Return ONLY external/detachable USB/HDD storage devices for File Manager Storage section."""
    return [r for r in get_allowed_roots() if r.get("kind") == "external"]


def add_storage_root(name: str, path_str: str) -> dict[str, Any]:
    """Register an additional storage root directory."""
    p = Path(path_str).expanduser().resolve()
    if not p.exists() or not p.is_dir():
        raise ValueError(f"Folder tidak ditemukan: {path_str}")

    clean_name = name.strip() or p.name or str(p)
    root_id = f"custom-{abs(hash(str(p))) % 100000}"

    def _mutate(cfg: dict[str, Any]) -> None:
        existing = cfg.setdefault("storage_roots", [])
        if any(str(Path(r["path"]).resolve()) == str(p) for r in existing):
            return
        existing.append({"id": root_id, "name": clean_name, "path": str(p)})

    update_config(_mutate)
    return {"id": root_id, "name": clean_name, "path": str(p)}


def _safe_usage(path: Path) -> dict[str, int]:
    try:
        u = psutil.disk_usage(str(path))
        return {"total": u.total, "used": u.used, "free": u.free}
    except OSError:
        return {"total": 0, "used": 0, "free": 0}


def resolve_safe_path_with_roots(target_path: str | None) -> tuple[Path, list[dict[str, Any]]]:
    """Resolve target_path and return both the resolved Path and allowed roots."""
    roots = get_allowed_roots()
    root_paths = [Path(r["path"]).resolve() for r in roots]

    if not target_path:
        return root_paths[0], roots

    autofs_pts = _get_unmounted_autofs_paths()
    if _is_blocked_by_autofs(target_path, autofs_pts):
        raise FileNotFoundError("Perangkat penyimpanan tidak terhubung.")

    candidate = Path(target_path).expanduser().resolve()
    for root in root_paths:
        if candidate == root or root in candidate.parents:
            return candidate, roots
    raise PermissionError("Akses path di luar direktori penyimpanan yang diizinkan.")


def resolve_safe_path(target_path: str | None) -> Path:
    """Resolve target_path and verify it resides inside an allowed root."""
    resolved, _ = resolve_safe_path_with_roots(target_path)
    return resolved


def _classify_name_or_ext(name: str, is_dir: bool) -> tuple[str, str]:
    if is_dir:
        return "", "folder"
    dot_idx = name.rfind(".")
    ext = name[dot_idx:].lower() if dot_idx > 0 else ""
    if ext in IMAGE_EXTENSIONS:
        return ext, "image"
    if ext in VIDEO_EXTENSIONS:
        return ext, "video"
    if ext in AUDIO_EXTENSIONS:
        return ext, "audio"
    if ext == ".pdf":
        return ext, "pdf"
    if ext in ARCHIVE_EXTENSIONS:
        return ext, "archive"
    if ext in TEXT_EXTENSIONS or name.lower() in {"dockerfile", "makefile"}:
        return ext, "text"
    return ext, "other"


def _classify_extension(path: Path) -> str:
    _, cat = _classify_name_or_ext(path.name, path.is_dir())
    return cat


def _dirent_metadata(dirent: os.DirEntry[str]) -> dict[str, Any]:
    """Fast directory entry metadata using os.DirEntry cached d_type and single stat()."""
    try:
        is_dir = dirent.is_dir(follow_symlinks=True)
    except OSError:
        is_dir = False
    try:
        st = dirent.stat(follow_symlinks=True)
        size = 0 if is_dir else st.st_size
        mtime = int(st.st_mtime)
    except OSError:
        size = 0
        mtime = 0
    ext, category = _classify_name_or_ext(dirent.name, is_dir)
    mime = "inode/directory" if is_dir else (mimetypes.guess_type(dirent.name)[0] or "application/octet-stream")
    return {
        "name": dirent.name,
        "path": dirent.path,
        "is_dir": is_dir,
        "size": size,
        "mtime": mtime,
        "ext": ext,
        "category": category,
        "mime": mime,
    }


def _entry_metadata(entry: Path) -> dict[str, Any]:
    is_dir = entry.is_dir()
    try:
        st = entry.stat()
        size = 0 if is_dir else st.st_size
        mtime = int(st.st_mtime)
    except OSError:
        size = 0
        mtime = 0
    ext, category = _classify_name_or_ext(entry.name, is_dir)
    mime, _ = mimetypes.guess_type(entry.name)
    return {
        "name": entry.name,
        "path": str(entry),
        "is_dir": is_dir,
        "size": size,
        "mtime": mtime,
        "ext": ext,
        "category": category,
        "mime": mime or "application/octet-stream",
    }


def list_directory(target_path: str | None) -> dict[str, Any]:
    """List directory contents and CasaOS-style breadcrumbs (Root > ... or Device > ...)."""
    resolved, roots = resolve_safe_path_with_roots(target_path)
    if not resolved.exists() or not resolved.is_dir():
        raise FileNotFoundError("Direktori tidak ditemukan.")

    # Prefer the deepest (most specific) matching root so Documents shows Documents and / shows Root
    matched_root = None
    best_depth = None
    for root in roots:
        rp = Path(root["path"]).resolve()
        if resolved == rp or rp in resolved.parents:
            depth = len(rp.parts)
            if best_depth is None or depth > best_depth:
                best_depth = depth
                matched_root = root

    breadcrumbs: list[dict[str, str]] = []
    if matched_root:
        rp = Path(matched_root["path"]).resolve()
        rel_parts = resolved.relative_to(rp).parts
        root_label = "Root" if matched_root.get("key") == "root" or matched_root.get("name") == "Local Storage" else matched_root["name"]
        breadcrumbs.append({"name": root_label, "path": str(rp)})
        acc = rp
        for part in rel_parts:
            acc = acc / part
            breadcrumbs.append({"name": part, "path": str(acc)})

    autofs_pts = _get_unmounted_autofs_paths()
    items: list[dict[str, Any]] = []
    with os.scandir(resolved) as it:
        for dirent in it:
            if _is_blocked_by_autofs(dirent.path, autofs_pts):
                continue
            items.append(_dirent_metadata(dirent))

    items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
    return {
        "path": str(resolved),
        "root": matched_root,
        "breadcrumbs": breadcrumbs,
        "items": items,
        "usage": _safe_usage(resolved),
    }


def search_files(base_path: str | None, query: str, limit: int = 150) -> list[dict[str, Any]]:
    """Search files/folders recursively under base_path."""
    q = query.strip().lower()
    if not q:
        return []
    root = resolve_safe_path(base_path)
    autofs_pts = _get_unmounted_autofs_paths()
    results: list[dict[str, Any]] = []
    for current_dir, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in sorted(dirnames) if not _is_blocked_by_autofs(os.path.join(current_dir, d), autofs_pts)
        ]
        for name in dirnames + sorted(filenames):
            if q in name.lower():
                results.append(_entry_metadata(Path(current_dir) / name))
                if len(results) >= limit:
                    return results
    return results


def make_directory(parent_path: str, name: str) -> dict[str, Any]:
    """Create a new subdirectory inside parent_path."""
    clean = Path(name.strip()).name
    if not clean or clean in {".", ".."}:
        raise ValueError("Nama folder tidak valid.")
    parent = resolve_safe_path(parent_path)
    target = resolve_safe_path(str(parent / clean))
    target.mkdir(parents=False, exist_ok=False)
    return _entry_metadata(target)


def create_empty_file(parent_path: str, name: str) -> dict[str, Any]:
    """Create a new empty file inside parent_path."""
    clean = Path(name.strip()).name
    if not clean or clean in {".", ".."}:
        raise ValueError("Nama file tidak valid.")
    parent = resolve_safe_path(parent_path)
    target = resolve_safe_path(str(parent / clean))
    if target.exists():
        raise FileExistsError("File sudah ada.")
    target.write_text("", encoding="utf-8")
    return _entry_metadata(target)


def read_text_content(file_path: str) -> dict[str, Any]:
    """Read UTF-8 text content for inline editor."""
    target = resolve_safe_path(file_path)
    if not target.is_file():
        raise FileNotFoundError("File tidak ditemukan.")
    size = target.stat().st_size
    if size > MAX_TEXT_EDIT_BYTES:
        raise ValueError("Ukuran file terlalu besar untuk editor teks (maks 2 MB).")
    content = target.read_text(encoding="utf-8", errors="replace")
    return {"path": str(target), "name": target.name, "content": content, "size": size}


def write_text_content(file_path: str, content: str) -> dict[str, Any]:
    """Save edited UTF-8 text content."""
    target = resolve_safe_path(file_path)
    if target.is_dir():
        raise IsADirectoryError("Target adalah folder.")
    target.write_text(content, encoding="utf-8")
    return _entry_metadata(target)


def _ratio_to_float(val: Any) -> float | None:
    try:
        if hasattr(val, "numerator") and hasattr(val, "denominator"):
            return float(val.numerator) / float(val.denominator) if val.denominator else None
        if isinstance(val, (tuple, list)) and len(val) == 2:
            return float(val[0]) / float(val[1]) if val[1] else None
        return float(val)
    except Exception:
        return None


def _gps_to_decimal(coords: Any, ref: str) -> float | None:
    try:
        if not coords or len(coords) < 3:
            return None
        d = _ratio_to_float(coords[0])
        m = _ratio_to_float(coords[1])
        s = _ratio_to_float(coords[2])
        if d is None or m is None or s is None:
            return None
        dec = d + m / 60.0 + s / 3600.0
        if str(ref).upper() in {"S", "W"}:
            dec = -dec
        return round(dec, 6)
    except Exception:
        return None


def get_media_metadata(target_path: str) -> dict[str, Any]:
    """Extract image EXIF / dimensions and video stream metadata safely."""
    resolved = resolve_safe_path(target_path)
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError("File tidak ditemukan.")

    info = _entry_metadata(resolved)
    cat = info["category"]

    if cat == "image":
        img_meta: dict[str, Any] = {"exif": {}}
        try:
            from PIL import ExifTags, Image

            with Image.open(resolved) as img:
                w, h = img.size
                img_meta["width"] = w
                img_meta["height"] = h
                img_meta["format"] = img.format or info["ext"].lstrip(".").upper()
                img_meta["mode"] = img.mode
                if w and h:
                    img_meta["megapixels"] = round((w * h) / 1_000_000, 2)

                raw_exif = img.getexif() if hasattr(img, "getexif") else None
                exif_out: dict[str, Any] = {}
                if raw_exif:
                    tag_lookup = ExifTags.TAGS
                    flat: dict[str, Any] = {}
                    for tag_id, val in raw_exif.items():
                        tag_name = tag_lookup.get(tag_id, str(tag_id))
                        flat[tag_name] = val
                    if hasattr(raw_exif, "get_ifd"):
                        try:
                            for sub_id, val in raw_exif.get_ifd(0x8769).items():
                                sub_name = tag_lookup.get(sub_id, str(sub_id))
                                flat.setdefault(sub_name, val)
                        except Exception:
                            pass
                        try:
                            gps_ifd = raw_exif.get_ifd(0x8825)
                            if gps_ifd:
                                gps_tags = {ExifTags.GPSTAGS.get(k, str(k)): v for k, v in gps_ifd.items()}
                                lat = _gps_to_decimal(gps_tags.get("GPSLatitude"), gps_tags.get("GPSLatitudeRef", "N"))
                                lon = _gps_to_decimal(gps_tags.get("GPSLongitude"), gps_tags.get("GPSLongitudeRef", "E"))
                                if lat is not None and lon is not None:
                                    exif_out["gps"] = f"{lat}, {lon}"
                        except Exception:
                            pass

                    make = str(flat.get("Make") or "").strip()
                    model = str(flat.get("Model") or "").strip()
                    camera = model if (make and make.lower() in model.lower()) else f"{make} {model}".strip()
                    if camera:
                        exif_out["camera"] = camera
                    if flat.get("LensModel"):
                        exif_out["lens"] = str(flat["LensModel"]).strip()
                    dt = flat.get("DateTimeOriginal") or flat.get("DateTimeDigitized") or flat.get("DateTime")
                    if dt:
                        exif_out["taken_at"] = str(dt).strip()
                    exp = _ratio_to_float(flat.get("ExposureTime"))
                    if exp and exp > 0:
                        exif_out["exposure"] = f"1/{round(1 / exp)} s" if exp < 1 else f"{round(exp, 2)} s"
                    fn = _ratio_to_float(flat.get("FNumber"))
                    if fn and fn > 0:
                        exif_out["aperture"] = f"f/{round(fn, 1)}"
                    iso = flat.get("ISOSpeedRatings") or flat.get("PhotographicSensitivity")
                    if iso:
                        iso_val = iso[0] if isinstance(iso, (tuple, list)) and iso else iso
                        exif_out["iso"] = f"ISO {iso_val}"
                    fl = _ratio_to_float(flat.get("FocalLength"))
                    if fl and fl > 0:
                        exif_out["focal_length"] = f"{round(fl, 1)} mm"
                    if flat.get("Software"):
                        exif_out["software"] = str(flat["Software"]).strip()
                img_meta["exif"] = exif_out
        except Exception:
            pass
        info["media"] = img_meta
        return info

    if cat == "video":
        vid_meta: dict[str, Any] = {}
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            try:
                res = subprocess.run(
                    [
                        ffprobe,
                        "-v",
                        "quiet",
                        "-print_format",
                        "json",
                        "-show_format",
                        "-show_streams",
                        str(resolved),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.strip():
                    probe = json.loads(res.stdout)
                    fmt = probe.get("format") or {}
                    if fmt.get("duration"):
                        vid_meta["duration"] = round(float(fmt["duration"]), 2)
                    if fmt.get("bit_rate"):
                        vid_meta["bit_rate"] = int(fmt["bit_rate"])
                    for st in probe.get("streams") or []:
                        if st.get("codec_type") == "video" and "video_codec" not in vid_meta:
                            vid_meta["video_codec"] = st.get("codec_name", "").upper()
                            vid_meta["width"] = st.get("width")
                            vid_meta["height"] = st.get("height")
                            fps_raw = str(st.get("r_frame_rate") or "")
                            if "/" in fps_raw:
                                num, den = fps_raw.split("/", 1)
                                if float(den or 0) > 0:
                                    vid_meta["fps"] = round(float(num) / float(den), 2)
                        elif st.get("codec_type") == "audio" and "audio_codec" not in vid_meta:
                            vid_meta["audio_codec"] = st.get("codec_name", "").upper()
            except Exception:
                pass
        info["media"] = vid_meta
        return info

    info["media"] = {}
    return info


def _sync_references_on_relocate(old_path: Path, new_path: Path) -> None:
    """Keep SMB shares and starred folder paths synchronized when folders move or rename."""
    from . import smb

    smb.relocate_shares_for_path(old_path, new_path)

    old_res = old_path.resolve()
    new_res = new_path.resolve()

    def _mutate(cfg: dict[str, Any]) -> None:
        for item in cfg.setdefault("starred_paths", []):
            raw = item.get("path")
            if not raw:
                continue
            sp = Path(raw).resolve()
            if sp == old_res:
                item["path"] = str(new_res)
                item["name"] = new_res.name or item["name"]
            elif old_res in sp.parents:
                item["path"] = str((new_res / sp.relative_to(old_res)).resolve())

    update_config(_mutate)


def _cleanup_references_on_delete(deleted_path: Path) -> None:
    """Remove orphaned SMB shares and starred entries when a folder is deleted."""
    from . import smb

    smb.remove_shares_for_path(deleted_path)
    del_res = deleted_path.resolve()

    def _mutate(cfg: dict[str, Any]) -> None:
        cfg["starred_paths"] = [
            s
            for s in cfg.get("starred_paths", [])
            if Path(s["path"]).resolve() != del_res and del_res not in Path(s["path"]).resolve().parents
        ]

    update_config(_mutate)


def rename_item(item_path: str, new_name: str) -> dict[str, Any]:
    """Rename a file or directory."""
    clean = Path(new_name.strip()).name
    if not clean or clean in {".", ".."}:
        raise ValueError("Nama baru tidak valid.")
    src = resolve_safe_path(item_path)
    dst = resolve_safe_path(str(src.parent / clean))
    if dst.exists():
        raise FileExistsError("Nama tujuan sudah ada.")
    was_dir = src.is_dir()
    src.rename(dst)
    if was_dir:
        _sync_references_on_relocate(src, dst)
    return _entry_metadata(dst)


def delete_items(paths: list[str]) -> int:
    """Delete multiple files or directories."""
    count = 0
    for p in paths:
        target = resolve_safe_path(p)
        if not target.exists():
            continue
        if any(target == Path(r["path"]).resolve() for r in get_allowed_roots()):
            raise PermissionError("Root penyimpanan tidak boleh dihapus.")
        if target.is_dir():
            shutil.rmtree(target)
            _cleanup_references_on_delete(target)
        else:
            target.unlink()
        count += 1
    return count


def _unique_destination(dest_dir: Path, name: str) -> Path:
    candidate = dest_dir / name
    if not candidate.exists():
        return candidate
    stem = Path(name).stem
    suffix = Path(name).suffix
    idx = 1
    while True:
        alt = dest_dir / f"{stem} ({idx}){suffix}"
        if not alt.exists():
            return alt
        idx += 1


def copy_or_move_items(paths: list[str], dest_dir_str: str, move: bool = False) -> list[dict[str, Any]]:
    """Copy or move files/directories into dest_dir."""
    dest_dir = resolve_safe_path(dest_dir_str)
    if not dest_dir.is_dir():
        raise NotADirectoryError("Folder tujuan tidak valid.")

    results: list[dict[str, Any]] = []
    for p in paths:
        src = resolve_safe_path(p)
        if not src.exists():
            continue
        if src.is_dir() and (dest_dir == src or src in dest_dir.parents):
            raise ValueError("Tidak dapat memindahkan/menyalin folder ke dalam dirinya sendiri.")
        dst = resolve_safe_path(str(_unique_destination(dest_dir, src.name)))
        if move:
            was_dir = src.is_dir()
            shutil.move(str(src), str(dst))
            if was_dir:
                _sync_references_on_relocate(src, dst)
        elif src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        results.append(_entry_metadata(dst))
    return results


def save_uploaded_files(dest_dir_str: str, files: list[Any], overwrite: bool = False) -> list[dict[str, Any]]:
    """Save uploaded FileStorage objects to dest_dir."""
    dest_dir = resolve_safe_path(dest_dir_str)
    if not dest_dir.is_dir():
        raise NotADirectoryError("Folder tujuan tidak ditemukan.")

    saved: list[dict[str, Any]] = []
    for f in files:
        if not f or not f.filename:
            continue
        filename = secure_filename(f.filename) or Path(f.filename).name
        if not filename:
            continue
        dst = resolve_safe_path(str(dest_dir / filename if overwrite else _unique_destination(dest_dir, filename)))
        f.save(str(dst))
        saved.append(_entry_metadata(dst))
    return saved


def create_temp_zip(paths: list[str]) -> str:
    """Create a temporary ZIP file containing selected files/directories."""
    resolved_items = [resolve_safe_path(p) for p in paths]
    fd, tmp_zip = tempfile.mkstemp(prefix="neospace_", suffix=".zip")
    os.close(fd)
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in resolved_items:
            if not item.exists():
                continue
            if item.is_file():
                zf.write(item, arcname=item.name)
            elif item.is_dir():
                base_parent = item.parent
                for root_dir, _, filenames in os.walk(item):
                    rd = Path(root_dir)
                    if not filenames and not any(rd.iterdir()):
                        zf.write(rd, arcname=str(rd.relative_to(base_parent)))
                    for fname in filenames:
                        fpath = rd / fname
                        zf.write(fpath, arcname=str(fpath.relative_to(base_parent)))
    return tmp_zip


def compress_to_zip(paths: list[str], archive_name: str, dest_dir_str: str) -> dict[str, Any]:
    """Compress selected paths into a ZIP archive inside dest_dir."""
    dest_dir = resolve_safe_path(dest_dir_str)
    clean_name = Path(archive_name.strip() or "archive.zip").name
    if not clean_name.lower().endswith(".zip"):
        clean_name += ".zip"
    target = resolve_safe_path(str(_unique_destination(dest_dir, clean_name)))
    tmp_zip = create_temp_zip(paths)
    shutil.move(tmp_zip, str(target))
    return _entry_metadata(target)


def extract_zip(archive_path: str, dest_dir_str: str | None = None) -> dict[str, Any]:
    """Safely extract a ZIP archive preventing path traversal (Zip Slip)."""
    src = resolve_safe_path(archive_path)
    if not src.is_file():
        raise FileNotFoundError("File arsip tidak ditemukan.")
    base_dest = resolve_safe_path(dest_dir_str) if dest_dir_str else src.parent
    extract_dir = resolve_safe_path(str(_unique_destination(base_dest, src.stem)))
    extract_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(src, "r") as zf:
        for member in zf.infolist():
            member_target = (extract_dir / member.filename).resolve()
            if extract_dir != member_target and extract_dir not in member_target.parents:
                raise PermissionError("Arsip berisi path berbahaya.")
        zf.extractall(extract_dir)
    return _entry_metadata(extract_dir)
