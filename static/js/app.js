import { apiFetch, closeModal, escapeHtml, formatBytes, formatUptime, openModal, toast } from './api.js';
import { applyDomTranslations, getLang, setLang, t } from './i18n.js';
import { initFileManagerEvents, loadFileManager, prefetchFileManager } from './filemanager.js';
import {
  initDockerEvents,
  loadDockerView,
  openAppMetaModal,
  openContainerLogsModal,
  openDeployModal,
  setOnDockerChanged,
} from './docker.js';
import { initSmbEvents, loadSmbView } from './smb.js';
import { openTerminalModal } from './terminal.js';

const RING_CIRCUMFERENCE = 194.78;

const state = {
  ui: {},
  wallpapers: [],
  activeBingUrl: '',
  renderedWallpaperUrl: '',
  containers: [],
  dockerStatus: null,
  username: 'Majalengka',
  displayName: 'Aghisna',
  avatarUrl: '',
  setupRequired: false,
  activeView: 'dashboard',
  openContextCid: null,
  lastStorageSig: '',
  lastAppsSig: '',
};

let clockTimer = null;
let telemetryTimer = null;

// Minimalist modern SVG icons
const SVG_FILES_APP = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>`;
const SVG_DOCKER_APP = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/></svg>`;
const SVG_PLUS = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>`;
const SVG_DRIVE_INT = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="4" y="3" width="16" height="18" rx="2"/><line x1="8" y1="17" x2="16" y2="17"/><circle cx="15" cy="7" r="1"/></svg>`;
const SVG_DRIVE_USB = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 2v13"/><path d="M8 6l4-4 4 4"/><rect x="8" y="15" width="8" height="6" rx="1.5"/><path d="M6 10h2v2H6z"/><path d="M16 10h2v2h-2z"/></svg>`;

async function bootstrap() {
  applyDomTranslations();
  bindGlobalEvents();
  initFileManagerEvents();
  initDockerEvents();
  initSmbEvents();

  setOnDockerChanged((d) => {
    state.containers = d.containers || [];
    state.dockerStatus = d.docker;
    renderDashboardApps();
  });

  await checkAuthAndStart();
}

async function checkAuthAndStart() {
  try {
    const authRes = await apiFetch('/api/auth/status');
    state.setupRequired = authRes.setup_required;
    state.username = authRes.username || 'Majalengka';
    state.displayName = authRes.display_name || 'Aghisna';
    state.avatarUrl = authRes.avatar_url || '';

    if (!authRes.authenticated) {
      showAuthScreen(authRes.setup_required);
      return;
    }

    document.getElementById('auth-screen').classList.add('hidden');
    document.getElementById('app-shell').classList.remove('hidden');
    updateDockIdentity();
    startClock();
    renderDashboardApps();

    await Promise.allSettled([
      loadSettings(true),
      refreshSystemOverview(),
      refreshWeather(),
      loadDockerView(),
      checkSystemUpdateSilent(),
    ]);
    setTimeout(() => prefetchFileManager(), 120);

    if (telemetryTimer) clearInterval(telemetryTimer);
    telemetryTimer = setInterval(() => {
      if (state.activeView !== 'files') refreshSystemOverview();
    }, 4000);
  } catch (err) {
    toast(err.message, 'error');
  }
}

function renderAvatarInto(el) {
  if (!el) return;
  if (state.avatarUrl) {
    el.innerHTML = `<img src="${escapeHtml(state.avatarUrl)}" alt="" />`;
  } else {
    el.textContent = (state.displayName || 'A').charAt(0).toUpperCase();
  }
}

function updateDockIdentity() {
  const dname = state.displayName || 'Aghisna';
  renderAvatarInto(document.getElementById('dock-trigger-avatar'));
  renderAvatarInto(document.getElementById('settings-avatar-preview'));
  const trigName = document.getElementById('dock-trigger-name');
  if (trigName) trigName.textContent = dname;
  const clockName = document.getElementById('clock-user-name');
  if (clockName) clockName.textContent = dname;
  const setNameInp = document.getElementById('set-display-name');
  if (setNameInp) setNameInp.value = dname;
}

function showAuthScreen(isSetup) {
  document.getElementById('app-shell').classList.add('hidden');
  document.getElementById('auth-screen').classList.remove('hidden');
  const confirmGroup = document.getElementById('auth-confirm-group');
  const submitBtn = document.getElementById('auth-submit-btn');

  if (isSetup) {
    confirmGroup.classList.remove('hidden');
    submitBtn.textContent = t('login_setup_btn');
  } else {
    confirmGroup.classList.add('hidden');
    submitBtn.textContent = t('login_btn');
  }
}

function switchView(viewName, opts = {}) {
  state.activeView = viewName;
  document.getElementById('user-dock-menu').classList.add('hidden');

  ['files', 'docker', 'settings'].forEach((name) => {
    document.getElementById(`view-${name}`)?.classList.toggle('active', viewName === name);
  });

  if (viewName === 'files') loadFileManager(opts.path || null, opts.subMode || 'files');
  if (viewName === 'docker') loadDockerView();
  if (viewName === 'settings') loadSettings(false);
}

async function fetchBingWallpaper(forceRefresh = false) {
  if (state.activeBingUrl && !forceRefresh) {
    return state.activeBingUrl;
  }
  try {
    const bing = await apiFetch(`/api/wallpapers/bing?t=${Date.now()}`);
    if (bing?.url) {
      state.activeBingUrl = bing.url;
      return bing.url;
    }
  } catch {
    // offline fallback
  }
  return state.ui.wallpaper || '/static/wallpapers/aurora-glass.svg';
}

async function loadSettings(allowBingFetch = false) {
  const res = await apiFetch('/api/settings');
  state.ui = res.ui || {};
  state.wallpapers = res.wallpapers || [];

  if (state.ui.language) {
    setLang(state.ui.language);
    applyDomTranslations();
  }

  applyUiSettings();
  renderSettingsPanel();
  renderDashboardApps();

  if (state.ui.wallpaper_mode === 'bing' && (allowBingFetch || !state.activeBingUrl)) {
    fetchBingWallpaper(allowBingFetch && !state.activeBingUrl).then(() => applyUiSettings());
  }
}

