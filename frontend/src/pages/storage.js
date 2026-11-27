import {heading, panel} from '../components/common/heading.js';
import {records} from '../components/common/records.js';
import {storageModeLabels, storageModeHints} from '../constants/workflow.js';
import {topic} from '../constants/project.js';
import {esc} from '../utils/dom.js';

// 按状态机给出当前可执行的切换动作；主操作用默认实心按钮，回退用 secondary。
const NEXT_STEPS = {
  legacy: [{mode:'dual', label:'进入双写（新旧并行）', kind:''}],
  dual: [{mode:'new', label:'核对一致，停用旧数据', kind:''},
         {mode:'legacy', label:'试切换失败，退回旧存法', kind:'secondary'}],
  new: [{mode:'legacy', label:'退回旧存法', kind:'secondary'}],
};

export function storagePage(state) {
  const status = state.storage || {mode:'legacy', total_cases:0, archived_cases:0, pending_cases:0};
  const role = state.session.role;
  const isOperator = role === 'operator';
  const isReviewer = role === 'reviewer';
  const pending = status.pending_cases;
  const coverage = status.total_cases
    ? Math.round(status.archived_cases / status.total_cases * 100) : 100;

  const overview = panel('当前存法与覆盖', `
    <dl class="storage-meta">
      <dt>存法状态</dt><dd><strong>${esc(storageModeLabels[status.mode] || status.mode)}</strong></dd>
      <dt>档案总数</dt><dd>${esc(status.total_cases)}</dd>
      <dt>已拆分明细</dt><dd>${esc(status.archived_cases)}</dd>
      <dt>待回填</dt><dd>${esc(pending)}</dd>
      <dt>回填进度</dt><dd>${coverage}%</dd>
    </dl>
    <p class="note">${esc(storageModeHints[status.mode] || '')}</p>`);

  const backfill = panel('第一步 · 幂等回填', `
    <p class="note">把旧 JSON 档案拆成菜单行、配方、原料、投料关系写入明细表。中断后重跑自动跳过已入库档案，同一档案不会重复入库。</p>
    ${isOperator
      ? `<form id="storage-backfill"><button type="submit" ${pending===0?'disabled':''}>${pending===0?'已全部回填':'回填历史档案'}</button></form>
         <p id="backfill-result" class="note" role="status"></p>`
      : '<p class="note">回填由经办员执行。</p>'}`);

  const verify = panel('第二步 · 双存核对', `
    <p class="note">同一档案分别用旧 JSON 与拆分明细展算，核对配方路径与建议包数完全一致后才可停用旧数据。</p>
    ${isReviewer
      ? `<form id="storage-verify"><button type="submit" ${status.archived_cases===0?'disabled':''}>核对两种存法</button></form>
         <div id="verify-result" role="status"></div>`
      : '<p class="note">核对由复核员执行。</p>'}`);

  const switches = (NEXT_STEPS[status.mode] || []).map(step => `
    <form class="switch-form" data-mode="${esc(step.mode)}">
      <button class="${step.kind}" type="submit" ${isReviewer?'':'disabled'}>${esc(step.label)}</button>
    </form>`).join('');
  const switchPanel = panel('第三步 · 存法切换', `
    <p class="note">切换全程保留旧表：退回旧存法后，试用期间录的新档按原编号仍可查到、可展算，排队任务按提交时固化的输入出备料单。</p>
    ${switches || ''}
    ${!isReviewer ? '<p class="note">存法切换由复核员执行。</p>' : ''}
    <p id="switch-result" class="note" role="status"></p>`);

  const audit = state.audit.filter(x => ['storage_mode', 'backfill'].includes(x.action));
  return `${heading(topic.modules[4], '菜单、配方、投料关系与原料拆分存储的迁移控制台', '')}
    ${overview}
    <div class="spread"><section>${backfill}${verify}</section><aside class="brief">${switchPanel}</aside></div>
    ${audit.length ? panel('迁移操作记录', records(
      ['操作者', '操作', '内容', '时间'],
      audit.map(x => [esc(x.actor), esc(x.action === 'backfill' ? '回填' : '存法切换'),
                      esc(x.reference), esc(x.created_at)]))) : ''}`;
}

export function bindStorage(api, refresh, fail) {
  const show = (id, text, ok=true) => {
    const el = document.getElementById(id);
    if (el) { el.textContent = text; el.className = ok ? 'note success' : 'note error'; }
  };
  document.getElementById('storage-backfill')?.addEventListener('submit', async event => {
    event.preventDefault();
    try {
      const result = await api('/storage/backfill', {method:'POST'});
      show('backfill-result',
        `本次新拆 ${result.migrated.length} 份，跳过已入库 ${result.skipped.length} 份，累计覆盖 ${result.archived_cases}/${result.total_cases}。`);
      await refresh();
    } catch (error) { fail(error); }
  });
  document.getElementById('storage-verify')?.addEventListener('submit', async event => {
    event.preventDefault();
    try {
      const result = await api('/storage/verify', {method:'POST'});
      const box = document.getElementById('verify-result');
      if (box) {
        box.innerHTML = result.matched
          ? `<p class="note success">核对通过：${result.checked_cases} 份档案的配方路径与建议包数完全一致，可以停用旧数据。</p>`
          : `<p class="note error">核对未通过，差异档案：${result.failed_cases.join('、')}。请保持双写并修正后重试。</p>`;
      }
    } catch (error) { fail(error); }
  });
  document.querySelectorAll('.switch-form').forEach(form => {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      try {
        const result = await api('/storage/mode', {
          method:'POST', data:{mode: form.dataset.mode}});
        show('switch-result', `已切换为：${storageModeLabels[result.current] || result.current}`);
        await refresh();
      } catch (error) { fail(error); }
    });
  });
}
