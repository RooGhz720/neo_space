import { apiFetch, closeModal, escapeHtml, openModal } from './api.js';
import { t } from './i18n.js';

const TERM_ROWS = 25;
const TERM_COLS = 96;

class SimpleVtScreen {
  constructor(rows = TERM_ROWS, cols = TERM_COLS) {
    this.rows = rows;
    this.cols = cols;
    this.pendingScrollHtml = [];
    this.scrollCount = 0;
    this.grid = this._blankGrid();
    this.curRow = 0;
    this.curCol = 0;
    this.fg = '';
    this.bold = false;
    this.state = 'text';
    this.csiBuf = '';
    this.resetPending = false;
  }

  _blankGrid() {
    return Array.from({ length: this.rows }, () => []);
  }

  clear() {
    this.pendingScrollHtml = [];
    this.scrollCount = 0;
    this.resetPending = true;
    this.grid = this._blankGrid();
    this.curRow = 0;
    this.curCol = 0;
  }

  _lineFeed() {
    if (this.curRow < this.rows - 1) {
      this.curRow += 1;
    } else {
      const top = this.grid.shift() || [];
      this.pendingScrollHtml.push(this._renderCells(top, -1));
      this.scrollCount += 1;
      this.grid.push([]);
    }
  }

  _putChar(ch) {
    if (this.curCol >= this.cols) {
      this.curCol = 0;
      this._lineFeed();
    }
    const line = this.grid[this.curRow];
    while (line.length < this.curCol) line.push({ ch: ' ', cls: '' });
    const cls = [this.bold ? 'ansi-bold' : '', this.fg ? `ansi-fg-${this.fg}` : ''].filter(Boolean).join(' ');
    line[this.curCol] = { ch, cls };
    this.curCol += 1;
  }

  _applySgr(params) {
    const nums = params === '' ? [0] : params.split(';').map((x) => parseInt(x || '0', 10));
    for (const n of nums) {
      if (n === 0) {
        this.fg = '';
        this.bold = false;
      } else if (n === 1) {
        this.bold = true;
      } else if (n === 22) {
        this.bold = false;
      } else if (n === 39) {
        this.fg = '';
      } else if ((n >= 30 && n <= 37) || (n >= 90 && n <= 97)) {
        this.fg = String(n);
      }
    }
  }

  _applyCsi(seq, cmd) {
    const clean = seq.replace(/^[?>=]/, '');
    const parts = clean ? clean.split(';').map((n) => parseInt(n || '0', 10)) : [];
    const p1 = parts[0] || 0;
    const p2 = parts[1] || 0;

    if (cmd === 'm') {
      this._applySgr(clean);
    } else if (cmd === 'H' || cmd === 'f') {
      this.curRow = Math.max(0, Math.min(this.rows - 1, (p1 || 1) - 1));
      this.curCol = Math.max(0, Math.min(this.cols - 1, (p2 || 1) - 1));
    } else if (cmd === 'A') {
      this.curRow = Math.max(0, this.curRow - (p1 || 1));
    } else if (cmd === 'B') {
      this.curRow = Math.min(this.rows - 1, this.curRow + (p1 || 1));
    } else if (cmd === 'C') {
      this.curCol = Math.min(this.cols - 1, this.curCol + (p1 || 1));
    } else if (cmd === 'D') {
      this.curCol = Math.max(0, this.curCol - (p1 || 1));
    } else if (cmd === 'G') {
      this.curCol = Math.max(0, Math.min(this.cols - 1, (p1 || 1) - 1));
    } else if (cmd === 'K') {
      const line = this.grid[this.curRow];
      if (p1 === 0) line.length = Math.min(line.length, this.curCol);
      else if (p1 === 1) {
        for (let i = 0; i < Math.min(line.length, this.curCol + 1); i += 1) line[i] = { ch: ' ', cls: '' };
      } else if (p1 === 2) {
        this.grid[this.curRow] = [];
      }
    } else if (cmd === 'J') {
      if (p1 === 2 || p1 === 3) {
        this.grid = this._blankGrid();
        this.curRow = 0;
        this.curCol = 0;
      } else if (p1 === 0) {
        this.grid[this.curRow].length = Math.min(this.grid[this.curRow].length, this.curCol);
        for (let r = this.curRow + 1; r < this.rows; r += 1) this.grid[r] = [];
      }
    }
  }