function getEffectiveWallpaperUrl() {
  if (state.ui.wallpaper_mode === 'bing' && state.activeBingUrl) {
    return state.activeBingUrl;
  }
  return state.ui.wallpaper || '/static/wallpapers/aurora-glass.svg';
}

function applyUiSettings() {
  const ui = state.ui;
  const wallBg = document.getElementById('wallpaper-bg');
  const nextUrl = getEffectiveWallpaperUrl();
  if (nextUrl && state.renderedWallpaperUrl !== nextUrl) {
    state.renderedWallpaperUrl = nextUrl;
    if (nextUrl.startsWith('http')) {
      const pre = new Image();
      pre.onload = () => {
        if (state.renderedWallpaperUrl === nextUrl) {
          wallBg.style.backgroundImage = `url("${nextUrl}")`;
        }
      };
      pre.src = nextUrl;
    } else {
      wallBg.style.backgroundImage = `url("${nextUrl}")`;
    }
  }

  const blur = Number(ui.wallpaper_blur ?? 0);
  const dim = Number(ui.wallpaper_dim ?? 12) / 100;
  const cardBlur = Number(ui.card_blur ?? 24);
  document.documentElement.style.setProperty('--wallpaper-blur', `${blur}px`);
  document.documentElement.style.setProperty('--wallpaper-dim', `${dim}`);
  document.documentElement.style.setProperty('--card-blur', `${cardBlur}px`);

  document.getElementById('widget-clock')?.classList.toggle('hidden', ui.show_clock_widget === false);
  document.getElementById('widget-system')?.classList.toggle('hidden', ui.show_system_widget === false);
  document.getElementById('weather-box')?.classList.toggle('hidden', ui.show_weather === false);
}

function renderSettingsPanel() {
  const ui = state.ui;
  const setVal = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.value = val;
  };
  const setText = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.textContent = val;
  };
  const setChk = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.checked = val;
  };

  setVal('set-language', getLang());
  setVal('set-weather-city', ui.weather_city || 'Jakarta');
  setVal('set-wallpaper-blur', ui.wallpaper_blur ?? 0);
  setText('val-blur', ui.wallpaper_blur ?? 0);
  setVal('set-card-blur', ui.card_blur ?? 24);
  setText('val-card-blur', ui.card_blur ?? 24);
  setVal('set-wallpaper-dim', ui.wallpaper_dim ?? 12);
  setText('val-dim', ui.wallpaper_dim ?? 12);
  setChk('set-show-weather', ui.show_weather !== false);
  setChk('set-show-clock', ui.show_clock_widget !== false);
  setChk('set-clock-24h', ui.clock_24h !== false);
  setChk('set-clock-seconds', Boolean(ui.clock_seconds));
  setChk('set-show-system', ui.show_system_widget !== false);

  const isBing = ui.wallpaper_mode === 'bing';
  const bingThumb = `
    <div class="wall-thumb ${isBing ? 'active' : ''}" data-wall-mode="bing" style="background:linear-gradient(135deg,#0284c7,#1e293b)">
      <span>🌐 ${escapeHtml(t('settings_bing_name'))}</span>
    </div>`;

  const grid = document.getElementById('settings-wallpaper-grid');
  grid.innerHTML =
    bingThumb +
    state.wallpapers
      .map((w) => {
        const active = !isBing && ui.wallpaper === w.url ? 'active' : '';
        return `
          <div class="wall-thumb ${active}" data-wall-url="${escapeHtml(w.url)}" style="background-image:url('${escapeHtml(w.url)}')">
            <span>${escapeHtml(w.name)}</span>
          </div>`;
      })
      .join('');

  grid.querySelector('[data-wall-mode="bing"]')?.addEventListener('click', async () => {
    state.ui.wallpaper_mode = 'bing';
    await fetchBingWallpaper(true);
    await apiFetch('/api/settings', { method: 'PUT', body: { wallpaper_mode: 'bing' } });
    applyUiSettings();
    renderSettingsPanel();
    toast(t('toast_bing_active'));
  });

  grid.querySelectorAll('[data-wall-url]').forEach((el) => {
    el.addEventListener('click', async () => {
      state.ui.wallpaper_mode = 'fixed';
      state.ui.wallpaper = el.dataset.wallUrl;
      applyUiSettings();
      renderSettingsPanel();
      await apiFetch('/api/settings', {
        method: 'PUT',
        body: { wallpaper_mode: 'fixed', wallpaper: el.dataset.wallUrl },
      });
      toast(t('toast_wall_updated'));
    });
  });
}

function startClock() {
  const tick = () => {
    const now = new Date();
    const h = now.getHours();
    const use24 = state.ui.clock_24h !== false;
    const showSec = Boolean(state.ui.clock_seconds);
    const locale = getLang() === 'en' ? 'en-US' : 'id-ID';

    const timeStr = now
      .toLocaleTimeString(locale, {
        hour: '2-digit',
        minute: '2-digit',
        second: showSec ? '2-digit' : undefined,
        hour12: !use24,
      })
      .replace('.', ':');
    const dateStr = now.toLocaleDateString(locale, {
      weekday: 'long',
      day: 'numeric',
      month: 'long',
      year: 'numeric',
    });

    let greeting = t('greeting_night');
    if (h >= 4 && h < 11) greeting = t('greeting_morning');
    else if (h >= 11 && h < 15) greeting = t('greeting_afternoon');
    else if (h >= 15 && h < 19) greeting = t('greeting_evening');

    document.getElementById('clock-time').textContent = timeStr;
    document.getElementById('clock-date').textContent = dateStr;
    document.getElementById('clock-greeting').textContent = greeting;
  };
  tick();
  if (clockTimer) clearInterval(clockTimer);
  clockTimer = setInterval(tick, 1000);
}

async function refreshWeather() {
  try {
    const res = await apiFetch('/api/system/weather');
    const w = res.weather || {};
    document.getElementById('weather-icon').textContent = w.icon || '🌤️';
    document.getElementById('weather-temp').textContent =
      w.temp_c !== null && w.temp_c !== undefined ? `${Math.round(w.temp_c)}°C` : '-';
    document.getElementById('weather-city').textContent = w.city || 'STB';
  } catch {
    // offline fallback
  }
}

