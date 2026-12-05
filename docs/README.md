# GitHub Pages 项目站点

站点地址：<https://ice-a.github.io/fde-tools-relay-mcp-agent/>。

在线演示部署后位于 `/fde-tools-relay-mcp-agent/demo/`，支持任务模板切换、步骤推进、暂停继续、分组检索、文档来源和证据查看。演示只包含虚构数据，状态保存在当前页面内存，刷新后还原。它不连接本机工作台，也不执行任何命令。

## 本地预览

在仓库根目录运行：

```powershell
python -m http.server 8080 --bind 127.0.0.1 --directory docs
```

打开 `http://127.0.0.1:8080/` 或 `http://127.0.0.1:8080/demo/`。所有站内资源使用相对地址，支持 GitHub Pages 的仓库子路径。

## 检查与部署

```powershell
python -m unittest discover -s tests -p test_pages.py -v
python tests/browser_pages.py
node --check docs/assets/site.js
node --check docs/demo/demo.js
```

浏览器检查需要 Playwright 及 Chromium，或本机安装的 Chrome。测试在临时本地 HTTP 服务中同时检查仓库子路径、交互、手机布局与演示网络请求；不启动实际 MCP 工作台。

在仓库的 Settings → Pages 将 Source 设为 GitHub Actions。将站点改动提交并推送到 `main` 后，`.github/workflows/pages.yml` 校验并部署；也可在 Actions 中手动运行「Deploy documentation」。实际发布地址以工作流的 `github-pages` 环境输出为准。

部署包只包含 `index.html`、`llms.txt`、`.nojekyll`、`assets/` 和指定的演示文件。项目内部 Markdown、状态目录、日志和真实资料不进入部署包。公开内容与本机运行数据分开维护。
