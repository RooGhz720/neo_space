import { apiFetch, closeModal, escapeHtml, openModal, toast } from './api.js';
import { t } from './i18n.js';

let cachedRoots = [];
let onSmbChangedCallback = null;

export function setOnSmbChanged(cb) {
  onSmbChangedCallback = cb;
}

export async function loadSmbView() {
  try {
    const [smbData, rootsData] = await Promise.all([
      apiFetch('/api/smb/shares'),
      apiFetch('/api/files/roots'),
    ]);
    cachedRoots = rootsData.all_roots || rootsData.roots || [];
    renderSmbStatus(smbData.status);
    renderSharesList(smbData.shares || []);
    const confEl = document.getElementById('smb-conf-preview');
    if (confEl) confEl.textContent = smbData.generated_conf || '';
    if (onSmbChangedCallback) onSmbChangedCallback(smbData);
    return smbData;
  } catch (err) {
    toast(err.message, 'error');
    return null;
  }
}

function renderSmbStatus(status) {
  const inline = document.getElementById('smb-status-inline');
  if (!inline) return;
  const badge = status.running
    ? `<span class="badge badge-ok">${escapeHtml(t('smb_active'))}</span>`
    : `<span class="badge badge-warn">${escapeHtml(t('smb_preview'))}</span>`;
  inline.innerHTML = `${badge} <span style="margin-left:6px">${escapeHtml(status.message || '')} · IP: <b>${escapeHtml(status.ip_address || '-')}</b></span>`;
}