function setRingPercent(ringId, pct) {
  const el = document.getElementById(ringId);
  if (!el) return;
  const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
  const offset = RING_CIRCUMFERENCE - (clamped / 100) * RING_CIRCUMFERENCE;
  el.style.strokeDashoffset = `${offset}`;
}

function renderSidebarStorage(disks, unmounted = []) {
  const container = document.getElementById('home-storage-list');
  const hasMounted = Boolean(disks && disks.length);
  const hasUnmounted = Boolean(unmounted && unmounted.length);
  if (!hasMounted && !hasUnmounted) {
    if (state.lastStorageSig !== 'empty') {
      state.lastStorageSig = 'empty';
      container.innerHTML = `<div class="muted">${escapeHtml(t('storage_empty'))}</div>`;
    }
    return;
  }

  const sig =
    getLang() +
    '|' +
    (disks || []).map((d) => `${d.mountpoint}:${d.used}:${d.total}:${d.kind}:${d.healthy}`).join(',') +
    '|u:' +
    (unmounted || []).map((u) => `${u.device}:${u.fstype}:${u.size}`).join(',');
  if (state.lastStorageSig === sig) {
    return; // Skip DOM rewrite so scroll position stays butter smooth!
  }
  state.lastStorageSig = sig;

  const mountedHtml = (disks || [])
    .map((d) => {
      const isExt = d.kind === 'external';
      const ico = isExt ? SVG_DRIVE_USB : SVG_DRIVE_INT;
      const isHealthy = d.healthy !== false;
      const healthLabel = isHealthy ? t('storage_healthy') : t('storage_unhealthy');
      const fillClass = Number(d.percent) >= 88 ? 'mini-bar-fill danger-fill' : 'mini-bar-fill';
      return `
        <div class="storage-mini-card" title="${escapeHtml(d.mountpoint)}">
          <div class="storage-mini-top">
            <div class="storage-mini-ico">${ico}</div>
            <div style="min-width:0;flex:1">
              <div class="storage-mini-title">
                <span class="storage-mini-name">${escapeHtml(d.name)}</span>
                <span class="storage-badge-health ${isHealthy ? '' : 'warn'}">${escapeHtml(healthLabel)}</span>
              </div>
              <div class="storage-mini-cap">${escapeHtml(t('storage_used'))}: ${formatBytes(d.used)} · ${escapeHtml(t('storage_total'))}: ${formatBytes(d.total)}</div>
            </div>
          </div>
          <div class="mini-bar-track"><div class="${fillClass}" style="width:${Math.min(100, d.percent)}%"></div></div>
        </div>
      `;
    })
    .join('');

  const unmountedHtml = (unmounted || [])
    .map((u) => {
      return `
        <div class="storage-mini-card" title="${escapeHtml(u.device)}">
          <div class="storage-mini-top">
            <div class="storage-mini-ico">${SVG_DRIVE_USB}</div>
            <div style="min-width:0;flex:1">
              <div class="storage-mini-title">
                <span class="storage-mini-name">${escapeHtml(u.name)}</span>
                <span class="storage-badge-health warn">${escapeHtml(t('storage_unmounted'))}</span>
              </div>
              <div class="storage-mini-cap">${escapeHtml(u.device)} · ${formatBytes(u.size)}</div>
            </div>
          </div>
        </div>
      `;
    })
    .join('');

  container.innerHTML = mountedHtml + unmountedHtml;
}

