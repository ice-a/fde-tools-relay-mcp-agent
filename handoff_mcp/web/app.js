'use strict';
const $ = id => document.getElementById(id);
const labels = {pending:'待认领', awaiting_primary:'工作中', delegated:'待审阅', completed:'已完成', failed:'失败', aborted:'已中止'};
const roles = {'static-analysis':'静态分析', 'dynamic-analysis':'动态分析', 'protocol-analysis':'协议与算法', implementation:'代码实现', verification:'独立验证', coordinator:'协调与整合'};
const formatter = new Intl.NumberFormat('zh-CN');
const number = value => formatter.format(value);
const known = Number.isFinite;
const time = value => new Date(value).toLocaleTimeString('zh-CN', {hour12:false});
const isStale = s => s.status === 'awaiting_primary' && s.lease_expires_at != null && Date.now() / 1000 >= s.lease_expires_at;
const active = s => ['awaiting_primary', 'delegated'].includes(s.status) && !isStale(s);
let board = {sessions:[]}, selected = '', filter = 'all', busy = false;

function text(node, value) {
  const content = String(value);
  if (node.textContent !== content) node.textContent = content;
}
function hide(node, hidden) {
  if (node.hidden !== hidden) node.hidden = hidden;
}
function clone(id) {
  return $(id + '-template').content.firstElementChild.cloneNode(true);
}

// Keep elements attached across polls, including when a different row changes.
function reconcile(parent, rows, keyFor, create, update) {
  const existing = new Map(Array.from(parent.children, node => [node.dataset.key, node]));
  let cursor = parent.firstElementChild;
  for (const row of rows) {
    const key = keyFor(row);
    const node = existing.get(key) || create();
    if (node.dataset.key !== key) node.dataset.key = key;
    update(node, row);
    if (node !== cursor) {
      if (node.parentNode === parent && parent.moveBefore) parent.moveBefore(node, cursor);
      else {
        const focused = node.contains(document.activeElement) ? document.activeElement : null;
        parent.insertBefore(node, cursor);
        if (focused) focused.focus({preventScroll:true});
      }
    }
    cursor = node.nextElementSibling;
    existing.delete(key);
  }
  for (const node of existing.values()) node.remove();
}

