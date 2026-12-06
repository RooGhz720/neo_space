import { apiFetch, closeModal, escapeHtml, formatBytes, openModal, toast } from './api.js';
import { t } from './i18n.js';

let latestDockerData = null;
let onDockerChangedCallback = null;

export function setOnDockerChanged(cb) {
  onDockerChangedCallback = cb;
}

export async function loadDockerView() {
  try {
    const data = await apiFetch('/api/docker/overview');
    latestDockerData = data;
    renderDockerBanner(data.docker);
    renderContainersList(data.containers || []);
    renderStacksList(data.stacks || []);
    if (data.docker?.available) {
      loadResources();
    } else {
      document.getElementById('docker-images-list').innerHTML = '';
      document.getElementById('docker-vn-list').innerHTML = '';
    }
    if (onDockerChangedCallback) onDockerChangedCallback(data);
    return data;
  } catch (err) {
    toast(err.message, 'error');
    return null;
  }
}

async function loadResources() {
  try {
    const res = await apiFetch('/api/docker/resources');
    renderImagesList(res.images || []);
    renderVolumesNetworks(res.volumes || [], res.networks || []);
  } catch {
    // ignored when docker offline
  }
}

function renderDockerBanner(docker) {
  const banner = document.getElementById('docker-status-banner');
  if (docker?.available) {
    banner.classList.remove('hidden');
    banner.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
        <div>
          <span class="badge badge-ok">${escapeHtml(t('docker_active_badge'))} (v${escapeHtml(docker.server_version)})</span>
          <span class="muted" style="margin-left:8px">${escapeHtml(docker.arch)}</span>
        </div>
        <div class="muted">Running: <b>${docker.containers_running}</b> / Total: <b>${docker.containers_total}</b> · Images: <b>${docker.images}</b></div>
      </div>
    `;
  } else {
    banner.classList.remove('hidden');
    banner.innerHTML = `
      <span class="badge badge-warn">${escapeHtml(t('docker_offline_badge'))}</span>
      <span style="margin-left:8px">${escapeHtml(docker?.error || '')} ${escapeHtml(t('docker_offline_hint'))}</span>
    `;
  }
}

function renderContainersList(containers) {
  const el = document.getElementById('docker-containers-list');
  if (!containers.length) {
    el.innerHTML = `<div class="glass-card row-card"><div><strong>${escapeHtml(t('docker_no_containers'))}</strong><p class="muted">${escapeHtml(t('docker_no_containers_desc'))}</p></div></div>`;
    return;
  }

  el.innerHTML = containers
    .map((c) => {
      const running = c.state === 'running';
      const badge = running
        ? `<span class="badge badge-ok">${escapeHtml(c.state)}</span>`
        : `<span class="badge badge-warn">${escapeHtml(c.state)}</span>`;
      const openBtn = c.web_url && running
        ? `<a class="btn btn-sm btn-primary" href="${escapeHtml(c.web_url)}" target="_blank" rel="noopener">${escapeHtml(t('docker_open_webui'))}</a>`
        : '';
      return `
        <div class="glass-card row-card">
          <div class="row-card-main">
            <div class="row-card-title">
              <span>${escapeHtml(c.display_name)}</span>
              ${badge}
              ${c.compose_project ? `<span class="badge">Stack: ${escapeHtml(c.compose_project)}</span>` : ''}
            </div>
            <div class="muted">Image: <code>${escapeHtml(c.image)}</code> · ${escapeHtml(c.status)}</div>
            <div class="muted">Ports: ${c.ports.length ? c.ports.map((p) => `<code>${escapeHtml(p)}</code>`).join(' ') : '-'}</div>
          </div>
          <div class="row-card-actions">
            ${openBtn}
            ${running
              ? `<button class="btn btn-sm btn-glass" data-c-act="stop" data-cid="${escapeHtml(c.id)}">${escapeHtml(t('ctx_stop'))}</button>`
              : `<button class="btn btn-sm btn-glass" data-c-act="start" data-cid="${escapeHtml(c.id)}">${escapeHtml(t('ctx_start'))}</button>`}
            <button class="btn btn-sm btn-glass" data-c-act="restart" data-cid="${escapeHtml(c.id)}">${escapeHtml(t('ctx_restart'))}</button>
            <button class="btn btn-sm btn-glass" data-c-logs="${escapeHtml(c.id)}" data-cname="${escapeHtml(c.display_name)}">${escapeHtml(t('docker_logs_btn'))}</button>
            <button class="btn btn-sm btn-glass" data-c-edit="${escapeHtml(c.name)}">${escapeHtml(t('docker_pin_btn'))}</button>
            <button class="btn btn-sm btn-danger" data-c-act="remove" data-cid="${escapeHtml(c.id)}">${escapeHtml(t('fm_delete'))}</button>
          </div>
        </div>
      `;
    })
    .join('');

  el.querySelectorAll('[data-c-act]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const act = btn.dataset.cAct;
      if (act === 'remove' && !confirm(t('docker_confirm_del_container'))) return;
      try {
        await apiFetch(`/api/docker/containers/${encodeURIComponent(btn.dataset.cid)}/${act}`, { method: 'POST' });
        toast(`${act}`);
        loadDockerView();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });

  el.querySelectorAll('[data-c-logs]').forEach((btn) => {
    btn.addEventListener('click', () => openContainerLogsModal(btn.dataset.cLogs, btn.dataset.cname));
  });

  el.querySelectorAll('[data-c-edit]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const c = containers.find((x) => x.name === btn.dataset.cEdit);
      if (c) openAppMetaModal(c);
    });
  });
}

function renderStacksList(stacks) {
  const el = document.getElementById('docker-stacks-list');
  if (!stacks.length) {
    el.innerHTML = `<div class="glass-card row-card"><div class="muted">${escapeHtml(t('docker_no_stacks'))}</div></div>`;
    return;
  }
  el.innerHTML = stacks
    .map((s) => `
      <div class="glass-card row-card">
        <div class="row-card-main">
          <div class="row-card-title">${escapeHtml(s.name)}</div>
          <div class="muted"><code>${escapeHtml(s.path)}</code></div>
        </div>
        <div class="row-card-actions">
          <button class="btn btn-sm btn-glass" data-s-act="up" data-sname="${escapeHtml(s.name)}">Up / Deploy</button>
          <button class="btn btn-sm btn-glass" data-s-act="restart" data-sname="${escapeHtml(s.name)}">${escapeHtml(t('ctx_restart'))}</button>
          <button class="btn btn-sm btn-glass" data-s-act="down" data-sname="${escapeHtml(s.name)}">Down</button>
          <button class="btn btn-sm btn-glass" data-s-edit="${escapeHtml(s.name)}">Edit YAML</button>
          <button class="btn btn-sm btn-danger" data-s-act="delete" data-sname="${escapeHtml(s.name)}">${escapeHtml(t('fm_delete'))}</button>
        </div>
      </div>
    `)
    .join('');

  el.querySelectorAll('[data-s-act]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const act = btn.dataset.sAct;
      if (act === 'delete' && !confirm(`Delete stack "${btn.dataset.sname}"?`)) return;
      try {
        await apiFetch(`/api/docker/stacks/${encodeURIComponent(btn.dataset.sname)}/${act}`, { method: 'POST' });
        toast(`${btn.dataset.sname}: ${act}`);
        loadDockerView();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });

  el.querySelectorAll('[data-s-edit]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const st = stacks.find((x) => x.name === btn.dataset.sEdit);
      if (st) openDeployModal('compose', st);
    });
  });
}

function renderImagesList(images) {
  const el = document.getElementById('docker-images-list');
  if (!images.length) {
    el.innerHTML = `<div class="glass-card row-card"><div class="muted">${escapeHtml(t('docker_no_images'))}</div></div>`;
    return;
  }
  el.innerHTML = images
    .map((img) => `
      <div class="glass-card row-card">
        <div class="row-card-main">
          <div class="row-card-title">${escapeHtml(img.tags.join(', '))}</div>
          <div class="muted">ID: <code>${escapeHtml(img.id)}</code> · ${formatBytes(img.size)}</div>
        </div>
        <div class="row-card-actions">
          <button class="btn btn-sm btn-danger" data-del-img="${escapeHtml(img.id)}">${escapeHtml(t('fm_delete'))}</button>
        </div>
      </div>
    `)
    .join('');

  el.querySelectorAll('[data-del-img]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      if (!confirm(t('docker_confirm_del_image'))) return;
      try {
        await apiFetch(`/api/docker/images/${encodeURIComponent(btn.dataset.delImg)}`, { method: 'DELETE' });
        toast(t('toast_deleted'));
        loadDockerView();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

function renderVolumesNetworks(volumes, networks) {
  const el = document.getElementById('docker-vn-list');
  el.innerHTML = `
    <div class="glass-card settings-card">
      <h3>${escapeHtml(t('docker_volumes_title'))} (${volumes.length})</h3>
      ${volumes.map((v) => `<div class="muted">• <code>${escapeHtml(v.Name)}</code> (${escapeHtml(v.Driver || '')})</div>`).join('') || `<div class="muted">${escapeHtml(t('docker_empty'))}</div>`}
    </div>
    <div class="glass-card settings-card">
      <h3>${escapeHtml(t('docker_networks_title'))} (${networks.length})</h3>
      ${networks.map((n) => `<div class="muted">• <code>${escapeHtml(n.Name)}</code> (${escapeHtml(n.Driver || '')})</div>`).join('') || `<div class="muted">${escapeHtml(t('docker_empty'))}</div>`}
    </div>
  `;
}

export async function openContainerLogsModal(cid, name) {
  openModal(`${t('ctx_logs_stats')}: ${name}`, `
    <div id="c-stats-line" class="muted">...</div>
    <pre id="c-logs-pre" class="log-box">...</pre>
    <div style="display:flex;justify-content:flex-end">
      <button id="btn-refresh-logs" class="btn btn-sm btn-glass">${escapeHtml(t('docker_refresh'))}</button>
    </div>
  `, (body) => {
    const fetchAll = async () => {
      try {
        const [logsRes, statsRes] = await Promise.allSettled([
          apiFetch(`/api/docker/containers/${encodeURIComponent(cid)}/logs?tail=250`),
          apiFetch(`/api/docker/containers/${encodeURIComponent(cid)}/stats`),
        ]);
        if (logsRes.status === 'fulfilled') {
          const pre = body.querySelector('#c-logs-pre');
          pre.textContent = logsRes.value.logs || '(Empty)';
          pre.scrollTop = pre.scrollHeight;
        }
        if (statsRes.status === 'fulfilled') {
          const s = statsRes.value.stats;
          body.querySelector('#c-stats-line').textContent =
            `CPU: ${s.cpu_percent}% · RAM: ${formatBytes(s.memory_used)} (${s.memory_percent}%)`;
        } else {
          body.querySelector('#c-stats-line').textContent = '-';
        }
      } catch (err) {
        toast(err.message, 'error');
      }
    };
    fetchAll();
    body.querySelector('#btn-refresh-logs').addEventListener('click', fetchAll);
  });
}

export function openAppMetaModal(container) {
  openModal(`${t('docker_app_meta_title')}: ${container.name}`, `
    <form id="app-meta-form" class="stack-form">
      <div class="form-group">
        <label>${escapeHtml(t('docker_display_name'))}</label>
        <input id="am-name" type="text" value="${escapeHtml(container.display_name || container.name)}" required />
      </div>
      <div class="form-group">
        <label>${escapeHtml(t('docker_icon_label'))}</label>
        <input id="am-icon" type="text" value="${escapeHtml(container.icon || 'box')}" />
      </div>
      <div class="form-group">
        <label>${escapeHtml(t('docker_webui_port'))}</label>
        <input id="am-port" type="number" value="${escapeHtml(container.web_port || '')}" placeholder="8096" />
      </div>
      <div class="form-group">
        <label>${escapeHtml(t('docker_url_path'))}</label>
        <input id="am-path" type="text" value="${escapeHtml(container.web_path || '')}" placeholder="/admin" />
      </div>
      <label class="toggle-row">
        <span>${escapeHtml(t('docker_pin_drawer'))}</span>
        <input id="am-pinned" type="checkbox" ${container.pinned !== false ? 'checked' : ''} />
      </label>
      <button type="submit" class="btn btn-primary">${escapeHtml(t('fm_save'))}</button>
    </form>
  `, (body) => {
    body.querySelector('#app-meta-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        await apiFetch('/api/docker/apps/meta', {
          method: 'POST',
          body: {
            container_name: container.name,
            display_name: body.querySelector('#am-name').value.trim(),
            icon: body.querySelector('#am-icon').value.trim() || 'box',
            port: body.querySelector('#am-port').value,
            path: body.querySelector('#am-path').value.trim(),
            pinned: body.querySelector('#am-pinned').checked,
          },
        });
        closeModal();
        toast(t('toast_saved'));
        loadDockerView();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

export function openDeployModal(initialTab = 'compose', existingStack = null) {
  const sampleCompose = existingStack?.yaml || `services:
  myapp:
    image: nginx:alpine
    container_name: myapp
    restart: unless-stopped
    ports:
      - "8088:80"`;

  openModal(t('docker_deploy_modal'), `
    <div class="subtabs">
      <button type="button" class="subtab ${initialTab === 'compose' ? 'active' : ''}" data-deploy-tab="compose">${escapeHtml(t('docker_compose_tab'))}</button>
      <button type="button" class="subtab ${initialTab === 'custom' ? 'active' : ''}" data-deploy-tab="custom">${escapeHtml(t('docker_custom_tab'))}</button>
    </div>

    <form id="deploy-compose-form" class="stack-form ${initialTab === 'compose' ? '' : 'hidden'}">
      <div class="form-group">
        <label>${escapeHtml(t('docker_stack_name'))}</label>
        <input id="dc-name" type="text" value="${escapeHtml(existingStack?.name || '')}" placeholder="jellyfin" required />
      </div>
      <div class="form-group">
        <label>Docker Compose YAML</label>
        <textarea id="dc-yaml" class="editor-textarea" required>${escapeHtml(sampleCompose)}</textarea>
      </div>
      <div class="two-col-grid">
        <div class="form-group">
          <label>${escapeHtml(t('docker_shortcut_container'))}</label>
          <input id="dc-app-container" type="text" placeholder="container_name" />
        </div>
        <div class="form-group">
          <label>${escapeHtml(t('docker_webui_port'))}</label>
          <input id="dc-app-port" type="number" placeholder="8088" />
        </div>
      </div>
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <button type="button" id="btn-dc-save-only" class="btn btn-glass">${escapeHtml(t('docker_save_only'))}</button>
        <button type="submit" class="btn btn-primary">${escapeHtml(t('docker_deploy_run'))}</button>
      </div>
    </form>

    <form id="deploy-custom-form" class="stack-form ${initialTab === 'custom' ? '' : 'hidden'}">
      <div class="two-col-grid">
        <div class="form-group">
          <label>${escapeHtml(t('docker_image_label'))}</label>
          <input id="cc-image" type="text" placeholder="adguard/adguardhome:latest" required />
        </div>
        <div class="form-group">
          <label>${escapeHtml(t('docker_container_name'))}</label>
          <input id="cc-name" type="text" placeholder="adguardhome" />
        </div>
      </div>
      <div class="two-col-grid">
        <div class="form-group">
          <label>${escapeHtml(t('docker_ports_label'))}</label>
          <input id="cc-ports" type="text" placeholder="3000:3000, 8081:80" />
        </div>
        <div class="form-group">
          <label>${escapeHtml(t('docker_volumes_label'))}</label>
          <input id="cc-vols" type="text" placeholder="/mnt/data/app:/config" />
        </div>
      </div>
      <div class="form-group">
        <label>${escapeHtml(t('docker_env_label'))}</label>
        <textarea id="cc-env" rows="3" placeholder="TZ=Asia/Jakarta&#10;PUID=1000"></textarea>
      </div>
      <div class="two-col-grid">
        <div class="form-group">
          <label>${escapeHtml(t('docker_restart_policy'))}</label>
          <select id="cc-restart">
            <option value="unless-stopped" selected>unless-stopped</option>
            <option value="always">always</option>
            <option value="on-failure">on-failure</option>
            <option value="no">no</option>
          </select>
        </div>
        <div class="form-group">
          <label>${escapeHtml(t('docker_icon_label'))}</label>
          <input id="cc-icon" type="text" value="box" />
        </div>
      </div>
      <button type="submit" class="btn btn-primary">${escapeHtml(t('docker_pull_run'))}</button>
    </form>
  `, (body) => {
    const composeForm = body.querySelector('#deploy-compose-form');
    const customForm = body.querySelector('#deploy-custom-form');
    body.querySelectorAll('[data-deploy-tab]').forEach((tabBtn) => {
      tabBtn.addEventListener('click', () => {
        body.querySelectorAll('[data-deploy-tab]').forEach((b) => b.classList.remove('active'));
        tabBtn.classList.add('active');
        const isCompose = tabBtn.dataset.deployTab === 'compose';
        composeForm.classList.toggle('hidden', !isCompose);
        customForm.classList.toggle('hidden', isCompose);
      });
    });

    const submitCompose = async (runUp) => {
      const cName = body.querySelector('#dc-app-container').value.trim();
      const cPort = body.querySelector('#dc-app-port').value.trim();
      try {
        const res = await apiFetch('/api/docker/deploy/compose', {
          method: 'POST',
          body: {
            name: body.querySelector('#dc-name').value.trim(),
            yaml: body.querySelector('#dc-yaml').value,
            run_up: runUp,
            app: cName ? { container_name: cName, display_name: cName, port: cPort || null, icon: 'box', pinned: true } : null,
          },
        });
        closeModal();
        toast(res.warning || t('toast_saved'));
        loadDockerView();
      } catch (err) {
        toast(err.message, 'error');
      }
    };

    composeForm.addEventListener('submit', (e) => {
      e.preventDefault();
      submitCompose(true);
    });
    body.querySelector('#btn-dc-save-only').addEventListener('click', () => submitCompose(false));

    customForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const ports = body.querySelector('#cc-ports').value
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean)
        .map((pair) => {
          const [host, container] = pair.split(':').map((x) => x.trim());
          return { host, container: container || host, proto: 'tcp' };
        });
      const volumes = body.querySelector('#cc-vols').value
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean)
        .map((pair) => {
          const parts = pair.split(':').map((x) => x.trim());
          return { host: parts[0], container: parts[1], readonly: parts[2] === 'ro' };
        });
      const env = body.querySelector('#cc-env').value
        .split('\n')
        .map((l) => l.trim())
        .filter((l) => l.includes('='))
        .map((l) => {
          const idx = l.indexOf('=');
          return { key: l.slice(0, idx).trim(), value: l.slice(idx + 1) };
        });

      try {
        await apiFetch('/api/docker/deploy/custom', {
          method: 'POST',
          body: {
            image: body.querySelector('#cc-image').value.trim(),
            name: body.querySelector('#cc-name').value.trim(),
            ports,
            volumes,
            env,
            restart_policy: body.querySelector('#cc-restart').value,
            icon: body.querySelector('#cc-icon').value.trim() || 'box',
            pinned: true,
          },
        });
        closeModal();
        toast(t('toast_saved'));
        loadDockerView();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  });
}

export function initDockerEvents() {
  document.getElementById('btn-docker-refresh').addEventListener('click', loadDockerView);
  document.getElementById('btn-docker-open-deploy').addEventListener('click', () => openDeployModal('compose'));
  document.getElementById('btn-docker-prune').addEventListener('click', async () => {
    if (!confirm(t('docker_confirm_prune'))) return;
    try {
      await apiFetch('/api/docker/prune', { method: 'POST' });
      toast(t('toast_deleted'));
      loadDockerView();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  document.getElementById('btn-docker-pull').addEventListener('click', async () => {
    const inp = document.getElementById('docker-pull-input');
    const image = inp.value.trim();
    if (!image) return;
    try {
      await apiFetch('/api/docker/images/pull', { method: 'POST', body: { image } });
      inp.value = '';
      toast(t('toast_saved'));
      loadDockerView();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  document.querySelectorAll('[data-docker-tab]').forEach((tab) => {
    tab.addEventListener('click', () => {
      document.querySelectorAll('[data-docker-tab]').forEach((tbtn) => tbtn.classList.remove('active'));
      document.querySelectorAll('.docker-tab-panel').forEach((p) => p.classList.remove('active'));
      tab.classList.add('active');
      document.getElementById(`docker-tab-${tab.dataset.dockerTab}`).classList.add('active');
    });
  });
}

export function getLatestDockerData() {
  return latestDockerData;
}
