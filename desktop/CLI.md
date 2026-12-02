# 软件内置运维查询

与电视监控一样，本地 AI 访问服务是应用的一部分，随软件启动和关闭。设置 → 运维查询 提供查询、操作两个开关，初始均关闭；关闭查询、退出登录或换账号时撤销操作授权与旧凭据。

工具随服务打包，应用启动时自动放到 `%LOCALAPPDATA%\OfferDesktop\cli\offer-cli.cmd`，不依赖系统 Python 或 Node，不需要用户另装、另启动服务。AI 可由 `%LOCALAPPDATA%\OfferDesktop\ai-cli.json` 发现当前入口。`OFFER_DESKTOP_DATA` 覆盖数据目录时工具与发现文件也随之移动。

以下是供 AI 调用的命令参考，用户使用软件内的开关即可。仓库的 [offer-cli.cmd](../offer-cli.cmd) 只是同一内置工具的开发便捷入口：

```powershell
.\offer-cli.cmd capabilities
.\offer-cli.cmd status
.\offer-cli.cmd boss companies
```

也可从任意目录使用绝对路径：

```powershell
& 'C:\Users\Butnoice\Desktop\projects\offer\offer-cli.cmd' status
```

正式打包规则已纳入这两个工具文件；本轮未构建新的便携发行包。开发应用已包含这项服务。
Python 模块及服务的 `--cli` 是开发适配入口，实际操作也转交 Windows 原生工具，不再自行读取 OA 会话；它们不是用户使用功能的前置条件。

保持软件运行并完成飞书 OA 登录，在设置内允许运维查询。
CLI 使用当前 Windows 用户 DPAPI 保护的独立可撤销凭据，OA 令牌只留在软件内部，由内置服务校验当前成员权限，无需另填 token、端口或平台账号。
软件退出、会话过期或无成员权限时返回错误，不自动登录、重启或创建额外采集进程。

## AI 发现与输出契约

```powershell
.\offer-cli.cmd --help
.\offer-cli.cmd media tasks create --help
.\offer-cli.cmd --pretty capabilities
.\offer-cli.cmd --dry-run media tasks create weibo '半糖' --max-items 10 --max-scrolls 0
```

全局选项 `--pretty`、`--dry-run`、`--apply` 放在子命令前。所有平台打开、任务创建/暂停/重跑/终止默认只返回计划；只有软件允许操作且显式 `--apply` 才执行。
`capabilities` 输出所有命令、说明、必需参数、默认值、可重复参数、枚举和退出码。
默认 UTF-8 JSON，成功为 `{"ok":true,"data":...}`；失败为
`{"ok":false,"error":{"code":"...","message":"..."}}` 并返回非零退出码。
Windows 内置工具的 `--help` 返回简短 JSON 指引，`capabilities` 返回运行软件实际支持的命令及参数。
dry-run 经内置服务校验后只显示固定请求与业务参数，不提交业务操作。它不访问平台页面，也不写导出文件。

| 退出码 | 含义 |
| --- | --- |
| 0 | 命令成功；提交任务成功仅表示已入队 |
| 2 | 参数错误 |
| 3 | 软件未启动、运行信息无效、连接失败或超时 |
| 4 | OA 未登录、过期或无权限 |
| 5 | 业务拒绝、冲突、限流、记录不存在或文件错误 |
| 6 | 内部服务、响应格式或未预期错误 |
| 130 | 用户中断 CLI；已提交任务不自动取消 |

错误不回显服务响应原文、令牌或密钥。超时可能发生在服务已接收操作之后，先查任务确认结果，不能直接重复提交。

## 平台记录

```powershell
.\offer-cli.cmd status
.\offer-cli.cmd auth status
.\offer-cli.cmd platforms list
.\offer-cli.cmd platforms check
.\offer-cli.cmd platforms open weibo
.\offer-cli.cmd platforms open boss-company
.\offer-cli.cmd platforms open boss-recruit
```

`status` / `platforms list` 查询本地五个平台记录，不访问平台网站。
`platforms check` 只读取已有页面和本地会话，不开页、不刷新、不登录。
`saved` 只表示登录资料已保存，`unknown` 表示未确认，不能视为平台在线登录成功。
`auth status` 校验的是软件的 OA 成员权限。
只有带 `--apply` 的 `platforms open` 明确打开内嵌平台页面；BOSS 两端仍共用现有会话，受原身份切换保护。

## 媒体采集、查询和导出

平台参数为 `weibo` / `douyin` / `toutiao` / `baidu`：

```powershell
.\offer-cli.cmd media sources
.\offer-cli.cmd media tasks create weibo '环平保险' --max-items 10 --max-scrolls 0
.\offer-cli.cmd media tasks create baidu '环平保险' --pages 3
.\offer-cli.cmd media tasks list weibo --page 1 --page-size 20
.\offer-cli.cmd media tasks show 123
.\offer-cli.cmd media tasks results 123
.\offer-cli.cmd media tasks pause 123
.\offer-cli.cmd media tasks rerun 123
.\offer-cli.cmd media posts list weibo --task-id 123 --query '保险'
.\offer-cli.cmd media posts show 456
.\offer-cli.cmd media posts export weibo --task-id 123 --output 'D:\结果\微博-123.csv'
.\offer-cli.cmd media related list baidu --task-id 123
.\offer-cli.cmd media related export baidu --task-id 123 --output 'D:\结果\百度相关搜索-123.csv'
```

