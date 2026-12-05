(() => {
  'use strict';

  const groups = {software: '软件开发', web: 'Web 分析', mobile: '移动端分析'};
  const templates = {
    software: {
      title: '修复空搜索结果的分页状态',
      context: '先阅读分页边界的历史记录，确认空结果、最后一页与筛选变更时的预期行为。',
      source: 'pagination-memory',
      evidence: 'test-log',
      steps: [
        ['查阅分组资料', '检索空结果与分页的已有经验，引用文档 v2 的对应小节。', 'research'],
        ['实现改动', '在分配的工作目录修复状态，保留代码差异。', 'implementation'],
        ['独立验证', '复核空结果和筛选变更，记录测试命令与退出码。', 'verification'],
        ['归档与提炼经验', '保存报告，把有证据的结论写为带引用的记忆。', 'documentation']
      ]
    },
    web: {
      title: '复核离线响应的分页解析',
      context: '使用授权环境导出的脱敏样本，先核对请求来源与 JavaScript 版本，再比较解析结果。',
      source: 'capture-memory',
      evidence: 'parser-replay',
      steps: [
        ['查阅分组资料', '查找样本脱敏、响应结构和分页约定。', 'research'],
        ['比较样本与解析逻辑', '引用脱敏 HAR、JavaScript 来源和相关代码位置。', 'analysis'],
        ['独立验证', '用离线样本重放解析器，对照预期 JSON。', 'verification'],
        ['归档与提炼经验', '保存复核报告，注明输入条件与证据引用。', 'documentation']
      ]
    },
    mobile: {
      title: '比较两个授权构建的元数据',
      context: '先核对平台与构建来源。静态差异只是观察事实，运行时行为仍需对应设备和工具验证。',
      source: 'build-memory',
      evidence: 'sample-report',
      steps: [
        ['查阅分组资料', '读取构建核对清单与历史观察记录。', 'research'],
        ['比较样本档案', '对照 Manifest、DEX 方法或原生库哈希。', 'analysis'],
        ['独立验证', '在对应构建和授权环境中复核，记录工具版本。', 'verification'],
        ['归档与提炼经验', '分开记录观察事实、推断和仍需验证的条件。', 'documentation']
      ]
    }
  };

  const knowledge = [
    {id: 'pagination-memory', group: 'software', type: '记忆', title: '筛选变更后，从第一页重新查询', version: 'v1', state: '有效', excerpt: '避免沿用上一组结果的分页位置；空结果仍保留可修改的筛选条件。', section: '分页边界', source: 'pagination-doc', evidence: 'test-log', content: '适用于本示例中按筛选条件查询的列表。筛选改变时重置页码；返回空结果时展示空状态。该结论由文档 v2 的「分页边界」和对应的示例测试记录支持。'},
    {id: 'pagination-doc', group: 'software', type: '文档', title: '列表分页与空结果处理记录', version: 'v2', state: '当前版本', excerpt: '记录空查询、最后一页和切换筛选时的预期行为。', section: '分页边界', content: '查询条件改变后，第一页使用新的筛选条件重新计算结果。没有匹配项时保留搜索框和筛选器，并显示空状态。最后一页不再提供下一页入口。', code: 'filter changed → page = 1\nempty results  → show empty state\nlast page      → disable next page', history: 'v1 记录基本分页约定；v2 补充空结果与筛选变更的边界。这里展示的是虚构文档的固定 v2。'},
    {id: 'capture-memory', group: 'web', type: '记忆', title: '先脱敏请求，再归档离线样本', version: 'v1', state: '有效', excerpt: '保留复核所需的结构与来源，移除鉴权信息和私人内容。', section: '样本来源', source: 'capture-doc', evidence: 'parser-replay', content: '适用于授权环境导出的离线请求记录。归档前移除 Cookie、Authorization 和私人数据。解析结论引用具体样本与 JavaScript 版本，避免把不同构建的观察混用。'},
    {id: 'capture-doc', group: 'web', type: '文档', title: '离线请求与解析器复核清单', version: 'v1', state: '当前版本', excerpt: '样本来源、脱敏字段、预期 JSON 与重放条件。', section: '样本来源', content: '确认样本来自授权环境。记录页面、采集条件与 JavaScript 版本，用最小样本保存响应结构。离线重放时比较字段与值，保留输入和输出的对应关系。', code: 'sample: sanitized-response.json\nexpected: {"items": [], "has_next": false}\ncheck: parser output equals expected JSON', history: 'v1 保存样本来源和最小重放条件。示例不包含真实请求或凭据。'},
    {id: 'build-memory', group: 'mobile', type: '记忆', title: '静态构建差异需要对应环境复核', version: 'v1', state: '待复核', excerpt: '来源已从 v1 更新到 v2，本条记忆仍引用旧版本。', section: '构建核对', source: 'build-doc', sourceVersion: 'v1', evidence: 'sample-report', content: '这条示例记忆保存了旧版本的构建检查条件。来源更新后应重新核对适用范围。待复核的记忆不会被描述为已经得到当前构建验证的结论。'},
    {id: 'build-doc', group: 'mobile', type: '文档', title: '授权样本的构建核对清单', version: 'v2', state: '当前版本', excerpt: '平台、文件哈希、元数据与验证范围。', section: '构建核对', content: '为每个样本保留平台、构建来源与文件哈希。比较 Manifest 或 plist 和原生库信息，明确区分静态观察与运行时推断。完整验证需要对应工具和设备环境。', code: 'build A / build B\ncompare: metadata + library hashes\nruntime behavior: requires device verification', history: 'v1 仅记录基本元数据；v2 增加原生库比较与运行时验证条件。引用 v1 的记忆需要复核。'}
  ];

  const evidence = [
    {id: 'test-log', group: 'software', title: '分页边界的测试记录', kind: '测试日志', input: '示例分页逻辑与三组边界输入。', observation: '示例输出覆盖空结果、筛选变更与最后一页。', code: '$ python -m unittest tests.test_pagination\n...\nRan 3 tests\nOK\nexit_code: 0', scope: '合成日志，仅用于展示证据阅读方式。本页未执行命令，不能作为实际项目的测试通过记录。', source: 'pagination-doc'},
    {id: 'parser-replay', group: 'web', title: '离线解析器的重放记录', kind: '解析重放', input: '移除鉴权字段后的合成响应与预期 JSON。', observation: '示例解析输出与预期字段一致。', code: 'input: {"data": {"list": [], "next": null}}\nexpected: {"items": [], "has_next": false}\nobserved: {"items": [], "has_next": false}\ncomparison: match', scope: '合成响应只说明离线比较方式。真实页面、动态加载和请求参数需要在授权环境中另行验证。', source: 'capture-doc'},
    {id: 'sample-report', group: 'mobile', title: '两个示例构建的静态对照', kind: '样本档案', input: '两个虚构构建的元数据清单。', observation: '示例版本字段变化，原生库比较被列为待复核事项。', code: 'build A: versionName = 1.0\nbuild B: versionName = 1.1\nmetadata: changed\nnative libraries: review required\nruntime behavior: not verified', scope: '本页没有读取 APK、连接设备或调用 ADB、JADX、Frida。静态差异不构成运行时行为结论。', source: 'build-doc'}
  ];

  const state = {template: 'software', completed: 1, paused: false, knowledge: 'pagination-memory', evidence: 'test-log'};
  const byId = id => document.getElementById(id);

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function announce(message) {
    byId('demo-status').textContent = message;
  }

  function openKnowledge(id) {
    const record = knowledge.find(item => item.id === id);
    if (!record) return;
    byId('knowledge-group').value = record.group;
    byId('knowledge-search').value = '';
    state.knowledge = id;
    window.location.hash = 'library';
    renderKnowledge();
  }

  function openEvidence(id) {
    state.evidence = id;
    window.location.hash = 'evidence';
    renderEvidence();
  }

  function action(label, callback) {
    const button = element('button', label, 'button');
    button.type = 'button';
    button.addEventListener('click', callback);
    return button;
  }

  function renderTasks() {
    const template = templates[state.template];
    const finished = state.completed === template.steps.length;
    document.querySelectorAll('[data-template]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.template === state.template)));
    byId('task-group').textContent = `示例项目 / ${groups[state.template]}`;
    byId('task-title').textContent = template.title;
    byId('task-context').textContent = template.context;
    byId('task-status').textContent = finished ? '演示已完成' : state.paused ? '演示已暂停 · 等待输入' : '演示进行中';
    byId('task-status').classList.toggle('paused', state.paused);
    byId('advance-task').disabled = finished || state.paused;
    byId('advance-task').textContent = finished ? '示例步骤已全部完成' : '演示完成当前步骤';
    byId('pause-task').disabled = finished;
    byId('pause-task').textContent = state.paused ? '演示补充输入并继续' : '演示暂停';
    const steps = template.steps.map(([title, description, role], index) => {
      const done = index < state.completed;
      const active = index === state.completed;
      const status = done ? '已完成' : active ? state.paused ? '等待输入' : '进行中' : '等待依赖';
      const item = element('li', undefined, `step${done ? ' done' : active ? state.paused ? ' paused' : ' active' : ''}`);
      const number = element('span', done ? '✓' : String(index + 1).padStart(2, '0'), 'step-number');
      number.setAttribute('aria-hidden', 'true');
      const content = element('div', undefined, 'step-content');
      const heading = element('div', undefined, 'step-title');
      heading.append(element('h3', title), element('span', status, 'step-state'));
      content.append(heading, element('p', description), element('p', `角色 / ${role}`));
      if (index === 0 || done && index === 2) {
        const link = element('a', index === 0 ? '查看资料引用 ↗' : '查看验证证据 ↗', 'step-link');
        link.href = index === 0 ? '#library' : '#evidence';
        link.addEventListener('click', event => {
          event.preventDefault();
          if (index === 0) openKnowledge(template.source);
          else openEvidence(template.evidence);
        });
        content.append(link);
      }
      item.append(number, content);
      return item;
    });
    byId('step-list').replaceChildren(...steps);
  }

  function recordButton(record, selected, callback, kind) {
    const button = element('button', undefined, 'record-button');
    button.type = 'button';
    button.dataset.recordId = record.id;
    button.setAttribute('aria-pressed', String(selected));
    const meta = element('span', undefined, 'record-meta');
    meta.append(element('span', kind, `type-label${record.state === '待复核' ? ' review' : ''}`), element('span', groups[record.group], 'record-group'));
    button.append(meta, element('span', record.title, 'record-title'), element('span', record.excerpt || record.observation, 'record-excerpt'));
    if (record.version) button.append(element('span', `${record.version} / ${record.state}`, 'record-version'));
    button.addEventListener('click', callback);
    return button;
  }

  function renderDocument(record) {
    const detail = byId('document-detail');
    if (!record) {
      detail.replaceChildren(element('h2', '没有匹配的资料'), element('p', '缩短关键词或选择其他分组。清空筛选后可以继续浏览全部示例。'));
      return;
    }
    const meta = element('div', undefined, 'detail-meta');
    meta.append(element('span', record.type, `type-label${record.state === '待复核' ? ' review' : ''}`), element('span', `示例项目 / ${groups[record.group]} / ${record.version}`));
    const reference = element('div', undefined, 'detail-reference');
    const source = knowledge.find(item => item.id === record.source) || record;
    const version = record.sourceVersion || source.version;
    reference.append(element('span', record.source ? `来源：${source.title} · ${version} · ${record.section}` : `固定引用 · ${record.version} · ${record.section}`), element('code', `demo:${source.id}@${version}#${record.section}`));
    const content = [meta, element('h2', record.title), element('h3', record.section), element('p', record.content)];
    if (record.code) content.push(element('pre', record.code, 'detail-code'));
    content.push(reference);
    if (record.history) content.push(element('p', record.history, 'detail-note'));
    if (record.state === '待复核') content.push(element('p', '来源现为 v2，本条记忆引用 v1。这里的按钮打开当前文档，用于比较变化；不会把旧引用改为 v2。', 'detail-note'));
    const actions = element('div', undefined, 'detail-actions');
    if (record.source) actions.append(action(record.sourceVersion ? '对照当前来源文档 ↗' : '阅读来源文档 ↗', () => openKnowledge(record.source)));
    if (record.evidence) actions.append(action('查看验证证据 ↗', () => openEvidence(record.evidence)));
    if (actions.children.length) content.push(actions);
    detail.replaceChildren(...content);
  }

  function updateSelection(containerId, selectedId) {
    byId(containerId).querySelectorAll('button').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.recordId === selectedId));
    });
  }

  function renderKnowledge() {
    const query = byId('knowledge-search').value.trim().toLocaleLowerCase();
    const group = byId('knowledge-group').value;
    const results = knowledge.filter(record => (group === 'all' || group === record.group) && `${record.title} ${record.excerpt} ${record.content} ${record.section} ${record.type} ${record.state} ${groups[record.group]}`.toLocaleLowerCase().includes(query));
    if (!results.some(record => record.id === state.knowledge)) state.knowledge = results[0]?.id || null;
    byId('result-count').textContent = `${results.length} 条示例资料与记忆`;
    const cards = results.map(record => recordButton(record, record.id === state.knowledge, () => {
      state.knowledge = record.id;
      updateSelection('knowledge-list', record.id);
      renderDocument(record);
    }, record.type));
    byId('knowledge-list').replaceChildren(...(cards.length ? cards : [element('p', '没有匹配项。试试「分页」「请求」或「构建」。', 'empty-state')]));
    renderDocument(results.find(record => record.id === state.knowledge));
  }

  function renderEvidence() {
    const record = evidence.find(item => item.id === state.evidence) || evidence[0];
    const cards = evidence.map(item => recordButton(item, item.id === record.id, () => {
      state.evidence = item.id;
      renderEvidenceDetail(item);
      updateSelection('evidence-list', item.id);
    }, item.kind));
    byId('evidence-list').replaceChildren(...cards);
    renderEvidenceDetail(record);
  }

  function renderEvidenceDetail(record) {
    const meta = element('div', undefined, 'detail-meta');
    meta.append(element('span', record.kind, 'type-label'), element('span', `示例项目 / ${groups[record.group]}`));
    const reference = element('div', undefined, 'detail-reference');
    reference.append(element('span', '演示引用'), element('code', `demo:evidence/${record.id}`));
    const actions = element('div', undefined, 'detail-actions');
    actions.append(action('查看关联文档 ↗', () => openKnowledge(record.source)));
    byId('evidence-detail').replaceChildren(meta, element('h2', record.title), reference, element('h3', '输入与来源'), element('p', record.input), element('h3', '示例观察结果'), element('p', record.observation), element('pre', record.code, 'detail-code'), element('h3', '验证范围'), element('p', record.scope), actions);
  }

  function renderView() {
    const requested = window.location.hash.slice(1);
    const view = ['tasks', 'library', 'evidence'].includes(requested) ? requested : 'tasks';
    document.querySelectorAll('.view').forEach(section => { section.hidden = section.id !== `${view}-view`; });
    document.querySelectorAll('[data-view]').forEach(link => {
      if (link.dataset.view === view) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
    byId('breadcrumb').textContent = {tasks: '任务工作台', library: '分组资料库', evidence: '执行证据'}[view];
    document.title = `Relay MCP — ${byId('breadcrumb').textContent}演示`;
    window.scrollTo(0, 0);
  }

  document.querySelectorAll('[data-template]').forEach(button => button.addEventListener('click', () => {
    if (state.template === button.dataset.template) return;
    state.template = button.dataset.template;
    state.completed = 1;
    state.paused = false;
    renderTasks();
    announce(`已切换到${groups[state.template]}示例。`);
  }));
  byId('advance-task').addEventListener('click', () => {
    if (state.paused || state.completed >= templates[state.template].steps.length) return;
    state.completed += 1;
    renderTasks();
    announce(`示例已完成 ${state.completed} 个步骤。`);
  });
  byId('pause-task').addEventListener('click', () => {
    if (state.completed >= templates[state.template].steps.length) return;
    state.paused = !state.paused;
    renderTasks();
    announce(state.paused ? '示例已暂停，已完成的步骤保留。' : '已模拟补充输入，继续示例。');
  });
  byId('reset-task').addEventListener('click', () => {
    state.completed = 1;
    state.paused = false;
    renderTasks();
    announce('当前模板已重置为初始状态。');
  });
  byId('task-source').addEventListener('click', () => openKnowledge(templates[state.template].source));
  byId('knowledge-search').addEventListener('input', renderKnowledge);
  byId('knowledge-group').addEventListener('change', renderKnowledge);
  byId('clear-search').addEventListener('click', () => {
    byId('knowledge-search').value = '';
    byId('knowledge-group').value = 'all';
    renderKnowledge();
  });
  window.addEventListener('hashchange', renderView);
  renderTasks();
  renderKnowledge();
  renderEvidence();
  renderView();
})();
