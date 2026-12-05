'use strict';

const byId = id => document.getElementById(id);
const pageParams = new URLSearchParams(location.search);
const statusNames = {draft:'草稿', documented:'文档记载', verified:'项目已验证', archived:'已归档'};
const fieldNames = {title:'标题', source_url:'来源链接', group:'分组', archived:'归档状态', status:'记忆状态', citations:'引用', evidence:'验证证据', aliases:'检索别名', applicability:'适用条件', conflicts:'冲突记录'};
let catalog = [], item, searchRequest = 0, csrfToken, submitManagement;
const limit = Math.min(100, Math.max(1, Math.floor(Number(pageParams.get('limit'))) || 20));
const requestedOffset = Number(pageParams.get('offset'));
let offset = Number.isSafeInteger(requestedOffset) && requestedOffset >= 0 ? requestedOffset : 0;
let nextOffset = null;

function element(tag, content) {
  const node = document.createElement(tag);
  node.textContent = content;
  return node;
}
function link(href, title) {
  const node = element('a', title);
  node.href = href;
  return node;
}
function options(id, choices, selected) {
  const select = byId(id);
  select.replaceChildren(...choices.map(([value, label]) => new Option(label, value)));
  select.value = String(selected);
}
function libraryUrl(params) {
  return '/library?' + params.toString();
}
function listParams() {
  const params = new URLSearchParams({project:byId('project').value});
  const checked = byId('groups').querySelectorAll('input:checked');
  for (const input of checked) params.append('group', input.value);
  for (const input of byId('public-groups').querySelectorAll('input:checked')) params.append('public_group', input.value);
  if (!checked.length) params.append('group', '');
  if (byId('query').value.trim()) params.set('q', byId('query').value.trim());
  if (byId('kind').value !== 'all') params.set('kind', byId('kind').value);
  if (byId('inactive').checked) params.set('include_inactive', 'true');
  if (limit !== 20) params.set('limit', String(limit));
  if (offset) params.set('offset', String(offset));
  return params;
}
function itemUrl(artifact, section, base) {
  const params = listParams();
  params.set('artifact', artifact);
  if (section) params.set('section', section);
  if (base) params.set('base', base);
  return libraryUrl(params);
}
async function request(path, params = new URLSearchParams()) {
  const response = await fetch('/api/library/' + path + '?' + params, {cache:'no-store'});
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json();
}
function showError(message, error) {
  byId('library-alert').textContent = message + '（' + error.message + '）';
  byId('library-alert').hidden = false;
  byId('result-status').textContent = '';
}
function showGroups(preselected) {
  const names = catalog.filter(row => row.project === byId('project').value).map(row => row.group);
  const selected = preselected.length ? preselected : names.slice(0, 1);
  byId('groups').replaceChildren(...names.map(name => {
    const label = document.createElement('label');
    label.className = 'group-option';
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.value = name;
    input.checked = selected.includes(name);
    label.append(input, name);
    return label;
  }));
  const publicChoices = catalog.filter(row => row.public && row.project !== byId('project').value);
  byId('public-scope').hidden = !publicChoices.length;
  byId('public-groups').replaceChildren(...publicChoices.map(row => {
    const label = element('label', '');
    label.className = 'group-option';
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.value = JSON.stringify({project:row.project, group:row.group});
    input.checked = pageParams.getAll('public_group').includes(input.value)
      || (item?.public_groups || []).some(scope => scope.project === row.project && scope.group === row.group);
    label.append(input, row.project + ' / ' + row.group);
    return label;
  }));
}
function itemDescription(row) {
  const parts = [row.kind === 'memory' ? '记忆' : '文档', row.group, 'v' + row.version];
  if (row.status) parts.push(statusNames[row.status] || row.status);
  if (row.stale) parts.push('待复核');
  if (row.archived) parts.push('已归档');
  if (row.conflicts?.length) parts.push('存在待复核冲突');
  if (row.source_unavailable) parts.push('来源已归档或共享范围变更');
  return parts.join(' · ');
}
async function showResults(updateUrl = true) {
  const requestId = ++searchRequest;
  item = null;
  byId('reader').hidden = byId('back-to-results').hidden = true;
  byId('browse').hidden = false;
  byId('library-alert').hidden = true;
  byId('results').replaceChildren();
  byId('more').hidden = byId('previous').hidden = true;
  nextOffset = null;
  const params = listParams();
  if (updateUrl) history.replaceState(null, '', libraryUrl(params));
  const status = byId('result-status');
  if (!catalog.length) {
    status.textContent = '文档库尚无分组。点击「导入资料」保存第一份文档。';
    return;
  }
  if (!params.get('group') || !params.get('project')) {
    status.textContent = '选择项目和至少一个分组以查看资料。';
    return;
  }
  status.textContent = '正在查找资料…';
  byId('previous').hidden = offset === 0;
  try {
    const {results, next_offset} = await request('search', params);
    if (requestId !== searchRequest) return;
    byId('results').replaceChildren(...results.map(row => {
      const li = document.createElement('li');
      const target = link(itemUrl(row.artifact), '');
      target.append(element('small', itemDescription(row)), element('strong', row.title));
      if (row.snippet) target.append(element('p', row.snippet));
      li.append(target);
      return li;
    }));
    status.textContent = results.length ? '第 ' + (offset + 1) + '–' + (offset + results.length) + ' 条资料'
      : offset ? '此页已无资料，可返回上一页。' : '当前分组没有匹配的资料。';
    nextOffset = next_offset;
    byId('more').hidden = nextOffset == null;
  } catch (error) {
    if (requestId === searchRequest) showError('资料加载失败，请重试', error);
  }
}
function referenceList(id, rows, makeNode) {
  byId(id).replaceChildren(...rows.map(row => {
    const li = document.createElement('li');
    li.append(makeNode(row));
    return li;
  }));
}
function showComparison(row) {
  const comparison = row.comparison;
  const split = comparison?.format === 'side_by_side';
  byId('reading-pane').classList.toggle('split', split);
  byId('old-pane').hidden = byId('new-label').hidden = !split;
  byId('comparison-label').hidden = !comparison;
  const metadata = comparison?.metadata_changes || [];
  byId('metadata-diff').hidden = !metadata.length;
  byId('metadata-diff').replaceChildren(...metadata.flatMap(change => [
    element('dt', fieldNames[change.field] || change.field),
    element('dd', JSON.stringify(change.before) + ' → ' + JSON.stringify(change.after))
  ]));
  if (comparison) {
    const label = 'v' + comparison.base_version + ' → v' + row.version;
    byId('comparison-label').textContent = label + (split ? ' · 全文对照' : ' · 逐行差异');
  }
  if (split) {
    byId('old-label').textContent = 'v' + comparison.base_version;
    byId('new-label').textContent = 'v' + row.version;
    byId('old-text').textContent = comparison.before;
  }
  const raw = comparison?.format === 'unified' || byId('raw-markdown').checked || split;
  byId('record-text').classList.toggle('rendered', !raw);
  if (raw) byId('record-text').textContent = comparison?.format === 'unified'
    ? comparison.diff || '两个版本的正文相同。' : row.markdown;
  else byId('record-text').replaceChildren(renderMarkdown(row.markdown));
}
function showItem(row) {
  byId('browse').hidden = true;
  byId('reader').hidden = byId('back-to-results').hidden = false;
  byId('back-to-results').href = libraryUrl(listParams());
  document.title = row.title + ' / Relay 文档库';
  byId('record-title').textContent = row.title;
  byId('record-scope').textContent = row.project + ' / ' + itemDescription(row);
  const source = byId('record-source');
  source.hidden = !row.source_url;
  if (row.source_url) {
    source.textContent = '来源 ';
    try {
      const url = new URL(row.source_url);
      if (!['http:', 'https:'].includes(url.protocol)) throw new Error();
      const target = link(url.href, row.source_url);
      target.rel = 'noreferrer';
      target.target = '_blank';
      source.append(target);
    } catch { source.append(row.source_url); }
  }
  const versions = [...row.versions].sort((a, b) => b - a).map(v => [v, 'v' + v]);
  options('version', versions, row.version);
  const others = versions.filter(([v]) => v !== row.version);
  byId('base-label').hidden = !others.length;
  options('base', [['', '选择版本'], ...others], row.comparison?.base_version || '');
  const sections = row.sections || [];
  const section = pageParams.get('section') || '';
  byId('section-label').hidden = !sections.length && !section;
  options('section', [['', '全文'], ...Array.from(new Set([...sections, section].filter(Boolean)), name => [name, name])], section);
  showComparison(row);
  const documentItem = row.kind === 'document';
  byId('move-document').hidden = byId('archive-document').hidden = !documentItem;
  byId('refresh-document').hidden = !documentItem || !row.source_url;
  byId('archive-document').textContent = row.archived ? '取消归档' : '归档';
  byId('merge-memory').hidden = byId('conflict-memory').hidden = documentItem;
  const applies = row.applicability || {};
  const details = [['technologies', '适用技术'], ['versions', '版本'], ['prerequisites', '前置条件']]
    .filter(([key]) => applies[key]?.length).map(([key, name]) => name + ' ' + applies[key].join('、'));
  byId('applicability').hidden = !details.length;
  byId('applicability').textContent = details.join(' · ');
  const citations = row.citations || [];
  byId('citation-panel').hidden = !citations.length;
  referenceList('citations', citations, citation => {
    const artifact = 'relay:document:' + citation.document_id + ':' + citation.version;
    const label = (citation.section || '全文') + ' · ' + citation.document_id.slice(0, 8) + ' · v' + citation.version;
    return link(itemUrl(artifact, citation.section), label);
  });
  const evidence = row.evidence || [];
  byId('evidence-panel').hidden = !evidence.length;
  referenceList('evidence', evidence, value => /^relay:evidence:[a-f0-9]{32}$/.test(value)
    ? link('/evidence?' + new URLSearchParams({artifact:value}), value) : document.createTextNode(value));
  referenceList('linked-steps', row.linked_steps, step =>
    link('/?' + new URLSearchParams({session:step.session_id, step:step.step_id}), step.task + ' / ' + step.goal));
  byId('no-steps').hidden = row.linked_steps.length > 0;
}
async function initialize() {
  byId('query').value = pageParams.get('q') || '';
  const selectedKind = pageParams.get('kind');
  byId('kind').value = ['document', 'memory'].includes(selectedKind) ? selectedKind : 'all';
  byId('inactive').checked = pageParams.get('include_inactive') === 'true';
  const artifact = pageParams.get('artifact');
  const itemParams = new URLSearchParams({artifact});
  for (const name of ['section', 'base']) {
    if (pageParams.get(name)) itemParams.set(name, pageParams.get(name));
  }
  if (artifact) byId('result-status').textContent = '正在读取版本…';
  try {
    const [data, snapshot] = await Promise.all([request('groups'), artifact ? request('item', itemParams) : null]);
    catalog = data.groups;
    item = snapshot;
    const projects = [...new Set(catalog.map(row => row.project))];
    const requested = pageParams.get('project');
    const project = projects.includes(requested) ? requested : snapshot?.project || (requested ? '' : projects[0]);
    options('project', projects.map(name => [name, name]), project || '');
    if (!project && projects.length) byId('project').add(new Option('选择项目', '', true, true), 0);
    if (!projects.length) byId('project').add(new Option('暂无项目', ''));
    byId('project').disabled = !projects.length;
    const groups = pageParams.getAll('group');
    showGroups(groups.length ? groups : snapshot ? [snapshot.group] : []);
    if (item) showItem(item);
    else await showResults(false);
  } catch (error) {
    showError(artifact ? '无法打开此资料版本' : '文档库加载失败', error);
    byId('back-to-results').href = '/library';
    byId('back-to-results').hidden = false;
  }
}

