#!/usr/bin/env bash
set -euo pipefail

# NeoSpace Easy Installer untuk Semua Linux (Dioptimalkan untuk Debian Bookworm ARM / STB HG680P)
#
# Pemasangan langsung dari GitHub (One-Liner):
#   curl -fsSL https://raw.githubusercontent.com/RooGhz720/neo_space/main/install.sh | sudo bash
#
# Atau dari folder lokal hasil git clone:
#   sudo bash install.sh
#
# Opsi lain:
#   sudo bash install.sh --uninstall

NEOSPACE_REPO="${NEOSPACE_REPO:-RooGhz720/neo_space}"
NEOSPACE_BRANCH="${NEOSPACE_BRANCH:-main}"

APP_NAME="neospace"
APP_DIR="/opt/neospace"
ENV_FILE="${APP_DIR}/.env"
ARCH="$(uname -m)"
HOST_NAME="$(hostname -s 2>/dev/null || echo 'neospace')"

# Port default 80 agar cukup buka http://<IP> atau http://<hostname>.local tanpa :port
if [[ -n "${NEOSPACE_PORT:-}" ]]; then
  PORT="${NEOSPACE_PORT}"
elif [[ -n "${CASALITE_PORT:-}" ]]; then
  PORT="${CASALITE_PORT}"
elif ss -tln 2>/dev/null | grep -qE '[:.]80\s'; then
  echo "[!] Port 80 sedang dipakai layanan lain, memakai port 8080."
  PORT="8080"
else
  PORT="80"
fi

