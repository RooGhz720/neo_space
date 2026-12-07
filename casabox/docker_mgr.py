"""Docker Engine & Docker Compose manager via Unix socket / CLI."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any

import yaml

from .config import STACKS_DIR, load_config, update_config
from .system import get_primary_ip

DOCKER_SOCKET_PATH = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")
_STACK_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


class _UnixHTTPConnection(http.client.HTTPConnection):
    """Minimal HTTP/1.1 connection over Unix domain socket for Docker Engine API."""

    def __init__(self, socket_path: str, timeout: float = 15.0):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        self.sock = sock


def _get_docker_connection(timeout: float = 15.0) -> http.client.HTTPConnection:
    docker_host = os.environ.get("DOCKER_HOST", "").strip()
    if docker_host.startswith("tcp://"):
        parsed = urllib.parse.urlparse(docker_host)
        return http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 2375, timeout=timeout)
    if not hasattr(socket, "AF_UNIX") or not Path(DOCKER_SOCKET_PATH).exists():
        raise FileNotFoundError(f"Docker socket tidak ditemukan di {DOCKER_SOCKET_PATH}")
    return _UnixHTTPConnection(DOCKER_SOCKET_PATH, timeout=timeout)


def _docker_api(
    method: str,
    path: str,
    body: dict[str, Any] | list[Any] | None = None,
    timeout: float = 15.0,
    expect_json: bool = True,
) -> tuple[int, Any]:
    conn = _get_docker_connection(timeout=timeout)
    headers: dict[str, str] = {}
    raw_body: bytes | None = None
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=raw_body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        if not expect_json:
            return resp.status, data
        if not data:
            return resp.status, None
        text = data.decode("utf-8", errors="replace")
        try:
            return resp.status, json.loads(text)
        except json.JSONDecodeError:
            return resp.status, text
    finally:
        conn.close()


_COMPOSE_CACHE: dict[str, Any] = {"ts": 0.0, "prefix": None, "checked": False}


def _compose_cmd_prefix() -> list[str] | None:
    import time

    now = time.monotonic()
    if _COMPOSE_CACHE["checked"] and (now - float(_COMPOSE_CACHE["ts"])) < 60.0:
        return _COMPOSE_CACHE["prefix"]
    prefix: list[str] | None = None
    if shutil.which("docker"):
        res = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True, check=False)
        if res.returncode == 0:
            prefix = ["docker", "compose"]
    if prefix is None and shutil.which("docker-compose"):
        prefix = ["docker-compose"]
    _COMPOSE_CACHE["ts"] = now
    _COMPOSE_CACHE["prefix"] = prefix
    _COMPOSE_CACHE["checked"] = True
    return prefix


def get_docker_status() -> dict[str, Any]:
    """Check Docker Engine availability and basic summary."""
    try:
        status, info = _docker_api("GET", "/info", timeout=3.0)
        if status >= 400 or not isinstance(info, dict):
            return {"available": False, "error": f"Docker API error ({status})"}
        return {
            "available": True,
            "server_version": info.get("ServerVersion", ""),
            "containers_total": info.get("Containers", 0),
            "containers_running": info.get("ContainersRunning", 0),
            "containers_paused": info.get("ContainersPaused", 0),
            "containers_stopped": info.get("ContainersStopped", 0),
            "images": info.get("Images", 0),
            "arch": info.get("Architecture", ""),
            "compose_available": _compose_cmd_prefix() is not None,
        }
    except Exception as exc:
        return {
            "available": False,
            "error": str(exc),
            "compose_available": _compose_cmd_prefix() is not None,
        }


def _decode_docker_log_stream(raw: bytes) -> str:
    """Strip Docker multiplexed stdout/stderr 8-byte headers when present."""
    if not raw:
        return ""
    out_lines: list[str] = []
    idx = 0
    total = len(raw)
    if total >= 8 and raw[0] in (0, 1, 2) and raw[1:4] == b"\x00\x00\x00":
        while idx + 8 <= total:
            stream_type = raw[idx]
            if stream_type not in (0, 1, 2) or raw[idx + 1 : idx + 4] != b"\x00\x00\x00":
                return raw.decode("utf-8", errors="replace")
            size = int.from_bytes(raw[idx + 4 : idx + 8], "big")
            idx += 8
            chunk = raw[idx : idx + size]
            idx += size
            out_lines.append(chunk.decode("utf-8", errors="replace"))
        return "".join(out_lines)
    return raw.decode("utf-8", errors="replace")


def list_containers() -> dict[str, Any]:
    """Return all Docker containers enriched with NeoSpace app metadata."""
    cfg = load_config()
    app_map = {a.get("container_name"): a for a in cfg.get("apps", []) if a.get("container_name")}
    host_ip = get_primary_ip()

    status_info = get_docker_status()
    if not status_info.get("available"):
        return {
            "docker": status_info,
            "containers": [],
            "apps": cfg.get("apps", []),
            "host_ip": host_ip,
        }

    code, raw_list = _docker_api("GET", "/containers/json?all=1")
    if code >= 400 or not isinstance(raw_list, list):
        raise RuntimeError(f"Gagal mengambil daftar container ({code})")

    containers: list[dict[str, Any]] = []
    for c in raw_list:
        names = [n.lstrip("/") for n in c.get("Names", [])]
        primary_name = names[0] if names else c.get("Id", "")[:12]
        ports = []
        public_ports = []
        for p in c.get("Ports", []):
            pub = p.get("PublicPort")
            priv = p.get("PrivatePort")
            proto = p.get("Type", "tcp")
            if pub:
                public_ports.append(pub)
                ports.append(f"{pub}:{priv}/{proto}")
            elif priv:
                ports.append(f"{priv}/{proto}")

        meta = app_map.get(primary_name, {})
        web_port = meta.get("port") or (public_ports[0] if public_ports else None)
        web_path = meta.get("path") or ""
        if web_path and not web_path.startswith("/"):
            web_path = "/" + web_path
        scheme = meta.get("scheme") or "http"
        web_url = f"{scheme}://{host_ip}:{web_port}{web_path}" if web_port else ""

        containers.append(
            {
                "id": c.get("Id", "")[:12],
                "full_id": c.get("Id", ""),
                "name": primary_name,
                "display_name": meta.get("display_name") or primary_name,
                "icon": meta.get("icon") or "box",
                "image": c.get("Image", ""),
                "state": c.get("State", ""),
                "status": c.get("Status", ""),
                "created": c.get("Created", 0),
                "ports": ports,
                "public_ports": sorted(set(public_ports)),
                "web_port": web_port,
                "web_path": web_path,
                "web_url": web_url,
                "pinned": bool(meta.get("pinned", True)),
                "labels": c.get("Labels") or {},
                "compose_project": (c.get("Labels") or {}).get("com.docker.compose.project", ""),
            }
        )

    return {
        "docker": status_info,
        "containers": containers,
        "apps": cfg.get("apps", []),
        "host_ip": host_ip,
    }


def container_action(container_id: str, action: str) -> dict[str, Any]:
    """Execute start, stop, restart, pause, unpause, or remove on a container."""
    allowed = {"start", "stop", "restart", "pause", "unpause", "remove"}
    if action not in allowed:
        raise ValueError(f"Aksi container tidak dikenal: {action}")

    cid = urllib.parse.quote(container_id, safe="")
    if action == "remove":
        code, res = _docker_api("DELETE", f"/containers/{cid}?force=1", timeout=20.0)
    else:
        code, res = _docker_api("POST", f"/containers/{cid}/{action}", timeout=30.0)

    if code >= 400:
        msg = res.get("message") if isinstance(res, dict) else str(res)
        raise RuntimeError(msg or f"Docker error {code}")
    return {"ok": True, "action": action, "container_id": container_id}


def get_container_logs(container_id: str, tail: int = 200) -> str:
    """Fetch recent stdout/stderr logs for a container."""
    cid = urllib.parse.quote(container_id, safe="")
    code, raw = _docker_api(
        "GET",
        f"/containers/{cid}/logs?stdout=1&stderr=1&tail={max(10, min(tail, 1000))}",
        expect_json=False,
    )
    if code >= 400:
        raise RuntimeError(f"Gagal mengambil log container ({code})")
    return _decode_docker_log_stream(raw if isinstance(raw, bytes) else b"")


def get_container_stats(container_id: str) -> dict[str, Any]:
    """Fetch one-shot CPU and memory stats for a running container."""
    cid = urllib.parse.quote(container_id, safe="")
    code, data = _docker_api("GET", f"/containers/{cid}/stats?stream=false", timeout=10.0)
    if code >= 400 or not isinstance(data, dict):
        raise RuntimeError(f"Gagal mengambil statistik container ({code})")

    cpu_delta = (
        data.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
        - data.get("precpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
    )
    sys_delta = data.get("cpu_stats", {}).get("system_cpu_usage", 0) - data.get("precpu_stats", {}).get(
        "system_cpu_usage", 0
    )
    online_cpus = data.get("cpu_stats", {}).get("online_cpus") or len(
        data.get("cpu_stats", {}).get("cpu_usage", {}).get("percpu_usage", []) or [1]
    )
    cpu_pct = (cpu_delta / sys_delta) * online_cpus * 100.0 if sys_delta > 0 and cpu_delta > 0 else 0.0

    mem_stats = data.get("memory_stats", {})
    mem_used = mem_stats.get("usage", 0) - mem_stats.get("stats", {}).get("cache", 0)
    mem_limit = mem_stats.get("limit", 0)
    mem_pct = (mem_used / mem_limit * 100.0) if mem_limit > 0 else 0.0

    return {
        "cpu_percent": round(cpu_pct, 2),
        "memory_used": max(0, mem_used),
        "memory_limit": mem_limit,
        "memory_percent": round(mem_pct, 2),
    }


def save_app_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    """Save/update dashboard shortcut metadata for an external Docker container."""
    container_name = (payload.get("container_name") or "").strip().lstrip("/")
    if not container_name:
        raise ValueError("Nama container wajib diisi.")

    port_val = payload.get("port")
    port = int(port_val) if str(port_val or "").strip().isdigit() else None

    entry = {
        "container_name": container_name,
        "display_name": (payload.get("display_name") or container_name).strip(),
        "icon": (payload.get("icon") or "box").strip(),
        "port": port,
        "path": (payload.get("path") or "").strip(),
        "scheme": "https" if payload.get("scheme") == "https" else "http",
        "pinned": bool(payload.get("pinned", True)),
    }

    def _mutate(cfg: dict[str, Any]) -> None:
        apps = cfg.setdefault("apps", [])
        for i, item in enumerate(apps):
            if item.get("container_name") == container_name:
                apps[i] = entry
                return
        apps.append(entry)

    update_config(_mutate)
    return entry


def pull_image(image: str) -> dict[str, Any]:
    """Pull an external Docker image from registry (e.g. Docker Hub / GHCR)."""
    clean_image = image.strip()
    if not clean_image:
        raise ValueError("Nama image wajib diisi.")
    q = urllib.parse.urlencode({"fromImage": clean_image})
    code, res = _docker_api("POST", f"/images/create?{q}", timeout=300.0, expect_json=False)
    if code >= 400:
        raise RuntimeError(f"Gagal pull image '{clean_image}': {res}")
    return {"ok": True, "image": clean_image}


def deploy_custom_container(payload: dict[str, Any]) -> dict[str, Any]:
    """Pull an external image and create + start a Docker container."""
    image = (payload.get("image") or "").strip()
    name = (payload.get("name") or "").strip().lstrip("/")
    if not image:
        raise ValueError("Nama Docker image wajib diisi (misal: lscr.io/linuxserver/plex:latest).")
    if not name:
        name = re.sub(r"[^a-zA-Z0-9_.-]", "-", image.split("/")[-1].split(":")[0])

    if payload.get("pull_image", True):
        pull_image(image)

    exposed_ports: dict[str, Any] = {}
    port_bindings: dict[str, list[dict[str, str]]] = {}
    first_host_port: int | None = None

    for p in payload.get("ports", []):
        host_p = str(p.get("host", "")).strip()
        cont_p = str(p.get("container", "")).strip()
        proto = "udp" if p.get("proto") == "udp" else "tcp"
        if not cont_p:
            continue
        key = f"{cont_p}/{proto}"
        exposed_ports[key] = {}
        if host_p:
            port_bindings.setdefault(key, []).append({"HostPort": host_p})
            if first_host_port is None and host_p.isdigit():
                first_host_port = int(host_p)

    binds: list[str] = []
    for v in payload.get("volumes", []):
        host_v = str(v.get("host", "")).strip()
        cont_v = str(v.get("container", "")).strip()
        mode = ":ro" if v.get("readonly") else ""
        if host_v and cont_v:
            binds.append(f"{host_v}:{cont_v}{mode}")

    env_list: list[str] = []
    for e in payload.get("env", []):
        k = str(e.get("key", "")).strip()
        val = str(e.get("value", ""))
        if k:
            env_list.append(f"{k}={val}")

    restart_name = payload.get("restart_policy") or "unless-stopped"
    if restart_name not in {"no", "always", "unless-stopped", "on-failure"}:
        restart_name = "unless-stopped"

    body: dict[str, Any] = {
        "Image": image,
        "Env": env_list,
        "ExposedPorts": exposed_ports,
        "HostConfig": {
            "Binds": binds,
            "PortBindings": port_bindings,
            "RestartPolicy": {"Name": restart_name},
        },
    }
    if payload.get("network_mode"):
        body["HostConfig"]["NetworkMode"] = str(payload["network_mode"]).strip()

    q_name = urllib.parse.urlencode({"name": name})
    code, created = _docker_api("POST", f"/containers/create?{q_name}", body=body, timeout=30.0)
    if code >= 400 or not isinstance(created, dict):
        msg = created.get("message") if isinstance(created, dict) else str(created)
        raise RuntimeError(msg or f"Gagal membuat container ({code})")

    cid = created["Id"]
    sc, start_res = _docker_api("POST", f"/containers/{cid}/start", timeout=30.0)
    if sc >= 400:
        msg = start_res.get("message") if isinstance(start_res, dict) else str(start_res)
        raise RuntimeError(msg or f"Container dibuat tetapi gagal start ({sc})")

    app_meta = save_app_metadata(
        {
            "container_name": name,
            "display_name": payload.get("display_name") or name,
            "icon": payload.get("icon") or "box",
            "port": payload.get("web_port") or first_host_port,
            "path": payload.get("web_path") or "",
            "pinned": payload.get("pinned", True),
        }
    )
    return {"ok": True, "id": cid[:12], "name": name, "app": app_meta}


def validate_compose_yaml(yaml_text: str) -> dict[str, Any]:
    """Parse and validate a Docker Compose YAML string."""
    if not yaml_text or not yaml_text.strip():
        raise ValueError("Isi Docker Compose YAML tidak boleh kosong.")
    parsed = yaml.safe_load(yaml_text)
    if not isinstance(parsed, dict) or "services" not in parsed or not isinstance(parsed["services"], dict):
        raise ValueError("Docker Compose YAML harus memiliki bagian 'services:'.")
    return parsed


def list_compose_stacks() -> list[dict[str, Any]]:
    """List saved Compose stacks from data/stacks."""
    STACKS_DIR.mkdir(parents=True, exist_ok=True)
    stacks: list[dict[str, Any]] = []
    for child in sorted(STACKS_DIR.iterdir()):
        yml = child / "docker-compose.yml"
        if child.is_dir() and yml.exists():
            stacks.append(
                {
                    "name": child.name,
                    "path": str(yml),
                    "yaml": yml.read_text(encoding="utf-8", errors="replace"),
                }
            )
    return stacks


def deploy_compose_stack(
    stack_name: str, yaml_text: str, run_up: bool = True, app_meta: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Save Docker Compose YAML and deploy it with `docker compose up -d`."""
    clean = stack_name.strip().lower()
    if not _STACK_NAME_RE.match(clean):
        raise ValueError("Nama stack harus huruf kecil/angka/'-'/'_' (maks 48 karakter).")

    validate_compose_yaml(yaml_text)
    stack_dir = STACKS_DIR / clean
    stack_dir.mkdir(parents=True, exist_ok=True)
    yml_path = stack_dir / "docker-compose.yml"
    yml_path.write_text(yaml_text, encoding="utf-8")

    if app_meta and app_meta.get("container_name"):
        save_app_metadata(app_meta)

    if not run_up:
        return {"ok": True, "saved_only": True, "name": clean, "path": str(yml_path)}

    prefix = _compose_cmd_prefix()
    if not prefix:
        return {
            "ok": True,
            "saved_only": True,
            "name": clean,
            "path": str(yml_path),
            "warning": "YAML tersimpan, tetapi Docker Compose CLI tidak ditemukan di host ini.",
        }

    res = subprocess.run(
        [*prefix, "-p", clean, "-f", str(yml_path), "up", "-d"],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip() or "Gagal menjalankan docker compose up.")

    return {
        "ok": True,
        "saved_only": False,
        "name": clean,
        "path": str(yml_path),
        "output": (res.stdout + "\n" + res.stderr).strip(),
    }


