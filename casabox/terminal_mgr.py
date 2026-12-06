"""Host OS authentication and interactive PTY terminal session manager."""

from __future__ import annotations

import base64
import ctypes
import ctypes.util
import hmac
import os
import secrets
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .auth import verify_password
from .config import load_config

_SESSIONS_LOCK = threading.RLock()
_SESSIONS: dict[str, dict[str, Any]] = {}
_MAX_BUFFER_CHUNKS = 4000


def _crypt_verify(password: str, shadow_hash: str) -> bool:
    """Verify password against a Linux /etc/shadow hash using stdlib crypt or libcrypt."""
    try:
        import crypt  # type: ignore

        computed = crypt.crypt(password, shadow_hash)
        return bool(computed) and hmac.compare_digest(computed, shadow_hash)
    except ImportError:
        pass

    for lib_name in (ctypes.util.find_library("crypt"), "libcrypt.so.1", "libcrypt.so.2", "libcrypt.so"):
        if not lib_name:
            continue
        try:
            lib = ctypes.CDLL(lib_name)
            lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            lib.crypt.restype = ctypes.c_char_p
            res = lib.crypt(password.encode("utf-8"), shadow_hash.encode("utf-8"))
            if res:
                return hmac.compare_digest(res.decode("utf-8", errors="replace"), shadow_hash)
        except Exception:
            continue
    return False


def _verify_linux_su_pam(username: str, password: str) -> bool:
    """Fallback authentication through PAM/su executed as nobody."""
    if not shutil.which("su"):
        return False
    import pty

    master_fd, slave_fd = pty.openpty()
    try:
        proc = subprocess.Popen(
            ["su", "-s", "/bin/sh", username, "-c", "echo __NEOSPACE_PAM_OK__"],
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
            preexec_fn=lambda: (os.setsid(), os.setgid(65534), os.setuid(65534))
            if hasattr(os, "geteuid") and os.geteuid() == 0
            else os.setsid,
        )
        os.close(slave_fd)
        slave_fd = -1

        time.sleep(0.25)
        os.write(master_fd, (password + "\n").encode("utf-8"))
        out = b""
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            import select

            rlist, _, _ = select.select([master_fd], [], [], 0.15)
            if rlist:
                try:
                    chunk = os.read(master_fd, 4096)
                    if not chunk:
                        break
                    out += chunk
                    if b"__NEOSPACE_PAM_OK__" in out:
                        return True
                except OSError:
                    break
        try:
            while True:
                import select

                rlist, _, _ = select.select([master_fd], [], [], 0.05)
                if not rlist:
                    break
                chunk = os.read(master_fd, 4096)
                if not chunk:
                    break
                out += chunk
        except OSError:
            pass
        return b"__NEOSPACE_PAM_OK__" in out
    except Exception:
        return False
    finally:
        if slave_fd >= 0:
            try:
                os.close(slave_fd)
            except OSError:
                pass
        try:
            os.close(master_fd)
        except OSError:
            pass


