"""NeoSpace - Main Flask Application & REST API."""

from __future__ import annotations

import io
import os
import secrets
from pathlib import Path
from typing import Any


def _load_dotenv() -> None:
    """Load key=value pairs from .env file if present without overriding existing env."""
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


_load_dotenv()

from flask import Flask, jsonify, render_template, request, send_file, send_from_directory
from werkzeug.utils import secure_filename

from casabox import auth, cloud, docker_mgr, filemanager, smb, system, terminal_mgr, updater
from casabox.config import (
    AVATARS_DIR,
    BUILTIN_WALLPAPERS,
    WALLPAPERS_DIR,
    ensure_directories,
    load_config,
    update_config,
)


def _compute_asset_version() -> str:
    """Compute a compact cache-busting tag from static JS/CSS mtimes."""
    static_dir = Path(__file__).resolve().parent / "static"
    latest = 0
    for ext in ("*.js", "*.css"):
        for f in static_dir.rglob(ext):
            try:
                latest = max(latest, int(f.stat().st_mtime))
            except OSError:
                continue
    return str(latest or 1)


def create_app() -> Flask:
    """Create and configure the NeoSpace Flask application."""
    ensure_directories()
    system.start_usb_automount_worker()
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024 * 1024  # 2 GB max upload
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    asset_ver = _compute_asset_version()

    @app.after_request
    def _prevent_stale_ui_cache(resp):
        p = request.path or ""
        if p == "/" or p.endswith((".js", ".css", ".html")):
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            resp.headers["Pragma"] = "no-cache"
        return resp

    # ---- Pages & Media ----
    @app.get("/")
    def index():
        return render_template("index.html", asset_ver=asset_ver)

    @app.get("/wallpapers/<path:filename>")
    def serve_custom_wallpaper(filename: str):
        return send_from_directory(WALLPAPERS_DIR, filename)

    @app.get("/avatars/<path:filename>")
    def serve_avatar(filename: str):
        return send_from_directory(AVATARS_DIR, filename)

    # ---- Auth & Profile ----
    @app.get("/api/auth/status")
    def api_auth_status():
        cfg = load_config()
        ok, info = auth.is_authenticated(request)
        return jsonify(
            {
                "ok": True,
                "authenticated": ok,
                "auth_enabled": cfg["auth"].get("enabled", True),
                "setup_required": not cfg["auth"].get("setup_completed", False),
                "username": info.get("sub") if ok else "",
                "display_name": cfg["auth"].get("display_name", "Aghisna") if ok else "",
                "avatar_url": cfg["auth"].get("avatar_url", "") if ok else "",
            }
        )

    @app.post("/api/auth/setup")
    def api_auth_setup():
        data = request.get_json(silent=True) or {}
        try:
            cfg = auth.complete_initial_setup(data.get("username", "Majalengka"), data.get("password", ""))
            token = auth.create_token(cfg["auth"]["username"], cfg["secret_key"])
            resp = jsonify(
                {
                    "ok": True,
                    "username": cfg["auth"]["username"],
                    "display_name": cfg["auth"].get("display_name", "Aghisna"),
                    "token": token,
                }
            )
            resp.set_cookie(auth.COOKIE_NAME, token, httponly=True, samesite="Lax", max_age=auth.TOKEN_TTL_HOURS * 3600)
            return resp
        except (ValueError, PermissionError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/auth/login")
    def api_auth_login():
        data = request.get_json(silent=True) or {}
        cfg = load_config()
        if not cfg["auth"].get("setup_completed", False):
            return jsonify({"ok": False, "error": "Setup awal belum dilakukan.", "setup_required": True}), 400
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
        if username != cfg["auth"].get("username") or not auth.verify_password(
            password, cfg["auth"].get("password_hash", "")
        ):
            return jsonify({"ok": False, "error": "Username atau password salah."}), 401

        token = auth.create_token(username, cfg["secret_key"])
        resp = jsonify(
            {
                "ok": True,
                "username": username,
                "display_name": cfg["auth"].get("display_name", "Aghisna"),
                "avatar_url": cfg["auth"].get("avatar_url", ""),
                "token": token,
            }
        )
        resp.set_cookie(auth.COOKIE_NAME, token, httponly=True, samesite="Lax", max_age=auth.TOKEN_TTL_HOURS * 3600)
        return resp

    @app.post("/api/auth/logout")
    def api_auth_logout():
        resp = jsonify({"ok": True})
        resp.delete_cookie(auth.COOKIE_NAME)
        return resp

    @app.post("/api/auth/change-password")
    @auth.require_auth
    def api_auth_change_password():
        data = request.get_json(silent=True) or {}
        try:
            cfg = auth.change_admin_credentials(
                data.get("current_password", ""),
                data.get("new_username"),
                data.get("new_password"),
            )
            return jsonify({"ok": True, "username": cfg["auth"]["username"]})
        except (ValueError, PermissionError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.put("/api/auth/profile")
    @auth.require_auth
    def api_auth_update_profile():
        data = request.get_json(silent=True) or {}
        cfg = auth.update_user_profile(display_name=data.get("display_name"))
        return jsonify(
            {
                "ok": True,
                "display_name": cfg["auth"].get("display_name", "Aghisna"),
                "avatar_url": cfg["auth"].get("avatar_url", ""),
            }
        )

    @app.post("/api/auth/avatar")
    @auth.require_auth
    def api_auth_upload_avatar():
        file = request.files.get("file")
        if not file or not file.filename:
            return jsonify({"ok": False, "error": "Pilih foto profil."}), 400
        ext = Path(file.filename).suffix.lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            return jsonify({"ok": False, "error": "Format foto harus PNG, JPG, WebP, atau GIF."}), 400

        # Remove older custom avatars to save STB storage
        for old in AVATARS_DIR.iterdir():
            if old.is_file():
                old.unlink(missing_ok=True)

        filename = f"avatar-{secrets.token_hex(5)}{ext}"
        dst = AVATARS_DIR / filename
        file.save(str(dst))
        url = f"/avatars/{filename}"
        auth.update_user_profile(avatar_url=url)
        return jsonify({"ok": True, "avatar_url": url})

    @app.delete("/api/auth/avatar")
    @auth.require_auth
    def api_auth_delete_avatar():
        for old in AVATARS_DIR.iterdir():
            if old.is_file():
                old.unlink(missing_ok=True)
        auth.update_user_profile(avatar_url="")
        return jsonify({"ok": True, "avatar_url": ""})

    # ---- UI Settings & Wallpapers ----
    @app.get("/api/settings")
    @auth.require_auth
    def api_get_settings():
        cfg = load_config()
        custom_walls = []
        for f in sorted(WALLPAPERS_DIR.iterdir()):
            if f.is_file() and f.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"}:
                custom_walls.append(
                    {
                        "id": f.stem,
                        "name": f.name,
                        "url": f"/wallpapers/{f.name}",
                        "type": "custom",
                    }
                )
        return jsonify(
            {
                "ok": True,
                "ui": cfg.get("ui", {}),
                "wallpapers": BUILTIN_WALLPAPERS + custom_walls,
            }
        )

    @app.put("/api/settings")
    @auth.require_auth
    def api_update_settings():
        data = request.get_json(silent=True) or {}
        allowed_keys = {
            "device_name",
            "wallpaper_mode",
            "wallpaper",
            "wallpaper_blur",
            "wallpaper_dim",
            "card_blur",
            "auto_mount_usb",
            "clock_24h",
            "clock_seconds",
            "show_clock_widget",
            "show_system_widget",
            "show_smb_widget",
            "show_weather",
            "weather_city",
            "language",
        }

        def _mutate(cfg: dict[str, Any]) -> None:
            ui = cfg.setdefault("ui", {})
            for k in allowed_keys:
                if k in data:
                    ui[k] = data[k]

        updated = update_config(_mutate)
        if data.get("auto_mount_usb") is True:
            try:
                system.auto_mount_usb_partitions()
            except Exception:
                pass
        return jsonify({"ok": True, "ui": updated["ui"]})

    @app.get("/api/wallpapers/bing")
    @auth.require_auth
    def api_bing_wallpaper():
        idx_raw = request.args.get("idx")
        idx = int(idx_raw) if (idx_raw and idx_raw.isdigit()) else None
        return jsonify(system.get_bing_wallpaper(pick_index=idx))

    @app.post("/api/wallpapers/upload")
    @auth.require_auth
    def api_upload_wallpaper():
        file = request.files.get("file")
        if not file or not file.filename:
            return jsonify({"ok": False, "error": "Pilih file gambar wallpaper."}), 400
        ext = Path(file.filename).suffix.lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"}:
            return jsonify({"ok": False, "error": "Format wallpaper harus PNG, JPG, WebP, GIF, atau SVG."}), 400

        safe_stem = secure_filename(Path(file.filename).stem) or "wallpaper"
        filename = f"{safe_stem}-{secrets.token_hex(4)}{ext}"
        dst = WALLPAPERS_DIR / filename
        file.save(str(dst))
        url = f"/wallpapers/{filename}"

        def _mutate(cfg: dict[str, Any]) -> None:
            cfg["ui"]["wallpaper"] = url
            cfg["ui"]["wallpaper_mode"] = "custom"

        update_config(_mutate)
        return jsonify({"ok": True, "url": url, "name": filename})

    @app.delete("/api/wallpapers/<path:filename>")
    @auth.require_auth
    def api_delete_wallpaper(filename: str):
        safe = Path(filename).name
        target = WALLPAPERS_DIR / safe
        if target.exists() and target.is_file():
            target.unlink()
        return jsonify({"ok": True})

    # ---- System Telemetry & Power ----
    @app.get("/api/system/overview")
    @auth.require_auth
    def api_system_overview():
        return jsonify({"ok": True, "system": system.get_system_overview()})

    @app.get("/api/system/weather")
    @auth.require_auth
    def api_system_weather():
        cfg = load_config()
        ui = cfg.get("ui", {})
        if ui.get("show_weather", True) is False:
            return jsonify({"ok": True, "weather": {"available": False, "disabled": True}})
        wx = system.get_weather_info(
            city=ui.get("weather_city", "Jakarta"),
            lat=float(ui.get("weather_lat", -6.2088)),
            lon=float(ui.get("weather_lon", 106.8456)),
        )
        return jsonify({"ok": True, "weather": wx})

    @app.post("/api/system/power")
    @auth.require_auth
    def api_system_power():
        data = request.get_json(silent=True) or {}
        try:
            res = system.trigger_power_action(data.get("action", ""))
            return jsonify({"ok": True, **res})
        except (ValueError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/system/update/check")
    @auth.require_auth
    def api_system_update_check():
        return jsonify(updater.check_github_update())

    @app.post("/api/system/update/apply")
    @auth.require_auth
    def api_system_update_apply():
        try:
            res = updater.apply_github_update()
            status = 200 if res.get("ok") else 400
            return jsonify(res), status
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    # ---- File Manager ----
    @app.get("/api/files/roots")
    @auth.require_auth
    def api_files_roots():
        cfg = load_config()
        all_roots = filemanager.get_allowed_roots()
        user_folders = [r for r in all_roots if r.get("kind") == "user"] or filemanager.ensure_user_folders()
        ext_roots = [r for r in all_roots if r.get("kind") == "external"]
        return jsonify(
            {
                "ok": True,
                "user_folders": user_folders,
                "roots": ext_roots,
                "all_roots": all_roots,
                "starred": cfg.get("starred_paths", []),
                "clouds": cloud.list_cloud_remotes(),
                "disks": system.list_storage_disks(),
                "unmounted_disks": system.list_unmounted_partitions(),
            }
        )

    @app.get("/api/storage/overview")
    @auth.require_auth
    def api_storage_overview():
        cfg = load_config()
        return jsonify(
            {
                "ok": True,
                "disks": system.list_storage_disks(),
                "unmounted_disks": system.list_unmounted_partitions(),
                "drives": system.list_physical_drives(),
                "auto_mount_usb": bool(cfg.get("ui", {}).get("auto_mount_usb", False)),
            }
        )

    @app.post("/api/storage/mount")
    @auth.require_auth
    def api_storage_mount():
        data = request.get_json(silent=True) or {}
        try:
            res = system.mount_partition(data.get("device", ""))
            return jsonify({"ok": True, **res})
        except (ValueError, PermissionError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/storage/unmount")
    @auth.require_auth
    def api_storage_unmount():
        data = request.get_json(silent=True) or {}
        try:
            res = system.unmount_partition(data.get("mountpoint", ""))
            return jsonify({"ok": True, **res})
        except (ValueError, PermissionError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/storage/format")
    @auth.require_auth
    def api_storage_format():
        data = request.get_json(silent=True) or {}
        try:
            res = system.format_partition(
                data.get("device", ""),
                data.get("fstype", ""),
                label=data.get("label", ""),
                remount=bool(data.get("remount", True)),
            )
            return jsonify({"ok": True, **res})
        except (ValueError, PermissionError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/roots")
    @auth.require_auth
    def api_files_add_root():
        data = request.get_json(silent=True) or {}
        try:
            root = filemanager.add_storage_root(data.get("name", ""), data.get("path", ""))
            return jsonify({"ok": True, "root": root})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/starred")
    @auth.require_auth
    def api_files_toggle_starred():
        data = request.get_json(silent=True) or {}
        try:
            target = str(filemanager.resolve_safe_path(data.get("path", "")))
            name = (data.get("name") or Path(target).name or target).strip()

            def _mutate(cfg: dict[str, Any]) -> None:
                starred = cfg.setdefault("starred_paths", [])
                existing_idx = next((i for i, x in enumerate(starred) if x.get("path") == target), None)
                if existing_idx is not None:
                    starred.pop(existing_idx)
                else:
                    starred.append({"name": name, "path": target})

            updated = update_config(_mutate)
            return jsonify({"ok": True, "starred": updated.get("starred_paths", [])})
        except PermissionError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/files/list")
    @auth.require_auth
    def api_files_list():
        try:
            res = filemanager.list_directory(request.args.get("path"))
            return jsonify({"ok": True, **res})
        except (PermissionError, FileNotFoundError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/files/search")
    @auth.require_auth
    def api_files_search():
        try:
            items = filemanager.search_files(request.args.get("path"), request.args.get("q", ""))
            return jsonify({"ok": True, "items": items})
        except PermissionError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/mkdir")
    @auth.require_auth
    def api_files_mkdir():
        data = request.get_json(silent=True) or {}
        try:
            item = filemanager.make_directory(data.get("path", ""), data.get("name", ""))
            return jsonify({"ok": True, "item": item})
        except (ValueError, PermissionError, FileExistsError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/newfile")
    @auth.require_auth
    def api_files_newfile():
        data = request.get_json(silent=True) or {}
        try:
            item = filemanager.create_empty_file(data.get("path", ""), data.get("name", ""))
            return jsonify({"ok": True, "item": item})
        except (ValueError, PermissionError, FileExistsError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/files/read")
    @auth.require_auth
    def api_files_read():
        try:
            data = filemanager.read_text_content(request.args.get("path", ""))
            return jsonify({"ok": True, **data})
        except (ValueError, PermissionError, FileNotFoundError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/files/media-info")
    @auth.require_auth
    def api_files_media_info():
        try:
            data = filemanager.get_media_metadata(request.args.get("path", ""))
            return jsonify({"ok": True, "media_info": data})
        except (ValueError, PermissionError, FileNotFoundError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.put("/api/files/write")
    @auth.require_auth
    def api_files_write():
        data = request.get_json(silent=True) or {}
        try:
            item = filemanager.write_text_content(data.get("path", ""), data.get("content", ""))
            return jsonify({"ok": True, "item": item})
        except (ValueError, PermissionError, IsADirectoryError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/rename")
    @auth.require_auth
    def api_files_rename():
        data = request.get_json(silent=True) or {}
        try:
            item = filemanager.rename_item(data.get("path", ""), data.get("new_name", ""))
            return jsonify({"ok": True, "item": item})
        except (ValueError, PermissionError, FileExistsError, FileNotFoundError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/copy-move")
    @auth.require_auth
    def api_files_copy_move():
        data = request.get_json(silent=True) or {}
        try:
            items = filemanager.copy_or_move_items(
                data.get("paths", []),
                data.get("dest", ""),
                move=bool(data.get("move", False)),
            )
            return jsonify({"ok": True, "items": items})
        except (ValueError, PermissionError, NotADirectoryError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/delete")
    @auth.require_auth
    def api_files_delete():
        data = request.get_json(silent=True) or {}
        try:
            count = filemanager.delete_items(data.get("paths", []))
            return jsonify({"ok": True, "deleted": count})
        except PermissionError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/upload")
    @auth.require_auth
    def api_files_upload():
        dest = request.form.get("path", "")
        overwrite = request.form.get("overwrite") == "true"
        uploaded = request.files.getlist("files")
        try:
            saved = filemanager.save_uploaded_files(dest, uploaded, overwrite=overwrite)
            return jsonify({"ok": True, "items": saved})
        except (PermissionError, NotADirectoryError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/files/download")
    @auth.require_auth
    def api_files_download():
        try:
            target = filemanager.resolve_safe_path(request.args.get("path"))
            inline = request.args.get("inline") == "1"
            if target.is_dir():
                tmp_zip = filemanager.create_temp_zip([str(target)])
                return send_file(tmp_zip, as_attachment=True, download_name=f"{target.name}.zip")
            return send_file(target, as_attachment=not inline, download_name=target.name, conditional=True)
        except (PermissionError, FileNotFoundError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/download-zip")
    @auth.require_auth
    def api_files_download_zip():
        data = request.get_json(silent=True) or {}
        try:
            tmp_zip = filemanager.create_temp_zip(data.get("paths", []))
            return send_file(tmp_zip, as_attachment=True, download_name="neospace-files.zip")
        except PermissionError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/compress")
    @auth.require_auth
    def api_files_compress():
        data = request.get_json(silent=True) or {}
        try:
            item = filemanager.compress_to_zip(
                data.get("paths", []),
                data.get("name", "archive.zip"),
                data.get("dest", ""),
            )
            return jsonify({"ok": True, "item": item})
        except (PermissionError, ValueError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/files/extract")
    @auth.require_auth
    def api_files_extract():
        data = request.get_json(silent=True) or {}
        try:
            item = filemanager.extract_zip(data.get("path", ""), data.get("dest"))
            return jsonify({"ok": True, "item": item})
        except (PermissionError, FileNotFoundError, Exception) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    # ---- Cloud Storage ----
    @app.get("/api/cloud/remotes")
    @auth.require_auth
    def api_cloud_list():
        return jsonify({"ok": True, "remotes": cloud.list_cloud_remotes(), "rclone_available": cloud.rclone_available()})

    @app.post("/api/cloud/remotes")
    @auth.require_auth
    def api_cloud_add():
        data = request.get_json(silent=True) or {}
        try:
            remote = cloud.add_cloud_remote(data)
            return jsonify({"ok": True, "remote": remote})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.delete("/api/cloud/remotes/<remote_id>")
    @auth.require_auth
    def api_cloud_delete(remote_id: str):
        cloud.delete_cloud_remote(remote_id)
        return jsonify({"ok": True})

    @app.get("/api/cloud/remotes/<remote_id>/list")
    @auth.require_auth
    def api_cloud_browse(remote_id: str):
        try:
            res = cloud.list_cloud_directory(remote_id, request.args.get("path", ""))
            return jsonify({"ok": True, **res})
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/cloud/remotes/<remote_id>/download")
    @auth.require_auth
    def api_cloud_download(remote_id: str):
        try:
            raw, fname, mime = cloud.download_cloud_file(remote_id, request.args.get("item_id", ""))
            return send_file(io.BytesIO(raw), as_attachment=True, download_name=fname, mimetype=mime)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    # ---- SMB Share Manager ----
    @app.get("/api/smb/shares")
    @auth.require_auth
    def api_smb_list():
        return jsonify({"ok": True, **smb.list_shares()})

    @app.post("/api/smb/shares")
    @auth.require_auth
    def api_smb_create():
        data = request.get_json(silent=True) or {}
        try:
            res = smb.upsert_share(data)
            return jsonify({"ok": True, **res})
        except (ValueError, PermissionError, FileNotFoundError, NotADirectoryError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.put("/api/smb/shares/<share_id>")
    @auth.require_auth
    def api_smb_update(share_id: str):
        data = request.get_json(silent=True) or {}
        try:
            res = smb.upsert_share(data, share_id=share_id)
            return jsonify({"ok": True, **res})
        except (ValueError, PermissionError, FileNotFoundError, NotADirectoryError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.delete("/api/smb/shares/<share_id>")
    @auth.require_auth
    def api_smb_delete(share_id: str):
        try:
            res = smb.delete_share(share_id)
            return jsonify({"ok": True, **res})
        except RuntimeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    # ---- Docker Manager ----
    @app.get("/api/docker/overview")
    @auth.require_auth
    def api_docker_overview():
        try:
            data = docker_mgr.list_containers()
            stacks = docker_mgr.list_compose_stacks()
            return jsonify({"ok": True, **data, "stacks": stacks})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.post("/api/docker/containers/<cid>/<action>")
    @auth.require_auth
    def api_docker_container_action(cid: str, action: str):
        try:
            return jsonify(docker_mgr.container_action(cid, action))
        except (ValueError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/docker/containers/<cid>/logs")
    @auth.require_auth
    def api_docker_container_logs(cid: str):
        try:
            tail = int(request.args.get("tail", 200))
            return jsonify({"ok": True, "logs": docker_mgr.get_container_logs(cid, tail=tail)})
        except RuntimeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/docker/containers/<cid>/stats")
    @auth.require_auth
    def api_docker_container_stats(cid: str):
        try:
            return jsonify({"ok": True, "stats": docker_mgr.get_container_stats(cid)})
        except RuntimeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/docker/deploy/custom")
    @auth.require_auth
    def api_docker_deploy_custom():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(docker_mgr.deploy_custom_container(data))
        except (ValueError, RuntimeError, FileNotFoundError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/docker/deploy/compose")
    @auth.require_auth
    def api_docker_deploy_compose():
        data = request.get_json(silent=True) or {}
        try:
            res = docker_mgr.deploy_compose_stack(
                data.get("name", ""),
                data.get("yaml", ""),
                run_up=bool(data.get("run_up", True)),
                app_meta=data.get("app"),
            )
            return jsonify(res)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/docker/stacks/<name>/<action>")
    @auth.require_auth
    def api_docker_stack_action(name: str, action: str):
        try:
            return jsonify(docker_mgr.stack_action(name, action))
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/docker/apps/meta")
    @auth.require_auth
    def api_docker_app_meta():
        data = request.get_json(silent=True) or {}
        try:
            app_entry = docker_mgr.save_app_metadata(data)
            return jsonify({"ok": True, "app": app_entry})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/docker/resources")
    @auth.require_auth
    def api_docker_resources():
        try:
            images = docker_mgr.list_images()
            vn = docker_mgr.list_volumes_and_networks()
            return jsonify({"ok": True, "images": images, **vn})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/docker/images/pull")
    @auth.require_auth
    def api_docker_pull_image():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(docker_mgr.pull_image(data.get("image", "")))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.delete("/api/docker/images/<path:image_id>")
    @auth.require_auth
    def api_docker_delete_image(image_id: str):
        try:
            return jsonify(docker_mgr.remove_image(image_id))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/docker/prune")
    @auth.require_auth
    def api_docker_prune():
        try:
            return jsonify({"ok": True, "result": docker_mgr.prune_docker()})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    # ---- Host Linux Terminal ----
    def _term_owner() -> str:
        _, payload = auth.is_authenticated(request)
        return str((payload or {}).get("sub") or "admin")

    @app.post("/api/terminal/login")
    @auth.require_auth
    def api_terminal_login():
        data = request.get_json(silent=True) or {}
        try:
            sess = terminal_mgr.create_terminal_session(
                username=data.get("username", ""),
                password=data.get("password", ""),
                owner=_term_owner(),
                cols=int(data.get("cols") or 96),
                rows=int(data.get("rows") or 26),
            )
            return jsonify({"ok": True, **sess})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except PermissionError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 401
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.get("/api/terminal/output")
    @auth.require_auth
    def api_terminal_output():
        sid = request.args.get("session_id", "").strip()
        try:
            cursor = int(request.args.get("cursor") or 0)
            res = terminal_mgr.read_terminal_output(sid, _term_owner(), cursor=cursor)
            return jsonify({"ok": True, **res})
        except KeyError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404

    @app.post("/api/terminal/input")
    @auth.require_auth
    def api_terminal_input():
        data = request.get_json(silent=True) or {}
        sid = (data.get("session_id") or "").strip()
        try:
            terminal_mgr.write_terminal_input(sid, _term_owner(), data.get("data", ""))
            return jsonify({"ok": True})
        except KeyError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404
        except RuntimeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    @app.post("/api/terminal/resize")
    @auth.require_auth
    def api_terminal_resize():
        data = request.get_json(silent=True) or {}
        sid = (data.get("session_id") or "").strip()
        try:
            terminal_mgr.resize_terminal(sid, _term_owner(), int(data.get("cols") or 96), int(data.get("rows") or 26))
            return jsonify({"ok": True})
        except KeyError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404

    @app.post("/api/terminal/close")
    @auth.require_auth
    def api_terminal_close():
        data = request.get_json(silent=True) or {}
        sid = (data.get("session_id") or "").strip()
        terminal_mgr.close_terminal_session(sid, _term_owner())
        return jsonify({"ok": True})

    return app


app = create_app()


if __name__ == "__main__":
    host = os.environ.get("NEOSPACE_HOST") or os.environ.get("CASALITE_HOST", "0.0.0.0")
    port = int(os.environ.get("NEOSPACE_PORT") or os.environ.get("CASALITE_PORT", "8080"))
    try:
        from waitress import serve

        serve(app, host=host, port=port, threads=16)
    except ImportError:
        app.run(host=host, port=port, threaded=True)