  feed(text) {
    for (let i = 0; i < text.length; i += 1) {
      const ch = text[i];
      if (this.state === 'text') {
        if (ch === '\x1b') {
          this.state = 'esc';
        } else if (ch === '\r') {
          this.curCol = 0;
        } else if (ch === '\n') {
          this._lineFeed();
        } else if (ch === '\b') {
          if (this.curCol > 0) this.curCol -= 1;
        } else if (ch === '\t') {
          const nextTab = Math.min(this.cols - 1, Math.floor(this.curCol / 8 + 1) * 8);
          while (this.curCol < nextTab) this._putChar(' ');
        } else if (ch >= ' ') {
          this._putChar(ch);
        }
      } else if (this.state === 'esc') {
        if (ch === '[') {
          this.state = 'csi';
          this.csiBuf = '';
        } else if (ch === ']') {
          this.state = 'osc';
        } else {
          this.state = 'text';
        }
      } else if (this.state === 'csi') {
        if (ch >= '@' && ch <= '~') {
          this._applyCsi(this.csiBuf, ch);
          this.state = 'text';
        } else {
          this.csiBuf += ch;
          if (this.csiBuf.length > 64) this.state = 'text';
        }
      } else if (this.state === 'osc') {
        if (ch === '\x07') this.state = 'text';
        else if (ch === '\x1b') this.state = 'osc_esc';
      } else if (this.state === 'osc_esc') {
        this.state = ch === '\\' ? 'text' : 'osc';
      }
    }
  }

  _renderCells(line, cursorCol = -1) {
    let out = '';
    const limit = Math.max(line.length, cursorCol >= 0 ? cursorCol + 1 : 0);
    let runCls = null;
    let runBuf = '';

    const flushRun = () => {
      if (!runBuf) return;
      const safe = escapeHtml(runBuf);
      out += runCls ? `<span class="${runCls}">${safe}</span>` : safe;
      runBuf = '';
      runCls = null;
    };

    for (let c = 0; c < limit; c += 1) {
      const cell = line[c] || { ch: ' ', cls: '' };
      if (c === cursorCol) {
        flushRun();
        out += `<span class="term-cursor">${escapeHtml(cell.ch)}</span>`;
      } else if (cell.cls === runCls) {
        runBuf += cell.ch;
      } else {
        flushRun();
        runCls = cell.cls;
        runBuf = cell.ch;
      }
    }
    flushRun();
    return out;
  }

  consumeScrollHtml() {
    if (!this.pendingScrollHtml.length) return '';
    const html = this.pendingScrollHtml.map((l) => `${l}\n`).join('');
    this.pendingScrollHtml = [];
    return html;
  }

  renderScreenHtml() {
    let lastNonEmpty = this.curRow;
    for (let r = this.rows - 1; r > lastNonEmpty; r -= 1) {
      if (this.grid[r].length > 0) {
        lastNonEmpty = r;
        break;
      }
    }
    const rowsHtml = [];
    for (let r = 0; r <= lastNonEmpty; r += 1) {
      rowsHtml.push(this._renderCells(this.grid[r], r === this.curRow ? this.curCol : -1));
    }
    return rowsHtml.join('\n');
  }
}

function b64ToUtf8(b64) {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
  return new TextDecoder('utf-8', { fatal: false }).decode(bytes);
}

function keyEventToSeq(e) {
  if (e.ctrlKey && !e.altKey) {
    const k = e.key.toLowerCase();
    if (k.length === 1 && k >= 'a' && k <= 'z') {
      if (k === 'v' || (k === 'c' && window.getSelection()?.toString())) return null;
      return String.fromCharCode(k.charCodeAt(0) - 96);
    }
  }
  if (e.key === 'Enter') return '\r';
  if (e.key === 'Backspace') return '\x7f';
  if (e.key === 'Tab') return '\t';
  if (e.key === 'Escape') return '\x1b';
  if (e.key === 'ArrowUp') return '\x1b[A';
  if (e.key === 'ArrowDown') return '\x1b[B';
  if (e.key === 'ArrowRight') return '\x1b[C';
  if (e.key === 'ArrowLeft') return '\x1b[D';
  if (e.key === 'Home') return '\x1b[H';
  if (e.key === 'End') return '\x1b[F';
  if (e.key === 'Delete') return '\x1b[3~';
  if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) return e.key;
  return null;
}