function openStorageManagerModal(initialTab = 'storage') {
  let activeTab = initialTab;
  let formatTarget = null;

  openModal(
    t('storage_mgr_title'),
    `<div id="sm-root" class="stack-form"><div class="muted">${escapeHtml(t('storage_loading'))}</div></div>`,
    (body) => {
      const renderManager = async () => {
        const root = body.querySelector('#sm-root');
        if (!root) return;
        try {
          const res = await apiFetch('/api/storage/overview');
          const disks = res.disks || [];
          const drives = res.drives || [];
          const autoMountUsb = Boolean(res.auto_mount_usb ?? state.ui?.auto_mount_usb);

          const formatFormHtml = formatTarget
            ? `
              <form id="sm-format-form" class="sm-card" style="border-color:rgba(248,113,113,0.45)">
                <div style="font-weight:600;color:#fca5a5">${escapeHtml(t('storage_format_title'))}: ${escapeHtml(formatTarget.name)} (${escapeHtml(formatTarget.device)})</div>
                <div class="muted" style="color:#fecaca">${escapeHtml(t('storage_format_warn'))}</div>
                <div class="two-col-grid">
                  <div class="form-group">
                    <label>${escapeHtml(t('storage_format_fs'))}</label>
                    <select id="sm-fmt-fs">
                      <option value="ext4">ext4</option>
                      <option value="exfat">exFAT</option>
                      <option value="vfat">FAT32 (vfat)</option>
                      <option value="ntfs">NTFS</option>
                    </select>
                  </div>
                  <div class="form-group">
                    <label>${escapeHtml(t('storage_format_label'))}</label>
                    <input id="sm-fmt-label" type="text" placeholder="DATA" />
                  </div>
                </div>
                <div style="display:flex;gap:8px;justify-content:flex-end">
                  <button type="button" id="sm-fmt-cancel" class="btn btn-sm btn-glass">${escapeHtml(t('fm_cancel'))}</button>
                  <button type="submit" class="btn btn-sm btn-danger">${escapeHtml(t('storage_format_confirm'))}</button>
                </div>
              </form>
            `
            : '';

          const storageCardsHtml = disks.length
            ? disks
                .map((d) => {
                  const ico = d.kind === 'external' ? SVG_DRIVE_USB : SVG_DRIVE_INT;
                  const fsName = (d.fstype || '-').toUpperCase();
                  const osBadge = d.is_os
                    ? `<span class="badge badge-lock">${escapeHtml(t('storage_os_badge'))}</span>`
                    : `<span class="badge ${d.healthy !== false ? 'badge-ok' : 'badge-warn'}">${escapeHtml(d.healthy !== false ? t('storage_healthy') : t('storage_unhealthy'))}</span>`;
                  const fillClass = Number(d.percent) >= 88 ? 'mini-bar-fill danger-fill' : 'mini-bar-fill';
                  const canEject = !d.is_os && (d.mountpoint.startsWith('/media/') || d.mountpoint.startsWith('/mnt/'));
                  const canFormat = !d.is_os && String(d.device || '').startsWith('/dev/');
                  return `
                    <div class="sm-card">
                      <div class="sm-card-head">
                        <div class="sm-card-left">
                          <div class="sm-card-ico">${ico}</div>
                          <div style="min-width:0">
                            <div class="sm-card-title">${escapeHtml(d.name)} ${osBadge}</div>
                            <div class="sm-card-sub">${escapeHtml(t('storage_single_drive'))}, ${escapeHtml(fsName)}</div>
                            <div class="sm-card-sub">${escapeHtml(d.device || d.mountpoint)} | ${escapeHtml(t('storage_avail_of'))}: ${formatBytes(d.free)} (${escapeHtml(t('storage_of'))}: ${formatBytes(d.total)})</div>
                          </div>
                        </div>
                        <div class="sm-card-actions">
                          ${canFormat ? `<button type="button" class="btn btn-sm btn-glass" data-sm-format="${escapeHtml(d.device)}" data-sm-name="${escapeHtml(d.name)}">${escapeHtml(t('storage_format_btn'))}</button>` : ''}
                          ${canEject ? `<button type="button" class="btn btn-sm btn-danger" data-sm-eject="${escapeHtml(d.mountpoint)}">${escapeHtml(t('storage_remove_btn'))}</button>` : ''}
                        </div>
                      </div>
                      <div class="mini-bar-track"><div class="${fillClass}" style="width:${Math.min(100, d.percent)}%"></div></div>
                    </div>
                  `;
                })
                .join('')
            : `<div class="muted">${escapeHtml(t('storage_empty'))}</div>`;

          const driveCardsHtml = drives.length
            ? drives
                .map((dr) => {
                  const ico = dr.removable ? SVG_DRIVE_USB : SVG_DRIVE_INT;
                  const fsName = (dr.fstype || '-').toUpperCase();
                  const statusBadge = dr.is_os
                    ? `<span class="badge badge-lock">${escapeHtml(t('storage_os_badge'))}</span>`
                    : dr.mounted
                      ? `<span class="badge badge-ok">${escapeHtml(t('storage_mounted_badge'))}</span>`
                      : `<span class="badge badge-warn">${escapeHtml(t('storage_unmounted'))}</span>`;
                  const canMount = !dr.mounted && String(dr.device || '').startsWith('/dev/');
                  const canEject = dr.mounted && !dr.is_os && (dr.mountpoint.startsWith('/media/') || dr.mountpoint.startsWith('/mnt/'));
                  const canFormat = !dr.is_os && String(dr.device || '').startsWith('/dev/');
                  return `
                    <div class="sm-card">
                      <div class="sm-card-head">
                        <div class="sm-card-left">
                          <div class="sm-card-ico">${ico}</div>
                          <div style="min-width:0">
                            <div class="sm-card-title">${escapeHtml(dr.name)} ${statusBadge}</div>
                            <div class="sm-card-sub">${escapeHtml(dr.device)}${dr.model ? ` · ${escapeHtml(dr.model)}` : ''}</div>
                            <div class="sm-card-sub">${formatBytes(dr.size)} · ${escapeHtml(fsName)}${dr.mountpoint ? ` · ${escapeHtml(dr.mountpoint)}` : ''}</div>
                          </div>
                        </div>
                        <div class="sm-card-actions">
                          ${canMount ? `<button type="button" class="btn btn-sm btn-primary" data-sm-mount="${escapeHtml(dr.device)}">${escapeHtml(t('fm_mount'))}</button>` : ''}
                          ${canEject ? `<button type="button" class="btn btn-sm btn-glass" data-sm-eject="${escapeHtml(dr.mountpoint)}">${escapeHtml(t('fm_eject'))}</button>` : ''}
                          ${canFormat ? `<button type="button" class="btn btn-sm btn-danger" data-sm-format="${escapeHtml(dr.device)}" data-sm-name="${escapeHtml(dr.name)}">${escapeHtml(t('storage_format_btn'))}</button>` : ''}
                        </div>
                      </div>
                    </div>
                  `;
                })
                .join('')
            : `<div class="muted">${escapeHtml(t('storage_empty'))}</div>`;

          root.innerHTML = `
            <div class="sm-tabs-bar">
              <div class="subtabs">
                <button type="button" class="subtab ${activeTab === 'storage' ? 'active' : ''}" data-sm-tab="storage">${escapeHtml(t('storage_tab_storage'))}</button>
                <button type="button" class="subtab ${activeTab === 'drive' ? 'active' : ''}" data-sm-tab="drive">${escapeHtml(t('storage_tab_drive'))}</button>
              </div>
              <label class="sm-automount-toggle">
                <span>${escapeHtml(t('storage_auto_mount_usb'))}</span>
                <input id="sm-auto-mount-usb" type="checkbox" ${autoMountUsb ? 'checked' : ''} />
              </label>
            </div>
            ${formatFormHtml}
            <div class="sm-list">${activeTab === 'storage' ? storageCardsHtml : driveCardsHtml}</div>
          `;

          root.querySelectorAll('[data-sm-tab]').forEach((tabBtn) => {
            tabBtn.addEventListener('click', () => {
              activeTab = tabBtn.dataset.smTab;
              renderManager();
            });
          });

          root.querySelector('#sm-auto-mount-usb')?.addEventListener('change', async (e) => {
            const enabled = Boolean(e.target.checked);
            try {
              const upd = await apiFetch('/api/settings', { method: 'PUT', body: { auto_mount_usb: enabled } });
              state.ui = upd.ui || state.ui;
              toast(t('toast_saved'));
              await refreshSystemOverview();
              renderManager();
            } catch (err) {
              toast(err.message, 'error');
            }
          });

          root.querySelectorAll('[data-sm-mount]').forEach((btn) => {
            btn.addEventListener('click', async () => {
              try {
                await apiFetch('/api/storage/mount', { method: 'POST', body: { device: btn.dataset.smMount } });
                toast(t('fm_mounted_ok'));
                await refreshSystemOverview();
                renderManager();
              } catch (err) {
                toast(err.message, 'error');
              }
            });
          });

          root.querySelectorAll('[data-sm-eject]').forEach((btn) => {
            btn.addEventListener('click', async () => {
              if (!confirm(t('storage_eject_confirm'))) return;
              try {
                await apiFetch('/api/storage/unmount', { method: 'POST', body: { mountpoint: btn.dataset.smEject } });
                toast(t('fm_ejected_ok'));
                await refreshSystemOverview();
                renderManager();
              } catch (err) {
                toast(err.message, 'error');
              }
            });
          });

          root.querySelectorAll('[data-sm-format]').forEach((btn) => {
            btn.addEventListener('click', () => {
              formatTarget = { device: btn.dataset.smFormat, name: btn.dataset.smName };
              renderManager();
            });
          });

          root.querySelector('#sm-fmt-cancel')?.addEventListener('click', () => {
            formatTarget = null;
            renderManager();
          });

          root.querySelector('#sm-format-form')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            if (!formatTarget) return;
            const fstype = root.querySelector('#sm-fmt-fs').value;
            const label = root.querySelector('#sm-fmt-label').value.trim();
            try {
              await apiFetch('/api/storage/format', {
                method: 'POST',
                body: { device: formatTarget.device, fstype, label, remount: true },
              });
              formatTarget = null;
              toast(t('storage_formatted_ok'));
              await refreshSystemOverview();
              renderManager();
            } catch (err) {
              toast(err.message, 'error');
            }
          });
        } catch (err) {
          root.innerHTML = `<div class="form-error">${escapeHtml(err.message)}</div>`;
        }
      };

      renderManager();
    }
  );
}