SCRIPT_PATH="${BASH_SOURCE[0]:-}"
if [[ -n "${SCRIPT_PATH}" && -f "${SCRIPT_PATH}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${SCRIPT_PATH}")" && pwd)"
else
  SCRIPT_DIR=""
fi

if [[ $EUID -ne 0 ]]; then
  echo "[!] Jalankan script ini sebagai root (gunakan sudo)."
  exit 1
fi

if [[ "${1:-}" == "--uninstall" ]]; then
  echo "[*] Menghapus layanan NeoSpace (dan sisa layanan lama bila ada)..."
  systemctl disable --now "${APP_NAME}" casalite >/dev/null 2>&1 || true
  rm -f "/etc/systemd/system/${APP_NAME}.service" /etc/systemd/system/casalite.service
  rm -f "/etc/avahi/services/${APP_NAME}.service" /etc/avahi/services/casalite.service
  rm -f "/etc/samba/${APP_NAME}.conf" /etc/samba/casalite.conf
  if [[ -f /etc/samba/smb.conf ]]; then
    sed -i '/neospace\.conf/d;/casalite\.conf/d' /etc/samba/smb.conf || true
    systemctl reload-or-restart smbd >/dev/null 2>&1 || true
  fi
  rm -f "/usr/local/bin/${APP_NAME}" /usr/local/bin/casalite
  rm -rf /opt/casalite
  systemctl daemon-reload >/dev/null 2>&1 || true

  INSTALLED_PKGS_FILE="${APP_DIR}/.installed_pkgs"
  SAVED_PKGS=""
  if [[ -f "${INSTALLED_PKGS_FILE}" ]]; then
    SAVED_PKGS="$(tr '\n' ' ' < "${INSTALLED_PKGS_FILE}" | xargs || true)"
  fi

  read -r -p "Hapus seluruh data, storage user, & folder ${APP_DIR}? [y/N]: " DEL_DATA </dev/tty || DEL_DATA="n"
  if [[ "${DEL_DATA,,}" == "y" ]]; then
    rm -rf "${APP_DIR}"
    echo "[✓] Seluruh data & ${APP_DIR} dihapus."
  else
    find "${APP_DIR}" -mindepth 1 -maxdepth 1 ! -name 'data' ! -name '.env' -exec rm -rf {} + 2>/dev/null || true
    echo "[*] Data di ${APP_DIR}/data dipertahankan."
  fi

  read -r -p "Hapus juga paket yang diperlukan NeoSpace (Samba, Avahi, WSDD, Python libs)? [y/N]: " DEL_PKGS </dev/tty || DEL_PKGS="n"
  if [[ "${DEL_PKGS,,}" == "y" ]]; then
    PKGS_TO_REMOVE="${SAVED_PKGS:-python3-flask python3-psutil python3-yaml python3-jwt python3-bcrypt python3-pil python3-waitress samba samba-common-bin avahi-daemon wsdd}"
    if command -v apt-get >/dev/null 2>&1; then
      apt-get purge -y ${PKGS_TO_REMOVE} || true
      apt-get autoremove -y --purge || true
    elif command -v dnf >/dev/null 2>&1; then
      dnf remove -y ${PKGS_TO_REMOVE} || true
    elif command -v pacman >/dev/null 2>&1; then
      pacman -Rns --noconfirm samba avahi || true
    elif command -v apk >/dev/null 2>&1; then
      apk del samba avahi || true
    fi
    echo "[✓] Paket dependensi NeoSpace telah dihapus."
  fi

  read -r -p "Hapus juga Docker Engine? (Pilih N jika ingin lanjut pasang CasaOS) [y/N]: " DEL_DOCKER </dev/tty || DEL_DOCKER="n"
  if [[ "${DEL_DOCKER,,}" == "y" ]]; then
    if command -v apt-get >/dev/null 2>&1; then
      apt-get purge -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin docker.io docker-compose || true
      apt-get autoremove -y --purge || true
    elif command -v dnf >/dev/null 2>&1; then
      dnf remove -y docker docker-compose || true
    elif command -v pacman >/dev/null 2>&1; then
      pacman -Rns --noconfirm docker docker-compose || true
    fi
    echo "[✓] Docker Engine telah dihapus."
  fi

  echo "[✓] Uninstall NeoSpace selesai."
  exit 0
fi

echo "=================================================="
echo " NeoSpace Installer (Host: ${HOST_NAME}, Arch: ${ARCH})"
echo " Repo: https://github.com/${NEOSPACE_REPO}"
echo "=================================================="

detect_pkg_mgr() {
  if command -v apt-get >/dev/null 2>&1; then echo "apt"
  elif command -v dnf >/dev/null 2>&1; then echo "dnf"
  elif command -v yum >/dev/null 2>&1; then echo "yum"
  elif command -v pacman >/dev/null 2>&1; then echo "pacman"
  elif command -v apk >/dev/null 2>&1; then echo "apk"
  else echo "unknown"
  fi
}

PKG_MGR="$(detect_pkg_mgr)"
echo "[1/6] Memasang dependensi sistem (${PKG_MGR}) & discovery jaringan (Avahi/WSDD)..."

case "${PKG_MGR}" in
  apt)
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -y
    # Pada Debian Bookworm (arm64/armhf/amd64), gunakan paket biner APT agar tidak compile Rust/C di STB
    apt-get install -y --no-install-recommends \
      python3 python3-venv python3-pip \
      python3-flask python3-psutil python3-yaml python3-jwt python3-bcrypt python3-pil \
      samba samba-common-bin avahi-daemon curl tar ca-certificates util-linux \
      exfatprogs ntfs-3g dosfstools e2fsprogs
    apt-get install -y --no-install-recommends python3-waitress wsdd || true
    ;;
  dnf|yum)
    "${PKG_MGR}" install -y python3 python3-pip samba samba-common-tools avahi curl tar util-linux e2fsprogs dosfstools || true
    "${PKG_MGR}" install -y exfatprogs ntfs-3g || true
    ;;
  pacman)
    pacman -Sy --noconfirm python python-pip samba avahi curl tar util-linux exfatprogs ntfs-3g dosfstools e2fsprogs
    ;;
  apk)
    apk add --no-cache python3 py3-pip samba avahi curl tar util-linux exfatprogs ntfs-3g dosfstools e2fsprogs
    ;;
  *)
    echo "[!] Package manager tidak dikenali. Pastikan python3, pip, curl, tar, samba, avahi, dan docker tersedia."
    ;;
esac