def verify_host_credentials(username: str, password: str) -> dict[str, Any]:
    """Authenticate credentials against the Linux host OS user (or NeoSpace auth on Windows preview)."""
    clean_user = (username or "").strip()
    if not clean_user or not password:
        raise ValueError("Username dan password wajib diisi.")

    if os.name == "nt":
        cfg = load_config()
        auth_cfg = cfg.get("auth", {})
        if clean_user != auth_cfg.get("username") or not verify_password(
            password, auth_cfg.get("password_hash", "")
        ):
            raise PermissionError("Username atau password salah.")
        return {
            "username": clean_user,
            "uid": 0,
            "gid": 0,
            "home": str(Path.home()),
            "shell": os.environ.get("COMSPEC", "cmd.exe"),
        }

    import pwd

    try:
        pw = pwd.getpwnam(clean_user)
    except KeyError as exc:
        raise PermissionError("User Linux tidak ditemukan.") from exc

    authenticated = False
    shadow_path = Path("/etc/shadow")
    if shadow_path.is_file():
        try:
            for line in shadow_path.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split(":")
                if parts and parts[0] == clean_user and len(parts) > 1:
                    pw_hash = parts[1]
                    if pw_hash in {"", "*", "!", "!!"} or pw_hash.startswith("!"):
                        authenticated = False
                    else:
                        authenticated = _crypt_verify(password, pw_hash)
                    break
        except PermissionError:
            authenticated = False

    if not authenticated:
        authenticated = _verify_linux_su_pam(clean_user, password)

    if not authenticated:
        raise PermissionError("Username atau password host Linux salah.")

    shell = pw.pw_shell or "/bin/bash"
    if not Path(shell).exists() or "nologin" in shell or "false" in shell:
        shell = "/bin/bash" if Path("/bin/bash").exists() else "/bin/sh"

    return {
        "username": clean_user,
        "uid": pw.pw_uid,
        "gid": pw.pw_gid,
        "home": pw.pw_dir if pw.pw_dir and Path(pw.pw_dir).is_dir() else "/",
        "shell": shell,
    }