示例中的任务 ID、内容 ID 和导出目录须替换为实际值。上方任务操作示例默认预览，实际执行须在最前面加 `--apply`；查询与导出无需该参数。
列表按页查询；内容列表返回摘要，`show` 获取本地保存的完整内容。
`media related list/export` 默认按搜索词和相关词去重，次数与首次/最近时间保留；任务结果包仍保留按页原始出现记录。
`media tasks results` 读取百度任务独立快照、原结果、关联词及结果包状态/路径；`media tasks show` 的 `archive` 可只查看保存状态。
百度任务结束或中断后仅保存到数据库，不自动生成结果包。只有主动点击任务页“导出结果”才生成并下载
`results/baidu/task-<id>.zip`，包含两份 CSV、完整 JSON 和任务信息。导出只读本地数据，不触发采集。旧任务没有逐轮快照时，
`snapshot_complete=false`、`snapshot_source=legacy_current_records` 如实标记来源，不伪称历史原文。
查询/导出支持 `--include-duplicates`，关键词情感判定及其筛选参数已移除。
百度相关搜索独立查询、独立导出，支持 `--task-id` 和 `--query`，不参与原内容条数；
保留当前页展示词条、模块位置、顺序、原搜索链接、页码偏移、结果页链接和采集时间，旧任务不会凭空补出历史词条。
“大家还在搜”也包含在同一个查询和导出中：`section=people_also_search`，“相关搜索”为 `related_search`，CSV 的“模块”列使用中文名称；同词在两个模块中分别保留。
CSV 使用现有接口的中文字段和公式注入防护；目标目录必须存在，拒绝覆盖同名文件，失败清理临时文件。单次导出上限 32 MiB，JSON 上限 8 MiB，超限要求缩小查询范围。

创建任务默认综合关键词搜索；`--max-items` 为 1–200，`--max-scrolls` 为 0–9，后者不含首页。
高级参数复用现有采集选项：

| 参数 | 取值 |
| --- | --- |
| `--strict-entity`、`--alias 词`（可重复，最多 20 个） | 启用实体匹配和别名 |
| `--sort` | 0 综合、1 最多点赞、2 最新发布 |
| `--publish-time` | 0 不限、1 一天、7 一周、180 半年 |
| `--duration` | 0-1、1-5、5-10000 分钟 |
| `--scope` | follow、watched、unwatched |
| `--content-type` | video、note |

筛选项是否支持取决于平台，沿用现有采集器能力；CLI 不新增平台筛选实现。
暂停正在执行的媒体任务是发出暂停请求，返回时可能仍为 running 且 `cancel_requested=1`；
执行器在安全检查点停止并标为 paused。用 `show` 再查最终状态，CLI 不持续轮询。
重跑保留历史筛选参数，新任务仍受队列去重、冷却及平台暂停约束。

## BOSS 企业岗位与 JD

```powershell
.\offer-cli.cmd boss companies
.\offer-cli.cmd boss positions '实际品牌ID'
.\offer-cli.cmd boss jobs '实际品牌ID' --position 100000
.\offer-cli.cmd boss jd '实际品牌ID' '实际岗位ID'
.\offer-cli.cmd boss tasks list --mode company --page-size 20
.\offer-cli.cmd boss tasks company '实际品牌ID' --name '企业名' --detect-only
.\offer-cli.cmd boss tasks company '实际品牌ID' --position 100000 --position 130000
.\offer-cli.cmd boss tasks cancel 123
```

占位的品牌/岗位 ID 须替换为实际 BOSS ID，支持其波浪线等字符。
先读 `companies` / `positions`，采集分类必须使用真实 code。
未保存分类时可明确提交 `--detect-only`；探测不采岗位 JD。
正常采集必须指定一个或多个分类，只有无细分分类的企业才使用 `__ALL__`。
任务仍由原企业采集流程执行，复用已保存的岗位 ID，逐岗保存完整 JD，保留原去重和防护。

`jobs` 返回所选分类的最新批次、目前岗位和历史失效岗位，须逐分类查询；
返回的采集时间代表本地快照时间，不是今天的线上实时状态。
`jd` 的 `post_description` 为空表示本地未保存正文，不能当作岗位没有要求。
`cancel` 是现有强制终止接口：running 任务被标记 failed，不能当作可恢复暂停。

招聘端候选人及人员查询：

```powershell
.\offer-cli.cmd boss tasks search '运营' --target-count 20
.\offer-cli.cmd candidates list --query '运营' --page-size 20
.\offer-cli.cmd people list --query '张' --page-size 20
```

`boss tasks search` 是招聘端候选人搜索，与求职端企业岗位采集不同。
它默认逐人详情和不限职位；可显式选择 `--no-detail`、`--current-position`，沿用原业务行为。
查询沿用接口权限和脱敏。CLI 不提供人员删除、密钥配置、任意 HTTP/脚本执行、自动解封或自动重试。

## 验证

```powershell
py -3.13 -m unittest discover -s desktop/tests -q
py -3.13 -m desktop.tests.cli_coverage
```

CLI 用临时 SQLite 和真实业务路由验证媒体任务去重/暂停/结果/CSV、OA 拒绝、企业岗位与 JD、增量 ID 及终止语义。
测试还通过 Windows 自带 PowerShell 和真实 DPAPI 访问本机临时 HTTP 服务，验证默认关闭、写预览、实际入库、授权撤销、限流、导出及不可覆盖。
测试不启动采集器、不访问平台，不写入现有业务数据库。覆盖统计用标准库 trace，按 CLI 各业务模块逐模块要求至少 80%；
控制台薄入口由子进程测试覆盖，不纳入同进程行统计。本轮不新增依赖或修改现有门禁阈值。
