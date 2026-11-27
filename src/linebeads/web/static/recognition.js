'use strict';
// 换仪互认凭证面板：独立于 desk.js，所有渲染走 textContent，避免注入。
(function () {
  const root = document.getElementById('ir-detail');
  const statusEl = document.getElementById('ir-status');
  const loadBtn = document.getElementById('ir-load-sample');
  const rerunBtn = document.getElementById('ir-rerun');
  const fetchBtn = document.getElementById('ir-fetch');
  const queryInput = document.getElementById('ir-query');
  if (!root || !loadBtn) return;

  let lastPayload = null;
  const api = '/api/linebeads';

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  }

  function setStatus(text, warn) {
    statusEl.textContent = text || '';
    statusEl.dataset.warning = warn ? '1' : '';
  }

  function kv(title, value) {
    const wrap = el('div', null, 'ir-kv');
    wrap.append(el('strong', title), el('span', value));
    return wrap;
  }

  function renderList(title, items, empty) {
    const wrap = el('div', null, 'ir-list');
    wrap.append(el('h4', title));
    wrap.append(el('p', items && items.length ? items.join('、') : empty || '—'));
    return wrap;
  }

  function renderCredential(doc) {
    root.replaceChildren();
    const scope = doc.scope || doc['互认范围'] || {};
    const dispatch = doc.dispatch || doc.dispatch_result || doc['实际派工结果'] || {};

    const head = el('div', null, 'ir-head');
    head.append(el('h3', '凭证 ' + (doc.credential_id || doc.stamp)));
    const badge = el('span', doc.created ? '本次新签发' : '同批重放 · 未新增', 'state');
    badge.dataset.state = doc.created ? '已分派' : '候补';
    head.append(badge);
    root.append(head);

    if (dispatch.halted) {
      const halt = el('p', '已停派：双仪任一份实测触发 ' + (dispatch.reason || 'WET_LOW_LIGHT') +
        '，不产生任何已分派单。', 'ir-halt');
      root.append(halt);
    }

    const grid = el('div', null, 'ir-grid');
    grid.append(
      kv('换算 slope / intercept', `${Number(doc.slope).toFixed(4)} / ${Number(doc.intercept).toFixed(4)}`),
      kv('特征版本', doc.feature_stamp || '—'),
      kv('拟合样本 / 校准样本', `${scope.fit_samples ?? '—'} / ${scope.calibration_samples ?? '—'}`),
      kv('工位使用 / 总额度 / 结余', `${dispatch.used ?? 0} / ${dispatch.capacity ?? '—'} / ${dispatch.balance ?? '—'}`),
      kv('已分派', (dispatch.admitted || []).join('、') || '无'),
      kv('转人工', (dispatch.manual || []).join('、') || '无'),
      kv('受换算误差影响', (dispatch.affected || []).join('、') || '无'),
    );
    root.append(grid);

    root.append(renderList('互认路面类别', scope.recognized_classes || scope.pavement_classes, '暂无校准证据，不予互认'));
    root.append(renderList('缺本类校准证据（不互认）', scope.unrecognized_classes, '无'));
    root.append(renderList('拟合路段', scope.fit_sections, '—'));
    root.append(renderList('校准路段（与拟合分离）', scope.calibration_sections, '—'));

    const rows = dispatch.rows || [];
    if (rows.length) {
      const table = el('table');
      const thead = table.createTHead().insertRow();
      ['单号', '处置', '原因', '工位', '风险分'].forEach((h) => {
        const th = el('th', h); th.scope = 'col'; thead.append(th);
      });
      const tbody = table.createTBody();
      rows.forEach((r) => {
        const tr = tbody.insertRow();
        tr.insertCell().textContent = r.key;
        const stateCell = tr.insertCell();
        const stateBadge = el('span', r.state, 'state');
        stateBadge.dataset.state = r.state;
        stateCell.append(stateBadge);
        tr.insertCell().textContent = r.reason || '';
        tr.insertCell().textContent = r.cost;
        tr.insertCell().textContent = typeof r.score === 'number' ? r.score.toFixed(3) : '—';
      });
      root.append(table);
    }
    queryInput.value = doc.credential_id || doc.stamp || '';
  }

  async function postIssue(payload) {
    const resp = await fetch(api + '/credentials', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.message || ('签发失败 ' + resp.status));
    return data;
  }

  loadBtn.addEventListener('click', async () => {
    try {
      setStatus('正在载入样例…');
      const sample = await (await fetch(api + '/recognition-sample')).json();
      lastPayload = sample;
      const doc = await postIssue(sample);
      rerunBtn.hidden = false;
      renderCredential(doc);
      setStatus(doc.created ? '已签发新凭证' : '该批已签发过，返回原凭证');
    } catch (err) {
      setStatus(err.message, true);
    }
  });

  rerunBtn.addEventListener('click', async () => {
    if (!lastPayload) return;
    try {
      const doc = await postIssue(lastPayload);
      renderCredential(doc);
      setStatus(doc.created ? '意外产生了新凭证' : '同批重跑：凭证号不变，登记簿不新增');
    } catch (err) {
      setStatus(err.message, true);
    }
  });

  async function queryCredential() {
    const id = (queryInput.value || '').trim();
    if (!id) { setStatus('请输入凭证号', true); return; }
    try {
      const resp = await fetch(api + '/credentials/' + encodeURIComponent(id));
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.message || ('查询失败 ' + resp.status));
      renderCredential(data);
      setStatus('已查询到凭证');
    } catch (err) {
      setStatus(err.message, true);
    }
  }
  fetchBtn.addEventListener('click', queryCredential);
  queryInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') queryCredential(); });
})();
