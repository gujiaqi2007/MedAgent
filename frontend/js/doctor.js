/* 医生工作台（含开具医嘱） */
(function () {
  if (!requireRole('doctor')) return;
  const userSelect = document.getElementById('user-select');
  const patientInfo = document.getElementById('patient-info');
  const reportBody = document.getElementById('report-body');
  const chartsEl = document.getElementById('charts');
  const exportBtn = document.getElementById('export-btn');
  const orderList = document.getElementById('order-list');
  const ordTitle = document.getElementById('ord-title');
  const ordMed = document.getElementById('ord-med');
  const ordDosage = document.getElementById('ord-dosage');
  const ordFreq = document.getElementById('ord-freq');
  const ordDays = document.getElementById('ord-days');
  const ordCron = document.getElementById('ord-cron');
  const ordNote = document.getElementById('ord-note');
  const ordSave = document.getElementById('ord-save');
  const patientListEl = document.getElementById('patient-list');
  const followupListEl = document.getElementById('followup-list');
  const consultListEl = document.getElementById('consult-list');
  const analysisBtn = document.getElementById('analysis-btn');
  const analysisBox = document.getElementById('analysis-box');
  const historyBtn = document.getElementById('history-btn');
  const summaryBtn = document.getElementById('summary-btn');
  const tagsBox = document.getElementById('tags-box');
  const historyBox = document.getElementById('history-box');
  const patientSwitcherEl = document.getElementById('patient-switcher');
  const todoCard = document.getElementById('todo-card');
  const todoBody = document.getElementById('todo-body');
  let cachedPatients = [];

  const REFS = {
    heart_rate: { label: '心率', unit: '次/分', low: 60, high: 100 },
    blood_pressure_sys: { label: '收缩压', unit: 'mmHg', low: 90, high: 140 },
    blood_pressure_dia: { label: '舒张压', unit: 'mmHg', low: 60, high: 90 },
    blood_oxygen: { label: '血氧', unit: '%', low: 95, high: 100 },
    blood_glucose: { label: '血糖', unit: 'mmol/L', low: 3.9, high: 6.1 },
    sleep_hours: { label: '睡眠', unit: '小时', low: 6, high: 9 },
    steps: { label: '步数', unit: '步', low: 3000, high: 20000 },
    weight: { label: '体重', unit: 'kg', low: 40, high: 90 },
  };

  async function loadUsers() {
    const r = await API.users();
    const list = r.users.filter(u => u.bound).length ? r.users.filter(u => u.bound) : r.users;
    userSelect.innerHTML = list.map(u =>
      `<option value="${u.id}" ${u.id === currentUserId() ? 'selected' : ''}>${esc(u.name)}</option>`).join('');
    if (!list.some(u => u.id === currentUserId()) && list.length) setCurrentUserId(list[0].id);
  }
  userSelect.onchange = () => {
    setCurrentUserId(userSelect.value);
    renderPatientSwitcher();
    refresh();
    if (typeof window.refreshMemoryPanel === 'function') window.refreshMemoryPanel();
  };

  async function refresh() {
    const d = await API.doctorOverview(currentUserId());
    const u = d.user || {};
    const lt = d.weekly.long_term || {};
    const adh = lt.adherence_30 || {};
    const sym = lt.symptoms || {};
    const al = lt.alerts || {};
    const snap = [];
    if (adh.rate != null) snap.push(`用药依从率 <b>${Math.round(adh.rate * 100)}%</b>`);
    if (sym.total) snap.push(`主诉 <b>${sym.total}</b> 次${sym.levels ? `（危急 ${sym.levels.red || 0} / 需关注 ${sym.levels.yellow || 0}）` : ''}`);
    if (al.total) snap.push(`告警 <b>${al.total}</b> 次`);
    patientInfo.innerHTML = `
      <p style="margin:4px 0"><b>姓名：</b>${esc(u.name)} · ${esc(u.gender || '')} · ${esc(u.birth_date || '')}</p>
      ${u.disease_category ? `<p style="margin:4px 0"><b>病情分类：</b>${esc(u.disease_category)}</p>` : ''}
      ${u.description ? `<p style="margin:4px 0"><b>病情描述：</b>${esc(u.description)}</p>` : ''}
      <p style="margin:4px 0"><b>既往病史：</b>${(u.medical_history || []).map(esc).join('、') || '无'}</p>
      <p style="margin:4px 0"><b>过敏史：</b>${(u.allergies || []).map(esc).join('、') || '无'}</p>
      <p style="margin:4px 0"><b>当前用药：</b>${(u.current_medications || []).map(esc).join('、') || '无'}</p>
      ${snap.length ? `<p style="margin:6px 0 2px">📋 ${snap.join(' · ')}</p>` : ''}`;

    orderList.innerHTML = d.orders.length
      ? d.orders.map(o => `<div class="alert-item info" style="margin-bottom:8px">
          <div><div class="t">${esc(o.title)}</div>
          <div class="m">${esc([o.medication, o.dosage, o.frequency].filter(Boolean).join(' · '))}${o.instructions ? ' — ' + esc(o.instructions) : ''}</div>
          <div class="muted small">${esc(o.created_at)} · ${o.status === 'active' ? '执行中' : '已停止'}</div></div>
          ${o.status === 'active' ? `<button class="btn ghost sm" onclick="window._stop('${o.id}')">停止</button>` : ''}
        </div>`).join('')
      : '<div class="muted small">暂无医嘱。</div>';

    const rep = d.weekly.summary;
    const comparisons = lt.comparison || [];
    const digest = lt.memory_digest || [];
    reportBody.innerHTML = `
      <p class="muted small">${esc(rep.period_start.slice(0, 10))} 至 ${esc(rep.period_end.slice(0, 10))} · 指标 ${rep.metric_count} 项 · 异常 ${rep.anomaly_count} 项</p>
      ${lt.narrative ? `<div class="alert-item info"><div><div class="t">🧠 长期记忆摘要</div>
        <div class="m">${esc(lt.narrative)}</div></div></div>` : ''}
      ${d.weekly.anomalies.length ? `<table><tr><th>指标</th><th>最新值</th><th>参考</th></tr>
        ${d.weekly.anomalies.map(a => `<tr><td>${esc(a.label)}</td><td><b style="color:#dc2626">${a.latest} ${esc(a.unit)}</b></td><td>${esc(a.reference)}</td></tr>`).join('')}</table>` : '<p class="small">未发现异常。</p>'}
      ${comparisons.length ? `<h3>与${esc(lt.baseline_label || '近 12 个月')}对比</h3>
        <table><tr><th>指标</th><th>本周期</th><th>基线</th><th>变化</th></tr>
        ${comparisons.slice(0, 5).map(c => `<tr><td>${esc(c.label)}</td><td><b>${c.current}</b> ${esc(c.unit)}</td>
          <td>${c.baseline_used} ${esc(c.unit)}</td><td>${c.direction} ${c.change_pct}%</td></tr>`).join('')}</table>` : ''}
      ${digest.length ? `<h3>🧠 关键既往记忆</h3><ul class="mem-digest">
        ${digest.slice(0, 4).map(x => `<li><b>${esc((x.at || '').slice(0, 10))}</b> ${esc(x.kind_label || '')}：${esc(x.content)}</li>`).join('')}</ul>` : ''}
      <h3>生活建议</h3><ul class="small">${d.weekly.advice.map(a => `<li>${esc(a)}</li>`).join('')}</ul>
      <p class="muted small">居家监测数据，供医生参考，不构成诊断。</p>`;

    const keys = Object.keys(d.series || {});
    chartsEl.innerHTML = keys.map(t => `<div class="chart" data-metric="${t}"></div>`).join('') || '<div class="muted small">暂无数据</div>';
    chartsEl.querySelectorAll('.chart').forEach(el => {
      const t = el.dataset.metric, ref = REFS[t] || {};
      renderLineChart(el, d.series[t], { label: ref.label, unit: ref.unit, referenceLow: ref.low, referenceHigh: ref.high });
    });
    await loadPatientList();
    await loadFollowups();
    await loadConsultations();
    await loadTags();
    await loadConversations();
  }

  async function loadPatientList() {
    try {
      const r = await API.get('/api/patients');
      cachedPatients = r.patients;
      renderPatientSwitcher();
      patientListEl.innerHTML = r.patients.length
        ? r.patients.map(p => `<div class="alert-item ${p.anomalies > 0 ? 'red' : 'info'}${p.user_id === currentUserId() ? ' on' : ''}" style="margin-bottom:8px">
            <div>
              <div class="t">${esc(p.name)} ${p.disease_category ? `<span class="badge blue">${esc(p.disease_category)}</span>` : ''} <span class="badge gray">优先级 ${p.sort_order || 0}</span></div>
              ${p.description ? `<div class="m">${esc(p.description)}</div>` : ''}
              <div class="m">${(p.medical_history || []).map(esc).join('、') || '无病史'} · 异常 ${p.anomalies} 项</div>
              ${p.recent_tags && p.recent_tags.length ? `<div class="m"><span class="muted">关注：</span>${p.recent_tags.map(esc).join('、')}</div>` : ''}
            </div>
            <div class="row" style="flex-wrap:nowrap">
              <button class="btn ghost sm" onclick="window._editPatient('${p.user_id}')">编辑</button>
              <button class="btn ghost sm" onclick="window._pickPatient('${p.user_id}')">查看</button>
            </div></div>`).join('')
        : '<div class="muted small">暂无患者。</div>';
    } catch (e) { patientListEl.textContent = '加载失败'; }
  }
  window._pickPatient = (id) => {
    setCurrentUserId(id);
    renderPatientSwitcher();
    const c = document.querySelector('.content');
    if (c) c.scrollTop = 0;
    refresh();
    if (typeof window.refreshMemoryPanel === 'function') window.refreshMemoryPanel();
  };

  function renderPatientSwitcher() {
    const cur = currentUserId();
    patientSwitcherEl.innerHTML = cachedPatients.length
      ? cachedPatients.map(p => {
          const dot = p.anomalies > 0 ? 'red' : 'green';
          const on = p.user_id === cur ? ' on' : '';
          return `<span class="patient-chip${on}" onclick="window._pickPatient('${p.user_id}')"><span class="dot ${dot}"></span>${esc(p.name)}<span style="font-size:11px;opacity:.8">异常 ${p.anomalies}</span></span>`;
        }).join('')
      : '<span class="muted small">暂无患者</span>';
  }

  /* ---- 今日待办聚合 ---- */
  async function loadTodo() {
    try {
      const r = await API.get('/api/doctor/todo');
      const chips = [];
      if (r.pending_consultations) chips.push(`<span class="todo-chip">待回复问诊 <b>${r.pending_consultations}</b></span>`);
      if (r.due_followups) chips.push(`<span class="todo-chip yellow">随访到期 <b>${r.due_followups}</b></span>`);
      if (r.critical_patients) chips.push(`<span class="todo-chip">危急患者 <b>${r.critical_patients}</b></span>`);
      let html = chips.length
        ? `<div class="row" style="flex-wrap:wrap;gap:8px">${chips.join('')}</div>`
        : '<span class="muted small">今日无待办。</span>';
      if (r.critical_patients) {
        const names = r.patients.filter(p => p.critical).map(p => esc(p.name)).join('、');
        html += `<div class="muted small" style="margin-top:6px">⚠️ 危急患者：${names}</div>`;
      }
      todoBody.innerHTML = html;
      todoCard.style.display = '';
    } catch (e) { todoCard.style.display = 'none'; }
  }

  window._editPatient = (id) => {
    const p = cachedPatients.find(x => x.user_id === id) || {};
    const bd = openModal('编辑病人 · ' + (p.name || ''), `
      <label>病情分类（如：心血管 / 呼吸 / 消化）</label>
      <input id="ep-cat" value="${esc(p.disease_category || '')}" placeholder="留空表示未分类">
      <label>病情描述</label>
      <textarea id="ep-desc" rows="3" placeholder="简要描述病情、注意事项">${esc(p.description || '')}</textarea>
      <label>排序优先级（数字越大越靠前）</label>
      <input id="ep-order" type="number" value="${p.sort_order || 0}">
      <div class="row" style="margin-top:14px"><button class="btn primary" id="ep-save">保存</button></div>`);
    bd.querySelector('#ep-save').onclick = async () => {
      try {
        await API.put('/api/patients/' + id, {
          disease_category: bd.querySelector('#ep-cat').value.trim(),
          description: bd.querySelector('#ep-desc').value.trim(),
          sort_order: Number(bd.querySelector('#ep-order').value) || 0,
        });
        toast('已保存', 'ok');
        bd.remove();
        loadPatientList();
        refresh();
      } catch (e) { toast('保存失败：' + e.message, 'err'); }
    };
  };

  /* ---- 医学综合分析（带缓存，可强制刷新） ---- */
  async function runAnalysis(force) {
    const q = force ? '&refresh=true' : '';
    analysisBox.innerHTML = '正在生成综合分析…（调用医疗 AI，约需数秒，请稍候）';
    try {
      const r = await API.get('/api/doctor/analysis?user_id=' + currentUserId() + q);
      let html = renderMarkdown(r.analysis);
      if (r.cached) {
        html = '<div class="muted small" style="margin-bottom:8px">⚡ 命中缓存，秒开 · <a href="#" onclick="window._analysisRefresh();return false;">重新生成</a></div>' + html;
      }
      analysisBox.innerHTML = html;
      const keys = Object.keys(r.series || {});
      if (keys.length) {
        const wrap = document.createElement('div');
        wrap.style.marginTop = '16px';
        wrap.innerHTML = '<h3>📈 指标波动（近 7 天）</h3>' +
          keys.map(t => `<div class="chart" data-metric="${t}"></div>`).join('');
        analysisBox.appendChild(wrap);
        wrap.querySelectorAll('.chart').forEach(el => {
          const t = el.dataset.metric, ref = REFS[t] || {};
          renderLineChart(el, r.series[t], { label: ref.label, unit: ref.unit, referenceLow: ref.low, referenceHigh: ref.high });
        });
      }
    } catch (e) { analysisBox.textContent = '分析失败：' + e.message; }
  }
  analysisBtn.onclick = () => runAnalysis(false);
  window._analysisRefresh = () => runAnalysis(true);

  /* ---- 完整历史与对话标签 ---- */
  async function loadTags() {
    try {
      const r = await API.get('/api/conversations/tags?user_id=' + currentUserId());
      tagsBox.innerHTML = r.tags.length
        ? r.tags.map(t => `<span class="tag-chip" onclick="window._filterTag('${esc(t.tag)}')">${esc(t.tag)}（${t.c}）</span>`).join('')
        : '<span class="muted">暂无分类标签</span>';
    } catch (e) { tagsBox.textContent = '加载失败'; }
  }
  let _curTag = '';
  window._filterTag = (tag) => { _curTag = tag; loadTags(); loadConversations(); };

  async function loadConversations() {
    try {
      const q = _curTag ? ('&tag=' + encodeURIComponent(_curTag)) : '';
      const r = await API.get('/api/conversations?user_id=' + currentUserId() + q);
      historyBox.innerHTML = r.conversations.length
        ? r.conversations.map(c => `<div class="alert-item info" style="margin-bottom:8px">
            <div><div class="t">${esc(c.tag || '未分类')} <span class="badge ${c.triage_level === 'red' ? 'red' : c.triage_level === 'yellow' ? 'yellow' : 'green'}">${c.triage_level || '-'}</span></div>
            <div class="m">${esc(c.started_at)}</div></div>
            <button class="btn ghost sm" onclick="window._openConv('${c.id}')">查看对话</button></div>`).join('')
        : '<div class="muted small">暂无对话记录。</div>';
    } catch (e) { historyBox.textContent = '加载失败'; }
  }
  window._openConv = (id) => {
    API.get('/api/conversations?user_id=' + currentUserId()).then(r => {
      const c = r.conversations.find(x => x.id === id);
      if (!c) return;
      const html = (c.transcript || []).map(t => `<div class="msg ${t.role === 'agent' ? 'ai' : 'me'}"><div class="avatar">${t.role === 'agent' ? '🤖' : '🙂'}</div><div class="bubble">${esc(t.text)}</div></div>`).join('');
      openModal('对话详情 · ' + (c.tag || '未分类'), html, { lg: true });
    });
  };

  historyBtn.onclick = async () => {
    const bd = openModal('完整历史', '<div class="muted">加载中…</div>', { lg: true });
    try {
      const r = await API.get('/api/doctor/history?user_id=' + currentUserId());
      const u = r.user || {};
      let html = `<h3>基本档案</h3><div class="m">${esc(u.name)} · ${esc(u.gender || '')} · ${esc(u.birth_date || '')}${u.disease_category ? ' · ' + esc(u.disease_category) : ''}</div>`;
      if (u.description) html += `<div class="m">病情描述：${esc(u.description)}</div>`;
      html += `<h3>指标统计</h3><table><tr><th>指标</th><th>次数</th><th>范围</th></tr>${r.metrics_summary.map(m => `<tr><td>${esc(m.type)}</td><td>${m.c}</td><td>${m.min_v}–${m.max_v}</td></tr>`).join('')}</table>`;
      html += `<h3>与 Agent 的对话（${r.conversations.length}）</h3>` + (r.conversations.length ? r.conversations.map(c => `<div class="alert-item info"><div class="t">${esc(c.tag || '未分类')} <span class="badge gray">${c.triage_level || '-'}</span></div><div class="m">${esc(c.started_at)}</div></div>`).join('') : '<div class="muted small">无</div>');
      html += `<h3>图文问诊（${r.consultations.length}）</h3>` + (r.consultations.length ? r.consultations.map(c => `<div class="alert-item info"><div class="t">${esc(c.subject)}</div><div class="m">${esc(c.status)} · ${esc(c.created_at)}</div></div>`).join('') : '<div class="muted small">无</div>');
      html += `<h3>护理任务</h3>` + (r.care_tasks.length ? r.care_tasks.map(t => `<div class="m">· ${esc(t.title)}（${esc(t.status)}）</div>`).join('') : '<div class="muted small">无</div>');
      html += `<h3>医嘱</h3>` + (r.orders.length ? r.orders.map(o => `<div class="m">· ${esc(o.title)}（${esc(o.status)}）</div>`).join('') : '<div class="muted small">无</div>');
      bd.querySelector('.modal-body').innerHTML = html;
    } catch (e) { bd.querySelector('.modal-body').textContent = '加载失败：' + e.message; }
  };

  summaryBtn.onclick = async () => {
    const bd = openModal('AI 摘要', '<div class="muted">正在生成摘要…</div>', { lg: true });
    try {
      const r = await API.get('/api/doctor/history?user_id=' + currentUserId() + '&summary=true');
      bd.querySelector('.modal-body').innerHTML = r.summary ? renderMarkdown(r.summary) : '<div class="muted">未启用 AI，无法生成摘要（请在 .env 配置 DEEPSEEK_API_KEY）。</div>';
    } catch (e) { bd.querySelector('.modal-body').textContent = '失败：' + e.message; }
  };

  async function loadFollowups() {
    try {
      const r = await API.get('/api/followups?user_id=' + currentUserId());
      followupListEl.innerHTML = r.followups.length
        ? r.followups.map(f => `<div class="alert-item info" style="margin-bottom:8px">
            <div><div class="t">${esc(f.title)}</div><div class="m">${esc(f.plan || '')}${f.next_date ? ' · 下次 ' + esc(f.next_date) : ''}</div></div>
            ${f.status === 'active' ? `<button class="btn ghost sm" onclick="window._doneFu('${f.id}')">完成</button>` : '<span class="badge gray">已完成</span>'}</div>`).join('')
        : '<div class="muted small">暂无随访计划。</div>';
    } catch (e) { followupListEl.textContent = '加载失败'; }
  }
  window._doneFu = async (id) => { await API.put('/api/followups/' + id, { status: 'done' }); toast('随访已完成', 'ok'); loadFollowups(); };

  async function loadConsultations() {
    try {
      const r = await API.get('/api/consultations?user_id=' + currentUserId());
      consultListEl.innerHTML = r.consultations.length
        ? r.consultations.map(c => `<div class="alert-item info" style="margin-bottom:8px">
            <div><div class="t">${esc(c.subject)}</div><div class="m">${c.status === 'replied' ? '已回复' : c.status === 'closed' ? '已关闭' : '待回复'} · ${esc(c.created_at)}</div></div>
            <button class="btn ghost sm" onclick="window._openConsult('${c.id}')">查看</button></div>`).join('')
        : '<div class="muted small">暂无问诊。</div>';
    } catch (e) { consultListEl.textContent = '加载失败'; }
  }
  window._openConsult = async (id) => {
    const r = await API.get('/api/consultations/' + id);
    const msgs = r.messages.map(m => `<div class="msg ${m.role === 'doctor' ? 'ai' : 'me'}"><div class="avatar">${m.role === 'doctor' ? '🩺' : '🙂'}</div><div class="bubble">${esc(m.text || '')}${m.image ? `<img class="img-msg" src="${m.image}">` : ''}</div></div>`).join('');
    const bd = openModal('图文问诊 · ' + (r.consultation.subject || ''), `
      <div class="chat-box" style="height:360px;overflow:auto">${msgs || '<div class="muted small">暂无消息</div>'}</div>
      <div class="chat-input">
        <input type="file" id="cd-file" accept="image/*" style="display:none">
        <button class="mic" id="cd-imgbtn" title="上传图片">🖼️</button>
        <input id="cd-input" placeholder="输入回复…">
        <button class="btn primary" id="cd-send">发送</button>
      </div>`, { lg: true });
    let imgData = '';
    bd.querySelector('#cd-imgbtn').onclick = () => bd.querySelector('#cd-file').click();
    bd.querySelector('#cd-file').onchange = (e) => {
      const f = e.target.files[0];
      if (!f) return;
      const rd = new FileReader();
      rd.onload = () => { imgData = rd.result; toast('图片已添加，点击发送即可', 'info'); };
      rd.readAsDataURL(f);
    };
    bd.querySelector('#cd-send').onclick = async () => {
      const text = bd.querySelector('#cd-input').value.trim();
      if (!text && !imgData) return;
      await API.post('/api/consultations/' + id + '/messages', { text, image: imgData || undefined });
      toast('已回复', 'ok');
      bd.remove();
      window._openConsult(id);
      loadConsultations();
    };
  };
  window._stop = async (id) => { await API.stopOrder(id); toast('医嘱已停止', 'ok'); refresh(); };

  ordSave.onclick = async () => {
    const title = ordTitle.value.trim();
    if (!title) { toast('请填写医嘱标题', 'warn'); return; }
    try {
      await API.createOrder({
        user_id: currentUserId(), title,
        medication: ordMed.value.trim(), dosage: ordDosage.value.trim(),
        frequency: ordFreq.value.trim(), duration_days: Number(ordDays.value) || null,
        instructions: ordNote.value.trim(), cron: ordCron.value.trim() || '08:00',
      });
      toast('医嘱已开具，并已加入每日提醒', 'ok');
      ordTitle.value = ordMed.value = ordDosage.value = ordFreq.value = ordDays.value = ordNote.value = '';
      refresh();
    } catch (e) { toast('开具失败：' + e.message, 'err'); }
  };

  document.getElementById('fu-add').onclick = async () => {
    const title = document.getElementById('fu-title').value.trim();
    if (!title) { toast('请填写随访主题', 'warn'); return; }
    try {
      await API.post('/api/followups', {
        user_id: currentUserId(), title,
        next_date: document.getElementById('fu-date').value || null,
      });
      toast('已创建随访', 'ok');
      document.getElementById('fu-title').value = '';
      loadFollowups();
    } catch (e) { toast('创建失败：' + e.message, 'err'); }
  };

  document.getElementById('sign-btn').onclick = async () => {
    try {
      await API.post('/api/signings', { user_id: currentUserId() });
      toast('已签约家庭医生', 'ok');
    } catch (e) { toast('签约失败：' + e.message, 'err'); }
  };

  exportBtn.onclick = async () => {
    try {
      const r = await API.exportReport('weekly', currentUserId());
      const blob = new Blob([JSON.stringify(r.export, null, 2)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `medagent_${currentUserId()}_${Date.now()}.json`;
      a.click();
      URL.revokeObjectURL(a.href);
      toast('已导出诊断凭据', 'ok');
    } catch (e) { toast('导出失败：' + e.message, 'err'); }
  };

  (async function init() {
    try { await loadMe(); } catch (e) {}
    const role = localStorage.getItem('medagent_role') || 'doctor';
    tagSections(role);
    renderSidebar(role, 'doctor');
    renderHero(role);
    loadTodo();
    try { await loadUsers(); } catch (e) { toast('加载用户失败：' + e.message, 'err'); }
    refresh().catch(e => toast('加载失败：' + e.message, 'err'));
  })();
})();