async function action(name, args = {}) {
  if (!csrfToken) {
    const security = await fetch('/api/security', {cache:'no-store'});
    if (!security.ok) throw new Error('无法读取管理凭证，请刷新页面');
    csrfToken = (await security.json()).csrf_token;
  }
  const response = await fetch('/api/library/action', {method:'POST', headers:{
    'Content-Type':'application/json', 'X-Relay-CSRF':csrfToken
  }, body:JSON.stringify({action:name, arguments:args})});
  const result = await response.json().catch(() => ({error:'HTTP ' + response.status}));
  if (!response.ok) throw new Error(result.error || 'HTTP ' + response.status);
  return result;
}
function selectedScope() {
  return {project:byId('project').value, group:byId('groups').querySelector('input:checked')?.value || '',
    public_groups:Array.from(byId('public-groups').querySelectorAll('input:checked'), input => JSON.parse(input.value))};
}
function formField(name, label, value = '', type = 'text', hint = '') {
  const wrapper = element('label', label);
  const control = document.createElement(type === 'textarea' ? 'textarea' : type === 'select' ? 'select' : 'input');
  control.name = name;
  control.id = 'manage-' + name;
  if (type === 'select') {
    for (const [optionValue, text] of value) control.add(new Option(text, optionValue));
  } else if (type === 'checkbox') {
    control.type = 'checkbox';
    control.checked = Boolean(value);
  } else {
    if (type !== 'textarea') control.type = type;
    if (type !== 'file') control.value = value;
  }
  wrapper.append(control);
  if (hint) wrapper.append(element('small', hint));
  byId('manage-fields').append(wrapper);
  return control;
}
function openManagement(title, submitLabel, handler, help = '') {
  byId('manage-heading').textContent = title;
  byId('manage-help').textContent = help;
  byId('manage-help').hidden = !help;
  byId('manage-fields').replaceChildren();
  byId('manage-result').replaceChildren();
  byId('manage-error').hidden = true;
  byId('manage-form').hidden = !handler;
  byId('manage-submit').textContent = submitLabel || '保存';
  submitManagement = handler;
  if (!byId('manage-dialog').open) byId('manage-dialog').showModal();
}
function formValue(name) { return byId('manage-form').elements.namedItem(name)?.value.trim() || ''; }
function markdownValue() { return byId('manage-form').elements.namedItem('markdown')?.value || ''; }
function publicScopes() { return selectedScope().public_groups; }
function lines(value) { return value.split(/\r?\n/).map(line => line.trim()).filter(Boolean); }
function jsonField(name, fallback) {
  const value = formValue(name);
  try { return value ? JSON.parse(value) : fallback; }
  catch { throw new Error(name + ' 需要有效的 JSON'); }
}
function scopeFields(project, group) {
  formField('project', '项目', project);
  formField('group', '分组', group);
}
async function saved(result) {
  if (result.memories?.length) result = result.memories[0];
  if (result.artifact) {
    location.assign('/library?' + new URLSearchParams({artifact:result.artifact}));
    return;
  }
  if (result.project && result.group) {
    location.assign('/library?' + new URLSearchParams({project:result.project, group:result.group}));
    return;
  }
  byId('manage-result').textContent = '已保存。';
  catalog = (await request('groups')).groups;
  await initialize();
}
function download(result) {
  const bytes = Uint8Array.from(atob(result.content), character => character.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], {type:'application/zip'}));
  const anchor = link(url, result.filename);
  anchor.download = result.filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  byId('manage-result').textContent = '已生成备份，共 ' + result.size + ' 字节。';
}
function memoryFields(record = {}) {
  formField('title', '标题', record.title || '');
  formField('markdown', '记忆正文', record.markdown || '', 'textarea');
  const statuses = Object.entries(statusNames);
  formField('status', '状态', statuses, 'select').value = record.status || 'draft';
  formField('citations', '文档引用', JSON.stringify(record.citations || [], null, 2), 'textarea',
    'JSON 数组，每项填写 document_id、version，可选 section。');
  formField('evidence', '验证证据', (record.evidence || []).join('\n'), 'textarea', '每行填写一项可复核证据。');
  formField('aliases', '检索别名', (record.aliases || []).join('\n'), 'textarea', '每行一项。');
  for (const [key, label] of [['technologies','适用技术'], ['versions','适用版本'], ['prerequisites','前置条件']]) {
    formField(key, label, (record.applicability?.[key] || []).join('\n'), 'textarea', '每行一项，可留空。');
  }
}
function memoryArguments() {
  return {title:formValue('title'), markdown:markdownValue(), status:formValue('status'),
    citations:jsonField('citations', []), evidence:lines(formValue('evidence')), aliases:lines(formValue('aliases')),
    applicability:Object.fromEntries(['technologies','versions','prerequisites'].map(key => [key, lines(formValue(key))])),
    public_groups:publicScopes()};
}
function renderJobs(jobs) {
  byId('manage-result').replaceChildren();
  if (!jobs.length) byId('manage-result').textContent = '当前项目暂无导入记录。';
  for (const job of jobs) {
    const row = element('section', '');
    row.className = 'job-row';
    row.append(element('strong', job.project + ' / ' + job.group));
    const counts = job.counts || {};
    row.append(element('p', job.status + ' · 成功 ' + (counts.succeeded || 0) + ' · 失败 ' + (counts.failed || 0) + ' · 总数 ' + (counts.total || 0)));
    const details = document.createElement('ul');
    for (const entry of job.items || []) {
      const li = element('li', entry.source_type === 'path' ? '本机目录条目 · ' + entry.status : entry.source + ' · ' + entry.status);
      if (entry.error) li.append(element('p', entry.error));
      if (entry.document?.artifact) li.append(link('/library?' + new URLSearchParams({artifact:entry.document.artifact}), '打开文档'));
      if (entry.status === 'failed' && entry.source_type === 'url') {
        const retryItem = element('button', '重试此条');
        retryItem.className = 'secondary-action';
        retryItem.addEventListener('click', async () => {
          retryItem.disabled = true;
          try { await action('retry_import', {job_id:job.job_id, item_ids:[entry.item_id]}); await showJobs({project:job.project}); }
          catch (error) { managementError(error); }
          finally { retryItem.disabled = false; }
        });
        li.append(' ', retryItem);
      }
      details.append(li);
    }
    row.append(details);
    if ((counts.failed || counts.pending || counts.running) && !(job.items || []).some(entry => entry.source_type === 'path')) {
      const retry = element('button', counts.failed ? '重试失败条目' : '恢复未完成条目');
      retry.className = 'secondary-action';
      retry.addEventListener('click', async () => {
        retry.disabled = true;
        try { await action('retry_import', {job_id:job.job_id}); await showJobs({project:job.project}); }
        catch (error) { managementError(error); }
        finally { retry.disabled = false; }
      });
      row.append(retry);
    }
    byId('manage-result').append(row);
  }
}
async function showJobs(scope = selectedScope()) {
  const result = await action('list_import_jobs', scope.project ? {project:scope.project} : {});
  const jobs = await Promise.all((result.jobs || []).map(job => action('read_import_job', {job_id:job.job_id})));
  renderJobs(jobs);
}
function managementError(error) {
  byId('manage-error').textContent = error.message;
  byId('manage-error').hidden = false;
}
async function manage(name) {
  const scope = selectedScope();
  if (name === 'import') {
    openManagement('导入资料', '导入', async () => {
      const args = {project:formValue('project'), group:formValue('group')};
      const urls = lines(formValue('urls'));
      const markdown = markdownValue();
      if (urls.length && markdown) throw new Error('链接和 Markdown 请选择一种来源。');
      if (urls.length) {
        byId('manage-result').textContent = '正在导入，逐条保存结果…';
        let polling = false;
        const poll = setInterval(async () => {
          if (polling || !byId('manage-dialog').open) return;
          polling = true;
          try { await showJobs(args); } catch {} finally { polling = false; }
        }, 2000);
        try {
          const job = await action('start_import', {...args, urls, renderer:formValue('renderer')});
          renderJobs([job]);
          await initialize();
        } finally { clearInterval(poll); }
      } else {
        const result = await action('import_document', {...args, markdown, title:formValue('title') || undefined});
        await saved(result);
      }
    });
    scopeFields(scope.project, scope.group);
    formField('urls', '来源链接', '', 'textarea', '每行一个公开链接。支持 HTML、Markdown 和 PDF。');
    formField('renderer', '页面提取方式', [['static','静态内容'],['dynamic','动态页面']], 'select');
    formField('title', 'Markdown 标题', '');
    formField('markdown', 'Markdown 正文', '', 'textarea');
    const capabilities = await action('import_capabilities');
    byId('manage-help').hidden = false;
    byId('manage-help').textContent = '静态页面已就绪。PDF 提取' + (capabilities.pdf?.available ? '可用' : '需要安装 pypdf 或 pdftotext')
      + '。动态页面' + (capabilities.dynamic?.available ? '可用' : '需要安装 Playwright 和 Chromium') + '。';
  } else if (name === 'edit') {
    const record = await request('item', new URLSearchParams({artifact:item.artifact}));
    openManagement('编辑 ' + record.title, '保存新版本', async () => {
      const result = record.kind === 'document'
        ? await action('update_document', {document_id:record.document_id, expected_version:record.version,
          title:formValue('title'), markdown:markdownValue(), aliases:lines(formValue('aliases'))})
        : await action('save_memory', {...memoryArguments(), project:record.project, group:record.group,
          memory_id:record.memory_id, expected_version:record.version});
      await saved(result);
    }, '编辑 v' + record.version + ' 的完整正文。版本已变化时需要重新打开最新版本。');
    if (record.kind === 'document') {
      formField('title', '标题', record.title);
      formField('markdown', 'Markdown 正文', record.markdown, 'textarea');
      formField('aliases', '检索别名', (record.aliases || []).join('\n'), 'textarea', '每行一项。');
    } else memoryFields(record);
  } else if (name === 'memory') {
    openManagement('新增记忆', '保存记忆', async () => saved(await action('save_memory', {
      project:formValue('project'), group:formValue('group'), ...memoryArguments()})));
    scopeFields(scope.project, scope.group);
    memoryFields();
  } else if (name === 'move') {
    openManagement('移动文档', '移动', async () => saved(await action('update_document', {
      document_id:item.document_id, expected_version:item.version, group:formValue('group')})),
    '历史版本引用保持可用。');
    formField('group', '目标分组', item.group);
  } else if (name === 'archive') {
    openManagement(item.archived ? '取消文档归档' : '归档文档', item.archived ? '取消归档' : '归档', async () => saved(await action('update_document', {
      document_id:item.document_id, expected_version:item.version, archived:!item.archived})),
    '文档 ' + item.title + ' 的历史版本可以继续读取。');
  } else if (name === 'refresh') {
    openManagement('刷新来源', '提取并保存新版本', async () => saved(await action('refresh_document', {
      document_id:item.document_id, expected_version:item.version, renderer:formValue('renderer')})), item.source_url);
    formField('renderer', '页面提取方式', [['static','静态内容'],['dynamic','动态页面']], 'select');
  } else if (name === 'group') {
    openManagement('管理分组', '执行', async () => {
      const operation = formValue('operation');
      const args = {project:formValue('project')};
      if (operation === 'set_search_aliases') args.aliases = jsonField('aliases', {});
      else args.group = formValue('group');
      if (operation === 'rename_group') args.new_group = formValue('new_group');
      if (['create_group','set_group_visibility'].includes(operation)) args.public = byId('manage-public').checked;
      const result = await action(operation, args);
      if (operation === 'export_group') download(result);
      else await saved(result);
    });
    const operation = formField('operation', '操作', [['create_group','创建分组'],['rename_group','修改组名'],['set_group_visibility','修改公共可见性'],['export_group','导出分组'],['set_search_aliases','设置项目同义词']], 'select');
    scopeFields(scope.project, scope.group);
    formField('new_group', '新组名');
    formField('public', '允许其他项目显式选择此公共组', false, 'checkbox');
    formField('aliases', '项目同义词', '{}', 'textarea', '填写词语到同义词列表的 JSON 对象，如 {"签名":["signature"]}。保存会替换项目已有设置。');
    const updateFields = () => {
      for (const [field, choices] of [['new_group',['rename_group']], ['public',['create_group','set_group_visibility']], ['aliases',['set_search_aliases']]]) {
        byId('manage-' + field).parentElement.hidden = !choices.includes(operation.value);
      }
      byId('manage-group').parentElement.hidden = operation.value === 'set_search_aliases';
      if (operation.value === 'set_group_visibility') byId('manage-public').checked = Boolean(catalog.find(row => row.project === formValue('project') && row.group === formValue('group'))?.public);
    };
    operation.addEventListener('change', updateFields);
    updateFields();
  } else if (name === 'backup') {
    openManagement('备份与恢复', '执行', async () => {
      const operation = formValue('operation');
      if (operation === 'backup_library') return download(await action(operation));
      const file = byId('manage-file').files[0];
      if (!file) throw new Error('请选择备份 ZIP 文件。');
      if (file.size > 24 * 1024 * 1024) throw new Error('网页支持最大 24 MiB 的备份，请通过 MCP 恢复更大的备份。');
      const bytes = new Uint8Array(await file.arrayBuffer());
      let binary = '';
      for (let start = 0; start < bytes.length; start += 32768) binary += String.fromCharCode(...bytes.subarray(start, start + 32768));
      const selectedBackup = btoa(binary);
      const preview = await action('restore_library', {content:selectedBackup, dry_run:true});
      byId('manage-result').textContent = '校验通过，共 ' + preview.item_count + ' 份资料、' + preview.file_count
        + ' 个快照文件，将新增 ' + preview.new_file_count + ' 个文件。';
      const restore = element('button', '按此校验结果恢复');
      restore.className = 'plain-action';
      restore.addEventListener('click', async () => {
        restore.disabled = true;
        try { const result = await action('restore_library', {content:selectedBackup, dry_run:false}); await saved(result); }
        catch (error) { managementError(error); restore.disabled = false; }
      });
      byId('manage-result').append(document.createElement('br'), restore);
    });
    formField('operation', '操作', [['backup_library','下载全部备份'],['restore_library','上传并校验备份']], 'select');
    formField('file', '恢复文件', '', 'file').accept = '.zip,application/zip';
  } else if (name === 'jobs') {
    openManagement('导入记录', '', null);
    await showJobs();
    const refresh = element('button', '刷新导入状态');
    refresh.className = 'secondary-action';
    refresh.addEventListener('click', () => showJobs().catch(managementError));
    byId('manage-help').replaceChildren(refresh);
    byId('manage-help').hidden = false;
  } else if (name === 'review') {
    openManagement('待复核资料', '', null);
    const groups = Array.from(byId('groups').querySelectorAll('input:checked'), input => input.value);
    const loadPage = async (start = 0) => {
      const result = await action('review_queue', {project:scope.project, groups, public_groups:scope.public_groups, offset:start});
      const rows = result.results || [];
      byId('manage-result').replaceChildren();
      if (!rows.length) byId('manage-result').textContent = '当前范围没有待复核资料。';
      for (const row of rows) {
        const div = element('div', '');
        div.className = 'review-row';
        div.append(link('/library?' + new URLSearchParams({artifact:row.artifact}), row.title || row.artifact));
        const reasons = [];
        if (row.stale) reasons.push('来源版本已变化');
        if (row.source_unavailable) reasons.push('来源已归档或共享范围变更');
        if (row.conflicts?.length) reasons.push('存在待处理冲突');
        div.append(element('p', reasons.join(' · ') || '需要重新复核'));
        byId('manage-result').append(div);
      }
      for (const [label, position] of [['上一页',start > 0 ? Math.max(0, start - 100) : null], ['下一页',result.next_offset]]) {
        if (position == null) continue;
        const button = element('button', label);
        button.className = 'secondary-action';
        button.addEventListener('click', () => loadPage(position).catch(managementError));
        byId('manage-result').append(button);
      }
    };
    await loadPage();
  } else if (name === 'merge' || name === 'conflict') {
    openManagement(name === 'merge' ? '合并记忆' : '复核记忆冲突', '保存', async () => {
      const references = lines(formValue('references')).map(value => value.replace(/^relay:memory:/, '').split(':'));
      if (references.some(([id, version]) => !/^[a-f0-9]{32}$/.test(id) || !/^[1-9][0-9]*$/.test(version))) {
        throw new Error('请填写完整的 relay:memory:ID:版本引用，每行一项。');
      }
      const memory_ids = references.map(([id]) => id);
      const expected_versions = references.map(([, version]) => Number(version));
      const result = name === 'merge'
        ? await action('merge_memories', {memory_ids, expected_versions, title:formValue('title'), markdown:markdownValue(), status:formValue('status'), public_groups:publicScopes()})
        : await action('review_memory_conflict', {memory_ids, expected_versions, reason:formValue('reason'), resolved:byId('manage-resolved').checked});
      await saved(result);
    });
    formField('references', '待处理记忆引用', item.artifact + '\n', 'textarea', '每行一项，至少两份记忆。');
    if (name === 'merge') {
      formField('title', '合并后的标题', item.title);
      formField('markdown', '合并后的正文', item.markdown, 'textarea');
      formField('status', '状态', Object.entries(statusNames).filter(([status]) => status !== 'archived'), 'select').value = 'documented';
    } else {
      formField('reason', '复核理由及证据', '', 'textarea');
      formField('resolved', '确认冲突已解决', false, 'checkbox');
    }
  }
}
byId('close-dialog').addEventListener('click', () => byId('manage-dialog').close());
byId('manage-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = byId('manage-submit');
  button.disabled = true;
  byId('manage-error').hidden = true;
  try { await submitManagement(); }
  catch (error) { managementError(error); }
  finally { button.disabled = false; }
});
document.querySelectorAll('[data-manage]').forEach(button => button.addEventListener('click', () => manage(button.dataset.manage).catch(managementError)));
byId('project').addEventListener('change', () => { showGroups([]); offset = 0; showResults(); });
for (const id of ['groups', 'public-groups', 'kind', 'inactive']) {
  byId(id).addEventListener('change', () => { offset = 0; showResults(); });
}
byId('search-form').addEventListener('submit', event => { event.preventDefault(); offset = 0; showResults(); });
byId('previous').addEventListener('click', () => { offset = Math.max(0, offset - limit); showResults(); });
byId('more').addEventListener('click', () => { offset = nextOffset; showResults(); });
byId('version').addEventListener('change', () => {
  const id = item.document_id || item.memory_id;
  location.assign(itemUrl('relay:' + item.kind + ':' + id + ':' + byId('version').value));
});
byId('base').addEventListener('change', () => location.assign(itemUrl(item.artifact, '', byId('base').value)));
byId('section').addEventListener('change', () => location.assign(itemUrl(item.artifact, byId('section').value)));
byId('raw-markdown').addEventListener('change', () => showComparison(item));
initialize();
