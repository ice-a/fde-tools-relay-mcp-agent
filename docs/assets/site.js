(() => {
  'use strict';
  const repository = 'https://github.com/ice-a/fde-tools-relay-mcp-agent';
  const clients = {
    codex: {name: 'Codex', note: '需要 Python 3.10+ 与已安装的 Codex CLI。安装器通过官方 CLI 管理 TOML 配置。'},
    claude: {name: 'Claude Code', note: '需要 Python 3.10+。写入 Claude Code 的用户级 MCP 配置，并增加指向共享 Skill 的轻量入口。'},
    cursor: {name: 'Cursor', note: '需要 Python 3.10+。保留现有 Cursor 配置，只注册 relay-mcp 并增加共享 Skill 入口。'},
    workbuddy: {name: 'WorkBuddy', note: '需要 Python 3.10+。使用统一 .agents 安装，WorkBuddy 目录只保存客户端连接和轻量 Skill 入口。'},
    generic: {name: '支持 stdio MCP 的 Agent 工具', note: '仅输出 ~/.agents/relay-mcp/clients/generic.mcp.json。按宿主格式导入；独立自检不代表未知工具已注册。'}
  };
  let client = 'codex';
  let os = 'windows';
  let notificationTimer;
  const parameters = new URLSearchParams(window.location.search);
  if (Object.hasOwn(clients, parameters.get('client'))) client = parameters.get('client');
  if (parameters.get('os') === 'unix') os = 'unix';

  function render() {
    const python = os === 'windows' ? 'python' : 'python3';
    document.querySelectorAll('[data-client]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.client === client));
    });
    document.querySelectorAll('[data-os]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.os === os));
    });
    document.getElementById('install-command').textContent = [
      `git clone ${repository}.git`,
      'cd fde-tools-relay-mcp-agent',
      `${python} scripts/setup.py install --client ${client}`,
      `${python} scripts/setup.py doctor --client ${client}`
    ].join('\n');
    document.getElementById('terminal-label').textContent = os === 'windows' ? 'PowerShell' : 'Terminal';
    document.getElementById('client-note').textContent = clients[client].note;
    document.getElementById('install-prompt').textContent = [
      `请安装 ${repository}，用于当前 ${clients[client].name}。`,
      '',
      '下载后先阅读 INSTALL.md。使用默认 ~/.agents 共享安装，只配置当前工具。',
      `执行 scripts/setup.py install --client ${client} 和对应的 doctor。`,
      '保留其他 MCP 配置；遇到同名冲突先报告，不自动使用 --replace。',
      '告诉我安装位置、实际验证结果和看板启动命令。',
      '需要新建会话加载 MCP 时明确说明，不把配置写入说成已连接。',
      client === 'generic' ? '通用模式只生成配置，请按当前宿主的实际 schema 导入，并明确验证连接。' : '',
      '',
      '连接可用后，读取 references/single-client-workflow.md，按我的任务创建有明确边界的原生子代理。',
      '若没有终端、配置或子代理能力，明确说明限制，不模拟安装或多个角色。'
    ].filter((line, index, all) => line || (index > 0 && all[index - 1])).join('\n');
    const dashboard = document.getElementById('dashboard-command');
    dashboard.textContent = `${python} "$HOME/.agents/skills/relay-mcp/server_entry.py" --dashboard --state-dir "$HOME/.agents/relay-mcp/state" --port 8765`;
    dashboard.parentElement.querySelector('.terminal-code-heading > span').textContent = os === 'windows' ? '安装后 · PowerShell' : '安装后 · Terminal';
  }

  function notify(message) {
    const status = document.getElementById('copy-status');
    clearTimeout(notificationTimer);
    status.textContent = message;
    status.classList.add('visible');
    notificationTimer = setTimeout(() => status.classList.remove('visible'), 2600);
  }

  async function copyText(value) {
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(value); return; } catch (_) { /* Try selection fallback. */ }
    }
    const area = document.createElement('textarea');
    area.value = value;
    area.setAttribute('readonly', '');
    area.style.cssText = 'position:fixed;left:-9999px;top:0;';
    document.body.appendChild(area);
    area.select();
    const copied = document.execCommand('copy');
    area.remove();
    if (!copied) throw new Error('Clipboard unavailable');
  }

  document.querySelectorAll('[data-client]').forEach(button => button.addEventListener('click', () => {
    client = button.dataset.client;
    render();
  }));
  document.querySelectorAll('[data-os]').forEach(button => button.addEventListener('click', () => {
    os = button.dataset.os;
    render();
  }));
  document.querySelectorAll('[data-copy]').forEach(button => button.addEventListener('click', async () => {
    const value = document.getElementById(button.dataset.copy).textContent.trim();
    try { await copyText(value); notify('已复制，可以粘贴到客户端或终端。'); }
    catch (_) { notify('当前浏览器无法复制，请选中文本手动复制。'); }
  }));
  render();
})();
