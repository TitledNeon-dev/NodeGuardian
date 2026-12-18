(() => {
  const sourceSelect = document.getElementById('chart-source');
  const sourceLabel = document.getElementById('chart-source-label');
  const agentsList = document.getElementById('agents-list');
  const procsBody = document.getElementById('procs-body');
  const tasksFeed = document.getElementById('tasks-feed');
  const alertsFeed = document.getElementById('alerts-feed');

  // Локальная кольцевая история (последние 24 замера каждые 5 с).
  const localHistory = { labels: [], cpu: [], ram: [], disk: [] };
  let latestSummary = null;
  let chart = null;

  function formatUptime(sec) {
    const mins = Math.floor(sec / 60);
    const d = Math.floor(mins / 1440);
    const h = Math.floor((mins % 1440) / 60);
    const m = mins % 60;
    return [d ? `${d}д` : '', h || d ? `${h}ч` : '', `${m}м`].filter(Boolean).join(' ');
  }

  function initChart() {
    const ctx = document.getElementById('metrics-chart').getContext('2d');
    chart = new Chart(ctx, {
      type: 'line',
      data: {
        labels: [],
        datasets: [
          {
            label: 'CPU %',
            data: [],
            borderColor: '#ff3df2',
            backgroundColor: 'rgba(255, 61, 242, 0.12)',
            borderWidth: 2.2,
            tension: 0.35,
            fill: true,
            pointRadius: 2,
          },
          {
            label: 'RAM %',
            data: [],
            borderColor: '#22e4ff',
            backgroundColor: 'rgba(34, 228, 255, 0.10)',
            borderWidth: 2.2,
            tension: 0.35,
            fill: true,
            pointRadius: 2,
          },
          {
            label: 'Диск %',
            data: [],
            borderColor: '#2bff6b',
            backgroundColor: 'rgba(43, 255, 107, 0.06)',
            borderWidth: 2,
            tension: 0.35,
            fill: false,
            pointRadius: 2,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: {
            labels: { color: 'rgba(255,255,255,0.75)', font: { family: 'JetBrains Mono', size: 11 } },
          },
        },
        scales: {
          x: {
            ticks: { color: 'rgba(255,255,255,0.45)', font: { family: 'JetBrains Mono', size: 10 }, maxTicksLimit: 8 },
            grid: { color: 'rgba(255,255,255,0.05)' },
          },
          y: {
            min: 0,
            max: 100,
            ticks: { color: 'rgba(255,255,255,0.45)', font: { family: 'JetBrains Mono', size: 10 }, callback: (v) => `${v}%` },
            grid: { color: 'rgba(255,255,255,0.06)' },
          },
        },
      },
    });
  }

  function updateChart() {
    if (!chart) return;
    const val = sourceSelect.value;

    if (val === 'local' || !latestSummary) {
      sourceLabel.textContent = 'Локальный сервер';
      const dbSeries = latestSummary?.local?.series || [];
      if (dbSeries.length >= 2) {
        chart.data.labels = dbSeries.map((p) => p.ts);
        chart.data.datasets[0].data = dbSeries.map((p) => p.cpu);
        chart.data.datasets[1].data = dbSeries.map((p) => p.ram);
        chart.data.datasets[2].data = dbSeries.map((p) => p.disk);
      } else {
        chart.data.labels = localHistory.labels;
        chart.data.datasets[0].data = localHistory.cpu;
        chart.data.datasets[1].data = localHistory.ram;
        chart.data.datasets[2].data = localHistory.disk;
      }
    } else {
      const agent = latestSummary.agents.find((a) => String(a.id) === val);
      if (agent) {
        sourceLabel.textContent = agent.name;
        chart.data.labels = agent.series.map((p) => p.ts);
        chart.data.datasets[0].data = agent.series.map((p) => p.cpu);
        chart.data.datasets[1].data = agent.series.map((p) => p.ram);
        chart.data.datasets[2].data = agent.series.map((p) => p.disk);
      }
    }
    chart.update('none');
  }

  function renderSummary(data) {
    latestSummary = data;
    const loc = data.local;

    document.getElementById('kpi-cpu').textContent = `${loc.cpu}%`;
    document.getElementById('kpi-cpu-bar').style.width = `${loc.cpu}%`;
    document.getElementById('kpi-uptime').textContent = `Uptime: ${formatUptime(loc.uptime_seconds)}`;

    document.getElementById('kpi-ram').textContent = `${loc.ram}%`;
    document.getElementById('kpi-ram-bar').style.width = `${loc.ram}%`;
    document.getElementById('kpi-ram-sub').textContent = `${loc.ram_used_gb} / ${loc.ram_total_gb} ГБ`;

    document.getElementById('kpi-disk').textContent = `${loc.disk}%`;
    document.getElementById('kpi-disk-bar').style.width = `${loc.disk}%`;
    document.getElementById('kpi-disk-sub').textContent = `Свободно ${loc.disk_free_gb} из ${loc.disk_total_gb} ГБ`;

    const onlineCount = data.agents.filter((a) => a.online).length;
    const activeAlerts = data.alerts.filter((a) => a.active).length;
    document.getElementById('kpi-agents').textContent = `${onlineCount} / ${data.agents.length}`;
    document.getElementById('kpi-alerts-sub').textContent = `Активных алертов: ${activeAlerts}`;
    document.getElementById('kpi-tasks-sub').textContent = `Активных задач: ${data.tasks.length}`;

    // Добавляем точку в локальную серию.
    localHistory.labels.push(loc.ts);
    localHistory.cpu.push(loc.cpu);
    localHistory.ram.push(loc.ram);
    localHistory.disk.push(loc.disk);
    if (localHistory.labels.length > 24) {
      localHistory.labels.shift();
      localHistory.cpu.shift();
      localHistory.ram.shift();
      localHistory.disk.shift();
    }

    // Обновляем селектор источников графика.
    const prevChoice = sourceSelect.value;
    sourceSelect.innerHTML = '<option value="local">Локальный сервер (live)</option>';
    data.agents.forEach((a) => {
      const opt = document.createElement('option');
      opt.value = String(a.id);
      opt.textContent = `${a.name} (${a.online ? 'online' : 'offline'})`;
      sourceSelect.appendChild(opt);
    });
    if ([...sourceSelect.options].some((o) => o.value === prevChoice)) {
      sourceSelect.value = prevChoice;
    }

    // Список агентов.
    if (!data.agents.length) {
      agentsList.innerHTML = '<div class="mono" style="font-size:.82rem; color:var(--dim);">Удалённых агентов нет. Нажмите «+ Агент» выше.</div>';
    } else {
      agentsList.innerHTML = '';
      data.agents.forEach((a) => {
        const row = document.createElement('div');
        row.className = `agent-row ${sourceSelect.value === String(a.id) ? 'selected' : ''}`;
        const pills = a.last
          ? `<span class="agent-pill">CPU ${a.last.cpu}%</span>
             <span class="agent-pill">RAM ${a.last.ram}%</span>
             <span class="agent-pill">Диск ${a.last.disk}%</span>`
          : '<span class="agent-pill">нет метрик</span>';
        row.innerHTML = `
          <div class="agent-row-top">
            <strong>${window.UI.escapeHtml(a.name)}</strong>
            <span class="onair ${a.online ? '' : 'offline'}"><i></i>${a.online ? 'online' : 'offline'}</span>
          </div>
          <div class="agent-pills">${pills}</div>
          <div class="mono" style="font-size:.7rem; color:var(--dim);">связь: ${window.UI.escapeHtml(a.last_seen || 'никогда')}</div>`;
        row.addEventListener('click', () => {
          sourceSelect.value = String(a.id);
          updateChart();
          document.querySelectorAll('.agent-row').forEach((el) => el.classList.remove('selected'));
          row.classList.add('selected');
        });
        agentsList.appendChild(row);
      });
    }

    // Процессы.
    procsBody.innerHTML = loc.top_processes
      .map((p) => `<tr><td>${window.UI.escapeHtml(p.name)}</td><td>${p.pid}</td><td>${p.ram}%</td><td>${p.cpu}%</td></tr>`)
      .join('');

    // Задачи (с кнопкой отмены прямо с дашборда).
    if (!data.tasks.length) {
      tasksFeed.innerHTML = '<div class="mono" style="font-size:.82rem; color:var(--dim);">Активных задач нет.</div>';
    } else {
      tasksFeed.innerHTML = '';
      data.tasks.forEach((t) => {
        const desc = t.kind === 'reminder'
          ? `⏰ ${window.UI.escapeHtml(t.payload?.text || '')}`
          : t.kind === 'watch_site'
            ? `👁 Сайт: <code>${window.UI.escapeHtml(t.payload?.url || '')}</code>`
            : `📊 Ежедневный отчёт (${window.UI.escapeHtml(t.schedule?.time || '08:00')})`;
        const item = document.createElement('div');
        item.className = 'feed-item';
        item.innerHTML = `
          <div class="task-row-head">
            <div>${desc}<div class="feed-item-meta">#${t.id} · ${window.UI.escapeHtml(t.kind)}</div></div>
            <button class="task-del-btn" title="Отменить задачу">✕</button>
          </div>`;
        item.querySelector('.task-del-btn').addEventListener('click', async () => {
          try {
            await window.UI.api(`/api/tasks/${t.id}`, { method: 'DELETE' });
            window.UI.toast(`Задача #${t.id} отменена`);
            loadSummary();
          } catch (e) {
            window.UI.toast(`Ошибка: ${e.message}`);
          }
        });
        tasksFeed.appendChild(item);
      });
    }

    // Разрешённые скрипты.
    const scriptsEl = document.getElementById('scripts-list');
    if (scriptsEl && Array.isArray(data.scripts)) {
      scriptsEl.innerHTML = data.scripts.length
        ? data.scripts.map((s) => `<span class="script-pill">📜 ${window.UI.escapeHtml(s)}</span>`).join('')
        : '<span class="mono" style="font-size:.78rem; color:var(--dim);">нет скриптов</span>';
    }

    // Алерты.
    if (!data.alerts.length) {
      alertsFeed.innerHTML = '<div class="mono" style="font-size:.82rem; color:var(--green);">Всё спокойно — предупреждений за 24 ч не было.</div>';
    } else {
      alertsFeed.innerHTML = data.alerts
        .map((al) => `
          <div class="feed-item ${al.active ? 'alert-active' : 'alert-ok'}">
            <div>${al.active ? '🚨' : '✅'} <strong>${window.UI.escapeHtml(al.rule)}</strong> — ${window.UI.escapeHtml(al.value)}</div>
            <div class="feed-item-meta">${window.UI.escapeHtml(al.ts || '')}${al.resolved_at ? ' · решён ' + window.UI.escapeHtml(al.resolved_at) : ' · активен'}</div>
          </div>`)
        .join('');
    }

    updateChart();
  }

  async function loadSummary() {
    try {
      const data = await window.UI.api('/api/metrics/summary?hours=24');
      renderSummary(data);
    } catch (e) {
      window.UI.toast(`Ошибка загрузки метрик: ${e.message}`);
    }
  }

  // Модалка регистрации агента.
  const modal = document.getElementById('agent-modal');
  const nameInput = document.getElementById('agent-name-input');
  const tokenRes = document.getElementById('agent-token-result');

  document.getElementById('open-agent-modal').addEventListener('click', () => {
    tokenRes.style.display = 'none';
    nameInput.value = '';
    modal.classList.add('open');
    nameInput.focus();
  });
  document.getElementById('close-agent-modal').addEventListener('click', () => {
    modal.classList.remove('open');
  });
  document.getElementById('create-agent-btn').addEventListener('click', async () => {
    const name = nameInput.value.trim();
    if (!name) return;
    try {
      const res = await window.UI.api('/api/agents', {
        method: 'POST',
        body: JSON.stringify({ name }),
      });
      const metricsUrl = `${location.origin}${window.UI.url('/api/metrics')}`;
      tokenRes.style.display = 'block';
      tokenRes.className = 'token-box';
      tokenRes.textContent =
        `Агент «${res.name}» создан!\n\n` +
        `ASSISTANT_URL=${metricsUrl}\n` +
        `AGENT_TOKEN=${res.token}\n\n` +
        `Запуск: python agent/agent.py`;
      window.UI.toast(`Агент «${res.name}» зарегистрирован`);
      loadSummary();
    } catch (e) {
      window.UI.toast(`Ошибка: ${e.message}`);
    }
  });

  sourceSelect.addEventListener('change', updateChart);
  document.getElementById('refresh-dash').addEventListener('click', loadSummary);

  const reportBtn = document.getElementById('run-report-btn');
  if (reportBtn) {
    reportBtn.addEventListener('click', async () => {
      reportBtn.disabled = true;
      reportBtn.textContent = '…';
      try {
        const res = await window.UI.api('/api/report', { method: 'POST' });
        alert(res.report || 'Отчёт сформирован.');
      } catch (e) {
        window.UI.toast(`Ошибка отчёта: ${e.message}`);
      } finally {
        reportBtn.disabled = false;
        reportBtn.textContent = '📊 Сводка';
      }
    });
  }

  initChart();
  window.UI.initModelSelector();
  window.UI.initLogout();
  loadSummary();
  setInterval(loadSummary, 5000);
})();
