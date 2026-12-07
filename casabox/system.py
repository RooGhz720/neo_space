"""System, Weather, & Armbian STB hardware telemetry helpers."""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import psutil

_NET_LOCK_STATE: dict[str, float] = {
    "ts": 0.0,
    "sent": 0.0,
    "recv": 0.0,
    "up_bps": 0.0,
    "down_bps": 0.0,
}

_LSBLK_CACHE: dict[str, Any] = {"ts": 0.0, "devices": []}
_LSBLK_CACHE_TTL = 2.0
_EJECTED_DEVICES: set[str] = set()
_AUTOMOUNT_STARTED = False

_WEATHER_CACHE: dict[str, Any] = {
    "ts": 0.0,
    "city": "",
    "data": None,
}
_BING_CACHE: dict[str, Any] = {
    "ts": 0.0,
    "images": [],
    "bag": [],
    "last_url": "",
    "expanding": False,
}
_BING_LOCK = threading.RLock()
_CPU_CACHE: dict[str, Any] = {"ts": 0.0, "pct": 0.0}

_WMO_CODE_MAP = {
    0: ("Cerah", "☀️"),
    1: ("Cerah Berawan", "🌤️"),
    2: ("Berawan Sebagian", "⛅"),
    3: ("Mendung", "☁️"),
    45: ("Berkabut", "🌫️"),
    48: ("Berkabut", "🌫️"),
    51: ("Gerimis Ringan", "🌦️"),
    53: ("Gerimis", "🌦️"),
    55: ("Gerimis Lebat", "🌧️"),
    61: ("Hujan Ringan", "🌦️"),
    63: ("Hujan Sedang", "🌧️"),
    65: ("Hujan Lebat", "🌧️"),
    80: ("Hujan Lokal", "🌦️"),
    81: ("Hujan Deras", "🌧️"),
    95: ("Hujan Petir", "⛈️"),
}


