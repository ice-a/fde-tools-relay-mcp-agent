'use strict';
const $ = id => document.getElementById(id);
const labels = {pending:'待认领',awaiting_primary:'工作中',delegated:'待审阅',completed:'已完成',failed:'失败',aborted:'已中止'};
const roleNames = {'static-analysis':'静态分析','dynamic-analysis':'动态分析','protocol-analysis':'协议与算法',implementation:'代码实现',verification:'独立验证',coordinator:'协调与整合'};
let board = {sessions:[]}, selected = '', filter = 'all', busy = false;
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const number = value => new Intl.NumberFormat('zh-CN').format(value);
const known = value => typeof value === 'number' && Number.isFinite(value);
const time = value => value ? new Date(value).toLocaleTimeString('zh-CN',{hour12:false}) : '未上报';
const isStale = s => s.status === 'awaiting_primary' && s.lease_expires_at && Date.now()/1000 >= s.lease_expires_at;
const active = s => ['awaiting_primary','delegated'].includes(s.status) && !isStale(s);
function costText(usage) { return known(usage?.cost) && usage?.currency ? `${usage.currency} ${number(usage.cost)}` : '未上报'; }
function tokenText(usage) { return known(usage?.input_tokens) || known(usage?.output_tokens) ? `${known(usage.input_tokens)?number(usage.input_tokens):'—'} in / ${known(usage.output_tokens)?number(usage.output_tokens):'—'} out` : '未上报'; }
function setFilter(value) { filter=value; document.querySelectorAll('[data-filter]').forEach(b=>{b.classList.toggle('selected',b.dataset.filter===filter); b.setAttribute('aria-pressed',String(b.dataset.filter===filter));}); renderSession(); }
function choose(id) { selected=id; $('session').value=id; try{localStorage.setItem('relay-session',id);}catch{} render(); }
function render() {
  const sessions=board.sessions;
  if (!sessions.some(s=>s.session_id===selected)) selected=sessions[0]?.session_id||'';
  $('session-count').textContent=sessions.length;
  $('session').innerHTML=sessions.length?sessions.map(s=>`<option value="${esc(s.session_id)}">${esc(s.task)}</option>`).join(''):'<option value="">暂无会话</option>';
  $('session').value=selected;
  $('sessions').innerHTML=sessions.map(s=>`<button class="session-item ${s.session_id===selected?'active':''}" data-session="${esc(s.session_id)}"><span class="session-name">${esc(s.task)}</span><small><span>${esc(s.session_id)}</span><span>${s.steps.filter(x=>x.status==='completed').length}/${s.steps.length}</span></small></button>`).join('');
  $('sessions').querySelectorAll('button').forEach(b=>b.addEventListener('click',()=>choose(b.dataset.session)));
  renderSession();
}
function renderSession() {
  const session=board.sessions.find(s=>s.session_id===selected), steps=session?.steps||[];
  const complete=steps.filter(s=>s.status==='completed').length;
  $('subtitle').textContent=session?.task||'观察每个 agent 的任务、进度与实际用量。';
  $('mode').textContent=session?.execution_mode==='parallel'?'PARALLEL':session?'SEQUENTIAL':'NO SESSION';
  $('m-complete').textContent=steps.length?`${complete} / ${steps.length}`:'—';
  $('m-progress').textContent=steps.length?`平均进度 ${Math.floor(steps.reduce((a,s)=>a+s.progress_percent,0)/steps.length)}% · ${session.state}`:'等待 MCP 客户端创建任务';
  $('m-active').textContent=steps.length?new Set(steps.filter(active).map(s=>s.owner||'primary')).size:'—';
  $('m-active-note').textContent=steps.some(isStale)?`${steps.filter(isStale).length} 个步骤租约已到期`:'按当前有效认领计算';
  let total=0, reported=0, fees=Object.create(null);
  for(const step of steps) {
    let has=false;
    for(const usage of [step.usage,step.backup_usage]) {
      if(!usage) continue;
      for(const key of ['input_tokens','output_tokens']) if(known(usage[key])){total+=usage[key];has=true;}
      if(known(usage.cost)&&usage.currency) fees[usage.currency]=(fees[usage.currency]||0)+usage.cost;
    }
    if(has) reported++;
  }
  $('m-tokens').textContent=reported?number(total):'—';
  $('m-token-note').textContent=`${reported} / ${steps.length} 个步骤有用量 · 可能不完整`;
  $('m-cost').textContent=Object.keys(fees).length?Object.entries(fees).map(([currency,value])=>`${currency} ${number(value)}`).join(' + '):'—';
  $('m-cost-note').textContent=`${steps.filter(s=>known(s.usage?.cost)).length} / ${steps.length} 个步骤已报费用`;
  $('count-all').textContent=steps.length;
  const search=$('search').value.toLowerCase().trim();
  const visible=steps.filter(s=>(filter==='all'||filter==='active'&&active(s)||filter==='pending'&&(s.status==='pending'||isStale(s))||s.status===filter)&&[s.goal,s.owner,s.role,s.model].some(x=>String(x||'').toLowerCase().includes(search)));
  $('steps').innerHTML=visible.length?visible.map(stepHTML).join(''):steps.length?'<div class="empty"><strong>没有匹配的任务</strong>尝试切换筛选条件或清空搜索。</div>':'<div class="empty"><strong>工作台已就绪，等待任务进入</strong>在连接了 Relay MCP 的工具中创建并行会话，任务会自动出现在这里。<code>start_session(execution_mode="parallel", …)</code></div>';
  $('activity').innerHTML=[...steps].filter(s=>s.updated_at).sort((a,b)=>b.updated_at.localeCompare(a.updated_at)).slice(0,7).map(s=>`<div class="activity-item"><time>${esc(time(s.updated_at))}</time><strong>${esc(s.owner||s.role||s.step_id)}</strong><p>${esc(s.progress_message||labels[s.status]||s.status)}</p></div>`).join('')||'<p class="panel-note">还没有 agent 上报状态。</p>';
  $('footer-note').textContent=session?`会话 ${session.session_id} · ${session.state}${session.terminal_reason?' · '+session.terminal_reason:''}`:'此界面不展示任务输入或结果正文';
}
function stepHTML(s) {
  const stale=isStale(s), state=stale?'租约到期':labels[s.status]||s.status;
  const badge=stale?'stale':s.status==='completed'?'done':active(s)?'running':['failed','aborted'].includes(s.status)?'failed':'';
  const source=s.usage?.source==='agent_reported'?'客户端上报':'等待上报';
  return `<article class="step ${stale?'is-stale':active(s)?'is-active':''}"><div class="step-header"><div><div class="step-kicker"><span>${String(s.index+1).padStart(2,'0')} / ${esc(s.step_id)}</span><span>${esc(roleNames[s.role]||s.role||'未指定角色')}</span></div><h3>${esc(s.goal)}</h3></div><span class="badge ${badge}">${state}</span></div><div class="identity"><span class="avatar">${esc((s.owner||'?').slice(0,2).toUpperCase())}</span><span class="agent-name">${esc(s.owner||'等待 Agent 认领')}</span><span class="model">${esc(s.model||'模型未上报')}</span></div><div class="progress-row"><progress max="100" value="${s.progress_percent}" aria-label="${esc(s.goal)} 完成百分比"></progress><span>${s.progress_percent}%</span></div><p class="step-message">${esc(stale?'心跳已过期，等待客户端重新认领。':s.progress_message||'等待客户端上报当前动作。')}</p><div class="step-bottom"><span>TOKENS <b>${esc(tokenText(s.usage))}</b></span><span>COST <b>${esc(costText(s.usage))}</b></span><span>${source}</span></div>${s.backup_usage?.calls?`<div class="step-extra">备选 ${esc(s.backup_usage.model)} · ${esc(tokenText(s.backup_usage))} · ${esc(s.backup_usage.source)} · ${s.backup_usage.calls} 次调用</div>`:''}${s.depends_on?.length?`<div class="step-extra">依赖 ${s.depends_on.map(esc).join(' → ')}</div>`:''}${s.write_paths?.length?`<div class="step-extra">写入边界 ${s.write_paths.map(esc).join(' · ')}</div>`:''}</article>`;
}
async function refresh() {
  if(busy) return; busy=true;
  try {
    const response=await fetch('/api/board',{cache:'no-store',signal:AbortSignal.timeout(8000)});
    if(!response.ok) throw new Error(`HTTP ${response.status}`);
    board=await response.json();
    $('connection').textContent='本地服务已连接'; $('connection-dot').classList.remove('error');
    $('updated').textContent=`${time(board.generated_at)} 已同步`;
    $('alert').hidden=!board.unreadable_sessions;
    $('alert').textContent=`${board.unreadable_sessions} 个会话文件暂时无法读取；其余数据正常显示。`;
    render();
  } catch(error) {
    $('connection').textContent='连接中断'; $('connection-dot').classList.add('error');
    $('alert').hidden=false; $('alert').textContent=`无法读取最新状态，当前为上次同步的数据。请检查本地服务；将自动重连。（${error.message}）`;
  } finally {busy=false;}
}
try{selected=localStorage.getItem('relay-session')||'';}catch{}
$('session').addEventListener('change',event=>choose(event.target.value));
$('search').addEventListener('input',renderSession);
document.querySelectorAll('[data-filter]').forEach(b=>b.addEventListener('click',()=>setFilter(b.dataset.filter)));
$('refresh').addEventListener('click',refresh);
$('guide-toggle').addEventListener('click',()=>{$('guide').hidden=!$('guide').hidden;});
$('guide-close').addEventListener('click',()=>{$('guide').hidden=true;});
setFilter('all'); render(); refresh(); setInterval(refresh,2000);
