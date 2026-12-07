import { apiFetch, closeModal, escapeHtml, formatBytes, openModal, toast } from './api.js';
import { getLang, t } from './i18n.js';
import { loadSmbView, openShareModal, setOnSmbChanged } from './smb.js';

const fmState = {
  userFolders: [],
  roots: [],
  unmounted: [],
  allRoots: [],
  starred: [],
  clouds: [],
  smbShares: [],
  currentPath: '',
  currentCloudId: '',
  currentCloudPath: '',
  cloudItems: [],
  breadcrumbs: [],
  items: [],
  usage: { total: 0, used: 0, free: 0 },
  viewMode: localStorage.getItem('neospace_fm_view') || 'grid',
  sortBy: 'name',
  searchQuery: '',
  selected: new Set(),
  openMenuPath: null,
  mode: 'files', // 'files' | 'smb' | 'cloud'
  dirCache: new Map(),
  navSeq: 0,
  lastSidebarSig: '',
  lastItemsSig: '',
};

const SVG_HDD_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="3" width="16" height="18" rx="2"/><line x1="8" y1="17" x2="16" y2="17"/><circle cx="15" cy="7" r="1"/></svg>`;

function renderItemVisual(item) {
  if (item.is_dir) {
    return `<svg class="zfile-folder-svg" viewBox="0 0 64 52"><path d="M6 6h20l5 6h27a4 4 0 0 1 4 4v28a4 4 0 0 1-4 4H6a4 4 0 0 1-4-4V10a4 4 0 0 1 4-4z"/></svg>`;
  }
  if (item.category === 'image') {
    return `<img class="zfile-thumb" loading="lazy" src="/api/files/download?path=${encodeURIComponent(item.path)}&inline=1" alt="" />`;
  }
  const label = (item.ext || '').replace('.', '').toUpperCase().slice(0, 4) || 'FILE';
  return `<div class="zfile-doc-badge cat-${escapeHtml(item.category)}">${escapeHtml(label)}</div>`;
}

function hydrateRootsResponse(rootsRes, smbRes) {
  fmState.userFolders = rootsRes.user_folders || [];
  fmState.roots = rootsRes.roots || [];
  fmState.unmounted = rootsRes.unmounted_disks || [];
  fmState.allRoots = rootsRes.all_roots || [];
  fmState.starred = rootsRes.starred || [];
  fmState.clouds = rootsRes.clouds || [];
  fmState.smbShares = smbRes?.shares || [];
}

export async function prefetchFileManager() {
  try {
    const [rootsRes, smbRes, listRes] = await Promise.all([
      apiFetch('/api/files/roots'),
      apiFetch('/api/smb/shares'),
      apiFetch('/api/files/list'),
    ]);
    hydrateRootsResponse(rootsRes, smbRes);
    if (listRes?.path) {
      fmState.dirCache.set(listRes.path, listRes);
      if (!fmState.currentPath && fmState.mode === 'files') {
        applyDirectoryResponse(listRes);
      }
    }
    renderSidebar();
  } catch {
    // non-fatal background warm-up
  }
}

export async function loadFileManager(targetPath = null, subMode = 'files') {
  try {
    if (subMode === 'smb') {
      const [rootsRes, smbRes] = await Promise.all([
        apiFetch('/api/files/roots'),
        apiFetch('/api/smb/shares'),
      ]);
      hydrateRootsResponse(rootsRes, smbRes);
      await showSmbMode();
      return;
    }

    const immediatePath =
      targetPath ||
      fmState.currentPath ||
      fmState.userFolders[0]?.path ||
      fmState.roots[0]?.path ||
      '';

    // Show cached directory & sidebar on Frame 1 with 0 network wait!
    if (immediatePath && fmState.dirCache.has(immediatePath)) {
      fmState.mode = 'files';
      document.getElementById('fm-smb-panel').classList.add('hidden');
      document.getElementById('btn-smb-refresh')?.classList.add('hidden');
      document.getElementById('fm-breadcrumbs')?.classList.remove('hidden');
      document.getElementById('fm-items-container').classList.remove('hidden');
      document.getElementById('fm-file-actions-bar').classList.remove('hidden');
      applyDirectoryResponse(fmState.dirCache.get(immediatePath));
    } else if (fmState.userFolders.length) {
      document.getElementById('btn-smb-refresh')?.classList.add('hidden');
      document.getElementById('fm-breadcrumbs')?.classList.remove('hidden');
      renderSidebar();
    }

    const q = immediatePath ? `?path=${encodeURIComponent(immediatePath)}` : '';
    const seq = ++fmState.navSeq;
    const [rootsRes, smbRes, listRes] = await Promise.all([
      apiFetch('/api/files/roots'),
      apiFetch('/api/smb/shares'),
      apiFetch(`/api/files/list${q}`),
    ]);
    hydrateRootsResponse(rootsRes, smbRes);
    if (seq === fmState.navSeq && fmState.mode === 'files' && listRes?.path) {
      fmState.dirCache.set(listRes.path, listRes);
      applyDirectoryResponse(listRes);
    } else {
      renderSidebar();
    }
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function refreshSidebarData() {
  try {
    const [rootsRes, smbRes] = await Promise.all([
      apiFetch('/api/files/roots'),
      apiFetch('/api/smb/shares'),
    ]);
    hydrateRootsResponse(rootsRes, smbRes);
    fmState.lastSidebarSig = '';
    renderSidebar();
  } catch {
    // ignore transient error
  }
}

async function showSmbMode() {
  fmState.mode = 'smb';
  closeFloatingFileMenu();
  document.getElementById('fm-items-container').classList.add('hidden');
  document.getElementById('fm-selection-bar').classList.add('hidden');
  document.getElementById('fm-file-actions-bar').classList.add('hidden');
  document.getElementById('fm-smb-panel').classList.remove('hidden');
  document.getElementById('btn-smb-refresh')?.classList.remove('hidden');
  document.getElementById('fm-breadcrumbs')?.classList.add('hidden');
  document.getElementById('fm-item-count').textContent = `${fmState.smbShares.length}`;
  document.getElementById('fm-breadcrumbs').innerHTML = '';
  document.getElementById('fm-capacity-text').textContent = '-';
  renderSidebar();
  await loadSmbView();
}

async function openCloudRemote(remoteId, subPath = '') {
  try {
    const remote = fmState.clouds.find((c) => c.id === remoteId);
    if (remote?.mount_path && !remote.has_token) {
      await navigateTo(remote.mount_path);
      return;
    }
    fmState.mode = 'cloud';
    fmState.currentCloudId = remoteId;
    fmState.currentCloudPath = subPath;
    document.getElementById('fm-smb-panel').classList.add('hidden');
    document.getElementById('btn-smb-refresh')?.classList.add('hidden');
    document.getElementById('fm-breadcrumbs')?.classList.remove('hidden');
    document.getElementById('fm-items-container').classList.remove('hidden');
    document.getElementById('fm-file-actions-bar').classList.add('hidden');
    document.getElementById('fm-selection-bar').classList.add('hidden');

    const res = await apiFetch(
      `/api/cloud/remotes/${encodeURIComponent(remoteId)}/list?path=${encodeURIComponent(subPath)}`
    );
    fmState.cloudItems = res.items || [];
    document.getElementById('fm-item-count').textContent = `${fmState.cloudItems.length} ${t('fm_items')}`;
    document.getElementById('fm-breadcrumbs').innerHTML = `<span class="crumb-btn">☁ ${escapeHtml(res.remote)}</span><span class="crumb-sep">&rsaquo;</span><span class="crumb-btn">${escapeHtml(subPath || 'root')}</span>`;
    document.getElementById('fm-capacity-text').textContent = `${res.provider.toUpperCase()}`;
    renderSidebar();
    renderCloudItems();
  } catch (err) {
    toast(err.message, 'error');
  }
}

function renderCloudItems() {
  const container = document.getElementById('fm-items-container');
  container.className = `zfiles-items ${fmState.viewMode === 'list' ? 'list-mode' : 'grid-mode'}`;
  if (!fmState.cloudItems.length) {
    container.innerHTML = `
      <div class="zfiles-empty-state">
        <div class="zfiles-empty-ico">☁️</div>
        <strong>${escapeHtml(t('fm_empty_title'))}</strong>
      </div>`;
    return;
  }

  container.innerHTML = fmState.cloudItems
    .map((item) => {
      const visual = item.is_dir
        ? `<svg class="zfile-folder-svg" viewBox="0 0 64 52"><path d="M6 6h20l5 6h27a4 4 0 0 1 4 4v28a4 4 0 0 1-4 4H6a4 4 0 0 1-4-4V10a4 4 0 0 1 4-4z"/></svg>`
        : `<div class="zfile-doc-badge">FILE</div>`;
      return `
        <div class="zfile-item" data-cloud-id="${escapeHtml(item.id)}" data-cloud-dir="${item.is_dir ? '1' : '0'}">
          <div class="zfile-thumb">${visual}</div>
          <div class="zfile-name">${escapeHtml(item.name)}</div>
          <div class="zfile-meta">${item.is_dir ? 'Folder' : formatBytes(item.size)}</div>
          ${!item.is_dir ? `<a class="zfiles-btn" href="/api/cloud/remotes/${encodeURIComponent(fmState.currentCloudId)}/download?item_id=${encodeURIComponent(item.id)}">↓</a>` : ''}
        </div>`;
    })
    .join('');

  container.querySelectorAll('.zfile-item').forEach((card) => {
    card.addEventListener('click', (e) => {
      if (e.target.closest('a')) return;
      if (card.dataset.cloudDir === '1') {
        openCloudRemote(fmState.currentCloudId, card.dataset.cloudId);
      }
    });
  });
}

function applyDirectoryResponse(res, forceRender = false) {
  fmState.currentPath = res.path;
  fmState.breadcrumbs = res.breadcrumbs || [];
  fmState.items = res.items || [];
  fmState.usage = res.usage || { total: 0, used: 0, free: 0 };
  fmState.selected.clear();
  fmState.searchQuery = '';
  document.getElementById('fm-search-input').value = '';

  document.getElementById('fm-item-count').textContent = `${fmState.items.length} ${t('fm_items')}`;

  const isStarred = fmState.starred.some((s) => s.path === fmState.currentPath);
  document.getElementById('btn-fm-star-current').textContent = isStarred ? '★' : '☆';

  renderSidebar();
  renderBreadcrumbs();
  renderCapacityBar();
  renderSelectionBar();
  renderItems(forceRender);
}

async function navigateTo(path, force = false) {
  const seq = ++fmState.navSeq;
  try {
    fmState.mode = 'files';
    fmState.openMenuPath = null;
    document.getElementById('fm-smb-panel').classList.add('hidden');
    document.getElementById('btn-smb-refresh')?.classList.add('hidden');
    document.getElementById('fm-breadcrumbs')?.classList.remove('hidden');
    document.getElementById('fm-items-container').classList.remove('hidden');
    document.getElementById('fm-file-actions-bar').classList.remove('hidden');

    if (force) {
      fmState.lastItemsSig = '';
      if (path) fmState.dirCache.delete(path);
    } else if (path && fmState.dirCache.has(path)) {
      applyDirectoryResponse(fmState.dirCache.get(path));
    } else if (path) {
      // Optimistically update active sidebar item immediately while fetching
      fmState.currentPath = path;
      syncSidebarActive();
    }

    const q = path ? `?path=${encodeURIComponent(path)}` : '';
    const res = await apiFetch(`/api/files/list${q}`);
    fmState.dirCache.set(res.path, res);
    if (seq !== fmState.navSeq || fmState.mode !== 'files') return;
    applyDirectoryResponse(res, force);
  } catch (err) {
    if (seq === fmState.navSeq) toast(err.message, 'error');
  }
}

function syncSidebarActive() {
  document.querySelectorAll('#fm-user-folders-list [data-uf-path]').forEach((btn) => {
    btn.classList.toggle('active', fmState.mode === 'files' && fmState.currentPath === btn.dataset.ufPath);
  });
  document.getElementById('btn-fm-shared-smb')?.classList.toggle('active', fmState.mode === 'smb');
  document.querySelectorAll('#fm-starred-list [data-star-path]').forEach((btn) => {
    btn.classList.toggle('active', fmState.mode === 'files' && fmState.currentPath === btn.dataset.starPath);
  });
  document.querySelectorAll('#fm-roots-list [data-root-path]').forEach((btn) => {
    const p = btn.dataset.rootPath;
    btn.classList.toggle('active', fmState.mode === 'files' && (fmState.currentPath === p || fmState.currentPath.startsWith(p)));
  });
  document.querySelectorAll('#fm-cloud-list [data-cloud-open]').forEach((btn) => {
    btn.classList.toggle('active', fmState.mode === 'cloud' && fmState.currentCloudId === btn.dataset.cloudOpen);
  });
}

function renderSidebar() {
  const sig = [
    getLang(),
    fmState.userFolders.map((u) => `${u.key}:${u.path}`).join(','),
    fmState.smbShares.map((s) => `${s.id}:${s.path}:${s.name}:${s.access_mode}`).join(','),
    fmState.starred.map((s) => `${s.path}:${s.name}`).join(','),
    fmState.roots.map((r) => `${r.path}:${r.free}:${r.name}`).join(','),
    fmState.unmounted.map((u) => `${u.device}:${u.fstype}:${u.size}`).join(','),
    fmState.clouds.map((c) => `${c.id}:${c.name}`).join(','),
  ].join('|');

  if (fmState.lastSidebarSig === sig) {
    syncSidebarActive();
    return;
  }
  fmState.lastSidebarSig = sig;
  const userFoldersEl = document.getElementById('fm-user-folders-list');
  if (userFoldersEl) {
    const ufIcons = { root: '🏠', documents: '📄', downloads: '⬇️', gallery: '🖼️', media: '🎬' };
    userFoldersEl.innerHTML = fmState.userFolders
      .map((uf) => {
        const active = fmState.mode === 'files' && fmState.currentPath === uf.path ? 'active' : '';
        return `
          <button class="zfiles-nav-item ${active}" data-uf-path="${escapeHtml(uf.path)}" title="${escapeHtml(uf.path)}">
            <span class="zfiles-nav-ico">${ufIcons[uf.key] || '📁'}</span>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(uf.name)}</span>
          </button>`;
      })
      .join('');
    userFoldersEl.querySelectorAll('[data-uf-path]').forEach((btn) => {
      btn.addEventListener('click', () => navigateTo(btn.dataset.ufPath));
    });
  }

  const sharedBtn = document.getElementById('btn-fm-shared-smb');
  sharedBtn.classList.toggle('active', fmState.mode === 'smb');

  // Show active SMB shares right under Shared (SMB) when present; keep empty if none
  const smbQuickEl = document.getElementById('fm-smb-quick-list');
  if (smbQuickEl) {
    smbQuickEl.innerHTML = fmState.smbShares
      .map(
        (s) => `
          <button class="zfiles-nav-item" data-smb-path="${escapeHtml(s.path)}" title="${escapeHtml(s.unc_path)}">
            <span class="zfiles-nav-ico">${s.access_mode === 'password' ? '🔒' : '📂'}</span>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(s.name)}</span>
          </button>`
      )
      .join('');
    smbQuickEl.querySelectorAll('[data-smb-path]').forEach((btn) => {
      btn.addEventListener('click', () => navigateTo(btn.dataset.smbPath));
    });
  }

  const starredEl = document.getElementById('fm-starred-list');
  if (!fmState.starred.length) {
    starredEl.innerHTML = `<div class="zfiles-muted-empty">${escapeHtml(t('fm_starred_empty'))}</div>`;
  } else {
    starredEl.innerHTML = fmState.starred
      .map((s) => {
        const active = fmState.mode === 'files' && fmState.currentPath === s.path ? 'active' : '';
        return `
          <button class="zfiles-nav-item ${active}" data-star-path="${escapeHtml(s.path)}">
            <span class="zfiles-nav-ico">⭐</span>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(s.name)}</span>
          </button>`;
      })
      .join('');
    starredEl.querySelectorAll('[data-star-path]').forEach((btn) => {
      btn.addEventListener('click', () => navigateTo(btn.dataset.starPath));
    });
  }

  // Detachable / USB storage devices ONLY (mounted + unmounted exFAT/FAT16/32/NTFS/ext4)
  const rootsEl = document.getElementById('fm-roots-list');
  if (!fmState.roots.length && !fmState.unmounted.length) {
    rootsEl.innerHTML = `<div class="zfiles-muted-empty">${escapeHtml(t('fm_no_external'))}</div>`;
  } else {
    const mountedHtml = fmState.roots
      .map((r) => {
        const active =
          fmState.mode === 'files' &&
          (fmState.currentPath === r.path || fmState.currentPath.startsWith(r.path.replace(/\/$/, '') + '/'))
            ? 'active'
            : '';
        const capSub = r.total ? ` (${formatBytes(r.free)})` : '';
        const canEject = r.path.startsWith('/media/') || r.path.startsWith('/mnt/');
        return `
          <div class="zfiles-storage-row">
            <button class="zfiles-nav-item ${active}" data-root-path="${escapeHtml(r.path)}" title="${escapeHtml(r.path)}${r.fstype ? ' · ' + escapeHtml(String(r.fstype).toUpperCase()) : ''}">
              <span class="zfiles-nav-ico">${SVG_HDD_ICON}</span>
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(r.name)}${capSub}</span>
            </button>
            ${canEject ? `<button class="zfiles-mini-action" data-eject-path="${escapeHtml(r.path)}" title="${escapeHtml(t('fm_eject'))}">⏏</button>` : ''}
          </div>`;
      })
      .join('');

    const unmountedHtml = fmState.unmounted
      .map((u) => {
        const fsTag = String(u.fstype || '').toUpperCase();
        return `
          <div class="zfiles-storage-row">
            <button class="zfiles-nav-item" data-mount-dev="${escapeHtml(u.device)}" title="${escapeHtml(u.device)} · ${escapeHtml(fsTag)} (${formatBytes(u.size)})">
              <span class="zfiles-nav-ico">${SVG_HDD_ICON}</span>
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(u.name)} (${escapeHtml(fsTag)})</span>
            </button>
            <button class="zfiles-mount-pill" data-mount-dev="${escapeHtml(u.device)}">${escapeHtml(t('fm_mount'))}</button>
          </div>`;
      })
      .join('');

    rootsEl.innerHTML = mountedHtml + unmountedHtml;

    rootsEl.querySelectorAll('[data-root-path]').forEach((btn) => {
      btn.addEventListener('click', () => navigateTo(btn.dataset.rootPath));
    });
    rootsEl.querySelectorAll('[data-mount-dev]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        try {
          const res = await apiFetch('/api/storage/mount', { method: 'POST', body: { device: btn.dataset.mountDev } });
          toast(t('fm_mounted_ok'));
          await refreshSidebarData();
          await navigateTo(res.mountpoint);
        } catch (err) {
          toast(err.message, 'error');
        }
      });
    });
    rootsEl.querySelectorAll('[data-eject-path]').forEach((btn) => {
      btn.addEventListener('click', async (e) => {
        e.stopPropagation();
        const mp = btn.dataset.ejectPath;
        try {
          await apiFetch('/api/storage/unmount', { method: 'POST', body: { mountpoint: mp } });
          toast(t('fm_ejected_ok'));
          const fallback = fmState.userFolders[0]?.path || fmState.roots.find((r) => r.path !== mp)?.path || '';
          await refreshSidebarData();
          if (fmState.currentPath.startsWith(mp) && fallback) {
            await navigateTo(fallback);
          }
        } catch (err) {
          toast(err.message, 'error');
        }
      });
    });
  }

  // Cloud Storage list
  const cloudEl = document.getElementById('fm-cloud-list');
  if (!fmState.clouds.length) {
    cloudEl.innerHTML = `<div class="zfiles-muted-empty">-</div>`;
  } else {
    cloudEl.innerHTML = fmState.clouds
      .map((c) => {
        const active = fmState.mode === 'cloud' && fmState.currentCloudId === c.id ? 'active' : '';
        const ico = c.provider === 'gdrive' ? '🟢' : '☁️';
        return `
          <div style="display:flex;align-items:center;gap:4px">
            <button class="zfiles-nav-item ${active}" style="flex:1;min-width:0" data-cloud-open="${escapeHtml(c.id)}">
              <span class="zfiles-nav-ico">${ico}</span>
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(c.name)}</span>
            </button>
            <button class="zfiles-icon-btn" style="width:24px;height:24px;font-size:0.75rem" data-cloud-del="${escapeHtml(c.id)}" title="${escapeHtml(t('fm_delete'))}">×</button>
          </div>`;
      })
      .join('');

    cloudEl.querySelectorAll('[data-cloud-open]').forEach((btn) => {
      btn.addEventListener('click', () => openCloudRemote(btn.dataset.cloudOpen, ''));
    });
    cloudEl.querySelectorAll('[data-cloud-del]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (!confirm(t('cloud_confirm_del'))) return;
        await apiFetch(`/api/cloud/remotes/${encodeURIComponent(btn.dataset.cloudDel)}`, { method: 'DELETE' });
        loadFileManager();
      });
    });
  }
}

function renderBreadcrumbs() {
  const el = document.getElementById('fm-breadcrumbs');
  if (!fmState.breadcrumbs.length) {
    el.innerHTML = `<span class="crumb-btn">Root</span>`;
    return;
  }
  el.innerHTML = fmState.breadcrumbs
    .map(
      (b, idx) =>
        `${idx > 0 ? '<span class="crumb-sep">&rsaquo;</span>' : ''}<button class="crumb-btn" data-crumb="${escapeHtml(b.path)}">${escapeHtml(b.name)}</button>`
    )
    .join('');
  el.querySelectorAll('[data-crumb]').forEach((btn) => {
    btn.addEventListener('click', () => navigateTo(btn.dataset.crumb));
  });
}

function renderCapacityBar() {
  const u = fmState.usage;
  document.getElementById('fm-capacity-text').textContent = u.total
    ? `${t('fm_free')}: ${formatBytes(u.free)} / ${t('fm_total')}: ${formatBytes(u.total)}`
    : '-';
}

function renderSelectionBar() {
  const bar = document.getElementById('fm-selection-bar');
  const count = fmState.selected.size;
  bar.classList.toggle('hidden', count === 0);
  document.getElementById('fm-selection-count').textContent = `${count} ${t('fm_selected')}`;
}

function getFilteredSortedItems() {
  const q = fmState.searchQuery.trim().toLowerCase();
  const list = fmState.items.filter((i) => !q || i.name.toLowerCase().includes(q));
  list.sort((a, b) => {
    if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1;
    if (fmState.sortBy === 'size') return b.size - a.size;
    if (fmState.sortBy === 'mtime') return b.mtime - a.mtime;
    return a.name.localeCompare(b.name);
  });
  return list;
}

function syncTopbarCreateButtons(isEmptyDir) {
  document.getElementById('btn-fm-new-folder').classList.toggle('hidden', isEmptyDir);
  document.getElementById('btn-fm-new-file').classList.toggle('hidden', isEmptyDir);
  document.getElementById('fm-topbar-import-lbl').classList.toggle('hidden', isEmptyDir);
}

function closeFloatingFileMenu() {
  document.getElementById('fm-floating-ctx-menu')?.remove();
  fmState.openMenuPath = null;
}

function openFloatingFileMenu(btn, item) {
  closeFloatingFileMenu();
  fmState.openMenuPath = item.path;

  const menu = document.createElement('div');
  menu.id = 'fm-floating-ctx-menu';
  menu.className = 'zfile-ctx-popover';
  menu.innerHTML = `
    <button class="zfile-ctx-item" data-ctx-action="rename">${escapeHtml(t('fm_rename'))}</button>
    <button class="zfile-ctx-item" data-ctx-action="copy">${escapeHtml(t('fm_copy'))}</button>
    <button class="zfile-ctx-item" data-ctx-action="move">${escapeHtml(t('fm_move'))}</button>
    ${item.is_dir ? `<button class="zfile-ctx-item" data-ctx-action="share">${escapeHtml(t('fm_share'))}</button>` : ''}
    <button class="zfile-ctx-item" data-ctx-action="download">${escapeHtml(t('fm_download'))}</button>
    ${item.ext === '.zip' ? `<button class="zfile-ctx-item" data-ctx-action="extract">${escapeHtml(t('fm_extract'))}</button>` : ''}
    <button class="zfile-ctx-item danger" data-ctx-action="delete">${escapeHtml(t('fm_delete'))}</button>
  `;
  document.body.appendChild(menu);

  // Position smartly so it NEVER clips at left, right, or bottom edge
  const btnRect = btn.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  const pad = 10;

  let left = btnRect.left;
  if (left + menuRect.width > window.innerWidth - pad) {
    left = Math.max(pad, btnRect.right - menuRect.width);
  }
  if (left < pad) left = pad;

  let top = btnRect.bottom + 4;
  if (top + menuRect.height > window.innerHeight - pad) {
    top = Math.max(pad, btnRect.top - menuRect.height - 4);
  }
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;

  menu.querySelectorAll('[data-ctx-action]').forEach((actionBtn) => {
    actionBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const act = actionBtn.dataset.ctxAction;
      closeFloatingFileMenu();

      if (act === 'rename') {
        promptRename(item);
      } else if (act === 'copy') {
        promptCopyOrMove(false, [item.path]);
      } else if (act === 'move') {
        promptCopyOrMove(true, [item.path]);
      } else if (act === 'share' && item.is_dir) {
        openShareModal(null, { name: item.name, path: item.path });
      } else if (act === 'download') {
        window.location.href = `/api/files/download?path=${encodeURIComponent(item.path)}`;
      } else if (act === 'extract') {
        try {
          await apiFetch('/api/files/extract', { method: 'POST', body: { path: item.path } });
          toast(t('toast_saved'));
          navigateTo(fmState.currentPath, true);
        } catch (err) {
          toast(err.message, 'error');
        }
      } else if (act === 'delete') {
        if (!confirm(t('fm_confirm_delete_one'))) return;
        try {
          await apiFetch('/api/files/delete', { method: 'POST', body: { paths: [item.path] } });
          toast(t('toast_deleted'));
          fmState.dirCache.clear();
          await refreshSidebarData();
          await navigateTo(fmState.currentPath, true);
        } catch (err) {
          toast(err.message, 'error');
        }
      }
    });
  });
}

function renderItems(forceRender = false) {
  const container = document.getElementById('fm-items-container');
  container.className = `zfiles-items ${fmState.viewMode === 'list' ? 'list-mode' : 'grid-mode'}`;
  const list = getFilteredSortedItems();
  const itemsSig =
    getLang() +
    '|' +
    fmState.currentPath +
    '|' +
    fmState.viewMode +
    '|' +
    fmState.sortBy +
    '|' +
    fmState.searchQuery +
    '|' +
    list.map((i) => `${i.path}:${i.size}:${i.mtime}`).join(',') +
    '|sel:' +
    Array.from(fmState.selected).join(',');
  if (!forceRender && fmState.lastItemsSig === itemsSig) {
    return;
  }
  fmState.lastItemsSig = itemsSig;
  const isActuallyEmptyDir = fmState.items.length === 0 && !fmState.searchQuery.trim();

  // Show create/import buttons ONLY in center when folder is empty, OR in topbar when non-empty
  syncTopbarCreateButtons(isActuallyEmptyDir);

  if (!list.length) {
    if (fmState.searchQuery.trim()) {
      container.innerHTML = `
        <div class="zfiles-empty-state">
          <div class="zfiles-empty-ico">🔍</div>
          <strong>${escapeHtml(t('fm_search_empty'))}</strong>
        </div>`;
      return;
    }

    container.innerHTML = `
      <div class="zfiles-empty-state">
        <div class="zfiles-empty-ico">📂</div>
        <strong style="font-size:1.05rem">${escapeHtml(t('fm_empty_title'))}</strong>
        <p class="zfiles-subtext">${escapeHtml(t('fm_empty_desc'))}</p>
        <div class="zfiles-empty-actions">
          <button id="empty-btn-mkdir" class="zfiles-btn">📁 ${escapeHtml(t('fm_new_folder'))}</button>
          <button id="empty-btn-newfile" class="zfiles-btn">📄 ${escapeHtml(t('fm_new_file'))}</button>
          <label class="zfiles-btn">
            <span>${escapeHtml(t('fm_import'))}</span>
            <input id="empty-upload-input" type="file" multiple hidden />
          </label>
        </div>
      </div>`;

    container.querySelector('#empty-btn-mkdir')?.addEventListener('click', openNewFolderModal);
    container.querySelector('#empty-btn-newfile')?.addEventListener('click', openNewFileModal);
    container.querySelector('#empty-upload-input')?.addEventListener('change', (e) => {
      uploadFilesWithProgress(e.target.files);
    });
    return;
  }

  const locale = getLang() === 'en' ? 'en-US' : 'id-ID';
  closeFloatingFileMenu();
  container.innerHTML = list
    .map((item) => {
      const checked = fmState.selected.has(item.path);
      const visual = renderItemVisual(item);
      const dateStr = item.mtime
        ? new Date(item.mtime * 1000).toLocaleString(locale, { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
        : '-';
      const sizeStr = item.is_dir ? t('fm_folder_label') : formatBytes(item.size);
      const menuHtml = `
        <div class="zfile-menu-wrap">
          <button class="zfile-menu-btn" data-open-menu="${escapeHtml(item.path)}" title="Menu">⋮</button>
        </div>`;

      if (fmState.viewMode === 'list') {
        return `
          <div class="zfile-item ${checked ? 'selected' : ''}" data-item-path="${escapeHtml(item.path)}">
            <input type="checkbox" class="fm-check" ${checked ? 'checked' : ''} data-check="${escapeHtml(item.path)}" />
            <div class="zfile-thumb">${visual}</div>
            <div class="zfile-name">${escapeHtml(item.name)}</div>
            <div class="zfile-meta fm-col-size">${sizeStr}</div>
            <div class="zfile-meta fm-col-date">${dateStr}</div>
            ${menuHtml}
          </div>`;
      }

      return `
        <div class="zfile-item ${checked ? 'selected' : ''}" data-item-path="${escapeHtml(item.path)}">
          <input type="checkbox" class="fm-check" ${checked ? 'checked' : ''} data-check="${escapeHtml(item.path)}" />
          ${menuHtml}
          <div class="zfile-thumb">${visual}</div>
          <div class="zfile-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</div>
          <div class="zfile-meta">${dateStr}</div>
        </div>`;
    })
    .join('');

  container.querySelectorAll('.fm-check').forEach((chk) => {
    chk.addEventListener('click', (e) => {
      e.stopPropagation();
      const p = chk.dataset.check;
      if (chk.checked) fmState.selected.add(p);
      else fmState.selected.delete(p);
      chk.closest('.zfile-item').classList.toggle('selected', chk.checked);
      renderSelectionBar();
    });
  });

  container.querySelectorAll('[data-open-menu]').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const p = btn.dataset.openMenu;
      const item = fmState.items.find((x) => x.path === p);
      if (!item) return;
      if (fmState.openMenuPath === p) {
        closeFloatingFileMenu();
      } else {
        openFloatingFileMenu(btn, item);
      }
    });
  });

  container.querySelectorAll('.zfile-item').forEach((card) => {
    card.addEventListener('click', (e) => {
      if (e.target.closest('.zfile-menu-wrap')) return;
      const item = fmState.items.find((x) => x.path === card.dataset.itemPath);
      if (!item) return;
      if (item.is_dir) navigateTo(item.path);
      else openPreviewOrEditor(item);
    });
  });
}

function openNewFolderModal() {
  openModal(t('fm_new_folder'), `
    <form id="fm-mkdir-form" class="stack-form">
      <div class="form-group">
        <label>${escapeHtml(t('fm_folder_name'))}</label>
        <input id="fm-mkdir-name" type="text" placeholder="FolderBaru" required />
      </div>
      <button type="submit" class="btn btn-primary">${escapeHtml(t('fm_new_folder'))}</button>
    </form>
  `, (body) => {
    const inp = body.querySelector('#fm-mkdir-name');
    inp.focus();
    body.querySelector('#fm-mkdir-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        await apiFetch('/api/files/mkdir', { method: 'POST', body: { path: fmState.currentPath, name: inp.value } });
        closeModal();
        toast(t('toast_created'));
        navigateTo(fmState.currentPath, true);
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

function openNewFileModal() {
  openModal(t('fm_new_file'), `
    <form id="fm-newfile-form" class="stack-form">
      <div class="form-group">
        <label>${escapeHtml(t('fm_file_name'))}</label>
        <input id="fm-newfile-name" type="text" placeholder="notes.txt" required />
      </div>
      <button type="submit" class="btn btn-primary">${escapeHtml(t('fm_new_file'))}</button>
    </form>
  `, (body) => {
    const inp = body.querySelector('#fm-newfile-name');
    inp.focus();
    body.querySelector('#fm-newfile-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        await apiFetch('/api/files/newfile', { method: 'POST', body: { path: fmState.currentPath, name: inp.value } });
        closeModal();
        toast(t('toast_created'));
        navigateTo(fmState.currentPath, true);
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

function openAddCloudModal() {
  openModal(t('fm_add_cloud'), `
    <form id="fm-cloud-form" class="stack-form">
      <div class="form-group">
        <label>${escapeHtml(t('cloud_provider'))}</label>
        <select id="cl-provider">
          <option value="gdrive">Google Drive (API Token / Rclone Mount)</option>
          <option value="webdav">WebDAV (Nextcloud / OwnCloud / HTTP DAV)</option>
          <option value="rclone">Rclone Local Mount Folder</option>
        </select>
      </div>
      <div class="form-group">
        <label>${escapeHtml(t('cloud_label'))}</label>
        <input id="cl-name" type="text" placeholder="Google Drive" required />
      </div>
      <div id="cl-webdav-fields" class="stack-form hidden">
        <div class="form-group">
          <label>${escapeHtml(t('cloud_webdav_url'))}</label>
          <input id="cl-endpoint" type="text" placeholder="https://cloud.example.com/remote.php/dav/files/user" />
        </div>
        <div class="two-col-grid">
          <div class="form-group">
            <label>${escapeHtml(t('cloud_username'))}</label>
            <input id="cl-user" type="text" />
          </div>
          <div class="form-group">
            <label>${escapeHtml(t('cloud_password'))}</label>
            <input id="cl-pass" type="password" />
          </div>
        </div>
      </div>
      <div id="cl-gdrive-fields" class="stack-form">
        <div class="form-group">
          <label>${escapeHtml(t('cloud_gdrive_token'))}</label>
          <input id="cl-token" type="password" placeholder="ya29.a0..." />
        </div>
      </div>
      <div id="cl-mount-field" class="form-group">
        <label>${escapeHtml(t('cloud_mount_path'))}</label>
        <input id="cl-mount" type="text" placeholder="/mnt/gdrive" />
      </div>
      <button type="submit" class="btn btn-primary">${escapeHtml(t('cloud_save'))}</button>
    </form>
  `, (body) => {
    const provSel = body.querySelector('#cl-provider');
    const davBox = body.querySelector('#cl-webdav-fields');
    const gdBox = body.querySelector('#cl-gdrive-fields');
    const mountBox = body.querySelector('#cl-mount-field');
    const syncProv = () => {
      const p = provSel.value;
      davBox.classList.toggle('hidden', p !== 'webdav');
      gdBox.classList.toggle('hidden', p !== 'gdrive');
      mountBox.classList.toggle('hidden', p === 'webdav');
    };
    provSel.addEventListener('change', syncProv);
    syncProv();

    body.querySelector('#fm-cloud-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        await apiFetch('/api/cloud/remotes', {
          method: 'POST',
          body: {
            provider: provSel.value,
            name: body.querySelector('#cl-name').value.trim(),
            endpoint: body.querySelector('#cl-endpoint').value.trim(),
            username: body.querySelector('#cl-user').value.trim(),
            password: body.querySelector('#cl-pass').value,
            token: body.querySelector('#cl-token').value.trim(),
            mount_path: body.querySelector('#cl-mount').value.trim(),
          },
        });
        closeModal();
        toast(t('toast_saved'));
        loadFileManager();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

function formatDuration(seconds) {
  const sec = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const pad = (v) => String(v).padStart(2, '0');
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function renderMediaMetaItems(entries, emptyHint = '') {
  if (!entries.length) {
    return emptyHint ? `<div class="muted">${escapeHtml(emptyHint)}</div>` : '';
  }
  return `
    <div class="media-meta-grid">
      ${entries
        .map(
          ([lbl, val]) => `
            <div class="media-meta-item">
              <span>${escapeHtml(lbl)}</span>
              <strong>${escapeHtml(val)}</strong>
            </div>`
        )
        .join('')}
    </div>`;
}

function openPhotoViewer(startItem) {
  const photos = getFilteredSortedItems().filter((x) => x.category === 'image');
  const list = photos.length ? photos : [startItem];
  let idx = Math.max(0, list.findIndex((x) => x.path === startItem.path));
  let slideTimer = null;
  let showInfo = true;
  let loadSeq = 0;

  const firstDl = `/api/files/download?path=${encodeURIComponent(list[idx].path)}`;
  const firstInline = `${firstDl}&inline=1`;

  openModal(
    list[idx].name,
    `
      <div class="fm-photo-stage">
        <img id="fm-photo-img" class="preview-media" src="${firstInline}" alt="${escapeHtml(list[idx].name)}" />
      </div>
      <div class="media-controls-bar">
        <div class="media-controls-group">
          <button id="fm-photo-prev" type="button" class="btn btn-sm btn-glass" ${list.length <= 1 ? 'disabled' : ''}>${escapeHtml(t('media_prev_photo'))}</button>
          <button id="fm-photo-slideshow" type="button" class="btn btn-sm btn-primary" ${list.length <= 1 ? 'disabled' : ''}>${escapeHtml(t('media_slideshow_start'))}</button>
          <button id="fm-photo-next" type="button" class="btn btn-sm btn-glass" ${list.length <= 1 ? 'disabled' : ''}>${escapeHtml(t('media_next_photo'))}</button>
          <span id="fm-photo-counter" class="media-time-pill">${idx + 1} / ${list.length}</span>
        </div>
        <div class="media-controls-group">
          <button id="fm-photo-exif-btn" type="button" class="btn btn-sm btn-glass">${escapeHtml(t('media_exif'))}</button>
          <a id="fm-photo-dl" class="btn btn-sm btn-primary" href="${firstDl}">${escapeHtml(t('fm_download'))}</a>
        </div>
      </div>
      <div id="fm-photo-meta-panel" class="media-meta-card"></div>
    `,
    (body) => {
      const imgEl = body.querySelector('#fm-photo-img');
      const counterEl = body.querySelector('#fm-photo-counter');
      const dlEl = body.querySelector('#fm-photo-dl');
      const slideBtn = body.querySelector('#fm-photo-slideshow');
      const metaPanel = body.querySelector('#fm-photo-meta-panel');

      const loadPhotoAt = async (targetIdx) => {
        idx = ((targetIdx % list.length) + list.length) % list.length;
        const cur = list[idx];
        const dlUrl = `/api/files/download?path=${encodeURIComponent(cur.path)}`;
        const inlineUrl = `${dlUrl}&inline=1`;

        const titleEl = document.getElementById('modal-title');
        if (titleEl) titleEl.textContent = cur.name;
        imgEl.src = inlineUrl;
        imgEl.alt = cur.name;
        dlEl.href = dlUrl;
        counterEl.textContent = `${idx + 1} / ${list.length}`;

        const seq = ++loadSeq;
        metaPanel.innerHTML = `<div class="muted">${escapeHtml(cur.name)} · ${formatBytes(cur.size)}</div>`;
        try {
          const res = await apiFetch(`/api/files/media-info?path=${encodeURIComponent(cur.path)}`);
          if (seq !== loadSeq) return;
          const m = res.media_info?.media || {};
          const exif = m.exif || {};
          const entries = [
            [t('media_size'), formatBytes(cur.size)],
            [t('media_format'), m.format || (cur.ext || '').replace('.', '').toUpperCase() || 'IMG'],
          ];
          if (m.width && m.height) {
            entries.push([t('media_resolution'), `${m.width} × ${m.height}${m.megapixels ? ` (${m.megapixels} MP)` : ''}`]);
          }
          if (exif.camera) entries.push([t('media_camera'), exif.camera]);
          if (exif.lens) entries.push([t('media_lens'), exif.lens]);
          if (exif.taken_at) entries.push([t('media_taken'), exif.taken_at]);
          if (exif.aperture) entries.push(['Aperture', exif.aperture]);
          if (exif.exposure) entries.push(['Exposure', exif.exposure]);
          if (exif.iso) entries.push(['ISO', exif.iso]);
          if (exif.focal_length) entries.push(['Focal', exif.focal_length]);
          if (exif.gps) entries.push(['GPS', exif.gps]);
          if (exif.software) entries.push(['Software', exif.software]);

          const hasExifTags = Object.keys(exif).length > 0;
          metaPanel.innerHTML =
            renderMediaMetaItems(entries) +
            (!hasExifTags ? `<div class="muted">${escapeHtml(t('media_no_exif'))}</div>` : '');
        } catch {
          // keep basic stats on fallback
        }
      };

      const toggleSlideshow = () => {
        if (list.length <= 1) return;
        if (slideTimer) {
          clearInterval(slideTimer);
          slideTimer = null;
          slideBtn.textContent = t('media_slideshow_start');
          slideBtn.classList.replace('btn-danger', 'btn-primary');
        } else {
          slideBtn.textContent = t('media_slideshow_stop');
          slideBtn.classList.replace('btn-primary', 'btn-danger');
          slideTimer = setInterval(() => loadPhotoAt(idx + 1), 3000);
        }
      };

      body.querySelector('#fm-photo-prev').addEventListener('click', () => loadPhotoAt(idx - 1));
      body.querySelector('#fm-photo-next').addEventListener('click', () => loadPhotoAt(idx + 1));
      slideBtn.addEventListener('click', toggleSlideshow);
      body.querySelector('#fm-photo-exif-btn').addEventListener('click', () => {
        showInfo = !showInfo;
        metaPanel.classList.toggle('hidden', !showInfo);
      });

      const onKey = (e) => {
        if (e.target && ['INPUT', 'TEXTAREA'].includes(e.target.tagName)) return;
        if (e.key === 'ArrowLeft' && list.length > 1) loadPhotoAt(idx - 1);
        else if (e.key === 'ArrowRight' && list.length > 1) loadPhotoAt(idx + 1);
        else if (e.key === ' ' && list.length > 1) {
          e.preventDefault();
          toggleSlideshow();
        }
      };
      document.addEventListener('keydown', onKey);
      body._cleanupMedia = () => {
        if (slideTimer) clearInterval(slideTimer);
        document.removeEventListener('keydown', onKey);
      };

      loadPhotoAt(idx);
    },
    () => {
      document.getElementById('modal-body')?._cleanupMedia?.();
    }
  );
}

function openVideoPlayer(item) {
  const dlUrl = `/api/files/download?path=${encodeURIComponent(item.path)}`;
  const inlineUrl = `${dlUrl}&inline=1`;
  let probeMeta = null;
  let showInfo = true;

  openModal(
    item.name,
    `
      <video id="fm-video-el" class="preview-media" controls autoplay src="${inlineUrl}"></video>
      <div class="media-controls-bar">
        <div class="media-controls-group">
          <button id="fm-vid-back5" type="button" class="btn btn-sm btn-glass">${escapeHtml(t('media_prev_5s'))}</button>
          <button id="fm-vid-toggle" type="button" class="btn btn-sm btn-primary">${escapeHtml(t('media_pause'))}</button>
          <button id="fm-vid-fwd5" type="button" class="btn btn-sm btn-glass">${escapeHtml(t('media_next_5s'))}</button>
          <span id="fm-vid-time" class="media-time-pill">00:00 / 00:00</span>
        </div>
        <div class="media-controls-group">
          <button id="fm-vid-info-btn" type="button" class="btn btn-sm btn-glass">${escapeHtml(t('media_info'))}</button>
          <a class="btn btn-sm btn-glass" href="${dlUrl}">${escapeHtml(t('fm_download'))}</a>
        </div>
      </div>
      <div id="fm-video-meta-panel" class="media-meta-card"></div>
    `,
    (body) => {
      const video = body.querySelector('#fm-video-el');
      const toggleBtn = body.querySelector('#fm-vid-toggle');
      const timeEl = body.querySelector('#fm-vid-time');
      const metaPanel = body.querySelector('#fm-video-meta-panel');

      const renderVideoMeta = () => {
        const w = video.videoWidth || probeMeta?.width;
        const h = video.videoHeight || probeMeta?.height;
        const dur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : probeMeta?.duration;
        const entries = [
          [t('media_size'), formatBytes(item.size)],
          [t('media_format'), (item.ext || '').replace('.', '').toUpperCase() || item.mime || 'VIDEO'],
        ];
        if (w && h) entries.push([t('media_resolution'), `${w} × ${h}`]);
        if (dur) entries.push([t('media_duration'), formatDuration(dur)]);
        if (probeMeta?.video_codec || probeMeta?.audio_codec) {
          const codecs = [probeMeta.video_codec, probeMeta.audio_codec].filter(Boolean).join(' / ');
          entries.push([t('media_codec'), codecs]);
        }
        if (probeMeta?.fps) entries.push(['FPS', `${probeMeta.fps} fps`]);
        if (probeMeta?.bit_rate) entries.push(['Bitrate', `${Math.round(probeMeta.bit_rate / 1000)} kbps`]);
        metaPanel.innerHTML = renderMediaMetaItems(entries);
      };

      const syncPlayState = () => {
        toggleBtn.textContent = video.paused ? t('media_play') : t('media_pause');
      };
      const syncTime = () => {
        const cur = formatDuration(video.currentTime || 0);
        const tot = formatDuration(Number.isFinite(video.duration) ? video.duration : (probeMeta?.duration || 0));
        timeEl.textContent = `${cur} / ${tot}`;
      };

      const seekDelta = (delta) => {
        const dur = Number.isFinite(video.duration) ? video.duration : Infinity;
        video.currentTime = Math.max(0, Math.min(dur, (video.currentTime || 0) + delta));
        syncTime();
      };
      const togglePlay = () => {
        if (video.paused) video.play().catch(() => {});
        else video.pause();
      };

      body.querySelector('#fm-vid-back5').addEventListener('click', () => seekDelta(-5));
      body.querySelector('#fm-vid-fwd5').addEventListener('click', () => seekDelta(5));
      toggleBtn.addEventListener('click', togglePlay);
      body.querySelector('#fm-vid-info-btn').addEventListener('click', () => {
        showInfo = !showInfo;
        metaPanel.classList.toggle('hidden', !showInfo);
      });

      video.addEventListener('play', syncPlayState);
      video.addEventListener('pause', syncPlayState);
      video.addEventListener('timeupdate', syncTime);
      video.addEventListener('loadedmetadata', () => {
        syncTime();
        renderVideoMeta();
      });

      const onKey = (e) => {
        if (e.target && ['INPUT', 'TEXTAREA'].includes(e.target.tagName)) return;
        if (e.key === 'ArrowLeft') {
          e.preventDefault();
          seekDelta(-5);
        } else if (e.key === 'ArrowRight') {
          e.preventDefault();
          seekDelta(5);
        } else if (e.key === ' ') {
          e.preventDefault();
          togglePlay();
        }
      };
      document.addEventListener('keydown', onKey);
      body._cleanupMedia = () => {
        try {
          video.pause();
          video.removeAttribute('src');
        } catch {
          // ignore
        }
        document.removeEventListener('keydown', onKey);
      };

      renderVideoMeta();
      apiFetch(`/api/files/media-info?path=${encodeURIComponent(item.path)}`)
        .then((res) => {
          probeMeta = res.media_info?.media || {};
          renderVideoMeta();
          syncTime();
        })
        .catch(() => {});
    },
    () => {
      document.getElementById('modal-body')?._cleanupMedia?.();
    }
  );
}

async function openPreviewOrEditor(item) {
  const inlineUrl = `/api/files/download?path=${encodeURIComponent(item.path)}&inline=1`;
  const dlUrl = `/api/files/download?path=${encodeURIComponent(item.path)}`;

  if (item.category === 'image') {
    openPhotoViewer(item);
    return;
  }
  if (item.category === 'video') {
    openVideoPlayer(item);
    return;
  }
  if (item.category === 'audio') {
    openModal(item.name, `
      <audio controls autoplay style="width:100%" src="${inlineUrl}"></audio>
      <div style="display:flex;justify-content:flex-end"><a class="btn btn-glass" href="${dlUrl}">${escapeHtml(t('fm_download'))}</a></div>
    `);
    return;
  }
  if (item.category === 'pdf') {
    openModal(item.name, `<iframe src="${inlineUrl}" style="width:100%;height:65vh;border:none;border-radius:10px;background:#fff"></iframe>`);
    return;
  }
  if (item.category === 'text') {
    try {
      const data = await apiFetch(`/api/files/read?path=${encodeURIComponent(item.path)}`);
      openModal(item.name, `
        <textarea id="fm-editor-textarea" class="editor-textarea">${escapeHtml(data.content)}</textarea>
        <div style="display:flex;justify-content:space-between;align-items:center">
          <a class="btn btn-glass" href="${dlUrl}">${escapeHtml(t('fm_download'))}</a>
          <button id="fm-editor-save" class="btn btn-primary">${escapeHtml(t('fm_save'))}</button>
        </div>
      `, (body) => {
        body.querySelector('#fm-editor-save').addEventListener('click', async () => {
          try {
            await apiFetch('/api/files/write', {
              method: 'PUT',
              body: { path: item.path, content: body.querySelector('#fm-editor-textarea').value },
            });
            toast(t('toast_saved'));
            closeModal();
            navigateTo(fmState.currentPath, true);
          } catch (err) {
            toast(err.message, 'error');
          }
        });
      });
      return;
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  openModal(item.name, `
    <p class="muted">${formatBytes(item.size)} · ${escapeHtml(item.mime)}</p>
    <div style="display:flex;gap:8px;justify-content:flex-end">
      ${item.ext === '.zip' ? `<button id="fm-modal-extract" class="btn btn-glass">${escapeHtml(t('fm_extract'))}</button>` : ''}
      <a class="btn btn-primary" href="${dlUrl}">${escapeHtml(t('fm_download'))}</a>
    </div>
  `, (body) => {
    body.querySelector('#fm-modal-extract')?.addEventListener('click', async () => {
      try {
        await apiFetch('/api/files/extract', { method: 'POST', body: { path: item.path } });
        closeModal();
        toast(t('toast_saved'));
        navigateTo(fmState.currentPath, true);
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

function promptRename(item) {
  openModal(t('fm_rename'), `
    <form id="fm-rename-form" class="stack-form">
      <div class="form-group">
        <label>${escapeHtml(t('fm_new_name'))}</label>
        <input id="fm-rename-input" type="text" value="${escapeHtml(item.name)}" required />
      </div>
      <button type="submit" class="btn btn-primary">${escapeHtml(t('fm_save'))}</button>
    </form>
  `, (body) => {
    const inp = body.querySelector('#fm-rename-input');
    inp.focus();
    inp.select();
    body.querySelector('#fm-rename-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        await apiFetch('/api/files/rename', { method: 'POST', body: { path: item.path, new_name: inp.value.trim() } });
        closeModal();
        toast(t('toast_renamed'));
        await refreshSidebarData();
        await navigateTo(fmState.currentPath, true);
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

function uploadFilesWithProgress(fileList) {
  if (!fileList || !fileList.length || fmState.mode !== 'files') return;
  const formData = new FormData();
  formData.append('path', fmState.currentPath);
  for (const f of fileList) formData.append('files', f);

  const progBox = document.getElementById('fm-upload-progress');
  const progBar = document.getElementById('fm-upload-bar');
  const progPct = document.getElementById('fm-upload-pct');
  const progLbl = document.getElementById('fm-upload-label');

  progBox.classList.remove('hidden');
  progLbl.textContent = `${t('fm_uploading')} (${fileList.length})...`;
  progBar.style.width = '0%';
  progPct.textContent = '0%';

  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/files/upload');
  xhr.upload.onprogress = (ev) => {
    if (ev.lengthComputable) {
      const pct = Math.round((ev.loaded / ev.total) * 100);
      progBar.style.width = `${pct}%`;
      progPct.textContent = `${pct}%`;
    }
  };
  xhr.onload = () => {
    progBox.classList.add('hidden');
    try {
      const res = JSON.parse(xhr.responseText);
      if (xhr.status >= 400 || !res.ok) throw new Error(res.error || 'Upload failed');
      toast(`${res.items.length} ${t('toast_saved')}`);
      navigateTo(fmState.currentPath, true);
    } catch (err) {
      toast(err.message, 'error');
    }
  };
  xhr.onerror = () => {
    progBox.classList.add('hidden');
    toast('Upload failed', 'error');
  };
  xhr.send(formData);
}

function promptCopyOrMove(move = false, explicitPaths = null) {
  const paths = explicitPaths || Array.from(fmState.selected);
  if (!paths.length) return;
  const quickTargets = [...fmState.userFolders, ...fmState.roots];
  openModal(move ? t('fm_move') : t('fm_copy'), `
    <form id="fm-cm-form" class="stack-form">
      <div class="form-group">
        <label>${escapeHtml(t('fm_dest_folder'))}</label>
        <input id="fm-cm-dest" type="text" value="${escapeHtml(fmState.currentPath)}" required />
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap">
        ${quickTargets.map((r) => `<button type="button" class="btn btn-sm btn-glass" data-pick-root="${escapeHtml(r.path)}">${escapeHtml(r.name)}</button>`).join('')}
      </div>
      <button type="submit" class="btn btn-primary">${escapeHtml(move ? t('fm_move') : t('fm_copy'))}</button>
    </form>
  `, (body) => {
    body.querySelectorAll('[data-pick-root]').forEach((b) => {
      b.addEventListener('click', () => {
        body.querySelector('#fm-cm-dest').value = b.dataset.pickRoot;
      });
    });
    body.querySelector('#fm-cm-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        await apiFetch('/api/files/copy-move', {
          method: 'POST',
          body: { paths, dest: body.querySelector('#fm-cm-dest').value.trim(), move },
        });
        closeModal();
        toast(t('toast_saved'));
        if (move) {
          fmState.dirCache.clear();
          await refreshSidebarData();
        }
        await navigateTo(fmState.currentPath, true);
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

export function initFileManagerEvents() {
  setOnSmbChanged((smbData) => {
    fmState.smbShares = smbData?.shares || [];
    if (fmState.mode === 'smb') {
      document.getElementById('fm-item-count').textContent = `${fmState.smbShares.length}`;
    }
    renderSidebar();
  });

  document.addEventListener('click', (e) => {
    if (fmState.openMenuPath && !e.target.closest('.zfile-menu-wrap') && !e.target.closest('#fm-floating-ctx-menu')) {
      closeFloatingFileMenu();
    }
  });
  document.getElementById('fm-items-container').addEventListener('scroll', closeFloatingFileMenu);
  document.querySelectorAll('[data-nav]').forEach((b) => b.addEventListener('click', closeFloatingFileMenu));

  document.getElementById('btn-fm-shared-smb').addEventListener('click', showSmbMode);
  document.getElementById('btn-fm-add-cloud').addEventListener('click', openAddCloudModal);

  document.getElementById('btn-fm-star-current').addEventListener('click', async () => {
    if (!fmState.currentPath || fmState.mode !== 'files') return;
    try {
      const res = await apiFetch('/api/files/starred', { method: 'POST', body: { path: fmState.currentPath } });
      fmState.starred = res.starred || [];
      const isStarred = fmState.starred.some((s) => s.path === fmState.currentPath);
      document.getElementById('btn-fm-star-current').textContent = isStarred ? '★' : '☆';
      renderSidebar();
      toast(t('toast_saved'));
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  document.getElementById('btn-fm-view-toggle').addEventListener('click', () => {
    fmState.viewMode = fmState.viewMode === 'grid' ? 'list' : 'grid';
    localStorage.setItem('neospace_fm_view', fmState.viewMode);
    renderItems();
  });

  document.getElementById('fm-sort-select').addEventListener('change', (e) => {
    fmState.sortBy = e.target.value;
    renderItems();
  });

  const searchInput = document.getElementById('fm-search-input');
  searchInput.addEventListener('input', () => {
    if (fmState.mode !== 'files') return;
    fmState.searchQuery = searchInput.value;
    renderItems();
  });
  searchInput.addEventListener('keydown', async (e) => {
    if (e.key === 'Enter' && searchInput.value.trim() && fmState.mode === 'files') {
      try {
        const res = await apiFetch(
          `/api/files/search?path=${encodeURIComponent(fmState.currentPath)}&q=${encodeURIComponent(searchInput.value.trim())}`
        );
        fmState.items = res.items || [];
        fmState.searchQuery = '';
        renderItems(true);
      } catch (err) {
        toast(err.message, 'error');
      }
    }
  });

  document.getElementById('btn-fm-new-folder').addEventListener('click', openNewFolderModal);
  document.getElementById('btn-fm-new-file').addEventListener('click', openNewFileModal);

  const uploadInput = document.getElementById('fm-upload-input');
  uploadInput.addEventListener('change', () => {
    uploadFilesWithProgress(uploadInput.files);
    uploadInput.value = '';
  });

  const dropzone = document.getElementById('fm-dropzone');
  const overlay = document.getElementById('fm-drag-overlay');
  dropzone.addEventListener('dragover', (e) => {
    if (fmState.mode !== 'files') return;
    e.preventDefault();
    overlay.classList.remove('hidden');
  });
  dropzone.addEventListener('dragleave', (e) => {
    if (!dropzone.contains(e.relatedTarget)) overlay.classList.add('hidden');
  });
  dropzone.addEventListener('drop', (e) => {
    if (fmState.mode !== 'files') return;
    e.preventDefault();
    overlay.classList.add('hidden');
    uploadFilesWithProgress(e.dataTransfer.files);
  });

  document.getElementById('btn-fm-bulk-clear').addEventListener('click', () => {
    fmState.selected.clear();
    renderSelectionBar();
    renderItems();
  });
  document.getElementById('btn-fm-bulk-copy').addEventListener('click', () => promptCopyOrMove(false));
  document.getElementById('btn-fm-bulk-move').addEventListener('click', () => promptCopyOrMove(true));

  document.getElementById('btn-fm-bulk-delete').addEventListener('click', async () => {
    const paths = Array.from(fmState.selected);
    if (!paths.length || !confirm(t('fm_confirm_delete_many'))) return;
    try {
      await apiFetch('/api/files/delete', { method: 'POST', body: { paths } });
      toast(t('toast_deleted'));
      fmState.dirCache.clear();
      await refreshSidebarData();
      await navigateTo(fmState.currentPath, true);
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  document.getElementById('btn-fm-bulk-zip').addEventListener('click', async () => {
    const paths = Array.from(fmState.selected);
    const name = prompt(t('fm_zip_prompt'), 'archive.zip');
    if (!name) return;
    try {
      await apiFetch('/api/files/compress', { method: 'POST', body: { paths, name, dest: fmState.currentPath } });
      toast(t('toast_created'));
      navigateTo(fmState.currentPath, true);
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  document.getElementById('btn-fm-bulk-download').addEventListener('click', async () => {
    const paths = Array.from(fmState.selected);
    if (!paths.length) return;
    try {
      const res = await fetch('/api/files/download-zip', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ paths }),
      });
      if (!res.ok) throw new Error('ZIP failed');
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'neospace-files.zip';
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast(err.message, 'error');
    }
  });
}
