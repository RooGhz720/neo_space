# NeoSpace — Personal NAS & Docker Panel untuk Linux & Armbian STB

Panel manajemen NAS & Docker yang ringan, minimalis, dan modern (mendukung **Bahasa Indonesia** & **English**) — fokus pada **NAS + SMB Share (password per folder)**, **File Manager Fullscreen**, **Cloud Storage**, **Wallpaper Bing Otomatis**, **Update Sistem 1-Klik dari GitHub**, dan **dukungan Docker Eksternal** tanpa App Store.

## Cara Install Cepat di Linux (One-Liner)
```bash
curl -fsSL https://raw.githubusercontent.com/RooGhz720/neo_space/main/install.sh | sudo bash
```

Atau dari hasil `git clone`:
```bash
git clone https://github.com/RooGhz720/neo_space.git
cd neo_space
sudo bash install.sh
```

`install.sh` otomatis berjalan di **port 80**, memasang **Avahi mDNS (`<hostname>.local`)** dan **WSDD/Samba** agar terlihat di jaringan lokal, dan dioptimalkan untuk **Debian Bookworm ARM (`arm64` / `armhf`)**.

### Update Sistem
- **Dari WebUI:** Klik profil **Aghisna** di pojok kanan bawah → pilih **Update Sistem** (*System Update*) → **Update Sekarang**.
- **Dari Terminal:** `sudo neospace update`

### Perintah CLI
```bash
neospace status     # Cek status service
neospace restart    # Restart panel
neospace logs       # Lihat log live
neospace env        # Edit .env dan restart otomatis
neospace update     # Perbarui langsung dari GitHub
neospace uninstall  # Hapus NeoSpace
```

---

## Requirement & Environment (`.env`)
Salin `.env.example` menjadi `.env` bila ingin menyesuaikan konfigurasi:
- `NEOSPACE_HOST`: Default `0.0.0.0`
- `NEOSPACE_PORT`: Default `80` (di installer Linux) / `8080` (dev lokal)
- `NEOSPACE_REPO`: Default `RooGhz720/neo_space`
- `NEOSPACE_BRANCH`: Default `main`
- `NEOSPACE_DATA_DIR`: Default `./data` (atau `/opt/neospace/data` di systemd)
- `NEOSPACE_STORAGE_ROOTS`: Opsional, daftar path manual dipisah `:` (Linux) atau `;` (Windows)
- `DOCKER_SOCKET`: Default `/var/run/docker.sock` (atau `DOCKER_HOST=tcp://...`)
- `NEOSPACE_AUTH_DISABLED`: `0` (aktif) atau `1` (nonaktif)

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