async function refreshSystemOverview() {
  try {
    const res = await apiFetch('/api/system/overview');
    const sys = res.system;

    document.getElementById('top-host-ip').textContent = `${sys.hostname} · ${sys.ip_address}`;
    document.getElementById('clock-uptime').textContent = `${t('uptime_prefix')} : ${formatUptime(sys.uptime_seconds)}`;

    document.getElementById('stat-cpu').textContent = `${Math.round(sys.cpu.percent)}%`;
    setRingPercent('ring-cpu', sys.cpu.percent);
    document.getElementById('stat-temp').textContent =
      sys.cpu.temp_c !== null ? `${t('sys_temp')}: ${sys.cpu.temp_c}°C` : `${sys.cpu.cores} ${t('sys_core')}`;

    document.getElementById('stat-ram').textContent = `${Math.round(sys.memory.percent)}%`;
    setRingPercent('ring-ram', sys.memory.percent);
    document.getElementById('stat-ram-detail').textContent =
      `${formatBytes(sys.memory.used)} / ${formatBytes(sys.memory.total)}`;

    const swapRow = document.getElementById('swap-row');
    if (sys.swap?.active && sys.swap.total > 0) {
      swapRow.classList.remove('hidden');
      document.getElementById('stat-swap').textContent = `${sys.swap.percent}%`;
      document.getElementById('bar-swap').style.width = `${Math.min(100, sys.swap.percent)}%`;
      document.getElementById('stat-swap-detail').textContent =
        `${formatBytes(sys.swap.used)} / ${formatBytes(sys.swap.total)}`;
    } else {
      swapRow.classList.add('hidden');
    }

    document.getElementById('stat-net-iface').textContent = sys.network.interface || 'eth0';
    document.getElementById('stat-net-down').textContent = `${formatBytes(sys.network.down_bps)}/s`;
    document.getElementById('stat-net-up').textContent = `${formatBytes(sys.network.up_bps)}/s`;

    renderSidebarStorage(sys.storage?.disks || [], sys.storage?.unmounted_disks || []);
  } catch {
    // ignore transient poll errors
  }
}

function renderDashboardApps(force = false) {
  const grid = document.getElementById('dash-apps-grid');
  const dockerApps = state.containers.filter((c) => c.pinned !== false);
  const sig =
    getLang() +
    '|' +
    String(state.openContextCid || '') +
    '|' +
    dockerApps.map((c) => `${c.id}:${c.state}:${c.display_name}:${c.icon}:${c.web_url}`).join(',');
  if (!force && state.lastAppsSig === sig) {
    return;
  }
  state.lastAppsSig = sig;

  // Built-in app ONLY Files — NO green status dot
  const filesTileHtml = `
    <div class="glass-card zima-app-tile" id="tile-builtin-files">
      <div class="zima-tile-icon files-app">${SVG_FILES_APP}</div>
      <div class="zima-tile-name">${escapeHtml(t('app_files'))}</div>
    </div>`;

  // Installed Docker apps ONLY get the status indicator dot
  const dockerTilesHtml = dockerApps
    .map((c) => {
      const running = c.state === 'running';
      const iconMarkup = c.icon && c.icon !== 'box' ? escapeHtml(c.icon) : SVG_DOCKER_APP;
      const isMenuOpen = state.openContextCid === c.id;
      return `
        <div class="glass-card zima-app-tile ${isMenuOpen ? 'menu-open' : ''}" data-open-url="${escapeHtml(c.web_url || '')}" data-cid="${escapeHtml(c.id)}">
          <div class="zima-tile-menu">
            <button class="zima-tile-menu-btn" data-tile-opt="${escapeHtml(c.id)}" title="Options">⋮</button>
          </div>
          ${isMenuOpen ? renderAppContextMenu(c) : ''}
          <span class="zima-tile-dot ${running ? 'running' : ''}" title="${escapeHtml(c.status)}"></span>
          <div class="zima-tile-icon docker-app">${iconMarkup}</div>
          <div class="zima-tile-name">${escapeHtml(c.display_name)}</div>
        </div>
      `;
    })
    .join('');

  const addTileHtml = `
    <div class="glass-card zima-app-tile add-tile" id="tile-add-docker-app">
      <div class="zima-tile-icon add-app">${SVG_PLUS}</div>
      <div class="zima-tile-name">${escapeHtml(t('app_add'))}</div>
    </div>`;

  grid.innerHTML = filesTileHtml + dockerTilesHtml + addTileHtml;

  document.getElementById('tile-builtin-files')?.addEventListener('click', () => switchView('files'));
  document.getElementById('tile-add-docker-app')?.addEventListener('click', () => openDeployModal('compose'));

  grid.querySelectorAll('.zima-app-tile[data-cid]').forEach((tile) => {
    tile.addEventListener('click', (e) => {
      if (e.target.closest('[data-tile-opt]') || e.target.closest('.app-context-popover')) return;
      const url = tile.dataset.openUrl;
      if (url) window.open(url, '_blank', 'noopener');
      else switchView('docker');
    });
  });

  grid.querySelectorAll('[data-tile-opt]').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const cid = btn.dataset.tileOpt;
      state.openContextCid = state.openContextCid === cid ? null : cid;
      renderDashboardApps();
    });
  });

  bindContextPopoverEvents(grid);
}