echo "[2/6] Memeriksa Docker Engine & layanan discovery jaringan..."
if ! command -v docker >/dev/null 2>&1; then
  echo "[*] Memasang Docker..."
  if [[ "${PKG_MGR}" == "apt" ]]; then
    curl -fsSL https://get.docker.com | sh || apt-get install -y docker.io docker-compose-plugin || apt-get install -y docker.io docker-compose
  elif [[ "${PKG_MGR}" == "pacman" ]]; then
    pacman -S --noconfirm docker docker-compose
  elif [[ "${PKG_MGR}" == "dnf" ]]; then
    dnf install -y docker docker-compose || curl -fsSL https://get.docker.com | sh
  else
    curl -fsSL https://get.docker.com | sh || true
  fi
fi

if command -v systemctl >/dev/null 2>&1; then
  systemctl enable --now smbd nmbd avahi-daemon docker >/dev/null 2>&1 || true
  systemctl enable --now wsdd >/dev/null 2>&1 || true
fi

TMP_CLONE=""
cleanup_tmp() {
  if [[ -n "${TMP_CLONE}" && -d "${TMP_CLONE}" ]]; then
    rm -rf "${TMP_CLONE}"
  fi
}
trap cleanup_tmp EXIT

# Tentukan sumber file: lokal atau unduh langsung dari GitHub
if [[ -n "${SCRIPT_DIR}" && -f "${SCRIPT_DIR}/app.py" && -f "${SCRIPT_DIR}/requirements.txt" ]]; then
  SRC_DIR="${SCRIPT_DIR}"
else
  echo "[*] Mengunduh NeoSpace dari GitHub (${NEOSPACE_REPO}@${NEOSPACE_BRANCH})..."
  TMP_CLONE="$(mktemp -d /tmp/neospace-src.XXXXXX)"
  TAR_URL="https://github.com/${NEOSPACE_REPO}/archive/refs/heads/${NEOSPACE_BRANCH}.tar.gz"
  curl -fsSL "${TAR_URL}" | tar -xz -C "${TMP_CLONE}" --strip-components=1
  SRC_DIR="${TMP_CLONE}"
fi

echo "[3/6] Menyalin NeoSpace ke ${APP_DIR}..."
mkdir -p "${APP_DIR}" "${APP_DIR}/data"
if [[ "${PKG_MGR}" == "apt" ]]; then
  printf "%s\n" python3-flask python3-psutil python3-yaml python3-jwt python3-bcrypt python3-pil python3-waitress samba samba-common-bin avahi-daemon wsdd exfatprogs ntfs-3g dosfstools > "${APP_DIR}/.installed_pkgs"
fi
if [[ "${SRC_DIR}" != "${APP_DIR}" ]]; then
  tar -C "${SRC_DIR}" --exclude='./data' --exclude='./.env' --exclude='./venv' --exclude='./__pycache__' --exclude='./.git' -cf - . | tar -C "${APP_DIR}" -xf -
fi

if [[ ! -f "${ENV_FILE}" ]]; then
  if [[ -f "${APP_DIR}/.env.example" ]]; then
    cp "${APP_DIR}/.env.example" "${ENV_FILE}"
    sed -i "s/^NEOSPACE_PORT=.*/NEOSPACE_PORT=${PORT}/" "${ENV_FILE}"
  else
    cat >"${ENV_FILE}" <<EOF
NEOSPACE_HOST=0.0.0.0
NEOSPACE_PORT=${PORT}
NEOSPACE_REPO=${NEOSPACE_REPO}
NEOSPACE_BRANCH=${NEOSPACE_BRANCH}
NEOSPACE_DATA_DIR=${APP_DIR}/data
DOCKER_SOCKET=/var/run/docker.sock
EOF
  fi
fi

# Catat commit hash terbaru dari GitHub agar fitur 'Update Sistem' di WebUI langsung akurat
LATEST_SHA="$(curl -fsSL -H 'Accept: application/vnd.github+json' "https://api.github.com/repos/${NEOSPACE_REPO}/commits/${NEOSPACE_BRANCH}" 2>/dev/null | python3 -c "import sys,json; print((json.load(sys.stdin).get('sha') or '')[:7])" 2>/dev/null || true)"
if [[ -n "${LATEST_SHA}" ]]; then
  python3 -c "import json,time; open('${APP_DIR}/data/version.json','w').write(json.dumps({'version':'1.0.0','commit':'${LATEST_SHA}','updated_at':time.strftime('%Y-%m-%d %H:%M:%S'),'repo':'${NEOSPACE_REPO}','branch':'${NEOSPACE_BRANCH}'},indent=2))" || true