function costText(usage) {
  return known(usage?.cost) && usage.currency ? usage.currency + ' ' + number(usage.cost) : '未上报';
}
function tokenText(usage) {
  if (!known(usage?.input_tokens) && !known(usage?.output_tokens)) return '未上报';
  return (known(usage.input_tokens) ? number(usage.input_tokens) : '—') + ' in / ' +
         (known(usage.output_tokens) ? number(usage.output_tokens) : '—') + ' out';
}
function setFilter(value) {
  filter = value;
  document.querySelectorAll('[data-filter]').forEach(button => {
    button.classList.toggle('selected', button.dataset.filter === filter);
    button.setAttribute('aria-pressed', String(button.dataset.filter === filter));
  });
  renderSession();
}
function choose(id) {
  selected = id;
  try { localStorage.setItem('relay-session', id); } catch {}
  render();
}
function render() {
  const sessions = board.sessions;
  if (!sessions.some(s => s.session_id === selected)) selected = sessions[0]?.session_id || '';
  text($('session-count'), sessions.length);
  const key = s => s.session_id;
  reconcile($('session'), sessions.length ? sessions : [{session_id:'', task:'暂无会话'}], key,
    () => document.createElement('option'), (node, session) => {
      if (node.value !== session.session_id || !node.hasAttribute('value')) node.value = session.session_id;
      text(node, session.task);
    });
  if ($('session').value !== selected) $('session').value = selected;
  reconcile($('sessions'), sessions, key, () => clone('session'), (node, session) => {
    node.classList.toggle('active', session.session_id === selected);
    text(node.querySelector('.session-name'), session.task);
    text(node.querySelector('small span'), session.session_id);
    text(node.querySelector('small span:last-child'), session.steps.filter(s => s.status === 'completed').length + '/' + session.steps.length);
  });
  renderSession();
}
function renderMetrics(steps, session) {
  const complete = steps.filter(s => s.status === 'completed').length;
  text($('m-complete'), steps.length ? complete + ' / ' + steps.length : '—');
  const average = Math.floor(steps.reduce((a, s) => a + s.progress_percent, 0) / steps.length);
  text($('m-progress'), steps.length ? '平均进度 ' + average + '% · ' + session.state : '等待 MCP 客户端创建任务');
  text($('m-active'), steps.length ? new Set(steps.filter(active).map(s => s.owner || 'primary')).size : '—');
  const stale = steps.filter(isStale).length;
  text($('m-active-note'), stale ? stale + ' 个步骤租约已到期' : '按当前有效认领计算');
  let total = 0, reported = 0, priced = 0;
  const fees = new Map();
  for (const step of steps) {
    let hasTokens = false, hasCost = false;
    for (const usage of [step.usage, step.backup_usage]) {
      if (!usage) continue;
      for (const key of ['input_tokens', 'output_tokens']) {
        if (known(usage[key])) { total += usage[key]; hasTokens = true; }
      }
      if (known(usage.cost) && usage.currency) {
        fees.set(usage.currency, (fees.get(usage.currency) || 0) + usage.cost);
        hasCost = true;
      }
    }
    if (hasTokens) reported++;
    if (hasCost) priced++;
  }
  text($('m-tokens'), reported ? number(total) : '—');
  text($('m-token-note'), reported + ' / ' + steps.length + ' 个步骤有用量 · 可能不完整');
  text($('m-cost'), fees.size ? Array.from(fees, ([unit, value]) => unit + ' ' + number(value)).join(' + ') : '—');
  text($('m-cost-note'), priced + ' / ' + steps.length + ' 个步骤已报费用');
}
function updateStep(node, s) {
  const el = selector => node.querySelector(selector);
  const stale = isStale(s);
  node.classList.toggle('is-stale', Boolean(stale));
  node.classList.toggle('is-active', active(s));
  text(el('.step-kicker span'), String(s.index + 1).padStart(2, '0') + ' / ' + s.step_id);
  text(el('.step-kicker span:last-child'), roles[s.role] || s.role || '未指定角色');
  text(el('h3'), s.goal);
  const badge = el('.badge');
  const state = stale ? 'stale' : s.status === 'completed' ? 'done' : active(s) ? 'running' : ['failed','aborted'].includes(s.status) ? 'failed' : '';
  const classes = state ? 'badge ' + state : 'badge';
  if (badge.className !== classes) badge.className = classes;
  text(badge, stale ? '租约到期' : labels[s.status] || s.status);
  text(el('.avatar'), (s.owner || '?').slice(0,2).toUpperCase());
  text(el('.agent-name'), s.owner || '等待 Agent 认领');
  text(el('.model'), s.model || '模型未上报');
  const progress = el('progress');
  if (progress.getAttribute('value') !== String(s.progress_percent)) progress.value = s.progress_percent;
  const label = s.goal + ' 完成百分比';
  if (progress.getAttribute('aria-label') !== label) progress.setAttribute('aria-label', label);
  text(el('.progress-row span'), s.progress_percent + '%');
  text(el('.step-message'), stale ? '心跳已过期，等待客户端重新认领。' : s.progress_message || '等待客户端上报当前动作。');
  text(el('.step-bottom b'), tokenText(s.usage));
  text(el('.step-bottom span:nth-child(2) b'), costText(s.usage));
  text(el('.step-bottom span:last-child'), s.usage?.source === 'agent_reported' ? '客户端上报' : '等待上报');
  const backup = s.backup_usage;
  for (const [selector, detail] of [
    ['.backup', backup?.calls && ['备选 ' + backup.model, tokenText(backup), backup.source, backup.calls + ' 次调用'].join(' · ')],
    ['.dependencies', s.depends_on?.length && '依赖 ' + s.depends_on.join(' → ')],
    ['.paths', s.write_paths?.length && '写入边界 ' + s.write_paths.join(' · ')]
  ]) {
    const field = el(selector);
    hide(field, !detail);
    if (detail) text(field, detail);
  }
}
function matchesFilter(step) {
  if (filter === 'all') return true;
  if (filter === 'active') return active(step);
  if (filter === 'pending') return step.status === 'pending' || isStale(step);
  return step.status === filter;
}
function renderSession() {
  const session = board.sessions.find(s => s.session_id === selected), steps = session?.steps || [];
  text($('subtitle'), session?.task || '观察每个 agent 的任务、进度与实际用量。');
  text($('mode'), session ? session.execution_mode.toUpperCase() : 'NO SESSION');
  renderMetrics(steps, session);
  text($('count-all'), steps.length);
  const search = $('search').value.toLowerCase().trim();
  const visible = steps.filter(s => matchesFilter(s) && [s.goal, s.owner, s.role, s.model].some(x => String(x || '').toLowerCase().includes(search)));
  const key = s => JSON.stringify([selected, s.step_id]);
  reconcile($('steps'), visible, key, () => clone('step'), updateStep);
  hide($('empty-board'), steps.length > 0);
  hide($('empty-filter'), !steps.length || visible.length > 0);
  const recent = steps.filter(s => s.updated_at).sort((a, b) => b.updated_at.localeCompare(a.updated_at)).slice(0, 7);
  reconcile($('activity'), recent, key, () => clone('activity'), (node, s) => {
    text(node.querySelector('time'), time(s.updated_at));
    text(node.querySelector('strong'), s.owner || s.role || s.step_id);
    text(node.querySelector('p'), s.progress_message || labels[s.status] || s.status);
  });
  hide($('empty-activity'), recent.length > 0);
  text($('footer-note'), session ? '会话 ' + session.session_id + ' · ' + session.state + (session.terminal_reason ? ' · ' + session.terminal_reason : '') : '此界面不展示任务输入或结果正文');
}
async function refresh() {
  if (busy) return;
  busy = true;
  try {
    const response = await fetch('/api/board', {cache:'no-store', signal:AbortSignal.timeout(8000)});
    if (!response.ok) throw new Error('HTTP ' + response.status);
    board = await response.json();
    text($('connection'), '本地服务已连接');
    $('connection-dot').classList.remove('error');
    text($('updated'), time(board.generated_at) + ' 已同步');
    hide($('alert'), !board.unreadable_sessions);
    if (board.unreadable_sessions) text($('alert'), board.unreadable_sessions + ' 个会话文件暂时无法读取。');
    render();
  } catch (error) {
    text($('connection'), '连接中断');
    $('connection-dot').classList.add('error');
    hide($('alert'), false);
    text($('alert'), '无法读取最新状态，当前为上次同步的数据。将自动重连。（' + error.message + '）');
    renderSession(); // The lease clock still advances while offline.
  } finally { busy = false; }
}
try { selected = localStorage.getItem('relay-session') || ''; } catch {}
$('session').addEventListener('change', event => choose(event.target.value));
$('sessions').addEventListener('click', event => {
  const button = event.target.closest('button[data-key]');
  if (button) choose(button.dataset.key);
});
$('search').addEventListener('input', renderSession);
document.querySelectorAll('[data-filter]').forEach(b => b.addEventListener('click', () => setFilter(b.dataset.filter)));
$('refresh').addEventListener('click', refresh);
$('guide-toggle').addEventListener('click', () => { $('guide').hidden = !$('guide').hidden; });
$('guide-close').addEventListener('click', () => { $('guide').hidden = true; });
setFilter('all');
refresh();
setInterval(refresh, 2000);