function openTerminalWindow(sessionId, hostUser) {
  const dialog = document.querySelector('#modal-backdrop .modal-dialog');

  let active = true;
  let cursor = 0;
  let inputQueue = '';
  let isSending = false;
  let rafId = null;
  const vt = new SimpleVtScreen(TERM_ROWS, TERM_COLS);

  const flushInput = async () => {
    if (isSending || !active || !inputQueue) return;
    isSending = true;
    while (active && inputQueue.length > 0) {
      const batch = inputQueue;
      inputQueue = '';
      try {
        await apiFetch('/api/terminal/input', {
          method: 'POST',
          body: { session_id: sessionId, data: batch },
        });
      } catch {
        break;
      }
    }
    isSending = false;
  };

  const sendInput = (text) => {
    if (!active || !text) return;
    inputQueue += text;
    flushInput();
  };

  openModal(
    t('term_title'),
    `
      <div class="term-toolbar">
        <span class="muted">${escapeHtml(hostUser)}</span>
        <div style="display:flex;gap:8px">
          <button type="button" id="btn-term-clear" class="btn btn-sm btn-glass">${escapeHtml(t('term_clear'))}</button>
          <button type="button" id="btn-term-disconnect" class="btn btn-sm btn-danger">${escapeHtml(t('term_close'))}</button>
        </div>
      </div>
      <div id="term-viewport" class="term-viewport" tabindex="0"><div id="term-scrollback"></div><div id="term-screen"></div></div>
    `,
    (body) => {
      if (dialog) dialog.classList.add('term-dialog');
      const vp = body.querySelector('#term-viewport');
      const sbEl = body.querySelector('#term-scrollback');
      const scrEl = body.querySelector('#term-screen');

      const paint = () => {
        rafId = null;
        if (vt.resetPending) {
          sbEl.textContent = '';
          vt.resetPending = false;
        }
        const scrollChunk = vt.consumeScrollHtml();
        if (scrollChunk) {
          sbEl.insertAdjacentHTML('beforeend', scrollChunk);
          while (sbEl.childNodes.length > 600) {
            sbEl.firstChild?.remove();
          }
        }
        scrEl.innerHTML = vt.renderScreenHtml();
        vp.scrollTop = vp.scrollHeight;
      };

      const schedulePaint = () => {
        if (!rafId) rafId = requestAnimationFrame(paint);
      };

      paint();
      vp.focus();

      vp.addEventListener('click', () => vp.focus());
      vp.addEventListener('keydown', (e) => {
        const seq = keyEventToSeq(e);
        if (seq !== null) {
          e.preventDefault();
          sendInput(seq);
        }
      });

      vp.addEventListener('paste', (e) => {
        const txt = e.clipboardData?.getData('text');
        if (txt) {
          e.preventDefault();
          sendInput(txt);
        }
      });

      body.querySelector('#btn-term-clear')?.addEventListener('click', () => {
        vt.clear();
        paint();
        sendInput('\x0c');
        vp.focus();
      });

      body.querySelector('#btn-term-disconnect')?.addEventListener('click', () => closeModal());

      const pollLoop = async () => {
        while (active) {
          try {
            const res = await apiFetch(
              `/api/terminal/output?session_id=${encodeURIComponent(sessionId)}&cursor=${cursor}`
            );
            if (!active) break;
            cursor = res.cursor ?? cursor;
            if (res.chunks && res.chunks.length) {
              for (const c of res.chunks) vt.feed(b64ToUtf8(c));
              schedulePaint();
            }
            if (!res.alive) {
              vt.feed(`\r\n[${t('term_closed_notice')}]\r\n`);
              schedulePaint();
              active = false;
              break;
            }
          } catch {
            if (!active) break;
            await new Promise((r) => setTimeout(r, 400));
          }
        }
      };

      pollLoop();
    },
    () => {
      active = false;
      if (rafId) cancelAnimationFrame(rafId);
      dialog?.classList.remove('term-dialog');
      apiFetch('/api/terminal/close', { method: 'POST', body: { session_id: sessionId } }).catch(() => {});
    }
  );
}

export function openTerminalModal() {
  openModal(
    t('term_login_title'),
    `
      <p class="muted">${escapeHtml(t('term_login_sub'))}</p>
      <form id="term-login-form" class="stack-form">
        <div class="form-group">
          <label for="term-host-user">${escapeHtml(t('term_login_user'))}</label>
          <input id="term-host-user" type="text" placeholder="root" autocomplete="username" required />
        </div>
        <div class="form-group">
          <label for="term-host-pass">${escapeHtml(t('term_login_pass'))}</label>
          <input id="term-host-pass" type="password" autocomplete="current-password" required />
        </div>
        <div id="term-login-err" class="form-error hidden"></div>
        <button id="term-login-submit" type="submit" class="btn btn-primary">${escapeHtml(t('term_login_btn'))}</button>
      </form>
    `,
    (body) => {
      const userInp = body.querySelector('#term-host-user');
      const passInp = body.querySelector('#term-host-pass');
      const errBox = body.querySelector('#term-login-err');
      const submitBtn = body.querySelector('#term-login-submit');
      userInp.focus();

      body.querySelector('#term-login-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        errBox.classList.add('hidden');
        submitBtn.disabled = true;
        try {
          const res = await apiFetch('/api/terminal/login', {
            method: 'POST',
            body: {
              username: userInp.value.trim(),
              password: passInp.value,
              cols: TERM_COLS,
              rows: TERM_ROWS,
            },
          });
          openTerminalWindow(res.session_id, res.username);
        } catch (err) {
          errBox.textContent = err.message;
          errBox.classList.remove('hidden');
          submitBtn.disabled = false;
          passInp.value = '';
          passInp.focus();
        }
      });
    }
  );
}