fi

echo "[4/6] Menyiapkan Python virtual environment (--system-site-packages)..."
python3 -m venv --system-site-packages "${APP_DIR}/venv"
if ! "${APP_DIR}/venv/bin/python" -c "import flask, psutil, yaml, jwt, bcrypt, PIL, waitress" >/dev/null 2>&1; then
  "${APP_DIR}/venv/bin/pip" install --prefer-binary --no-cache-dir -r "${APP_DIR}/requirements.txt"
fi

echo "[5/6] Membuat service systemd, Avahi mDNS (${HOST_NAME}.local), & CLI '${APP_NAME}'..."
systemctl disable --now casalite >/dev/null 2>&1 || true
rm -f /etc/systemd/system/casalite.service /etc/avahi/services/casalite.service
if [[ -d /etc/avahi/services ]]; then
  cat >"/etc/avahi/services/${APP_NAME}.service" <<EOF
<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name replace-wildcards="yes">NeoSpace (%h)</name>
  <service>
    <type>_http._tcp</type>
    <port>${PORT}</port>
  </service>
</service-group>
EOF
  systemctl restart avahi-daemon >/dev/null 2>&1 || true
fi

if command -v systemctl >/dev/null 2>&1; then
  cat >"/etc/systemd/system/${APP_NAME}.service" <<EOF
[Unit]
Description=NeoSpace - Personal NAS & Docker Panel
After=network-online.target docker.service smbd.service avahi-daemon.service
Wants=network-online.target docker.service smbd.service avahi-daemon.service

[Service]
Type=simple
User=root
WorkingDirectory=${APP_DIR}
EnvironmentFile=${ENV_FILE}
ExecStart=${APP_DIR}/venv/bin/python ${APP_DIR}/app.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

  systemctl daemon-reload
  systemctl enable --now "${APP_NAME}"
  systemctl restart "${APP_NAME}" || true
fi

cat >"/usr/local/bin/${APP_NAME}" <<EOF
#!/usr/bin/env bash
case "\${1:-status}" in
  start|stop|restart|status) systemctl "\${1:-status}" ${APP_NAME} ;;
  logs) journalctl -u ${APP_NAME} -f -n 100 ;;
  env) \${EDITOR:-nano} ${ENV_FILE} && systemctl restart ${APP_NAME} ;;
  update) NEOSPACE_REPO="${NEOSPACE_REPO}" NEOSPACE_BRANCH="${NEOSPACE_BRANCH}" curl -fsSL "https://raw.githubusercontent.com/${NEOSPACE_REPO}/${NEOSPACE_BRANCH}/install.sh" | bash ;;
  uninstall) bash ${APP_DIR}/install.sh --uninstall ;;
  *) echo "Penggunaan: ${APP_NAME} {start|stop|restart|status|logs|env|update|uninstall}" ;;
esac
EOF
chmod +x "/usr/local/bin/${APP_NAME}"

echo "[6/6] Selesai!"
IP_ADDR=$(hostname -I 2>/dev/null | awk '{print $1}' || echo "127.0.0.1")
PORT_SUFFIX=""
if [[ "${PORT}" != "80" ]]; then
  PORT_SUFFIX=":${PORT}"
fi
echo ""
echo "=================================================="
echo " NeoSpace berhasil dipasang!"
echo " Buka via IP       : http://${IP_ADDR}${PORT_SUFFIX}"
echo " Buka via Hostname : http://${HOST_NAME}.local${PORT_SUFFIX}"
echo " Login Default     : Majalengka / 24434"
echo " Config Env        : ${ENV_FILE}"
echo " CLI Kontrol       : neospace {status|restart|logs|env|update|uninstall}"
echo "=================================================="
