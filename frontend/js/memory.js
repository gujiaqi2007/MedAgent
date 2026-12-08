/* 长期记忆面板：让使用者/监护人/医生看到 Agent 记住了什么、为什么被召回，并可删除。 */
(function () {
  const panel = document.getElementById('memory-panel');
  if (!panel) return;

  const KIND_CLASS = {
    fact: 'blue', summary: 'green', episode: 'yellow', observation: 'gray', profile: 'blue',
  };
  let lastQuery = '';
  let lastContext = '';

  function chip(text, cls) {
    return `<span class="mem-chip ${cls || ''}">${esc(text)}</span>`;
  }

  function renderItem(m) {
    const kindCls = KIND_CLASS[m.kind] || 'gray';
    const when = m.occurred_at ? String(m.occurred_at).slice(0, 10) : '';
    const why = m.why ? `<div class="muted small">召回依据：${esc(m.why)}</div>` : '';
    return `<div class="alert-item info" style="margin-bottom:8px">
      <div style="flex:1;min-width:0">
        <div class="t"><span class="badge ${kindCls}">${esc(m.kind_label || m.kind)}</span>
          ${esc(m.category_label || m.category || '')}
          <span class="muted small">${esc(when)}</span></div>
        <div class="m">${esc(m.content)}</div>${why}
      </div>
      <button class="btn ghost sm" onclick="window._memDel('${m.id}')">删除</button>
    </div>`;
  }

  function renderProfile(p, stats) {
    const prof = p.profile || {};
    const spanDays = prof.span_days || stats.span_days || 0;
    const months = spanDays ? Math.max(1, Math.round(spanDays / 30)) : 0;
    const summaries = (stats.by_kind && stats.by_kind.summary) || 0;
    const lines = [];
    if (prof.chronic && prof.chronic.length) lines.push(`<b>慢性病：</b>${esc(prof.chronic.join('、'))}`);
    if (prof.allergies && prof.allergies.length) lines.push(`<b>过敏史：</b>${esc(prof.allergies.join('、'))}`);
    if (prof.medications && prof.medications.length) lines.push(`<b>长期用药：</b>${esc(prof.medications.join('、'))}`);
    if (prof.preferences && prof.preferences.length) lines.push(`<b>沟通偏好：</b>${esc(prof.preferences.join('；'))}`);
    if (prof.risk_180 && Object.keys(prof.risk_180).length) {
      const risk = Object.entries(prof.risk_180).map(([k, v]) =>
        `${k === 'red' ? '危急' : k === 'yellow' ? '需关注' : '居家'} ${v} 次`).join('、');
      lines.push(`<b>近 180 天主诉：</b>${esc(risk)}`);
    }
    return `<div class="mem-chips">
        ${chip(`🧠 ${stats.total} 条记忆`, 'blue')}
        ${chip(`🗓️ 跨度 ${months} 个月`)}
        ${chip(`📚 ${summaries} 条阶段小结`, 'green')}
        ${chip(`🏷️ ${Object.keys(stats.by_category || {}).length} 类信息`)}
      </div>
      <div class="small mem-profile">${lines.join('<br>') || '暂无档案信息。'}</div>`;
  }

  function renderTools() {
    return `<div class="mem-tools">
      <input id="mem-q" placeholder="问一句：之前血压高是怎么处理的？" style="flex:2;min-width:180px">
      <button class="btn primary sm" onclick="window._memSearch()">检索记忆</button>
      <button class="btn ghost sm" onclick="window._memContext()">查看 Agent 上下文</button>
      <button class="btn ghost sm" onclick="window._memConsolidate()">整理记忆</button>
    </div>
    <div id="mem-results"></div>
    <div id="mem-context"></div>`;
  }

  async function load() {
    try {
      const uid = currentUserId();
      const [p, l] = await Promise.all([API.memoryProfile(uid), API.memoryList(uid, { limit: 10 })]);
      panel.innerHTML = renderProfile(p, p.stats)
        + renderTools()
        + `<div class="muted small" style="margin:8px 0">最近的记忆（按时间倒序）：</div>`
        + (l.memories.length ? l.memories.map(renderItem).join('')
          : '<div class="muted small">暂无记忆，先和使用者聊聊或录入指标吧。</div>');
      lastQuery = '';
      lastContext = '';
    } catch (e) {
      panel.innerHTML = `<div class="muted small">记忆加载失败：${esc(e.message)}</div>`;
    }
  }

  window._memSearch = async () => {
    const input = document.getElementById('mem-q');
    const q = (input && input.value || '').trim();
    if (!q) { toast('请输入要回忆的问题', 'warn'); return; }
    lastQuery = q;
    const box = document.getElementById('mem-results');
    box.innerHTML = '<div class="muted small">检索中…</div>';
    try {
      const r = await API.memorySearch(currentUserId(), q, 8);
      box.innerHTML = `<div class="muted small" style="margin:6px 0">检索「${esc(q)}」命中 ${r.count} 条：</div>`
        + (r.items.length ? r.items.map(renderItem).join('')
          : '<div class="muted small">没有找到相关记忆。</div>');
    } catch (e) { box.innerHTML = `<div class="muted small">检索失败：${esc(e.message)}</div>`; }
  };

  window._memContext = async () => {
    const input = document.getElementById('mem-q');
    const q = (input && input.value || lastQuery || '').trim();
    const box = document.getElementById('mem-context');
    box.innerHTML = '<div class="muted small">正在组装上下文…</div>';
    try {
      const r = await API.memoryContext(currentUserId(), q);
      lastContext = r.text || '';
      box.innerHTML = `<div class="muted small" style="margin:8px 0">
          这是本轮会进入大模型的记忆上下文：${r.chars} 字（约 ${r.approx_tokens} tokens，预算 ${r.budget_chars} 字）
        </div><pre class="mem-ctx">${esc(lastContext || '（空）')}</pre>`;
    } catch (e) { box.innerHTML = `<div class="muted small">上下文预览失败：${esc(e.message)}</div>`; }
  };

  window._memConsolidate = async () => {
    try {
      const r = await API.memoryConsolidate(currentUserId());
      toast(`已整理：${r.result.months} 个月、${r.result.years} 个年度小结`, 'ok');
      await load();
    } catch (e) { toast('整理失败：' + e.message, 'err'); }
  };

  window._memDel = async (id) => {
    if (!confirm('删除这条记忆？删除后 Agent 不再使用它（保留审计记录）。')) return;
    try {
      await API.memoryDelete(id);
      toast('已删除该条记忆', 'ok');
      await load();
    } catch (e) { toast('删除失败：' + e.message, 'err'); }
  };

  window.refreshMemoryPanel = load;

  (async function init() {
    if (typeof loadMe === 'function') {
      try { await loadMe(); } catch (e) {}
    }
    await load();
  })();
})();
