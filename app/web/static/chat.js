(() => {
  const messagesEl = document.getElementById('chat-messages');
  const emptyEl = document.getElementById('chat-empty');
  const pendingEl = document.getElementById('pending-bar');
  const form = document.getElementById('chat-form');
  const input = document.getElementById('chat-input');
  const sendBtn = document.getElementById('send-btn');
  const newBtn = document.getElementById('new-dialog-btn');
  const sidebar = document.getElementById('sidebar');
  const backdrop = document.getElementById('sidebar-backdrop');
  const mobileBtn = document.getElementById('mobile-menu-btn');

  let busy = false;
  let lastSeenId = 0;
  const renderedIds = new Set();

  function closeSidebar() {
    sidebar?.classList.remove('open');
    backdrop?.classList.remove('open');
  }
  mobileBtn?.addEventListener('click', () => {
    sidebar?.classList.toggle('open');
    backdrop?.classList.toggle('open');
  });
  backdrop?.addEventListener('click', closeSidebar);

  function scrollBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function appendMessage(role, text, time = '', channel = 'web', opts = {}) {
    if (opts.id && renderedIds.has(opts.id)) return null;
    if (opts.id) renderedIds.add(opts.id);
    if (emptyEl) emptyEl.style.display = 'none';

    const wrap = document.createElement('div');
    wrap.className = `msg ${role}`;

    const meta = document.createElement('div');
    meta.className = 'msg-meta';
    const label = role === 'user' ? 'Вы' : 'NodeGuardian';
    meta.innerHTML =
      `<span class="chan-badge ${window.UI.escapeHtml(channel)}">${window.UI.escapeHtml(channel)}</span>` +
      `<span>${label}</span>` +
      (time ? `<span>· ${window.UI.escapeHtml(time)}</span>` : '');

    const bubble = document.createElement('div');
    bubble.className = 'msg-bubble';
    bubble.innerHTML = window.UI.renderMarkdown(text);

    // Кнопки копирования для блоков кода.
    bubble.querySelectorAll('[data-copy]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const codeText = btn.parentElement?.querySelector('code')?.textContent || '';
        try {
          await navigator.clipboard.writeText(codeText);
          btn.textContent = 'скопировано ✓';
          setTimeout(() => { btn.textContent = 'копировать'; }, 1600);
        } catch {
          window.UI.toast('Не удалось скопировать');
        }
      });
    });

    wrap.appendChild(meta);
    wrap.appendChild(bubble);

    const tools = Array.isArray(opts.tools_used) ? opts.tools_used : [];
    const elapsedMs = Number(opts.elapsed_ms || 0);
    if (role === 'assistant' && (tools.length || elapsedMs > 0)) {
      const row = document.createElement('div');
      row.className = 'tool-pills';
      tools.forEach((t) => {
        const pill = document.createElement('span');
        pill.className = 'tool-pill';
        pill.textContent = `🛠 ${t}`;
        row.appendChild(pill);
      });
      if (elapsedMs > 0) {
        const lat = document.createElement('span');
        lat.className = 'latency-pill';
        lat.textContent = `${(elapsedMs / 1000).toFixed(1)} с`;
        row.appendChild(lat);
      }
      wrap.appendChild(row);
    }

    messagesEl.appendChild(wrap);
    scrollBottom();
    return wrap;
  }

  function showTyping() {
    const el = document.createElement('div');
    el.className = 'msg assistant';
    el.id = 'typing-indicator';
    el.innerHTML = `
      <div class="typing-row">
        <span class="eq-bars"><i></i><i></i><i></i><i></i></span>
        <span>NodeGuardian думает и проверяет данные…</span>
      </div>`;
    messagesEl.appendChild(el);
    scrollBottom();
  }

  function hideTyping() {
    document.getElementById('typing-indicator')?.remove();
  }

  function renderPendingActions(actions) {
    pendingEl.innerHTML = '';
    if (!Array.isArray(actions) || !actions.length) return;

    actions.forEach((act) => {
      const card = document.createElement('div');
      card.className = 'action-card';
      const args = JSON.stringify(act.arguments || {});
      card.innerHTML = `
        <div class="action-card-info">
          ⚠️ <strong>Требуется подтверждение:</strong>
          <code>${window.UI.escapeHtml(act.tool_name)}(${window.UI.escapeHtml(args)})</code>
        </div>
        <div class="action-card-btns">
          <button class="btn btn-success" data-ok>✅ Выполнить</button>
          <button class="btn btn-danger" data-no>❌ Отмена</button>
        </div>`;

      card.querySelector('[data-ok]').addEventListener('click', async () => {
        const res = await window.UI.api(`/api/actions/${encodeURIComponent(act.action_id)}/confirm`, {
          method: 'POST',
        });
        appendMessage('assistant', `✅ ${res.result}`, '', 'web');
        renderPendingActions(res.pending_actions);
      });
      card.querySelector('[data-no]').addEventListener('click', async () => {
        const res = await window.UI.api(`/api/actions/${encodeURIComponent(act.action_id)}/cancel`, {
          method: 'POST',
        });
        appendMessage('assistant', `❌ ${res.result}`, '', 'web');
        renderPendingActions(res.pending_actions);
      });

      pendingEl.appendChild(card);
    });
  }

  async function loadHistory() {
    try {
      const data = await window.UI.api('/api/chat/history');
      if (data.messages && data.messages.length) {
        if (emptyEl) emptyEl.style.display = 'none';
        data.messages.forEach((m) =>
          appendMessage(m.role, m.text, m.time, m.channel, { id: m.id, tools_used: m.tools_used })
        );
      }
      if (data.last_id) lastSeenId = Math.max(lastSeenId, data.last_id);
      renderPendingActions(data.pending_actions);
    } catch (e) {
      window.UI.toast(`Ошибка загрузки истории: ${e.message}`);
    }
  }

  // Живая синхронизация новых сообщений из Telegram без F5 (каждые 3.5 секунды).
  async function syncNewMessages() {
    if (busy || document.hidden) return;
    try {
      const data = await window.UI.api(`/api/chat/history?after_id=${lastSeenId}`);
      if (data.messages && data.messages.length) {
        let fromTelegram = false;
        data.messages.forEach((m) => {
          const added = appendMessage(m.role, m.text, m.time, m.channel, {
            id: m.id,
            tools_used: m.tools_used,
          });
          if (added && m.channel === 'telegram') fromTelegram = true;
        });
        if (fromTelegram) window.UI.toast('Синхронизировано с Telegram');
      }
      if (data.last_id) lastSeenId = Math.max(lastSeenId, data.last_id);
      if (data.pending_actions) renderPendingActions(data.pending_actions);
    } catch {
      /* тихий повтор */
    }
  }

  async function sendText(text) {
    const cleaned = text.trim();
    if (!cleaned || busy) return;

    closeSidebar();
    busy = true;
    sendBtn.disabled = true;
    input.value = '';
    input.style.height = 'auto';

    const now = new Date();
    const hm = `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`;
    appendMessage('user', cleaned, hm, 'web');
    showTyping();

    try {
      const data = await window.UI.api('/api/chat', {
        method: 'POST',
        body: JSON.stringify({ text: cleaned }),
      });
      hideTyping();
      appendMessage('assistant', data.reply, data.time || hm, 'web', {
        tools_used: data.tools_used,
        elapsed_ms: data.elapsed_ms,
      });
      if (data.last_id) lastSeenId = Math.max(lastSeenId, data.last_id);
      renderPendingActions(data.pending_actions);
    } catch (e) {
      hideTyping();
      appendMessage('assistant', `Ошибка: ${e.message}`, hm, 'web');
    } finally {
      busy = false;
      sendBtn.disabled = false;
      input.focus();
    }
  }

  async function refreshLocalMeters() {
    try {
      const m = await window.UI.api('/api/metrics/local');
      document.getElementById('m-cpu').textContent = `${m.cpu}%`;
      document.getElementById('b-cpu').style.width = `${m.cpu}%`;
      document.getElementById('m-ram').textContent = `${m.ram}%`;
      document.getElementById('b-ram').style.width = `${m.ram}%`;
      document.getElementById('m-disk').textContent = `${m.disk}%`;
      document.getElementById('b-disk').style.width = `${m.disk}%`;
    } catch {
      /* тихий повтор на следующем тике */
    }
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    sendText(input.value);
  });

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendText(input.value);
    }
  });

  input.addEventListener('input', () => {
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 150)}px`;
  });

  document.querySelectorAll('.chip[data-prompt]').forEach((chip) => {
    chip.addEventListener('click', () => sendText(chip.dataset.prompt));
  });

  newBtn.addEventListener('click', async () => {
    try {
      await window.UI.api('/api/chat/new', { method: 'POST' });
      messagesEl.querySelectorAll('.msg').forEach((el) => el.remove());
      renderedIds.clear();
      lastSeenId = 0;
      if (emptyEl) emptyEl.style.display = 'block';
      pendingEl.innerHTML = '';
      closeSidebar();
      window.UI.toast('Начат новый диалог');
    } catch (e) {
      window.UI.toast(`Ошибка: ${e.message}`);
    }
  });

  window.UI.initModelSelector();
  window.UI.initLogout();
  loadHistory();
  refreshLocalMeters();
  setInterval(refreshLocalMeters, 5000);
  setInterval(syncNewMessages, 3500);
})();
