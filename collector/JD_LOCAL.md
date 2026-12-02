# 本地岗位 JD 核验

本工具独立于原云端采集队列。通过用户已登录的求职端查看岗位，保存正文证据，匹配
“半糖、半糖去冰、环平、元保”。列表里的公司名称或职位名称不算 JD 正文命中。

2026-10-27 首轮核验：6 份完整 JD，1 个外部岗位同时命中“半糖”和“元保”。
数据位于 `%LOCALAPPDATA%\OfferJd\research-20261027`，不是全站结果。

## 登录与会话

双击 `start_jd_browser.cmd`。端口固定 9223，独立登录目录为
`%LOCALAPPDATA%\OfferJd\browser`。选择求职端并手动登录，保持窗口可见。
端口被其他进程或身份占用时脚本报错，不杀进程、不改变其他浏览器。

开发机首次安装依赖，在项目根目录运行：

```powershell
py -3.13 -m pip install -r collector/requirements-jd.txt
py -3.13 -u collector/jd_local_session.py
```

会话保持同一条 CDP 连接，20 分钟后自动断开；浏览器与登录态保留。
只允许 Network/DOM/Page 读取和限定的 Input 操作，不支持 Runtime、脚本执行、
Page.navigate、接口重放、建标签、刷新或关闭页面。验证码或异常状态出现即停操作。
这不能保证账号无风控，异常后不得自动重连或继续试探。

## 查询与取证

`jd_control.py` 通过随机凭据保护的本地控制端口访问当前会话。
操作前先查看 snapshot，根据实际 DOM 定位唯一的搜索输入框或岗位卡片。
每次操作有最短 12 秒间隔，每轮最多 40 次；搜索按钮另有至少 90 秒间隔。
不做无人值守全站抓取，不自动翻页扩量。

```powershell
py -3.13 collector/jd_control.py snapshot --brief
py -3.13 collector/jd_control.py screenshot --name evidence.png
```

浏览器最小化时应先暂停并恢复原窗口，再检查页面状态；不能把未生效输入当成成功搜索。
`jd_select_search.ps1` 只在已明确聚焦搜索框后使用，且验证浏览器进程、目录和前台窗口；
它只发送 Ctrl+A，后续通过受限的 `text` 操作替换搜索词。

本地默认按上海时区日期分目录，启动前可用 `OFFER_JD_OUTPUT` 指定输出路径。
留存响应仅包含岗位与企业名称等必要字段，不保留招聘者身份、会话标识或安全参数。
页面快照和原始截图可能含账号栏，仅用于本地定位；发布证据前应裁掉这些部分。

## 按当前列表逐条核对（不依赖关键词搜索）

在已有 Chrome（9223）里手动准备好求职端列表与筛选条件，然后在项目目录运行：

```powershell
py -3.13 collector/jd_review.py --max-jobs 5 --max-scrolls 20
```

该脚本只读当前列表，并点击列表中的岗位内容区域；不修改求职意向和筛选，
不搜索、不导航、不直接调用网站 API、不发送电话/消息、不收藏或投递。
直接复用 `crawler.safe_session.SafeSession` 的连接、DOM 定位、点击和滚轮方法，
不启用 Runtime 或 Playwright。采集过程不读取或改变窗口前台、最小化状态；运行时不要操作这张列表。
沿用原版虚拟列表处理：每轮重新枚举可见节点与岗位 ID，读完一条后小幅滚动；
滚轮没有确认时观察下一轮 DOM，不因单次确认缺失退出整轮，也不重复点击岗位。
系统鼠标和其他软件不受 CDP 点击影响。多张 BOSS 标签页时必须显式传入
`--target-id`（9223 `/json/list` 中对应现有页面的 id），不猜测操作哪一页。

默认一批最多 5 条，上限 10 条；每条详情独立随机停留 8–15 秒，核对后不重复等待；
读完小幅滚动 220–360 像素，无新可见岗位时向下滚动 650 像素，滚动后等待 2–3.5 秒。
默认最多滚动 20 次。普通单批最多 15 分钟，
两次启动之间至少冷却 180 秒。到达限额会退出，不自动重新连接。

明确要求累计核对指定数量时，可以传 `--target-total`（最大 200）：

```powershell
py -3.13 collector/jd_review.py --target-total 200 --max-scrolls 200
```

累计模式先读取已有记录，只补足剩余数量；保持同一条 CDP 连接，
每核对 20 条休息 90–180 秒，最多运行 3 小时。该模式会滚动加载后续列表；
连续 12 轮滚动没有新的待核对可见岗位时停止，不反复刷新寻找结果。
异常停止时不会凑数或把未完成项算成已核对。
详情停留与 CDP 指令的响应等待分别计算，指令等待由原版 SafeSession 处理。
不承诺这些间隔能避免风控。验证提示、未登录、接口拒绝、连接断开、页面或筛选改变时立即停止，
不刷新重试，也不重登。单条未取得完整且身份一致的详情时记录 `pending_jobs`，不计入已核对，
不重复点击该岗位；连续 4 条没有取得有效详情才停止。正文优先取本次被动返回且岗位 ID 一致的详情，
无新响应时才以身份一致的当前 DOM 正文补足。

输出默认在 `%LOCALAPPDATA%\OfferJd\jd-review`：

- `reviewed.json` / `reviewed.csv`：所有实际核对过的岗位正文、公司、链接。
- `matches.csv`：正文出现任意一个目标词的岗位及原文片段；公司名不算正文命中。
- `status.json` / `batches.jsonl`：当前/历史批次范围、数量、停止原因。
- `job-responses.jsonl`：本次页面自然产生、经脱敏的岗位详情响应。

重复运行同一输出目录会按岗位 ID 跳过已核对的岗位。列表中不相关标题也会核对，
不因职位名称直接判定未命中。页面正文通过详情 ID 和标题双重校验；字体编码薪资
不作数字猜测。没有读到详情不会记为零命中。历史结果与新结果分批记录。

按 `Ctrl+C` 停止；也可从另一 PowerShell 执行：

```powershell
New-Item -ItemType File -Force "$env:LOCALAPPDATA\OfferJd\STOP_JD_REVIEW"
```

停止标记会持续生效。明确准备恢复后，只删除该标记再启动：

```powershell
Remove-Item -LiteralPath "$env:LOCALAPPDATA\OfferJd\STOP_JD_REVIEW"
```

如果进程意外结束留下 `jd-review.lock`，先确认文件中 PID 对应的核对进程已经结束，
再清理这个锁；不能在运行中删除锁开启第二个控制器。

## 被动响应的离线整理

```powershell
py -3.13 collector/jd_evidence.py "$env:LOCALAPPDATA/OfferJd/research-20261027"
```

输出 `evidence.json`、`jd-matches.csv`、`jd-evidence.sqlite3`。
岗位按 ID 去重；正文保留采集时间和 SHA-256。CSV 用 UTF-8 BOM，可在 Excel 中打开。
同一个岗位命中多个词只算一个命中岗位；“半糖去冰”包含“半糖”，两词匹配会同时记录。
未命中只描述已读取的正文，搜索为空也不代表其他城市、其他排序或所有 JD 都不存在。
