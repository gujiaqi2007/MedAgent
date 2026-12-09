/* AI 智能导诊（使用者端） */
(function () {
  if (!requireRole('user')) return;
  const chatBox = document.getElementById('chat-box');
  const input = document.getElementById('msg-input');
  const sendBtn = document.getElementById('send-btn');
  const micBtn = document.getElementById('mic-btn');
  const sosBtn = document.getElementById('sos-btn');
  const metricType = document.getElementById('metric-type');
  const metricValue = document.getElementById('metric-value');
  const saveMetric = document.getElementById('save-metric');
  const syncBtn = document.getElementById('sync-btn');
  const syncStatus = document.getElementById('sync-status');
  const dueList = document.getElementById('due-list');

  let sessionId = null, recognizing = false;

  function addMe(text) {
    const d = document.createElement('div');
    d.className = 'msg me';
    d.innerHTML = `<div class="avatar">🙂</div><div class="bubble">${esc(text)}</div>`;
    chatBox.appendChild(d);
    chatBox.scrollTop = chatBox.scrollHeight;
  }

  // 追问卡片：点击问题 → 展开选项(+其他)；点选项才作为回答发送
  function renderFollowups(container, followups) {
    container.innerHTML = '';
    (followups || []).forEach(f => {
      const div = document.createElement('div');
      div.className = 'fq';
      div.innerHTML = `<div class="q">${esc(f.q)}<span class="hint">点击选择</span></div><div class="opts" style="display:none"></div>`;
      const opts = div.querySelector('.opts');
      div.querySelector('.q').onclick = () => {
        if (opts.style.display === 'flex') { opts.style.display = 'none'; return; }
        opts.style.display = 'flex';
        opts.innerHTML = '';
        (f.options || ['是', '否', '不清楚']).forEach(o => {
          const b = document.createElement('button');
          b.className = 'opt';
          b.textContent = o;
          b.onclick = () => send(o);
          opts.appendChild(b);
        });
        const other = document.createElement('button');
        other.className = 'opt other';
        other.textContent = '其他';
        other.onclick = () => { input.focus(); input.placeholder = '请直接输入您的回答…'; };
        opts.appendChild(other);
      };
      container.appendChild(div);
    });
  }

  function addAgent(r) {
    const d = document.createElement('div');
    d.className = 'msg ai';
    d.innerHTML = `<div class="avatar">🤖</div>
      <div class="bubble">
        <div class="row" style="margin-bottom:6px">${levelBadge(r.triage_level)} <b>${esc(r.title)}</b></div>
        ${r.plain ? `<div class="plain">${esc(r.plain)}</div>` : ''}
        ${r.advice ? `<div class="advice">${renderMarkdown(r.advice)}</div>` : ''}
        ${r.source ? `<div class="src">依据：${esc(r.source)}</div>` : ''}
        <div class="followups"></div>
      </div>`;
    chatBox.appendChild(d);
    renderFollowups(d.querySelector('.followups'), r.followups);
    chatBox.scrollTop = chatBox.scrollHeight;
    Speech.speak(r.title + '。' + (r.plain || '') + ' ' + (r.advice || ''));
  }

  async function send(msg) {
    msg = (msg || '').trim();
    if (!msg) return;
    addMe(msg);
    input.value = '';
    sendBtn.disabled = true;
    try {
      const r = await API.chat(currentUserId(), msg, sessionId);
      sessionId = r.session_id;
      addAgent(r);
      if (r.suggest_120) toast('已建议立即拨打 120，请尽快处理', 'err');
      if (r.notified_guardian) toast('已通知监护人', 'info');
      loadDue();
    } catch (e) {
      toast('发送失败：' + e.message, 'err');
    } finally {
      sendBtn.disabled = false;
    }
  }

  sendBtn.onclick = () => send(input.value);
  input.addEventListener('keydown', e => { if (e.key === 'Enter') send(input.value); });

  micBtn.onclick = () => {
    if (recognizing) return;
    recognizing = true;
    micBtn.classList.add('rec');
    const lang = (document.getElementById('dialect') || {}).value || 'zh-CN';
    Speech.startRecognition(
      (txt) => { input.value = txt; },
      () => { recognizing = false; micBtn.classList.remove('rec'); if (input.value.trim()) send(input.value); },
      lang
    );
  };

  sosBtn.onclick = async () => {
    if (!confirm('确定紧急呼救吗？将立即通知监护人。')) return;
    try {
      await API.sos(currentUserId());
      toast('紧急呼救已发出', 'err');
      Speech.speak('已为您发出紧急呼救，请保持电话畅通。');
    } catch (e) { toast('呼救失败：' + e.message, 'err'); }
  };

  async function loadDue() {
    try {
      const r = await API.reminders(currentUserId());
      const due = r.reminders.filter(x => x.due_now);
      if (!due.length) { dueList.textContent = '今日暂无待办提醒。'; return; }
      dueList.innerHTML = due.map(d => `<div class="alert-item info" style="margin-bottom:8px">
        <div><div class="t">${esc(d.title)}</div><div class="m">${esc(d.detail || '')} · ${esc(d.cron)}</div></div>
        <button class="btn green sm" onclick="window._take('${d.id}')">已完成</button></div>`).join('');
    } catch (e) { dueList.textContent = '加载失败'; }
  }
  window._take = async (id) => {
    await API.takeReminder(id, currentUserId());
    toast('已记录', 'ok');
    loadDue();
  };

  saveMetric.onclick = async () => {
    const type = metricType.value;
    const value = parseFloat(metricValue.value);
    if (isNaN(value)) { toast('请输入数值', 'warn'); return; }
    try {
      await API.addMetric({ user_id: currentUserId(), metrics: [{ type, value, source: 'manual' }] });
      metricValue.value = '';
      toast('已保存', 'ok');
    } catch (e) { toast('保存失败：' + e.message, 'err'); }
  };

  syncBtn.onclick = async () => {
    try {
      const r = await API.syncDevice(currentUserId(), true);
      syncStatus.textContent = '已同步 ' + r.inserted + ' 条';
      toast('设备数据已同步', 'ok');
    } catch (e) { toast('同步失败：' + e.message, 'err'); }
  };

  /* ---------- 康复指导 ---------- */
  async function loadRehab() {
    try {
      const r = await API.get('/api/rehab?user_id=' + currentUserId());
      const box = document.getElementById('rehab-list');
      box.innerHTML = r.items.map(it => `
        <div class="alert-item info" style="margin-bottom:8px">
          <div><div class="t">${esc(it.name)} <span class="muted small">${esc(it.duration)}</span></div>
          <div class="m">${it.steps.map(s => '• ' + esc(s)).join('<br>')}</div></div>
        </div>`).join('') || '<div class="muted small">暂无推荐。</div>';
    } catch (e) { document.getElementById('rehab-list').textContent = '加载失败'; }
  }

  /* ---------- 图文问诊 ---------- */
  async function loadConsult() {
    try {
      const r = await API.get('/api/consultations?user_id=' + currentUserId());
      const box = document.getElementById('consult-box');
      box.innerHTML = r.consultations.length
        ? r.consultations.map(c => `<div class="alert-item info" style="margin-bottom:8px">
            <div><div class="t">${esc(c.subject)}</div><div class="m">${c.status === 'replied' ? '医生已回复' : c.status === 'closed' ? '已关闭' : '待医生回复'} · ${esc(c.created_at)}</div></div>
            <button class="btn ghost sm" onclick="window._openMyConsult('${c.id}')">查看</button></div>`).join('')
        : '<div class="muted small">暂无问诊，可在下方发起。</div>';
    } catch (e) { document.getElementById('consult-box').textContent = '加载失败'; }
  }
  window._openMyConsult = async (id) => {
    const r = await API.get('/api/consultations/' + id);
    document.getElementById('consult-box').innerHTML = `
      <div class="chat-box" style="height:220px;overflow:auto">
        ${r.messages.map(m => `<div class="msg ${m.role === 'doctor' ? 'ai' : 'me'}"><div class="avatar">${m.role === 'doctor' ? '🩺' : '🙂'}</div><div class="bubble">${esc(m.text)}</div></div>`).join('')}
      </div>
      <button class="btn ghost sm" onclick="window._backConsult()">返回列表</button>`;
  };
  window._backConsult = () => loadConsult();
  document.getElementById('consult-send').onclick = async () => {
    const msg = document.getElementById('consult-msg').value.trim();
    if (!msg) return;
    try {
      await API.post('/api/consultations', { user_id: currentUserId(), subject: '健康咨询', message: msg });
      toast('已发起问诊，等待医生回复', 'ok');
      document.getElementById('consult-msg').value = '';
      loadConsult();
    } catch (e) { toast('发起失败：' + e.message, 'err'); }
  };

  /* ---------- 心理筛查 ---------- */
  async function renderMentalScales() {
    const box = document.getElementById('mental-scales');
    try {
      const { scales } = await API.get('/api/assessments/mental/scales');
      const entries = Object.entries(scales);
      box.innerHTML = `
        <label for="mental-scale">选择量表</label>
        <select id="mental-scale">
          <option value="">请选择</option>
          ${entries.map(([id, scale]) => `<option value="${esc(id)}">${esc(scale.title)}</option>`).join('')}
        </select>
        ${entries.map(([id, scale]) => `
          <form data-scale="${esc(id)}" hidden>
            <p>${esc(scale.prompt)}</p>
            ${scale.questions.map((question, i) => `
              <fieldset class="mental-question">
                <legend>${i + 1}. ${esc(question)}</legend>
                <div class="row">
                  ${scale.options.map((option, value) => `
                    <label><input type="radio" name="q${i}" value="${value}" required>${esc(option)}</label>
                  `).join('')}
                </div>
              </fieldset>
            `).join('')}
            <button type="submit" class="btn primary">提交筛查</button>
            <p role="status"></p>
          </form>
        `).join('')}`;

      const select = box.querySelector('select');
      for (const form of box.querySelectorAll('form')) {
        const scale = form.dataset.scale;
        const button = form.querySelector('button');
        const result = form.querySelector('[role="status"]');
        select.addEventListener('change', () => { form.hidden = select.value !== scale; });
        form.addEventListener('change', () => { result.textContent = ''; });
        form.addEventListener('submit', async event => {
          event.preventDefault();
          const data = new FormData(form);
          const answers = scales[scale].questions.map((_, i) => data.get(`q${i}`));
          if (answers.includes(null)) {
            result.textContent = '请完成所有题目后再提交。';
            return;
          }
          button.disabled = true;
          select.disabled = true;
          const questions = form.querySelectorAll('fieldset');
          questions.forEach(fieldset => { fieldset.disabled = true; });
          result.textContent = '正在提交…';
          try {
            const res = await API.post('/api/assessments/mental', {
              user_id: currentUserId(), scale, answers: answers.map(Number),
            });
            const { score, max_score, label, advice } = res.result;
            result.textContent = `${score} / ${max_score} 分（${label}）。${advice}`;
          } catch (e) {
            result.textContent = '提交失败：' + e.message;
          } finally {
            button.disabled = false;
            select.disabled = false;
            questions.forEach(fieldset => { fieldset.disabled = false; });
          }
        });
      }
    } catch (e) { box.textContent = '加载失败'; }
  }

  (async function init() {
    try { await loadMe(); } catch (e) {}
    const role = localStorage.getItem('medagent_role') || 'user';
    tagSections(role);
    renderSidebar(role, 'user');
    renderHero(role);
    API.get('/api/ai/status').then(s => {
      const tip = document.getElementById('ai-tip');
      if (tip) tip.textContent = `当前模式：${s.mode}。可以先点下面的问题卡片选择答案；语音播报已把「120」读作「幺二零」。`;
    }).catch(() => {});
    const d = document.createElement('div');
    d.className = 'msg ai';
    d.innerHTML = `<div class="avatar">🤖</div><div class="bubble"><div class="plain">您好，我是健康小助手。哪里不舒服，可以直接说，也可以点 🎤 说话。</div></div>`;
    chatBox.appendChild(d);
    loadDue();
    loadRehab();
    loadConsult();
    renderMentalScales();
  })();
})();