function renderAppContextMenu(c) {
  const running = c.state === 'running';
  return `
    <div class="app-context-popover" data-cid-menu="${escapeHtml(c.id)}">
      ${c.web_url && running ? `<button class="ctx-item" data-ctx-act="open" data-url="${escapeHtml(c.web_url)}">↗ ${escapeHtml(t('ctx_open_webui'))}</button>` : ''}
      ${running
        ? `<button class="ctx-item" data-ctx-act="stop" data-cid="${escapeHtml(c.id)}">⏸ ${escapeHtml(t('ctx_stop'))}</button>`
        : `<button class="ctx-item" data-ctx-act="start" data-cid="${escapeHtml(c.id)}">▶ ${escapeHtml(t('ctx_start'))}</button>`}
      <button class="ctx-item" data-ctx-act="restart" data-cid="${escapeHtml(c.id)}">↻ ${escapeHtml(t('ctx_restart'))}</button>
      <button class="ctx-item" data-ctx-act="config" data-cname="${escapeHtml(c.name)}">⚙ ${escapeHtml(t('ctx_config'))}</button>
      ${c.compose_project ? `<button class="ctx-item" data-ctx-act="compose" data-stack="${escapeHtml(c.compose_project)}">✎ ${escapeHtml(t('ctx_edit_compose'))}</button>` : ''}
      <button class="ctx-item" data-ctx-act="logs" data-cid="${escapeHtml(c.id)}" data-cname="${escapeHtml(c.display_name)}">📄 ${escapeHtml(t('ctx_logs_stats'))}</button>
      <button class="ctx-item" data-ctx-act="manager">🐳 ${escapeHtml(t('ctx_docker_mgr'))}</button>
      <button class="ctx-item danger" data-ctx-act="remove" data-cid="${escapeHtml(c.id)}" data-cname="${escapeHtml(c.display_name)}">🗑 ${escapeHtml(t('ctx_delete'))}</button>
    </div>
  `;
}

function bindContextPopoverEvents(grid) {
  grid.querySelectorAll('[data-ctx-act]').forEach((btn) => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const act = btn.dataset.ctxAct;
      const cid = btn.dataset.cid;
      state.openContextCid = null;

      if (act === 'open') {
        window.open(btn.dataset.url, '_blank', 'noopener');
        renderDashboardApps();
        return;
      }
      if (act === 'manager' || act === 'compose') {
        switchView('docker');
        return;
      }
      if (act === 'logs') {
        renderDashboardApps();
        openContainerLogsModal(cid, btn.dataset.cname);
        return;
      }
      if (act === 'config') {
        renderDashboardApps();
        const c = state.containers.find((x) => x.name === btn.dataset.cname);
        if (c) openAppMetaModal(c);
        return;
      }
      if (act === 'remove' && !confirm(`${t('ctx_delete')} "${btn.dataset.cname}"?`)) {
        renderDashboardApps();
        return;
      }

      try {
        await apiFetch(`/api/docker/containers/${encodeURIComponent(cid)}/${act}`, { method: 'POST' });
        toast(`${act}`);
        loadDockerView();
      } catch (err) {
        toast(err.message, 'error');
        renderDashboardApps();
      }
    });
  });
}

async function checkSystemUpdateSilent() {
  try {
    const res = await apiFetch('/api/system/update/check');
    const hasUpd = Boolean(res.online && res.update_available && res.current_commit !== 'unknown');
    document.getElementById('dock-trigger-upd-dot')?.classList.toggle('hidden', !hasUpd);
    document.getElementById('dock-menu-upd-dot')?.classList.toggle('hidden', !hasUpd);
  } catch {
    document.getElementById('dock-trigger-upd-dot')?.classList.add('hidden');
    document.getElementById('dock-menu-upd-dot')?.classList.add('hidden');
  }
}