def stack_action(stack_name: str, action: str) -> dict[str, Any]:
    """Run up, down, restart, pull, or delete on a saved Compose stack."""
    clean = stack_name.strip().lower()
    if not _STACK_NAME_RE.match(clean):
        raise ValueError("Nama stack tidak valid.")
    stack_dir = STACKS_DIR / clean
    yml_path = stack_dir / "docker-compose.yml"
    if not yml_path.exists():
        raise FileNotFoundError("Stack tidak ditemukan.")

    if action == "delete":
        prefix = _compose_cmd_prefix()
        if prefix:
            subprocess.run([*prefix, "-p", clean, "-f", str(yml_path), "down"], capture_output=True, check=False)
        shutil.rmtree(stack_dir, ignore_errors=True)
        return {"ok": True, "action": "delete", "name": clean}

    prefix = _compose_cmd_prefix()
    if not prefix:
        raise RuntimeError("Docker Compose CLI tidak tersedia di sistem ini.")

    cmd_map = {
        "up": ["up", "-d"],
        "down": ["down"],
        "restart": ["restart"],
        "pull": ["pull"],
    }
    if action not in cmd_map:
        raise ValueError("Aksi stack tidak dikenal.")

    res = subprocess.run(
        [*prefix, "-p", clean, "-f", str(yml_path), *cmd_map[action]],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip() or "Compose gagal.")
    return {"ok": True, "action": action, "name": clean, "output": (res.stdout + "\n" + res.stderr).strip()}


