import {cardHead, label, note, seriesOptions} from '../components/board.js';
import {formData, handle, inlineError} from '../form.js';
import {esc, pct, shortDay} from '../format.js';
import {client, member} from '../session.js';
import {jointStates} from '../types.js';

function seriesScore(metrics, seriesId) {
  if (!metrics?.series) return null;
  return metrics.series[String(seriesId)] || null;
}

function legsTable(active, catalog) {
  return `<div class="ledger"><table class="manifest">
    <thead><tr><th scope="col">车型</th><th scope="col">申报时现用版</th><th scope="col">现用版</th>
      <th scope="col">联签试行面板</th><th scope="col">共同分差</th></tr></thead>
    <tbody>${active.legs.map(leg => {
      const score = seriesScore(active.metrics, leg.series_id);
      return `<tr><th scope="row">${esc(leg.series_code)}</th>
        <td>${leg.base_reference ? esc(leg.base_reference) : '无现行版'}</td>
        <td>${leg.switched ? label('已切换为联签版', 'issued') : leg.base_stale ? label('已更换', 'returned') : '仍为申报版'}</td>
        <td>${leg.panel_id ? `<a href="#trials?id=${leg.panel_id}">${esc(leg.panel_reference || '查看')}</a>` : '—'}</td>
        <td>${score ? `${pct(score.delta)} · 精简 ${pct(score.compact_score)} / 全项 ${pct(score.full_score)}` : '—'}</td></tr>`;
    }).join('')}</tbody></table></div>`;
}

function sharedItems(active, catalog) {
  const selected = new Set(active.items.filter(row => row.selected).map(row => row.id));
  return `<details open><summary>两种车型共用的自选项</summary><ul class="plain-list">
    ${catalog.map(measure => `<li>${esc(measure.code)} ${esc(measure.label)} ${selected.has(measure.id) ? label('共同保留', 'kept') : label('不并看', 'omitted')}${measure.locked ? ' ' + label('目录锁定', 'locked') : ''}</li>`).join('')}
  </ul></details>`;
}

function foldDetails(active) {
  const legs = active.metrics?.series || {};
  return Object.entries(legs).map(([seriesId, score]) => {
    const code = active.legs.find(leg => String(leg.series_id) === seriesId)?.series_code || seriesId;
    return `<details><summary>${esc(code)} 按日期留组三折</summary><ul>
      ${(score.folds || []).map(row => `<li>${(row.held_days || []).map(shortDay).map(esc).join('、')} → ${pct(row.compact)}</li>`).join('')}
    </ul></details>`;
  }).join('');
}

function detail(active, catalog, role) {
  if (!active) return note('尚未创建联签候选。记录岗可在右侧提交。');
  const metrics = active.metrics;
  return `<article class="rank-sheet" data-joint="${active.id}">
    <header><div><p class="code">${esc(active.reference)}</p><h2>${esc(active.title)}</h2></div>${label(jointStates[active.state] || active.state, active.state)}</header>
    <p>采样截止 ${esc(active.cutoff_day)} · 共同预算 ${active.budget} 项</p>
    <p>${esc(active.explanation || '正在按共同预算核算两种车型。')}</p>
    ${metrics ? `<dl class="scoreline">
      <div><dt>共同预算组合</dt><dd>${metrics.combinations ?? '—'}</dd></div>
      <div><dt>两侧最差分差</dt><dd>${pct(metrics.worst_delta || 0)}</dd></div>
      <div><dt>搭配结果</dt><dd>${metrics.eligible ? '两侧均达标' : '无达标搭配'}</dd></div>
    </dl>
    <p class="sub">判定要求：两种车型各自按日期留组的分差都不超过 0.15。任一侧找不到达标搭配即整体退回，不单独切换一边。</p>` : ''}
    ${legsTable(active, catalog)}
    ${active.items.length ? sharedItems(active, catalog) : ''}
    ${metrics ? foldDetails(active) : ''}
    ${active.state === 'trial' && role === 'supervisor' ? `<form id="joint-issue-form">
      <label class="check"><input type="checkbox" name="confirm" required>两边同日切换，失败则都不换</label>
      <button type="submit">联签切换两侧影子版</button>${inlineError}</form>` : ''}
    ${active.state === 'trial' ? `<p class="sub">两边各自完成早、晚班复核后，才能整对切换。签发时会再核对两边现用版仍是申报时版本。</p>` : ''}
  </article>`;
}

export async function jointsPage(root, ctx) {
  const [{measures, series}, joints] = await Promise.all([client().catalog(), client().joints()]);
  const id = Number(ctx.query.get('id'));
  const active = joints.find(row => row.id === id) || joints[0];
  const role = member().role;
  root.innerHTML = `${cardHead('联签候选', '两种车型共用剪片工位：按共同预算挑同一套自选项，各自与全项基线比较分差。')}
    <div class="ranking-layout">
      <nav class="panel-list" aria-label="联签候选"><button id="refresh" type="button" class="subtle">刷新计算结果</button>
        ${joints.map(row => `<a href="#joints?id=${row.id}" class="${row === active ? 'chosen' : ''}"><strong>${esc(row.reference)}</strong>
          <small>${esc(jointStates[row.state] || row.state)}</small></a>`).join('')}
      </nav>
      ${detail(active, measures, role)}
      ${role === 'technician' ? `<aside class="entry"><h2>联签试行单</h2><form id="joint-form">
        <label>车型一<select name="series_a_id">${seriesOptions(series, series[0]?.id)}</select></label>
        <label>车型二<select name="series_b_id">${seriesOptions(series, series[1]?.id)}</select></label>
        <label>名称<input name="title" placeholder="共用剪片工位联签试行" required minlength="4"></label>
        <label>训练截止日<input type="date" name="cutoff_day" value="2026-11-18" required></label>
        <label>共同自选项保留数<input type="number" name="budget" min="1" max="5" value="2" required></label>
        <button type="submit">提交共同预算分析</button>${inlineError}</form></aside>` : ''}
    </div>`;
  root.querySelector('#refresh').onclick = () => ctx.refresh();
  handle(root.querySelector('#joint-form'), async form => {
    const data = formData(form, ['series_a_id', 'series_b_id', 'budget']);
    const row = await client().proposeJoint(data);
    ctx.flash(`联签候选 ${row.reference} 已排队。`);
    location.hash = `joints?id=${row.id}`;
  });
  handle(root.querySelector('#joint-issue-form'), async form => {
    const row = await client().issueJoint(active.id, form.elements.confirm.checked);
    ctx.refresh(`已联签切换 ${row.reference}。`);
  });
}