function openSystemUpdateModal() {
  let restartPoll = null;
  let activeController = null;

  openModal(
    t('upd_modal_title'),
    `
      <div id="upd-box" class="stack-form">
        <div class="muted">${escapeHtml(t('upd_checking'))}</div>
      </div>
    `,
    (body) => {
      const renderCheck = async () => {
        const box = body.querySelector('#upd-box');
        if (!box) return;
        if (activeController) activeController.abort();
        activeController = new AbortController();
        const timer = setTimeout(() => activeController.abort(), 9000);

        box.innerHTML = `<div class="muted">${escapeHtml(t('upd_checking'))}</div>`;
        try {
          const res = await apiFetch('/api/system/update/check', { signal: activeController.signal });
          clearTimeout(timer);
          const canApplyUpdate = Boolean(res.online && res.update_available);
          const hasDot = Boolean(res.online && res.update_available && res.current_commit !== 'unknown');
          document.getElementById('dock-trigger-upd-dot')?.classList.toggle('hidden', !hasDot);
          document.getElementById('dock-menu-upd-dot')?.classList.toggle('hidden', !hasDot);

          const statusBadge = !res.online
            ? `<span class="badge badge-warn">${escapeHtml(t('upd_offline'))}${res.error ? ` (${escapeHtml(res.error)})` : ''}</span>`
            : res.update_available
              ? `<span class="badge badge-lock">${escapeHtml(t('upd_available'))}</span>`
              : `<span class="badge badge-ok">${escapeHtml(t('upd_uptodate'))}</span>`;

          const applyBtnHtml = canApplyUpdate
            ? `<button id="btn-upd-apply" class="btn btn-primary">${escapeHtml(t('upd_apply_btn'))}</button>`
            : '';

          box.innerHTML = `
            <div>${statusBadge}</div>
            <div class="muted">${escapeHtml(t('upd_repo'))}: <a href="${escapeHtml(res.repo_url)}" target="_blank" rel="noopener" style="color:#7dd3fc">${escapeHtml(res.repo)}</a> (${escapeHtml(res.branch)})</div>
            <div class="glass-card" style="padding:12px 14px;display:flex;flex-direction:column;gap:6px">
              <div><span class="muted">${escapeHtml(t('upd_current'))}:</span> <b>v${escapeHtml(res.current_version)}</b> (<code>${escapeHtml(res.current_commit)}</code>)</div>
              ${res.online ? `<div><span class="muted">${escapeHtml(t('upd_latest'))}:</span> <code>${escapeHtml(res.latest_commit)}</code> — ${escapeHtml(res.latest_message || '')}</div>` : ''}
            </div>
            <div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap">
              <button id="btn-upd-recheck" class="btn btn-glass">${escapeHtml(t('upd_check_btn'))}</button>
              ${applyBtnHtml}
            </div>
          `;

          box.querySelector('#btn-upd-recheck')?.addEventListener('click', renderCheck);
          box.querySelector('#btn-upd-apply')?.addEventListener('click', async () => {
            const applyBtn = box.querySelector('#btn-upd-apply');
            if (!applyBtn) return;
            applyBtn.disabled = true;
            applyBtn.textContent = '...';
            box.insertAdjacentHTML('beforeend', `<div id="upd-progress" class="muted">${escapeHtml(t('upd_applying'))}</div>`);
            try {
              const up = await apiFetch('/api/system/update/apply', { method: 'POST' });
              if (up.ok && up.restarting) {
                const prog = box.querySelector('#upd-progress');
                if (prog) prog.textContent = t('upd_reloading');
                let attempts = 0;
                restartPoll = setInterval(async () => {
                  attempts += 1;
                  if (attempts > 30) {
                    clearInterval(restartPoll);
                    restartPoll = null;
                    if (prog) prog.textContent = t('upd_offline');
                    return;
                  }
                  try {
                    const r = await fetch('/api/auth/status', { cache: 'no-store' });
                    if (r.ok) {
                      clearInterval(restartPoll);
                      restartPoll = null;
                      window.location.reload();
                    }
                  } catch {
                    // waiting for service restart
                  }
                }, 1500);
              }
            } catch (err) {
              box.querySelector('#upd-progress')?.remove();
              applyBtn.disabled = false;
              applyBtn.textContent = t('upd_apply_btn');
              toast(err.message, 'error');
            }
          });
        } catch (err) {
          clearTimeout(timer);
          document.getElementById('dock-trigger-upd-dot')?.classList.add('hidden');
          document.getElementById('dock-menu-upd-dot')?.classList.add('hidden');
          const reason = err?.name === 'AbortError' ? 'Timeout' : (err?.message || 'Network error');
          box.innerHTML = `
            <div><span class="badge badge-warn">${escapeHtml(t('upd_offline'))} (${escapeHtml(reason)})</span></div>
            <div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap">
              <button id="btn-upd-recheck" class="btn btn-glass">${escapeHtml(t('upd_check_btn'))}</button>
            </div>
          `;
          box.querySelector('#btn-upd-recheck')?.addEventListener('click', renderCheck);
        }
      };
      renderCheck();
    },
    () => {
      if (activeController) activeController.abort();
      if (restartPoll) clearInterval(restartPoll);
    }
  );
}