def list_images() -> list[dict[str, Any]]:
    """List local Docker images."""
    code, data = _docker_api("GET", "/images/json")
    if code >= 400 or not isinstance(data, list):
        return []
    images = []
    for img in data:
        tags = img.get("RepoTags") or ["<none>:<none>"]
        images.append(
            {
                "id": img.get("Id", "").replace("sha256:", "")[:12],
                "full_id": img.get("Id", ""),
                "tags": tags,
                "size": img.get("Size", 0),
                "created": img.get("Created", 0),
            }
        )
    return images


def remove_image(image_id: str) -> dict[str, Any]:
    """Delete a local Docker image."""
    iid = urllib.parse.quote(image_id, safe="")
    code, res = _docker_api("DELETE", f"/images/{iid}?force=1")
    if code >= 400:
        msg = res.get("message") if isinstance(res, dict) else str(res)
        raise RuntimeError(msg or "Gagal menghapus image.")
    return {"ok": True}


def list_volumes_and_networks() -> dict[str, Any]:
    """Return Docker volumes and networks."""
    v_code, v_data = _docker_api("GET", "/volumes")
    n_code, n_data = _docker_api("GET", "/networks")
    volumes = v_data.get("Volumes", []) if v_code < 400 and isinstance(v_data, dict) else []
    networks = n_data if n_code < 400 and isinstance(n_data, list) else []
    return {"volumes": volumes or [], "networks": networks or []}


def prune_docker() -> dict[str, Any]:
    """Prune stopped containers and dangling images."""
    _, c_res = _docker_api("POST", "/containers/prune", timeout=60.0)
    _, i_res = _docker_api("POST", "/images/prune", timeout=60.0)
    return {"containers": c_res, "images": i_res}
