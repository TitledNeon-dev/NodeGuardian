/* Общие эффекты в духе TitledNeon bio: свечение курсора, блик карточек, часы, тосты и Markdown */

(() => {
  const glow = document.getElementById('cursor-glow');
  if (glow) {
    window.addEventListener('pointermove', (e) => {
      glow.style.transform = `translate(${e.clientX}px, ${e.clientY}px)`;
    }, { passive: true });
  }

  document.addEventListener('pointermove', (e) => {
    const card = e.target.closest?.('.glass-card');
    if (!card) return;
    const rect = card.getBoundingClientRect();
    card.style.setProperty('--mx', `${e.clientX - rect.left}px`);
    card.style.setProperty('--my', `${e.clientY - rect.top}px`);
  }, { passive: true });

  const pad = (n) => String(n).padStart(2, '0');
  function tickClock() {
    const d = new Date();
    const s = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
    document.querySelectorAll('[data-clock]').forEach((el) => { el.textContent = s; });
  }
  tickClock();
  setInterval(tickClock, 1000);
})();

const BASE_PATH = (document.querySelector('meta[name="base-path"]')?.content || '').replace(/\/+$/, '');
window.BASE_PATH = BASE_PATH;

window.UI = {
  url(path) {
    if (!path.startsWith('/')) return path;
    if (BASE_PATH && (path === BASE_PATH || path.startsWith(BASE_PATH + '/'))) return path;
    return `${BASE_PATH}${path}`;
  },

  toast(text) {
    let stack = document.getElementById('toast-stack');
    if (!stack) {
      stack = document.createElement('div');
      stack.id = 'toast-stack';
      stack.className = 'toast-stack';
      document.body.appendChild(stack);
    }
    const el = document.createElement('div');
    el.className = 'toast';
    el.textContent = text;
    stack.appendChild(el);
    setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .3s'; }, 2800);
    setTimeout(() => el.remove(), 3200);
  },

  escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  },

  renderMarkdown(raw) {
    const blocks = [];
    let text = String(raw || '');
    text = text.replace(/```(?:\w+)?\n?([\s\S]*?)```/g, (_, code) => {
      const escaped = window.UI.escapeHtml(code.trim());
      blocks.push(
        `<pre><button type="button" class="copy-code-btn" data-copy>копировать</button><code>${escaped}</code></pre>`
      );
      return `\x00BLK${blocks.length - 1}\x00`;
    });
    text = text.replace(/`([^`\n]+)`/g, (_, code) => {
      blocks.push(`<code>${window.UI.escapeHtml(code)}</code>`);
      return `\x00BLK${blocks.length - 1}\x00`;
    });
    text = window.UI.escapeHtml(text);
    text = text.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
    text = text.replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, '<em>$1</em>');
    text = text.replace(/\n/g, '<br>');
    blocks.forEach((html, i) => {
      text = text.replace(`\x00BLK${i}\x00`, html);
    });
    return text;
  },

  async api(url, options = {}) {
    const fullUrl = window.UI.url(url);
    const res = await fetch(fullUrl, {
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
      ...options,
    });
    const loginPath = window.UI.url('/login');
    if (res.status === 401 && !location.pathname.startsWith(loginPath)) {
      location.href = loginPath;
      throw new Error('Unauthorized');
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `Ошибка HTTP ${res.status}`);
    }
    return data;
  },

  async initModelSelector() {
    const sel = document.getElementById('model-select');
    const refreshBtn = document.getElementById('model-refresh');
    if (!sel) return;

    const load = async (notify = false) => {
      try {
        const path = notify ? '/api/models?refresh=1' : '/api/models';
        const info = await window.UI.api(path);
        sel.innerHTML = '';
        const list = Array.isArray(info.models) ? [...info.models] : [];
        if (info.active && !list.includes(info.active)) {
          list.unshift(info.active);
        }
        list.forEach((m) => {
          const opt = document.createElement('option');
          opt.value = m;
          opt.textContent = m;
          if (m === info.active) opt.selected = true;
          sel.appendChild(opt);
        });
        if (notify) {
          window.UI.toast(info.error ? `API моделей: ${info.error}` : `Загружено моделей: ${list.length}`);
        }
      } catch (e) {
        if (notify) window.UI.toast(`Не удалось загрузить модели: ${e.message}`);
      }
    };

    sel.addEventListener('change', async () => {
      try {
        const res = await window.UI.api('/api/model', {
          method: 'POST',
          body: JSON.stringify({ model: sel.value }),
        });
        window.UI.toast(`Модель переключена: ${res.active}`);
      } catch (e) {
        window.UI.toast(`Ошибка смены модели: ${e.message}`);
      }
    });

    if (refreshBtn) {
      refreshBtn.addEventListener('click', () => load(true));
    }
    load(false);
  },

  initLogout() {
    const btn = document.getElementById('logout-btn');
    if (!btn) return;
    btn.addEventListener('click', async () => {
      await fetch(window.UI.url('/api/auth/logout'), { method: 'POST', credentials: 'same-origin' });
      location.href = window.UI.url('/login');
    });
  },
};
