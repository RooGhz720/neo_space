"""Comprehensive unit & API tests for NeoSpace."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path

# Configure isolated temporary data directory before importing casabox
_TMP_DIR = tempfile.TemporaryDirectory()
os.environ["NEOSPACE_DATA_DIR"] = _TMP_DIR.name
os.environ["NEOSPACE_STRICT_ROOTS"] = "1"

from app import create_app  # noqa: E402
from casabox import config  # noqa: E402


class NeoSpaceTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = create_app()
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls) -> None:
        _TMP_DIR.cleanup()

    def _ensure_authenticated(self) -> None:
        status = self.client.get("/api/auth/status").get_json()
        if not status["authenticated"]:
            res = self.client.post("/api/auth/login", json={"username": "Majalengka", "password": "24434"})
            self.assertEqual(res.status_code, 200)

    def test_01_auth_setup_and_login_flow(self) -> None:
        idx_res = self.client.get("/")
        self.assertEqual(idx_res.status_code, 200)
        self.assertIn("no-store", idx_res.headers.get("Cache-Control", ""))
        self.assertIn("/static/js/app.js?v=", idx_res.get_data(as_text=True))

        res = self.client.get("/api/system/overview")
        self.assertEqual(res.status_code, 401)

        status = self.client.get("/api/auth/status").get_json()
        self.assertFalse(status["setup_required"])

        bad_login = self.client.post("/api/auth/login", json={"username": "Majalengka", "password": "wrong"})
        self.assertEqual(bad_login.status_code, 401)

        ok_login = self.client.post("/api/auth/login", json={"username": "Majalengka", "password": "24434"})
        self.assertEqual(ok_login.status_code, 200)
        self.assertTrue(ok_login.get_json()["ok"])

        sys_res = self.client.get("/api/system/overview")
        self.assertEqual(sys_res.status_code, 200)
        sys_data = sys_res.get_json()["system"]
        self.assertIn("cpu", sys_data)
        self.assertIn("memory", sys_data)
        self.assertIn("swap", sys_data)
        self.assertIn("disks", sys_data["storage"])

        sto_res = self.client.get("/api/storage/overview")
        self.assertEqual(sto_res.status_code, 200)
        sto_data = sto_res.get_json()
        self.assertIn("disks", sto_data)
        self.assertIn("drives", sto_data)
        self.assertIn("auto_mount_usb", sto_data)

        bad_fmt = self.client.post("/api/storage/format", json={"device": "/dev/sda1", "fstype": "btrfs"})
        self.assertEqual(bad_fmt.status_code, 400)

        wx_res = self.client.get("/api/system/weather")
        self.assertEqual(wx_res.status_code, 200)
        self.assertIn("weather", wx_res.get_json())

        pwr_res = self.client.post("/api/system/power", json={"action": "reboot"})
        self.assertEqual(pwr_res.status_code, 200)
        self.assertTrue(pwr_res.get_json()["ok"])

        upd_res = self.client.get("/api/system/update/check")
        self.assertEqual(upd_res.status_code, 200)
        self.assertEqual(upd_res.get_json()["repo"], "RooGhz720/neo_space")

        import urllib.error
        from unittest.mock import patch

        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline test")):
            off_res = self.client.get("/api/system/update/check")
            self.assertEqual(off_res.status_code, 200)
            off_json = off_res.get_json()
            self.assertFalse(off_json["online"])
            self.assertFalse(off_json["update_available"])
            self.assertIn("Koneksi gagal", off_json["error"])

        self.client.post("/api/auth/logout")
        self.assertEqual(self.client.get("/api/settings").status_code, 401)

        re_login = self.client.post("/api/auth/login", json={"username": "Majalengka", "password": "24434"})
        self.assertEqual(re_login.status_code, 200)
        self.assertEqual(re_login.get_json()["display_name"], "Aghisna")

        prof = self.client.put("/api/auth/profile", json={"display_name": "Aghisna Dev"})
        self.assertEqual(prof.status_code, 200)
        self.assertEqual(prof.get_json()["display_name"], "Aghisna Dev")

        fake_avatar = (io.BytesIO(b"\x89PNG\r\n\x1a\n"), "me.png")
        av = self.client.post("/api/auth/avatar", data={"file": fake_avatar}, content_type="multipart/form-data")
        self.assertEqual(av.status_code, 200)
        self.assertTrue(av.get_json()["avatar_url"].startswith("/avatars/"))

        av_del = self.client.delete("/api/auth/avatar")
        self.assertEqual(av_del.status_code, 200)
        self.assertEqual(av_del.get_json()["avatar_url"], "")

    def test_02_settings_and_wallpaper_upload(self) -> None:
        self._ensure_authenticated()
        res = self.client.get("/api/settings")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.get_json()["wallpapers"]), 1)

        bing = self.client.get("/api/wallpapers/bing")
        self.assertEqual(bing.status_code, 200)
        self.assertTrue(bing.get_json()["ok"])

        bing2 = self.client.get("/api/wallpapers/bing")
        self.assertEqual(bing2.status_code, 200)
        if bing.get_json().get("pool_size", 0) > 1:
            self.assertNotEqual(bing.get_json()["url"], bing2.get_json()["url"])

        upd = self.client.put(
            "/api/settings",
            json={"weather_city": "Bandung", "language": "en", "wallpaper_blur": 4, "card_blur": 16, "wallpaper_dim": 20},
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.get_json()["ui"]["language"], "en")
        self.assertEqual(upd.get_json()["ui"]["weather_city"], "Bandung")
        self.assertEqual(upd.get_json()["ui"]["card_blur"], 16)

        fake_svg = (io.BytesIO(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"), "custom.svg")
        up_res = self.client.post("/api/wallpapers/upload", data={"file": fake_svg}, content_type="multipart/form-data")
        self.assertEqual(up_res.status_code, 200)
        url = up_res.get_json()["url"]
        self.assertTrue(url.startswith("/wallpapers/"))

    def test_03_file_manager_operations_and_security(self) -> None:
        self._ensure_authenticated()
        root_path = str(config.DEFAULT_STORAGE_DIR)

        from casabox import filemanager as fm_mod

        self.assertTrue(fm_mod._is_blocked_by_autofs("/mnt/NAS", {"/mnt/NAS", "/mnt/UTAMA"}))
        self.assertFalse(fm_mod._is_blocked_by_autofs("/mnt", {"/mnt/NAS"}))

        roots_res = self.client.get("/api/files/roots")
        self.assertEqual(roots_res.status_code, 200)
        roots_json = roots_res.get_json()
        self.assertIn("unmounted_disks", roots_json)
        self.assertIn("user_folders", roots_json)

        from casabox import system as sys_mod

        for fs in ("exfat", "vfat", "msdos", "ntfs", "ext4"):
            self.assertIn(fs, sys_mod.SUPPORTED_USB_FS)

        trav = self.client.get("/api/files/list", query_string={"path": str(Path(root_path).parent.parent)})
        self.assertEqual(trav.status_code, 400)

        mk = self.client.post("/api/files/mkdir", json={"path": root_path, "name": "TestDir"})
        self.assertEqual(mk.status_code, 200)
        dir_path = mk.get_json()["item"]["path"]

        nf = self.client.post("/api/files/newfile", json={"path": dir_path, "name": "notes.txt"})
        self.assertEqual(nf.status_code, 200)
        file_path = nf.get_json()["item"]["path"]

        wr = self.client.put("/api/files/write", json={"path": file_path, "content": "Halo STB HG680P!"})
        self.assertEqual(wr.status_code, 200)

        rd = self.client.get("/api/files/read", query_string={"path": file_path})
        self.assertEqual(rd.status_code, 200)
        self.assertEqual(rd.get_json()["content"], "Halo STB HG680P!")

        up = self.client.post(
            "/api/files/upload",
            data={"path": dir_path, "files": (io.BytesIO(b"binary-data"), "hello.bin")},
            content_type="multipart/form-data",
        )
        self.assertEqual(up.status_code, 200)

        cmp_res = self.client.post(
            "/api/files/compress",
            json={"paths": [file_path], "name": "backup.zip", "dest": dir_path},
        )
        self.assertEqual(cmp_res.status_code, 200)
        zip_path = cmp_res.get_json()["item"]["path"]

        ext_res = self.client.post("/api/files/extract", json={"path": zip_path, "dest": dir_path})
        self.assertEqual(ext_res.status_code, 200)

        srch = self.client.get("/api/files/search", query_string={"path": root_path, "q": "notes"})
        self.assertEqual(srch.status_code, 200)
        self.assertGreaterEqual(len(srch.get_json()["items"]), 1)

        star1 = self.client.post("/api/files/starred", json={"path": dir_path, "name": "TestDir"})
        self.assertEqual(star1.status_code, 200)
        self.assertEqual(len(star1.get_json()["starred"]), 1)
        star2 = self.client.post("/api/files/starred", json={"path": dir_path, "name": "TestDir"})
        self.assertEqual(star2.status_code, 200)
        self.assertEqual(len(star2.get_json()["starred"]), 0)

        rn = self.client.post("/api/files/rename", json={"path": file_path, "new_name": "renamed.txt"})
        self.assertEqual(rn.status_code, 200)

        from PIL import Image

        exif_img = Path(dir_path) / "photo_exif.jpg"
        im = Image.new("RGB", (64, 48), color=(40, 120, 220))
        exif = im.getexif()
        exif[0x010F] = "NeoCam"
        exif[0x0110] = "HG680P Pro"
        im.save(exif_img, format="JPEG", exif=exif)

        mi_res = self.client.get("/api/files/media-info", query_string={"path": str(exif_img)})
        self.assertEqual(mi_res.status_code, 200)
        mi = mi_res.get_json()["media_info"]
        self.assertEqual(mi["media"]["width"], 64)
        self.assertEqual(mi["media"]["height"], 48)
        self.assertEqual(mi["media"]["exif"]["camera"], "NeoCam HG680P Pro")

        dl = self.client.post("/api/files/delete", json={"paths": [dir_path]})
        self.assertEqual(dl.status_code, 200)

        cl_add = self.client.post(
            "/api/cloud/remotes",
            json={"provider": "webdav", "name": "Nextcloud", "endpoint": "https://cloud.example.com/dav"},
        )
        self.assertEqual(cl_add.status_code, 200)
        rid = cl_add.get_json()["remote"]["id"]
        cl_list = self.client.get("/api/cloud/remotes").get_json()
        self.assertEqual(len(cl_list["remotes"]), 1)
        cl_del = self.client.delete(f"/api/cloud/remotes/{rid}")
        self.assertEqual(cl_del.status_code, 200)

    def test_04_smb_per_folder_password_shares(self) -> None:
        self._ensure_authenticated()
        root_path = str(config.DEFAULT_STORAGE_DIR)

        priv = self.client.post(
            "/api/smb/shares",
            json={
                "name": "Rahasia",
                "path": str(Path(root_path) / "Rahasia"),
                "access_mode": "password",
                "username": "user_rahasia",
                "password": "folderpass123",
                "read_only": False,
                "create_dir": True,
            },
        )
        self.assertEqual(priv.status_code, 200)

        pub = self.client.post(
            "/api/smb/shares",
            json={
                "name": "Film",
                "path": str(Path(root_path) / "Film"),
                "access_mode": "public",
                "read_only": True,
                "create_dir": True,
            },
        )
        self.assertEqual(pub.status_code, 200)

        listed = self.client.get("/api/smb/shares").get_json()
        self.assertEqual(len(listed["shares"]), 2)
        for s in listed["shares"]:
            self.assertNotIn("password", s)
        conf = listed["generated_conf"]
        self.assertIn("[Rahasia]", conf)
        self.assertIn("valid users = user_rahasia", conf)
        self.assertIn("guest ok = no", conf)
        self.assertIn("[Film]", conf)
        self.assertIn("guest ok = yes", conf)
        self.assertIn("guest only = yes", conf)
        self.assertIn("force user = nobody", conf)

        sid = listed["shares"][0]["id"]
        dres = self.client.delete(f"/api/smb/shares/{sid}")
        self.assertEqual(dres.status_code, 200)

        # Verify moving & renaming a shared folder automatically updates SMB share path
        movable = Path(root_path) / "Film"
        dest_parent = Path(root_path) / "MovedTarget"
        dest_parent.mkdir(parents=True, exist_ok=True)
        mv = self.client.post("/api/files/copy-move", json={"paths": [str(movable)], "dest": str(dest_parent), "move": True})
        self.assertEqual(mv.status_code, 200)
        moved_path = str((dest_parent / "Film").resolve())

        listed_after_move = self.client.get("/api/smb/shares").get_json()
        self.assertEqual(listed_after_move["shares"][0]["path"], moved_path)

        rn = self.client.post("/api/files/rename", json={"path": moved_path, "new_name": "FilmHD"})
        self.assertEqual(rn.status_code, 200)
        renamed_path = str((dest_parent / "FilmHD").resolve())

        listed_after_rename = self.client.get("/api/smb/shares").get_json()
        self.assertEqual(listed_after_rename["shares"][0]["path"], renamed_path)
        self.assertIn(renamed_path, listed_after_rename["generated_conf"])

        # Deleting the shared folder cleans up orphaned share
        dl = self.client.post("/api/files/delete", json={"paths": [str(dest_parent)]})
        self.assertEqual(dl.status_code, 200)
        listed_after_del = self.client.get("/api/smb/shares").get_json()
        self.assertEqual(len(listed_after_del["shares"]), 0)

    def test_05_docker_compose_validation_and_app_meta(self) -> None:
        self._ensure_authenticated()

        bad_yml = self.client.post(
            "/api/docker/deploy/compose",
            json={"name": "badstack", "yaml": "foo: bar", "run_up": False},
        )
        self.assertEqual(bad_yml.status_code, 400)

        good_yml = self.client.post(
            "/api/docker/deploy/compose",
            json={
                "name": "adguard",
                "yaml": "services:\n  adguard:\n    image: adguard/adguardhome:latest\n    ports:\n      - '3000:3000'\n",
                "run_up": False,
                "app": {"container_name": "adguard", "display_name": "AdGuard Home", "port": 3000, "icon": "🛡️"},
            },
        )
        self.assertEqual(good_yml.status_code, 200)

        ov = self.client.get("/api/docker/overview")
        self.assertEqual(ov.status_code, 200)
        data = ov.get_json()
        self.assertEqual(len(data["stacks"]), 1)
        self.assertEqual(data["stacks"][0]["name"], "adguard")

    def test_06_host_terminal_auth_and_session(self) -> None:
        self._ensure_authenticated()

        bad = self.client.post("/api/terminal/login", json={"username": "Majalengka", "password": "wrong"})
        self.assertEqual(bad.status_code, 401)

        ok = self.client.post("/api/terminal/login", json={"username": "Majalengka", "password": "24434"})
        self.assertEqual(ok.status_code, 200)
        sess = ok.get_json()
        sid = sess["session_id"]
        self.assertTrue(sess["alive"])

        wr = self.client.post("/api/terminal/input", json={"session_id": sid, "data": "echo NEOSPACE_TERM_OK\r\n"})
        self.assertEqual(wr.status_code, 200)

        out_res = self.client.get("/api/terminal/output", query_string={"session_id": sid, "cursor": 0})
        self.assertEqual(out_res.status_code, 200)
        self.assertIn("chunks", out_res.get_json())

        cl = self.client.post("/api/terminal/close", json={"session_id": sid})
        self.assertEqual(cl.status_code, 200)

        after = self.client.get("/api/terminal/output", query_string={"session_id": sid, "cursor": 0})
        self.assertEqual(after.status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
