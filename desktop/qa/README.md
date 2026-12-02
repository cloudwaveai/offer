# 本地 Electron 采集流程核验

这里的脚本使用正常 Electron 窗口、独立临时资料及独立会话。所有测试 HTTPS 页面由
本地 `session.protocol.handle` 返回，不访问真实网站、不读取生产配置或登录资料。
窗口使用 `showInactive()`，并核对测试结束时没有获得前台焦点。无需 computer-use。

从项目根目录运行：

```powershell
node --check desktop/qa/media-workflow.cjs
$env:ELECTRON_RUN_AS_NODE = $null
& desktop/node_modules/electron/dist/electron.exe desktop/qa/media-workflow.cjs
```

结果在 `desktop/dist/media-workflow-qa/result.json`。流程调用生产任务 API、worker、解析器、
SQLite 保存及 CSV 导出，覆盖四平台后续结果加载、保存后暂停、验证后停机、结果保留及拒绝
新任务。为缩短本地夹具测试，快速模式只在子进程内替换等待策略，不修改源码或正式设置。

最新夹具另覆盖抖音五组筛选、可见“暂时没有更多了”（含空结果）、微博短列表；
`cold-page.cjs` 用一次本地慢 HTTP 响应验证加载前不执行 DOM 检查，
`server-backoff.cjs` 验证本地 429 等待头持久化和拒绝提前解除，
`intersection.cjs` 验证最小化时普通 IntersectionObserver 仍能触发；这些均不调用真实平台。

需要核对长等待、租约和心跳时运行：

```powershell
& desktop/node_modules/electron/dist/electron.exe desktop/qa/media-workflow.cjs --production-pacing
```

该模式使用正式的 120 秒间隔和预算，串行跑四平台正常流程，通常需要约 16 分钟。
结果为 `result-production-pacing.json`；验证和暂停场景由快速模式单独覆盖。
每次使用新建的 `profiles/run-*`，不会与正式的 `%LOCALAPPDATA%/OfferDesktop` 混用。
本地通过不能代替真实网站登录、筛选或翻页验收。

百度租约回归可使用 `--production-pacing --baidu-only`，结果单独保存在
`result-production-pacing-baidu.json`，需要实际等待 120 秒后翻页。