def get_primary_ip() -> str:
    """Best-effort detection of the primary LAN IPv4 address."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"


def read_soc_temperature() -> float | None:
    """Read SoC/CPU temperature in Celsius (supports Armbian /sys/class/thermal)."""
    thermal_base = Path("/sys/class/thermal")
    if thermal_base.exists():
        for zone in sorted(thermal_base.glob("thermal_zone*/temp")):
            try:
                raw = zone.read_text(encoding="utf-8").strip()
                val = float(raw)
                if val > 200:
                    val /= 1000.0
                if 0 < val < 150:
                    return round(val, 1)
            except (OSError, ValueError):
                continue

    if hasattr(psutil, "sensors_temperatures"):
        try:
            temps = psutil.sensors_temperatures()
            for entries in (temps or {}).values():
                for entry in entries:
                    if entry.current and 0 < entry.current < 150:
                        return round(float(entry.current), 1)
        except Exception:
            pass
    return None


def _compute_network_rates() -> dict[str, Any]:
    now = time.monotonic()
    try:
        counters = psutil.net_io_counters()
        sent = float(counters.bytes_sent) if counters else 0.0
        recv = float(counters.bytes_recv) if counters else 0.0
    except Exception:
        sent = 0.0
        recv = 0.0

    prev_ts = _NET_LOCK_STATE["ts"]
    if prev_ts > 0 and now > prev_ts:
        dt_sec = now - prev_ts
        up_bps = max(0.0, (sent - _NET_LOCK_STATE["sent"]) / dt_sec)
        down_bps = max(0.0, (recv - _NET_LOCK_STATE["recv"]) / dt_sec)
    else:
        up_bps = 0.0
        down_bps = 0.0

    _NET_LOCK_STATE.update(
        {"ts": now, "sent": sent, "recv": recv, "up_bps": up_bps, "down_bps": down_bps}
    )

    # Detect primary active interface name
    iface = "eth0"
    try:
        stats = psutil.net_if_stats()
        for name, st in stats.items():
            if st.isup and not name.lower().startswith(("lo", "docker", "veth", "br-")):
                iface = name
                break
    except Exception:
        pass

    return {
        "interface": iface,
        "bytes_sent": int(sent),
        "bytes_recv": int(recv),
        "up_bps": round(up_bps, 1),
        "down_bps": round(down_bps, 1),
    }


SUPPORTED_USB_FS = {
    "exfat",
    "vfat",
    "msdos",
    "fat",
    "fat16",
    "fat32",
    "ntfs",
    "ntfs3",
    "fuseblk",
    "ext4",
    "ext3",
    "ext2",
}


def _invalidate_lsblk_cache() -> None:
    _LSBLK_CACHE["ts"] = 0.0


def _lsblk_raw_devices() -> list[dict[str, Any]]:
    """Query block devices via lsblk -J on Linux (short 2s cache to keep navigation snappy)."""
    if os.name == "nt" or not shutil.which("lsblk"):
        return []
    now = time.monotonic()
    if (now - float(_LSBLK_CACHE["ts"])) < _LSBLK_CACHE_TTL:
        return list(_LSBLK_CACHE["devices"])
    try:
        res = subprocess.run(
            ["lsblk", "-J", "-b", "-o", "NAME,KNAME,PATH,SIZE,TYPE,MOUNTPOINT,FSTYPE,LABEL,MODEL,TRAN,RM,UUID"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []
        data = json.loads(res.stdout)
        devices = data.get("blockdevices", []) or []
        _LSBLK_CACHE["ts"] = now
        _LSBLK_CACHE["devices"] = devices
        return list(devices)
    except Exception:
        return []


def _lsblk_mount_metadata() -> dict[str, dict[str, Any]]:
    """Map mountpoint -> {label, model, tran, rm} via lsblk on Linux."""
    devices = _lsblk_raw_devices()
    if not devices:
        return {}

    mount_map: dict[str, dict[str, Any]] = {}

    def _walk(nodes: list[dict[str, Any]], parent_meta: dict[str, Any]) -> None:
        for node in nodes:
            cur_meta = {
                "model": node.get("model") or parent_meta.get("model") or "",
                "tran": (node.get("tran") or parent_meta.get("tran") or "").lower(),
                "rm": bool(node.get("rm") or parent_meta.get("rm")),
                "label": node.get("label") or "",
                "name": node.get("name") or "",
            }
            mp = node.get("mountpoint")
            if mp:
                mount_map[mp] = cur_meta
            if node.get("children"):
                _walk(node["children"], cur_meta)

    _walk(devices, {})
    return mount_map


def list_unmounted_partitions() -> list[dict[str, Any]]:
    """List unmounted external/HDD/USB partitions with exfat, fat16/32, ntfs, or ext4 filesystems."""
    devices = _lsblk_raw_devices()
    if not devices:
        return []

    results: list[dict[str, Any]] = []

    def _walk(nodes: list[dict[str, Any]], parent_meta: dict[str, Any]) -> None:
        for node in nodes:
            tran = (node.get("tran") or parent_meta.get("tran") or "").lower()
            rm = bool(node.get("rm") or parent_meta.get("rm"))
            model = str(node.get("model") or parent_meta.get("model") or "").strip()
            children = node.get("children") or []
            cur_meta = {"tran": tran, "rm": rm, "model": model}

            if children:
                _walk(children, cur_meta)
                continue

            mp = (node.get("mountpoint") or "").strip()
            fstype = (node.get("fstype") or "").strip().lower()
            ntype = (node.get("type") or "").strip().lower()
            if mp or ntype not in {"part", "disk"} or fstype not in SUPPORTED_USB_FS:
                continue

            # Include removable / USB devices and non-mounted external data partitions (exfat/vfat/msdos/ntfs/ext4)
            if not (tran == "usb" or rm or fstype in {"exfat", "vfat", "msdos", "fat16", "fat32", "ntfs", "ntfs3"} or tran in {"sata", "ata", "nvme", "mmc"}):
                continue

            dev_path = (node.get("path") or "").strip()
            if not dev_path and node.get("name"):
                dev_path = f"/dev/{node['name']}"
            if not dev_path:
                continue

            label = str(node.get("label") or "").strip()
            try:
                size_bytes = int(node.get("size") or 0)
            except (TypeError, ValueError):
                size_bytes = 0

            # Skip 1 KB MBR extended container partitions with no filesystem
            if size_bytes < 1024 * 1024 and not fstype and not mp:
                continue

            display_name = label or model or Path(dev_path).name
            results.append(
                {
                    "device": dev_path,
                    "name": display_name,
                    "label": label,
                    "model": model,
                    "fstype": fstype,
                    "size": size_bytes,
                    "tran": tran or ("usb" if rm else "disk"),
                    "kind": "external",
                    "mounted": False,
                }
            )

    _walk(devices, {})
    return results


def _sanitize_mount_name(raw_name: str, fallback: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in {"-", "_"}) else "_" for ch in (raw_name or "").strip())
    cleaned = cleaned.strip("_")
    return cleaned or fallback


def mount_partition(device_path: str) -> dict[str, Any]:
    """Mount an unmounted exfat, fat16/32 (vfat/msdos), ntfs, or ext4 partition under /media."""
    if os.name == "nt":
        raise RuntimeError("Mount/eject partisi HDD/USB hanya tersedia di Linux/STB.")
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        raise PermissionError("Layanan NeoSpace harus berjalan sebagai root untuk mount partisi.")

    target_dev = (device_path or "").strip()
    candidates = {item["device"]: item for item in list_unmounted_partitions()}
    if target_dev not in candidates:
        raise ValueError(f"Partisi tidak ditemukan atau sudah terpasang: {target_dev}")

    part = candidates[target_dev]
    fs = part["fstype"].lower()
    folder_base = _sanitize_mount_name(part.get("label") or Path(target_dev).name, Path(target_dev).name)
    mount_root = Path("/media")
    mount_root.mkdir(parents=True, exist_ok=True)
    mountpoint = mount_root / folder_base
    suffix = 1
    while mountpoint.exists() and any(mountpoint.iterdir()):
        mountpoint = mount_root / f"{folder_base}_{suffix}"
        suffix += 1
    mountpoint.mkdir(parents=True, exist_ok=True)

    attempts: list[list[str]] = []
    if fs in {"vfat", "msdos", "fat", "fat16", "fat32"}:
        actual_fs = "msdos" if fs == "fat16" or fs == "msdos" else "vfat"
        attempts.append(["mount", "-t", actual_fs, "-o", "rw,uid=0,gid=0,umask=000,iocharset=utf8", target_dev, str(mountpoint)])
        attempts.append(["mount", "-t", actual_fs, "-o", "rw,uid=0,gid=0,umask=000", target_dev, str(mountpoint)])
    elif fs == "exfat":
        attempts.append(["mount", "-t", "exfat", "-o", "rw,uid=0,gid=0,umask=000", target_dev, str(mountpoint)])
        if shutil.which("mount.exfat-fuse"):
            attempts.append(["mount.exfat-fuse", "-o", "rw,uid=0,gid=0,umask=000", target_dev, str(mountpoint)])
        attempts.append(["mount", target_dev, str(mountpoint)])
    elif fs in {"ntfs", "ntfs3", "fuseblk"}:
        attempts.append(["mount", "-t", "ntfs3", "-o", "rw,uid=0,gid=0,umask=000", target_dev, str(mountpoint)])
        if shutil.which("ntfs-3g"):
            attempts.append(["ntfs-3g", "-o", "rw,uid=0,gid=0,umask=000", target_dev, str(mountpoint)])
        attempts.append(["mount", "-t", "ntfs", "-o", "rw,uid=0,gid=0,umask=000", target_dev, str(mountpoint)])
    else:
        # ext4 / ext3 / ext2
        attempts.append(["mount", "-t", fs, "-o", "rw", target_dev, str(mountpoint)])
        attempts.append(["mount", target_dev, str(mountpoint)])

    last_err = ""
    for cmd in attempts:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode == 0:
            _invalidate_lsblk_cache()
            return {"device": target_dev, "mountpoint": str(mountpoint), "fstype": fs, "name": part["name"]}
        last_err = (res.stderr or res.stdout or "").strip()

    try:
        if mountpoint.exists() and not any(mountpoint.iterdir()):
            mountpoint.rmdir()
    except OSError:
        pass
    raise RuntimeError(last_err or f"Gagal mount {target_dev} ({fs}).")


def unmount_partition(mountpoint: str) -> dict[str, Any]:
    """Safely unmount an external drive mounted under /media or /mnt."""
    if os.name == "nt":
        raise RuntimeError("Unmount partisi hanya tersedia di Linux/STB.")
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        raise PermissionError("Layanan NeoSpace harus berjalan sebagai root untuk unmount partisi.")

    mp_str = str(Path(mountpoint).resolve())
    if not (mp_str.startswith("/media/") or mp_str.startswith("/mnt/")):
        raise PermissionError("Hanya perangkat eksternal di /media atau /mnt yang boleh dilepas.")

    # Track device so Auto Mount USB will not immediately remount an intentionally ejected drive
    try:
        for dev_node in list_physical_drives():
            if dev_node.get("mountpoint") == mp_str and dev_node.get("device"):
                _EJECTED_DEVICES.add(dev_node["device"])
    except Exception:
        pass

    subprocess.run(["sync"], capture_output=True, check=False)
    res = subprocess.run(["umount", mp_str], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "").strip() or f"Gagal melepas {mp_str} (sedang dipakai).")

    try:
        p = Path(mp_str)
        if p.exists() and p.is_dir() and not any(p.iterdir()):
            p.rmdir()
    except OSError:
        pass
    _invalidate_lsblk_cache()
    return {"mountpoint": mp_str, "unmounted": True}


def auto_mount_usb_partitions() -> list[dict[str, Any]]:
    """Mount any newly attached unmounted USB/removable partitions unless explicitly ejected."""
    if os.name == "nt":
        return []
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        return []

    unmounted = list_unmounted_partitions()
    # Prune ejected tracker once a device is physically unplugged
    all_dev_paths = {d["device"] for d in list_physical_drives()}
    _EJECTED_DEVICES.intersection_update(all_dev_paths)

    mounted_now: list[dict[str, Any]] = []
    for part in unmounted:
        dev = part.get("device", "")
        if not dev or dev in _EJECTED_DEVICES:
            continue
        if part.get("tran") != "usb" and part.get("fstype", "").lower() not in {"exfat", "vfat", "msdos", "fat16", "fat32", "ntfs", "ntfs3"}:
            continue
        try:
            mounted_now.append(mount_partition(dev))
        except Exception:
            continue
    return mounted_now


def start_usb_automount_worker() -> None:
    """Start lightweight background watcher that auto-mounts USB drives when enabled in settings."""
    global _AUTOMOUNT_STARTED
    if _AUTOMOUNT_STARTED or os.name == "nt":
        return
    if os.environ.get("NEOSPACE_STRICT_ROOTS") == "1":
        return
    _AUTOMOUNT_STARTED = True

    def _loop() -> None:
        from .config import load_config

        while True:
            try:
                cfg = load_config()
                if cfg.get("ui", {}).get("auto_mount_usb"):
                    auto_mount_usb_partitions()
            except Exception:
                pass
            time.sleep(3.0)

    threading.Thread(target=_loop, daemon=True).start()


def list_storage_disks() -> list[dict[str, Any]]:
    """Return mounted filesystems classified as internal or external attachment."""
    disks: list[dict[str, Any]] = []
    seen_mounts: set[str] = set()
    ignored_fs = {"autofs", "squashfs", "tmpfs", "devtmpfs", "overlay", "proc", "sysfs", "cgroup2"}
    lsblk_meta = _lsblk_mount_metadata()

    for part in psutil.disk_partitions(all=False):
        if part.fstype.lower() in ignored_fs:
            continue
        if part.mountpoint in seen_mounts:
            continue
        if os.name != "nt" and any(
            part.mountpoint.startswith(prefix)
            for prefix in ("/snap", "/boot", "/var/lib/docker")
        ):
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        seen_mounts.add(part.mountpoint)

        is_ro = "ro" in {o.strip().lower() for o in (part.opts or "").split(",") if o.strip()}
        meta = lsblk_meta.get(part.mountpoint, {})
        if os.name == "nt":
            is_ext = "removable" in (part.opts or "").lower() or (
                not part.mountpoint.upper().startswith("C:")
            )
            is_os = part.mountpoint.upper().startswith("C:")
            label = f"Drive {part.mountpoint.rstrip(chr(92))}"
        else:
            is_ext = (
                meta.get("tran") == "usb"
                or bool(meta.get("rm"))
                or part.mountpoint.startswith(("/mnt/", "/media/"))
            )
            is_os = part.mountpoint == "/" or part.mountpoint.startswith(("/boot", "/usr", "/var", "/home"))
            label = meta.get("label") or meta.get("model") or (
                "Internal Storage" if part.mountpoint == "/" else Path(part.mountpoint).name
            )

        disks.append(
            {
                "name": str(label).strip() or part.mountpoint,
                "device": part.device,
                "mountpoint": part.mountpoint,
                "fstype": part.fstype,
                "kind": "external" if is_ext else "internal",
                "is_os": is_os,
                "healthy": not is_ro,
                "total": usage.total,
                "used": usage.used,
                "free": usage.free,
                "percent": round(usage.percent, 1),
            }
        )

    disks.sort(key=lambda d: (0 if d["kind"] == "internal" else 1, d["mountpoint"]))
    return disks


def list_physical_drives() -> list[dict[str, Any]]:
    """Return physical disks and partitions for the Storage Manager Drive tab."""
    if os.name == "nt" or not shutil.which("lsblk"):
        return [
            {
                "device": d["device"],
                "name": d["name"],
                "model": d["name"],
                "fstype": d["fstype"],
                "mountpoint": d["mountpoint"],
                "size": d["total"],
                "tran": "usb" if d["kind"] == "external" else "disk",
                "removable": d["kind"] == "external",
                "is_os": bool(d.get("is_os")),
                "mounted": True,
                "healthy": bool(d.get("healthy", True)),
            }
            for d in list_storage_disks()
        ]

    devices = _lsblk_raw_devices()
    drives: list[dict[str, Any]] = []

    def _node_has_os_mount(node: dict[str, Any]) -> bool:
        mp = (node.get("mountpoint") or "").strip()
        if mp == "/" or mp.startswith(("/boot", "/usr", "/var", "/home")):
            return True
        return any(_node_has_os_mount(ch) for ch in (node.get("children") or []))

    def _walk(nodes: list[dict[str, Any]], parent_meta: dict[str, Any]) -> None:
        for node in nodes:
            tran = (node.get("tran") or parent_meta.get("tran") or "").lower()
            rm = bool(node.get("rm") or parent_meta.get("rm"))
            model = str(node.get("model") or parent_meta.get("model") or "").strip()
            children = node.get("children") or []
            cur_meta = {"tran": tran, "rm": rm, "model": model}

            if children:
                _walk(children, cur_meta)
                continue

            ntype = (node.get("type") or "").strip().lower()
            fstype = (node.get("fstype") or "").strip().lower()
            if ntype not in {"part", "disk"} or fstype == "swap":
                continue

            dev_path = (node.get("path") or "").strip()
            if not dev_path and node.get("name"):
                dev_path = f"/dev/{node['name']}"
            if not dev_path or "/dev/loop" in dev_path or "/dev/zram" in dev_path:
                continue

            mp = (node.get("mountpoint") or "").strip()
            label = str(node.get("label") or "").strip()
            try:
                size_bytes = int(node.get("size") or 0)
            except (TypeError, ValueError):
                size_bytes = 0

            # Skip 1 KB MBR extended container partitions with no filesystem
            if size_bytes < 1024 * 1024 and not fstype and not mp:
                continue

            is_os = mp == "/" or mp.startswith(("/boot", "/usr", "/var", "/home"))
            drives.append(
                {
                    "device": dev_path,
                    "name": label or model or Path(dev_path).name,
                    "model": model,
                    "fstype": fstype,
                    "mountpoint": mp,
                    "size": size_bytes,
                    "tran": tran or ("usb" if rm else "disk"),
                    "removable": rm or tran == "usb",
                    "is_os": is_os,
                    "mounted": bool(mp),
                    "healthy": True,
                }
            )

    _walk(devices, {})
    return drives


def format_partition(device_path: str, fstype: str, label: str = "", remount: bool = True) -> dict[str, Any]:
    """Safely format a non-OS partition as ext4, exfat, vfat (FAT32), or ntfs on Linux."""
    clean_fs = (fstype or "").strip().lower()
    if clean_fs not in {"ext4", "exfat", "vfat", "ntfs"}:
        raise ValueError("Format filesystem harus salah satu dari: ext4, exfat, vfat, ntfs.")
    if os.name == "nt":
        raise RuntimeError("Format partisi hanya tersedia di Linux/STB.")
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        raise PermissionError("Layanan NeoSpace harus berjalan sebagai root untuk memformat partisi.")

    target_dev = (device_path or "").strip()
    drives = {d["device"]: d for d in list_physical_drives()}
    if target_dev not in drives:
        raise ValueError(f"Perangkat/partisi tidak ditemukan: {target_dev}")

    info = drives[target_dev]
    if info.get("is_os"):
        raise PermissionError("Tidak diizinkan memformat partisi sistem operasi (OS).")

    if info.get("mounted") and info.get("mountpoint"):
        unmount_partition(info["mountpoint"])

    safe_label = _sanitize_mount_name(label, "")[:15] if label else ""
    if clean_fs == "ext4":
        cmd = ["mkfs.ext4", "-F", *(["-L", safe_label] if safe_label else []), target_dev]
    elif clean_fs == "exfat":
        cmd = ["mkfs.exfat", *(["-n", safe_label] if safe_label else []), target_dev]
    elif clean_fs == "vfat":
        cmd = ["mkfs.vfat", "-F", "32", *(["-n", safe_label.upper()[:11]] if safe_label else []), target_dev]
    else:
        cmd = ["mkfs.ntfs", "-f", *(["-L", safe_label] if safe_label else []), target_dev]

    if not shutil.which(cmd[0]):
        raise RuntimeError(f"Utilitas '{cmd[0]}' belum terpasang di sistem.")

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "").strip() or f"Gagal memformat {target_dev}.")

    _invalidate_lsblk_cache()
    result: dict[str, Any] = {"device": target_dev, "fstype": clean_fs, "formatted": True}
    if remount:
        try:
            mounted = mount_partition(target_dev)
            result["mountpoint"] = mounted["mountpoint"]
        except Exception:
            pass
    return result


def get_weather_info(city: str = "Jakarta", lat: float = -6.2088, lon: float = 106.8456) -> dict[str, Any]:
    """Fetch current weather via Open-Meteo (cached 30m) with safe offline fallback."""
    now = time.monotonic()
    clean_city = (city or "Jakarta").strip()
    if (
        _WEATHER_CACHE["data"] is not None
        and _WEATHER_CACHE["city"].lower() == clean_city.lower()
        and (now - _WEATHER_CACHE["ts"]) < 1800
    ):
        return _WEATHER_CACHE["data"]

    try:
        # Resolve coordinates by city name if changed
        target_lat, target_lon, resolved_name = lat, lon, clean_city
        if clean_city.lower() != "jakarta":
            geo_q = urllib.parse.urlencode({"name": clean_city, "count": 1, "language": "id", "format": "json"})
            with urllib.request.urlopen(
                f"https://geocoding-api.open-meteo.com/v1/search?{geo_q}", timeout=2.5
            ) as resp:
                geo = json.loads(resp.read().decode("utf-8"))
                results = geo.get("results") or []
                if results:
                    target_lat = results[0]["latitude"]
                    target_lon = results[0]["longitude"]
                    resolved_name = results[0].get("name") or clean_city

        wx_q = urllib.parse.urlencode(
            {
                "latitude": target_lat,
                "longitude": target_lon,
                "current": "temperature_2m,weather_code",
                "timezone": "auto",
            }
        )
        with urllib.request.urlopen(
            f"https://api.open-meteo.com/v1/forecast?{wx_q}", timeout=2.5
        ) as resp:
            wx = json.loads(resp.read().decode("utf-8"))
            cur = wx.get("current", {})
            code = int(cur.get("weather_code", 0))
            desc, icon = _WMO_CODE_MAP.get(code, ("Cerah Berawan", "🌤️"))
            result = {
                "available": True,
                "city": resolved_name,
                "temp_c": round(float(cur.get("temperature_2m", 0)), 1),
                "condition": desc,
                "icon": icon,
            }
            _WEATHER_CACHE.update({"ts": now, "city": clean_city, "data": result})
            return result
    except Exception:
        return {
            "available": False,
            "city": clean_city,
            "temp_c": None,
            "condition": "Lokal",
            "icon": "🌤️",
        }


def _read_cpu_percent_fast() -> float:
    now = time.monotonic()
    if (now - float(_CPU_CACHE["ts"])) < 0.8:
        return float(_CPU_CACHE["pct"])
    pct = psutil.cpu_percent(interval=None)
    _CPU_CACHE["ts"] = now
    _CPU_CACHE["pct"] = pct
    return pct


def get_system_overview() -> dict[str, Any]:
    """Collect lightweight telemetry for the dashboard without blocking sleep."""
    cpu_percent = _read_cpu_percent_fast()
    mem = psutil.virtual_memory()
    try:
        swap = psutil.swap_memory()
        swap_total = swap.total
        swap_used = swap.used
        swap_percent = round(swap.percent, 1)
    except Exception:
        swap_total, swap_used, swap_percent = 0, 0, 0.0
    uptime_seconds = max(0, int(time.time() - psutil.boot_time()))
    disks = list_storage_disks()

    total_storage = sum(d["total"] for d in disks) if disks else 0
    used_storage = sum(d["used"] for d in disks) if disks else 0

    return {
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "ip_address": get_primary_ip(),
        "uptime_seconds": uptime_seconds,
        "cpu": {
            "percent": round(cpu_percent, 1),
            "cores": psutil.cpu_count(logical=True) or 1,
            "temp_c": read_soc_temperature(),
        },
        "memory": {
            "total": mem.total,
            "used": mem.used,
            "available": mem.available,
            "percent": round(mem.percent, 1),
        },
        "swap": {
            "total": swap_total,
            "used": swap_used,
            "percent": swap_percent,
            "active": swap_total > 0,
        },
        "storage": {
            "total": total_storage,
            "used": used_storage,
            "percent": round((used_storage / total_storage * 100), 1) if total_storage else 0.0,
            "disks": disks,
            "unmounted_disks": list_unmounted_partitions(),
        },
        "network": _compute_network_rates(),
    }


def _fetch_bing_market(mkt: str, idx: int) -> list[dict[str, str]]:
    api_url = f"https://www.bing.com/HPImageArchive.aspx?format=js&idx={idx}&n=8&mkt={mkt}"
    req = urllib.request.Request(api_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=2.5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    out: list[dict[str, str]] = []
    for im in data.get("images") or []:
        rel = im.get("url", "")
        if not rel:
            continue
        full_url = f"https://www.bing.com{rel}" if rel.startswith("/") else rel
        base = im.get("urlbase") or rel.split("&")[0]
        out.append(
            {
                "base": base,
                "url": full_url,
                "title": im.get("title") or im.get("copyright") or "Bing Wallpaper",
            }
        )
    return out


def _expand_bing_pool_async() -> None:
    import concurrent.futures
    import random

    markets = ["en-GB", "de-DE", "fr-FR", "ja-JP", "zh-CN", "en-CA", "es-ES", "it-IT", "pt-BR", "en-IN", "en-US"]
    tasks = [(mkt, idx) for mkt in markets for idx in (0, 8)]
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(_fetch_bing_market, mkt, idx) for mkt, idx in tasks]
            for fut in concurrent.futures.as_completed(futs, timeout=8.0):
                try:
                    batch = fut.result()
                except Exception:
                    continue
                if not batch:
                    continue
                with _BING_LOCK:
                    existing = {im["base"]: im for im in _BING_CACHE["images"]}
                    added = []
                    for item in batch:
                        if item["base"] not in existing:
                            existing[item["base"]] = item
                            added.append(item)
                    if added:
                        _BING_CACHE["images"] = list(existing.values())
                        _BING_CACHE["ts"] = time.monotonic()
                        bag_bases = {im["base"] for im in _BING_CACHE["bag"]}
                        new_items = [im for im in added if im["base"] not in bag_bases and im["url"] != _BING_CACHE["last_url"]]
                        random.shuffle(new_items)
                        _BING_CACHE["bag"].extend(new_items)
    except Exception:
        pass
    finally:
        with _BING_LOCK:
            _BING_CACHE["expanding"] = False


def get_bing_wallpaper(pick_index: int | None = None) -> dict[str, Any]:
    """Return a non-repeating Bing daily wallpaper from a 100+ multi-market shuffle bag."""
    import random

    now = time.monotonic()
    with _BING_LOCK:
        stale = (now - float(_BING_CACHE["ts"])) > 21600  # 6 hours
        need_seed = not _BING_CACHE["images"] or stale

    if need_seed:
        # Fast initial seed from en-US idx=0 (8 images) so first response is fast; background thread expands to 100+
        seeded: dict[str, dict[str, str]] = {}
        try:
            for item in _fetch_bing_market("en-US", 0):
                seeded.setdefault(item["base"], item)
        except Exception:
            pass
        with _BING_LOCK:
            if seeded:
                _BING_CACHE["images"] = list(seeded.values())
                _BING_CACHE["ts"] = now
                fresh_bag = list(_BING_CACHE["images"])
                random.shuffle(fresh_bag)
                _BING_CACHE["bag"] = fresh_bag
            if not _BING_CACHE["expanding"]:
                _BING_CACHE["expanding"] = True
                threading.Thread(target=_expand_bing_pool_async, daemon=True).start()

    with _BING_LOCK:
        images = list(_BING_CACHE["images"])
        if images:
            if pick_index is not None:
                idx = max(0, min(len(images) - 1, int(pick_index)))
                chosen = images[idx]
            else:
                if not _BING_CACHE["bag"]:
                    refill = list(images)
                    random.shuffle(refill)
                    if len(refill) > 1 and refill[0]["url"] == _BING_CACHE["last_url"]:
                        refill.append(refill.pop(0))
                    _BING_CACHE["bag"] = refill
                chosen = _BING_CACHE["bag"].pop(0)
                if chosen["url"] == _BING_CACHE["last_url"] and _BING_CACHE["bag"]:
                    _BING_CACHE["bag"].append(chosen)
                    chosen = _BING_CACHE["bag"].pop(0)
            _BING_CACHE["last_url"] = chosen["url"]
            return {
                "ok": True,
                "source": "bing",
                "url": chosen["url"],
                "title": chosen["title"],
                "pool_size": len(images),
            }

    return {
        "ok": True,
        "source": "builtin",
        "url": "/static/wallpapers/aurora-glass.svg",
        "title": "Mountain Horizon",
    }


def trigger_power_action(action: str) -> dict[str, Any]:
    """Trigger system reboot or poweroff on Linux Armbian STB (safe notice on Windows)."""
    if action not in {"reboot", "poweroff"}:
        raise ValueError("Aksi daya tidak dikenal.")
    if os.name == "nt":
        return {
            "executed": False,
            "preview": True,
            "message": f"Mode preview Windows: perintah '{action}' hanya dieksekusi di Armbian Linux.",
        }
    cmd = ["systemctl", action] if shutil.which("systemctl") else [action]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"Gagal menjalankan {action}.")
    return {"executed": True, "preview": False, "message": f"Perintah {action} dikirim ke STB."}