function openChangePasswordModal() {
  openModal(t('pw_modal_title'), `
    <form id="modal-change-password-form" class="stack-form">
      <div class="form-group">
        <label>${escapeHtml(t('pw_current'))}</label>
        <input id="mcp-current" type="password" required />
      </div>
      <div class="form-group">
        <label>${escapeHtml(t('pw_new_user'))}</label>
        <input id="mcp-new-user" type="text" placeholder="${escapeHtml(state.username)}" />
      </div>
      <div class="form-group">
        <label>${escapeHtml(t('pw_new_pass'))}</label>
        <input id="mcp-new-pass" type="password" required />
      </div>
      <button type="submit" class="btn btn-primary">${escapeHtml(t('pw_save'))}</button>
    </form>
  `, (body) => {
    body.querySelector('#modal-change-password-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        const res = await apiFetch('/api/auth/change-password', {
          method: 'POST',
          body: {
            current_password: body.querySelector('#mcp-current').value,
            new_username: body.querySelector('#mcp-new-user').value.trim() || null,
            new_password: body.querySelector('#mcp-new-pass').value,
          },
        });
        state.username = res.username || state.username;
        updateDockIdentity();
        closeModal();
        toast(t('pw_updated'));
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

async function uploadAvatarFile(file) {
  if (!file) return;
  const fd = new FormData();
  fd.append('file', file);
  try {
    const res = await apiFetch('/api/auth/avatar', { method: 'POST', body: fd });
    state.avatarUrl = res.avatar_url || '';
    updateDockIdentity();
    toast(t('toast_avatar_saved'));
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function handlePowerCommand(action) {
  const msg = action === 'reboot' ? t('confirm_restart') : t('confirm_poweroff');
  if (!confirm(msg)) return;
  try {
    const res = await apiFetch('/api/system/power', { method: 'POST', body: { action } });
    toast(res.message || `${action}`);
  } catch (err) {
    toast(err.message, 'error');
  }
}

function bindGlobalEvents() {
  document.querySelectorAll('[data-nav]').forEach((btn) => {
    btn.addEventListener('click', () => switchView(btn.dataset.nav));
  });

  ['view-settings', 'view-docker'].forEach((overlayId) => {
    document.getElementById(overlayId)?.addEventListener('click', (e) => {
      if (e.target.id === overlayId) switchView('dashboard');
    });
  });

  document.getElementById('btn-storage-manage')?.addEventListener('click', () => openStorageManagerModal('storage'));

  document.getElementById('modal-close').addEventListener('click', closeModal);
  document.getElementById('modal-backdrop').addEventListener('click', (e) => {
    if (e.target.id === 'modal-backdrop') closeModal();
  });

  document.addEventListener('click', (e) => {
    if (state.openContextCid && !e.target.closest('.zima-tile-menu') && !e.target.closest('.app-context-popover')) {
      state.openContextCid = null;
      renderDashboardApps();
    }
    const dockWrap = document.getElementById('user-dock-wrap');
    if (dockWrap && !dockWrap.contains(e.target)) {
      document.getElementById('user-dock-menu').classList.add('hidden');
    }
  });

  // Bottom-right User Dock controls
  document.getElementById('btn-user-dock-toggle').addEventListener('click', (e) => {
    e.stopPropagation();
    document.getElementById('user-dock-menu').classList.toggle('hidden');
  });
  document.getElementById('dock-btn-settings').addEventListener('click', () => switchView('settings'));
  document.getElementById('dock-btn-password').addEventListener('click', () => {
    document.getElementById('user-dock-menu').classList.add('hidden');
    openChangePasswordModal();
  });
  document.getElementById('dock-btn-docker').addEventListener('click', () => switchView('docker'));
  document.getElementById('dock-btn-terminal')?.addEventListener('click', () => {
    document.getElementById('user-dock-menu').classList.add('hidden');
    openTerminalModal();
  });
  document.getElementById('dock-btn-update').addEventListener('click', () => {
    document.getElementById('user-dock-menu').classList.add('hidden');
    openSystemUpdateModal();
  });
  document.getElementById('dock-btn-restart').addEventListener('click', () => {
    document.getElementById('user-dock-menu').classList.add('hidden');
    handlePowerCommand('reboot');
  });
  document.getElementById('dock-btn-poweroff').addEventListener('click', () => {
    document.getElementById('user-dock-menu').classList.add('hidden');
    handlePowerCommand('poweroff');
  });
  document.getElementById('btn-logout').addEventListener('click', async () => {
    document.getElementById('user-dock-menu').classList.add('hidden');
    await apiFetch('/api/auth/logout', { method: 'POST' });
    checkAuthAndStart();
  });

  // Auth form
  document.getElementById('auth-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const errBox = document.getElementById('auth-error');
    errBox.classList.add('hidden');
    const username = document.getElementById('auth-username').value.trim();
    const password = document.getElementById('auth-password').value;

    try {
      if (state.setupRequired) {
        const confirmPw = document.getElementById('auth-password-confirm').value;
        if (password !== confirmPw) throw new Error(t('login_mismatch'));
        await apiFetch('/api/auth/setup', { method: 'POST', body: { username, password } });
      } else {
        await apiFetch('/api/auth/login', { method: 'POST', body: { username, password } });
      }
      document.getElementById('auth-password').value = '';
      document.getElementById('auth-password-confirm').value = '';
      await checkAuthAndStart();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove('hidden');
    }
  });

  // System Setting controls
  const blurSlider = document.getElementById('set-wallpaper-blur');
  const cardBlurSlider = document.getElementById('set-card-blur');
  const dimSlider = document.getElementById('set-wallpaper-dim');
  blurSlider.addEventListener('input', () => {
    document.getElementById('val-blur').textContent = blurSlider.value;
    state.ui.wallpaper_blur = Number(blurSlider.value);
    applyUiSettings();
  });
  cardBlurSlider.addEventListener('input', () => {
    document.getElementById('val-card-blur').textContent = cardBlurSlider.value;
    state.ui.card_blur = Number(cardBlurSlider.value);
    applyUiSettings();
  });
  dimSlider.addEventListener('input', () => {
    document.getElementById('val-dim').textContent = dimSlider.value;
    state.ui.wallpaper_dim = Number(dimSlider.value);
    applyUiSettings();
  });

  document.getElementById('settings-wallpaper-upload').addEventListener('change', async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    try {
      const upRes = await apiFetch('/api/wallpapers/upload', { method: 'POST', body: fd });
      state.ui.wallpaper_mode = 'custom';
      state.ui.wallpaper = upRes.url;
      await loadSettings(false);
      toast(t('toast_wall_updated'));
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  document.getElementById('settings-avatar-upload').addEventListener('change', (e) => {
    uploadAvatarFile(e.target.files[0]);
    e.target.value = '';
  });
  document.getElementById('btn-reset-avatar').addEventListener('click', async () => {
    const res = await apiFetch('/api/auth/avatar', { method: 'DELETE' });
    state.avatarUrl = res.avatar_url || '';
    updateDockIdentity();
    toast(t('toast_avatar_reset'));
  });
  document.getElementById('btn-save-profile').addEventListener('click', async () => {
    const displayName = document.getElementById('set-display-name').value.trim() || 'Aghisna';
    const res = await apiFetch('/api/auth/profile', { method: 'PUT', body: { display_name: displayName } });
    state.displayName = res.display_name;
    updateDockIdentity();
    toast(t('toast_profile_saved'));
  });

  document.getElementById('btn-save-ui-settings').addEventListener('click', async () => {
    const lang = document.getElementById('set-language').value;
    const payload = {
      language: lang,
      weather_city: document.getElementById('set-weather-city').value.trim() || 'Jakarta',
      show_weather: document.getElementById('set-show-weather').checked,
      wallpaper_blur: Number(blurSlider.value),
      card_blur: Number(cardBlurSlider.value),
      wallpaper_dim: Number(dimSlider.value),
      show_clock_widget: document.getElementById('set-show-clock').checked,
      clock_24h: document.getElementById('set-clock-24h').checked,
      clock_seconds: document.getElementById('set-clock-seconds').checked,
      show_system_widget: document.getElementById('set-show-system').checked,
    };
    try {
      const res = await apiFetch('/api/settings', { method: 'PUT', body: payload });
      state.ui = res.ui;
      setLang(lang);
      applyDomTranslations();
      applyUiSettings();
      renderSettingsPanel();
      startClock();
      refreshWeather();
      refreshSystemOverview();
      renderDashboardApps();
      loadSmbView();
      loadDockerView();
      toast(t('toast_settings_saved'));
    } catch (err) {
      toast(err.message, 'error');
    }
  });
}

bootstrap();
