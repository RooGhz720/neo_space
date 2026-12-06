# NeoSpace — Personal NAS & Docker Panel untuk Linux & Armbian STB

Panel manajemen NAS & Docker yang ringan, minimalis, dan modern (mendukung **Bahasa Indonesia** & **English**) — fokus pada **NAS + SMB Share (password per folder)**, **File Manager Fullscreen**, **Cloud Storage**, **Wallpaper Bing Otomatis**, dan **dukungan Docker Eksternal** tanpa App Store.

## Fitur Utama
- **Homescreen Glassmorphism:** Jam, tanggal, cuaca (*weather*), sapaan, daftar penyimpanan internal/eksternal (*scrollable*), status sistem (CPU, Suhu SoC, RAM, Swap, Status Jaringan, Waktu Aktif), serta App Drawer & User Dock di pojok kanan bawah.
- **Wallpaper Bing Otomatis:** 1 wallpaper bawaan + rotasi wallpaper Bing otomatis tiap muat ulang browser + unggah wallpaper sendiri.
- **File Manager Fullscreen:** Semua partisi otomatis terdeteksi, menu titik tiga (`⋮`), drag & drop unggah, pratinjau gambar/video/audio/PDF, editor teks, kompres/ekstrak ZIP, **Berbagi (SMB)**, dan **Penyimpanan Cloud** (Google Drive API / WebDAV / Rclone).
- **SMB / Samba Share (Password per Folder):** Mode Publik atau Privat (username + password khusus per folder).
- **Docker Eksternal Tanpa App Store:** Deploy via Docker Compose YAML maupun Custom Container + log & stats + menu kontekstual titik tiga.

---

## Cara Install Cepat di Linux (One-Liner via GitHub)
Setelah repository ini di-upload ke GitHub (ganti `USER/REPO` dengan username & nama repo GitHub Anda, dan isi variabel `NEOSPACE_REPO` di baris atas `install.sh`):

```bash
curl -fsSL https://raw.githubusercontent.com/USER/REPO/main/install.sh | sudo bash
```

Atau dengan `git clone`:
```bash
git clone https://github.com/USER/REPO.git
cd REPO
sudo bash install.sh
```

`install.sh` dioptimalkan untuk **Debian Bookworm ARM (`arm64` / `armhf`)** serta mendukung distro Linux lain (`apt`, `dnf`, `yum`, `pacman`, `apk`).

### Perintah CLI Setelah Terpasang
```bash
neospace status     # Cek status service
neospace restart    # Restart panel
neospace logs       # Lihat log live
neospace env        # Edit .env dan restart otomatis
neospace update     # Perbarui dari GitHub
neospace uninstall  # Hapus NeoSpace
```

---

## Requirement & Environment (`.env`)
Salin `.env.example` menjadi `.env` bila ingin menyesuaikan konfigurasi:
- `CASALITE_HOST`: Default `0.0.0.0`
- `CASALITE_PORT`: Default `8080`
- `CASALITE_DATA_DIR`: Default `./data` (atau `/opt/neospace/data` di systemd)
- `CASALITE_STORAGE_ROOTS`: Opsional, daftar path manual dipisah `:` (Linux) atau `;` (Windows)
- `DOCKER_SOCKET`: Default `/var/run/docker.sock` (atau `DOCKER_HOST=tcp://...`)
- `CASALITE_AUTH_DISABLED`: `0` (aktif) atau `1` (nonaktif)

**Login Default:** Username `Majalengka` / Password `24434` (Nama Tampilan: `Aghisna`).

---

## Alternatif: Jalankan via Docker Compose
```bash
docker compose up -d --build
```

## Menjalankan di Windows (Lokal)
```powershell
py app.py
```
Buka `http://127.0.0.1:8080` di browser.