function renderSharesList(shares) {
  const list = document.getElementById('smb-shares-list');
  if (!list) return;
  if (!shares.length) {
    list.innerHTML = `<div class="zfiles-smb-empty">${escapeHtml(t('smb_empty_msg'))}</div>`;
    return;
  }

  list.innerHTML = shares
    .map((s) => {
      const accessBadge =
        s.access_mode === 'password'
          ? `<span class="badge badge-lock">🔒 ${escapeHtml(t('smb_password_badge'))} (${escapeHtml(s.username)})</span>`
          : `<span class="badge badge-ok">🌐 ${escapeHtml(t('smb_public'))}</span>`;
      const roBadge = s.read_only
        ? `<span class="badge">${escapeHtml(t('smb_ro'))}</span>`
        : `<span class="badge">${escapeHtml(t('smb_rw'))}</span>`;
      return `
        <div class="zfiles-smb-card">
          <div style="display:flex;flex-direction:column;gap:4px;min-width:220px;flex:1">
            <div style="display:flex;align-items:center;gap:8px;font-weight:600;color:#0f172a">
              <span>${escapeHtml(s.name)}</span>
              ${accessBadge}
              ${roBadge}
            </div>
            <div class="zfiles-subtext">Path: <code>${escapeHtml(s.path)}</code></div>
            <div class="zfiles-subtext">Windows: <code>${escapeHtml(s.unc_path)}</code> · Android/Mac: <code>${escapeHtml(s.smb_url)}</code></div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button class="zfiles-btn" data-copy-unc="${escapeHtml(s.unc_path)}">${escapeHtml(t('smb_copy_addr'))}</button>
            <button class="zfiles-btn" data-edit-share="${escapeHtml(s.id)}">${escapeHtml(t('smb_edit_pass'))}</button>
            <button class="zfiles-btn danger" data-del-share="${escapeHtml(s.id)}">${escapeHtml(t('fm_delete'))}</button>
          </div>
        </div>
      `;
    })
    .join('');

  list.querySelectorAll('[data-copy-unc]').forEach((btn) => {
    btn.addEventListener('click', () => {
      navigator.clipboard?.writeText(btn.dataset.copyUnc);
      toast(`${t('toast_copied')}: ${btn.dataset.copyUnc}`);
    });
  });

  list.querySelectorAll('[data-edit-share]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const share = shares.find((x) => x.id === btn.dataset.editShare);
      if (share) openShareModal(share);
    });
  });

  list.querySelectorAll('[data-del-share]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      if (!confirm(t('smb_confirm_del'))) return;
      try {
        await apiFetch(`/api/smb/shares/${encodeURIComponent(btn.dataset.delShare)}`, { method: 'DELETE' });
        toast(t('toast_deleted'));
        loadSmbView();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

export function openShareModal(existing = null, prefill = null) {
  const defaultPath =
    existing?.path ||
    prefill?.path ||
    (cachedRoots[0]?.path ? `${cachedRoots[0].path}/ShareBaru` : '');
  const defaultName = existing?.name || prefill?.name || '';
  const rootDatalist = cachedRoots.map((r) => `<option value="${escapeHtml(r.path)}">${escapeHtml(r.name)}</option>`).join('');

  openModal(existing ? `${t('smb_edit_pass')}: ${existing.name}` : t('smb_add'), `
    <form id="smb-share-form" class="stack-form">
      <div class="form-group">
        <label>${escapeHtml(t('smb_share_name'))}</label>
        <input id="smb-f-name" type="text" value="${escapeHtml(defaultName)}" placeholder="DataPribadi" required />
      </div>
      <div class="form-group">
        <label>${escapeHtml(t('smb_folder_path'))}</label>
        <input id="smb-f-path" type="text" list="smb-root-hints" value="${escapeHtml(defaultPath)}" placeholder="/mnt/hdd/DataPribadi" required />
        <datalist id="smb-root-hints">${rootDatalist}</datalist>
      </div>
      <div class="form-group">
        <label>${escapeHtml(t('smb_access_mode'))}</label>
        <select id="smb-f-mode">
          <option value="password" ${existing?.access_mode === 'password' || !existing ? 'selected' : ''}>${escapeHtml(t('smb_mode_private'))}</option>
          <option value="public" ${existing?.access_mode === 'public' ? 'selected' : ''}>${escapeHtml(t('smb_mode_public'))}</option>
        </select>
      </div>
      <div id="smb-auth-fields" class="stack-form">
        <div class="form-group">
          <label>${escapeHtml(t('smb_username'))}</label>
          <input id="smb-f-user" type="text" value="${escapeHtml(existing?.username || '')}" placeholder="smb_datapribadi" />
        </div>
        <div class="form-group">
          <label>${escapeHtml(existing?.has_password ? t('smb_new_folder_pass') : t('smb_folder_pass'))}</label>
          <input id="smb-f-pass" type="password" placeholder="Password" />
        </div>
      </div>
      <label class="toggle-row">
        <span>${escapeHtml(t('smb_ro'))}</span>
        <input id="smb-f-ro" type="checkbox" ${existing?.read_only ? 'checked' : ''} />
      </label>
      <div class="form-group">
        <label>${escapeHtml(t('smb_comment'))}</label>
        <input id="smb-f-comment" type="text" value="${escapeHtml(existing?.comment || '')}" />
      </div>
      <button type="submit" class="btn btn-primary">${escapeHtml(existing ? t('smb_save') : t('smb_create'))}</button>
    </form>
  `, (body) => {
    const modeSel = body.querySelector('#smb-f-mode');
    const authBox = body.querySelector('#smb-auth-fields');
    const syncMode = () => {
      authBox.classList.toggle('hidden', modeSel.value !== 'password');
    };
    modeSel.addEventListener('change', syncMode);
    syncMode();

    body.querySelector('#smb-share-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const payload = {
        name: body.querySelector('#smb-f-name').value.trim(),
        path: body.querySelector('#smb-f-path').value.trim(),
        access_mode: modeSel.value,
        username: body.querySelector('#smb-f-user').value.trim(),
        password: body.querySelector('#smb-f-pass').value,
        read_only: body.querySelector('#smb-f-ro').checked,
        comment: body.querySelector('#smb-f-comment').value.trim(),
        create_dir: true,
      };
      try {
        const url = existing ? `/api/smb/shares/${encodeURIComponent(existing.id)}` : '/api/smb/shares';
        const method = existing ? 'PUT' : 'POST';
        await apiFetch(url, { method, body: payload });
        closeModal();
        toast(t('toast_saved'));
        loadSmbView();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

export function initSmbEvents() {
  document.getElementById('btn-smb-refresh')?.addEventListener('click', loadSmbView);
  document.getElementById('btn-smb-add')?.addEventListener('click', () => openShareModal(null));
}