def _set_pty_size(fd: int, rows: int, cols: int) -> None:
    if os.name == "nt":
        return
    try:
        import fcntl
        import termios

        r = max(10, min(120, int(rows)))
        c = max(30, min(300, int(cols)))
        winsize = struct.pack("HHHH", r, c, 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
    except Exception:
        pass


def create_terminal_session(username: str, password: str, owner: str, cols: int = 100, rows: int = 28) -> dict[str, Any]:
    """Authenticate host user and spawn an interactive PTY shell session."""
    user_info = verify_host_credentials(username, password)
    sid = f"term-{secrets.token_hex(8)}"
    cond = threading.Condition()

    session: dict[str, Any] = {
        "id": sid,
        "owner": owner,
        "username": user_info["username"],
        "alive": True,
        "chunks": [],
        "base_seq": 0,
        "next_seq": 0,
        "cond": cond,
        "master_fd": None,
        "proc": None,
        "last_active": time.monotonic(),
    }

    if os.name == "nt":
        proc = subprocess.Popen(
            [user_info["shell"]],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=user_info["home"],
            bufsize=0,
        )
        session["proc"] = proc

        def _win_reader() -> None:
            try:
                assert proc.stdout is not None
                while True:
                    data = proc.stdout.read(1024)
                    if not data:
                        break
                    b64 = base64.b64encode(data).decode("ascii")
                    with cond:
                        session["chunks"].append(b64)
                        session["next_seq"] += 1
                        if len(session["chunks"]) > _MAX_BUFFER_CHUNKS:
                            drop = len(session["chunks"]) - _MAX_BUFFER_CHUNKS
                            del session["chunks"][:drop]
                            session["base_seq"] += drop
                        cond.notify_all()
            finally:
                with cond:
                    session["alive"] = False
                    cond.notify_all()

        threading.Thread(target=_win_reader, daemon=True).start()
    else:
        import pty

        master_fd, slave_fd = pty.openpty()
        _set_pty_size(slave_fd, rows, cols)
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env["HOME"] = user_info["home"]
        env["USER"] = user_info["username"]
        env["LOGNAME"] = user_info["username"]
        env["SHELL"] = user_info["shell"]

        uid = user_info["uid"]
        gid = user_info["gid"]
        is_root_proc = hasattr(os, "geteuid") and os.geteuid() == 0

        def _preexec() -> None:
            os.setsid()
            try:
                import fcntl
                import termios

                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except Exception:
                pass
            if is_root_proc and uid != 0:
                os.initgroups(user_info["username"], gid)
                os.setgid(gid)
                os.setuid(uid)

        proc = subprocess.Popen(
            [user_info["shell"], "-l"],
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            cwd=user_info["home"],
            env=env,
            preexec_fn=_preexec,
            close_fds=True,
        )
        os.close(slave_fd)
        session["master_fd"] = master_fd
        session["proc"] = proc

        def _pty_reader() -> None:
            try:
                while True:
                    try:
                        data = os.read(master_fd, 4096)
                    except OSError:
                        break
                    if not data:
                        break
                    b64 = base64.b64encode(data).decode("ascii")
                    with cond:
                        session["chunks"].append(b64)
                        session["next_seq"] += 1
                        if len(session["chunks"]) > _MAX_BUFFER_CHUNKS:
                            drop = len(session["chunks"]) - _MAX_BUFFER_CHUNKS
                            del session["chunks"][:drop]
                            session["base_seq"] += drop
                        cond.notify_all()
            finally:
                with cond:
                    session["alive"] = False
                    cond.notify_all()
                try:
                    os.close(master_fd)
                except OSError:
                    pass

        threading.Thread(target=_pty_reader, daemon=True).start()

    with _SESSIONS_LOCK:
        # Clean stale dead sessions older than 10 minutes
        cutoff = time.monotonic() - 600
        for stale_id in [k for k, v in _SESSIONS.items() if not v["alive"] and v["last_active"] < cutoff]:
            _SESSIONS.pop(stale_id, None)
        _SESSIONS[sid] = session

    return {
        "session_id": sid,
        "username": user_info["username"],
        "shell": user_info["shell"],
        "alive": True,
    }


def _get_owned_session(session_id: str, owner: str) -> dict[str, Any]:
    with _SESSIONS_LOCK:
        sess = _SESSIONS.get(session_id)
    if not sess or sess.get("owner") != owner:
        raise KeyError("Sesi terminal tidak ditemukan.")
    return sess


def read_terminal_output(session_id: str, owner: str, cursor: int = 0, timeout: float = 1.2) -> dict[str, Any]:
    """Long-poll buffered PTY output chunks starting from cursor."""
    sess = _get_owned_session(session_id, owner)
    cond: threading.Condition = sess["cond"]
    sess["last_active"] = time.monotonic()

    with cond:
        if cursor >= sess["next_seq"] and sess["alive"]:
            cond.wait(timeout=max(0.05, min(3.0, timeout)))
        base = sess["base_seq"]
        start_idx = max(0, cursor - base)
        chunks = list(sess["chunks"][start_idx:])
        next_cursor = sess["next_seq"]
        alive = sess["alive"]

    return {
        "session_id": session_id,
        "chunks": chunks,
        "cursor": next_cursor,
        "alive": alive,
    }


def write_terminal_input(session_id: str, owner: str, data: str) -> None:
    """Write UTF-8 user keystrokes into the PTY."""
    sess = _get_owned_session(session_id, owner)
    if not sess["alive"]:
        raise RuntimeError("Sesi terminal sudah berakhir.")
    sess["last_active"] = time.monotonic()
    raw = data.encode("utf-8", errors="ignore")
    if not raw:
        return
    if os.name == "nt":
        proc = sess.get("proc")
        if proc and proc.stdin:
            proc.stdin.write(raw)
            proc.stdin.flush()
    else:
        fd = sess.get("master_fd")
        if fd is not None:
            os.write(fd, raw)


def resize_terminal(session_id: str, owner: str, cols: int, rows: int) -> None:
    """Resize the underlying PTY window dimensions."""
    sess = _get_owned_session(session_id, owner)
    sess["last_active"] = time.monotonic()
    fd = sess.get("master_fd")
    if fd is not None:
        _set_pty_size(fd, rows, cols)


def close_terminal_session(session_id: str, owner: str) -> None:
    """Terminate PTY shell process and release session resources."""
    with _SESSIONS_LOCK:
        sess = _SESSIONS.get(session_id)
        if not sess or sess.get("owner") != owner:
            return
        _SESSIONS.pop(session_id, None)

    cond: threading.Condition = sess["cond"]
    with cond:
        sess["alive"] = False
        cond.notify_all()

    proc = sess.get("proc")
    if proc:
        for stream_attr in ("stdin", "stdout", "stderr"):
            stream = getattr(proc, stream_attr, None)
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    fd = sess.get("master_fd")
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
