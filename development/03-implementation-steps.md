# 实施步骤:微博 → OneBot11 推送工具

> 前置阅读:[01-feasibility.md](./01-feasibility.md)、[02-architecture.md](./02-architecture.md)
> 原则:每阶段可独立验收;阶段 3 完成后即可在 macOS 开发机上跑通全链路;阶段 5 在 Windows 部署机复验。

## 阶段总览(预估 ~4 人日)

| 阶段 | 内容 | 预估 | 里程碑 |
|---|---|---|---|
| 0 | 依赖与摸底 | 0.5 天 | 无 Cookie 拉取成功,字段符合 01 文档结论 |
| 1 | 存储层 | 0.5 天 | pytest 通过,表结构与 02 §4.1 一致 |
| 2 | 增量拉取 | 1 天 | 连跑两次,第二次 0 新帖 |
| 3 | OneBot 推送 | 1 天 | mock 假服务器收到格式正确的消息 |
| 4 | 配置与调度 | 0.5 天 | macOS launchd + Windows schtasks 均可触发 |
| 5 | 真实联调 | 1 天 | QQ 收到与用户给定格式一致的消息 |

---

## 阶段 0:依赖与摸底(0.5 天)

**目标**:环境就绪 + 落地验证 01 文档中的事实结论。

任务:
1. 改造 [pyproject.toml](../pyproject.toml):
   - `[build-system]` 用 hatchling
   - `dependencies = ["crawl4weibo==0.5.2"]`(pin 版本保可复现)
   - `[project.scripts] weibo-qq-webhook = "weibo_qq_webhook.cli:main"`
   - `[tool.hatch.build.targets.wheel] packages = ["src/weibo_qq_webhook"]`
2. 删除模板 [main.py](../main.py),建 `src/weibo_qq_webhook/` 骨架(`__init__.py`、`__main__.py`、`cli.py` 含 `--probe <uid>` 摸底子命令,支持 `--login-cookies` / `--cookie-storage PATH` / `--no-browser-cookies` / `--expand` / `--count`)
3. `uv sync`(生成 uv.lock);安装 chromium:`PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright uv run playwright install chromium`(国内网络直连官方 CDN 会卡住)

验收(macOS,**已于 2026-08-28 完成**):
- `uv run python -m weibo_qq_webhook --probe 7745672941 --login-cookies --cookie-storage reference/weibo_storage_state.json` 成功拉取第 1 页 11 条,字段核实:id / bid / user_id / created_at(带时区)/ pic_urls 齐全,与 01 文档结论一致
- 实测修正(已回写 01/02 文档):① URL 用 mid 构造 `https://weibo.com/{uid}/{id}`,与用户示例逐字一致;② pic_urls 为 `mw2000` 档,尺寸替换用正则;③ 时间线含置顶帖 → 增量算法改为整页粒度(02 §4.2);④ 纯 requests 方式被 432 拦截 → 必须浏览器 cookie 方式;⑤ 单帖解析失败不中断(12 条中 1 条失败仅记日志)
- 登录态获取流程:`WeiboClient(login_cookies=True)` headful 手动登录一次 → 持久化到 `~/.crawl4weibo/weibo_storage_state.json`,之后每轮复用(项目内另存一份于 reference/ 供开发测试)

## 阶段 1:存储层(0.5 天)

**目标**:config + storage 就绪,可单测。

任务:
1. `config.py`:tomllib 加载;dataclass 校验(枚举 `image.mode`、`onebot.message_type`;数值范围);相对路径以 config.toml 所在目录为锚解析(02 §2 跨平台约定)
2. `storage.py`:
   - `init_schema()` —— DDL 见 02 §4.1
   - `known_ids(uid) -> set[str]`
   - `insert_post(post, uid)`(INSERT OR IGNORE)
   - `retention(uid, keep, keep_all)` —— 02 §4.3(只裁 pushed=1),含缓存图片清理钩子
   - `pending_posts() -> list[dict]`、`mark_pushed(id)`、`mark_failed(id, error)`
3. `tests/test_storage.py`(pytest,tmp_path 建库):插入幂等、known_ids、裁剪边界(keep=N 时恰好 N 条;pushed=0 不被裁)、状态流转

验收(macOS):`uv run pytest` 全绿;`sqlite3 data/weibo.db ".schema posts"` 与 02 §4.1 一致。

## 阶段 2:增量拉取(1 天)

**目标**:增量算法 + 文本清洗,连跑不重不漏。

任务:
1. `weibo_client.py`:
   - `fetch_new_posts(uid, known, max_pages)` —— 02 §4.2 算法(整页粒度停止、页间去重、空页终止)
   - `clean_text(html)` —— `<br>`→`\n`、去标签、emoji `<img>` 保留 alt、`html.unescape`、压缩空白(02 §5)
   - `create_client(cfg)` —— 按 `[weibo]` 配置构造客户端(登录态复用 storage state)
   - 异常处理:拉取异常(CrawlError,含 RateLimitError/NetworkError)记日志放弃该账户本轮,已收集的新帖保留,下轮自动续拉
2. `storage.py` 扩展:`seen_ids` 表(只增不裁)+ `record_seen`;`known_ids = posts ∪ seen_ids`;`insert_post` 支持 `pushed=1`(首次建库基线不进待推队列)
3. `tests/test_incremental.py`:fake client 桩测试**整页粒度停止(含置顶帖场景:第 1 页 = [已见置顶, 新帖, 旧帖] 必须继续收集新帖,不能在第 0 位终止)**、页间去重、空页终止、max_pages 上限、异常中断保留已收集、clean_text 各规则
4. `runner.py` 骨架:加载配置 → 逐账户 fetch → 清洗入库 → record_seen → retention → 打印本轮摘要;首次/常规页数区分(`first_run_pages`/`poll_pages`)

验收(macOS,**已于 2026-08-28 完成**):
- `uv run pytest`:48 passed
- 真实账户连跑两次:第 1 次(首次)新帖 11 条全部入库建基线(pushed=1,不推送);第 2 次 0 新帖
- seen_ids 防重现实测:删除 1 条 posts 记录后重跑仍 0 新帖(被裁/被删的旧帖不会重现为重推)

## 阶段 3:OneBot 推送(1 天)

**目标**:消息组装 + 推送 + 失败重试闭环。

任务:
1. `message_builder.py`:02 §5 组装规则(标题/空行/正文/图片顺序/URL 开关)+ 拆分逻辑 + 尺寸替换;`tests/test_message_builder.py`
2. `onebot.py`:02 §6 契约(requests、Bearer 鉴权、超时、retcode 判定,`send_msg_rate_limited` 开关)
3. `tests/mock_onebot_server.py`:Python `http.server` 假 OneBot,监听 127.0.0.1:5700,打印收到的完整 body,返回 `{"status":"ok","retcode":0,"data":{"message_id":1}}`;支持 `--fail` 模式返回失败、`--token` 校验鉴权
4. `push.py`:pending 遍历 → 图片三模式下载(file/base64/url)→ 多块发送 → 成功/失败标记;`dry_run` 分支只打印组装结果、不发请求、不改状态;target_id=0 且有 pending 时报明确错误
5. `cli.py` 收口:`--config / --dry-run / --verbose`(`--dry-run` 覆盖配置文件);`runner.py` 接入 push_pending

验收(macOS,**已于 2026-08-28 完成**):
- `uv run pytest`:64 passed
- mock 联调(终末地 10 条待推):10 条全部推送成功,消息体与用户格式逐字段一致(标题/空行/正文/图片序/URL);9 图帖按 `max_images_per_msg` 拆 2 块(第 1 块 9 图 + 第 2 块余图+URL);`/send_msg_rate_limited` 端点正确
- 失败重试闭环:`--fail` 模式 → `push_error` 有值、`push_attempts=1`;恢复 ok 后下一轮自动补推,状态清零
- 图片三模式:url(mw690 URL 直传)/ file(下载 845KB 到 data/images,发绝对路径)/ base64(JPEG 魔数正确)各验一次
- `--dry-run`:mock 0 次请求,DB 状态不变,预览日志输出
- 联调中发现并修复:正文尾部链接残留文字(「查看图片」「X的微博视频」)在 clean_text 中剥离

**增量功能:多目标推送(2026-08-28,已完成)**:`[[onebot]]` 数组支持多个推送目标(旧 `[onebot]` 单表自动兼容),每条微博广播到所有目标;按目标粒度送达追踪(`pushed_targets` 列,旧库自动 ALTER 迁移),部分目标失败时下轮只补发未送达目标。验收:pytest 70 passed;双 mock 联调——目标 A 成功/B 失败 → 下轮仅 B 收到补发,A 零重复。

**增量功能:按账户正则过滤(2026-08-28,已完成)**:`accounts.exclude_patterns` 正则数组(匹配清洗后正文,`re.search` 语义,非法正则加载即报错);命中帖**照常入库保留信息,直接置 `pushed=1` 永不推送**,入库后自然被去重覆盖、不重现。验收:pytest 77 passed;本机实测过滤帖不入待推队列、第二轮 0 新帖。

## 阶段 4:配置与调度(0.5 天)

**目标**:双平台部署资产齐备 + 日志落盘 + Windows 部署指南。

任务:
1. `config.example.toml` 入库(02 §3 全文);`config.toml`、`data/`、`logs/`、`launchd/*.generated.plist` 进 .gitignore
2. macOS:`launchd/com.weibo.qq-webhook.plist`(占位符模板)+ `scripts/install_launchd.sh`(sed 替换、load/unload、--interval)+ `scripts/run.sh`(02 §7.1)
3. Windows:`scripts/setup_windows.ps1`(uv/venv 自动选择、chromium 国内镜像)+ `scripts/install_schtasks.ps1`(/sc minute、-Interval、-Uninstall)+ `scripts/run.ps1`(02 §7.2)
4. 日志落盘:控制台 + `logs/app.log` RotatingFileHandler(5MB × 3,UTF-8;02 §8)
5. `development/04-deployment.md`:Windows 部署步骤、阶段 5 联调 checklist、问题排查表、双平台差异对照

验收:
- macOS(**本机已验,2026-08-28**):`bash -n` 语法通过;launchd 安装 → `launchctl list | grep weibo` 可见 → `kickstart` 触发 → `logs/app.log` 落盘 → 卸载清理
- Windows(部署机复验,步骤见 04-deployment.md):`schtasks /query /tn weibo-qq-webhook` 可见;`schtasks /run` 后 logs/ 有记录;任务在目标用户会话下可运行(如有登录态要求,记录说明或改用 `/sc onlogon`)

## 阶段 5:真实联调(1 天,在 Windows 部署机上执行)

**目标**:真实环境全链路验证。详细步骤、checklist 与排查表见 [04-deployment.md](./04-deployment.md)。

任务:
1. 按 04-deployment.md 完成 Windows 部署(setup → 试运行 → 调度安装)
2. 矩阵:私聊 / 群聊 × 图片 file / base64 / url 各验一次
3. 保留策略:设 `keep=5` 拉 10 条 → 库内仅 5 条(且 pushed=0 的记录不被裁)
4. 完整周期:调度间隔 10 分钟观察 2–3 轮,确认无重复、无漏推
5. 失败重试:停 OneBot 触发一轮 → 恢复后自动补推

验收:QQ 端收到与用户给定格式**逐字一致**的消息(标题/空行/正文/图片顺序/URL);连续 3 轮无重复推送。

---

## 验证方案汇总(各阶段通用)

| 手段 | 用途 |
|---|---|
| `tests/mock_onebot_server.py` | 无需真 QQ,校验消息段结构、鉴权、限速 API 响应、失败重试 |
| `--dry-run` | 只抓取入库不推送,隔离排查抓取层 |
| `sqlite3 data/weibo.db "select uid,count(*),sum(pushed) from posts group by uid"` | 核对入库与推送覆盖 |
| `launchctl kickstart` / `schtasks /run` | 验证调度触发与日志落盘 |
| `--verbose` 日志 | 每轮摘要:新帖数、推送成功/失败、重推 |

## 交付物清单(按阶段)

| 阶段 | 交付文件 |
|---|---|
| 0 | `pyproject.toml`(改造)、`uv.lock`、`src/weibo_qq_webhook/{__init__,__main__,cli}.py`(probe) |
| 1 | `config.py`、`storage.py`、`tests/test_storage.py` |
| 2 | `weibo_client.py`、`runner.py` 骨架、`tests/test_incremental.py` |
| 3 | `message_builder.py`、`onebot.py`、`push.py`、`tests/mock_onebot_server.py`、`tests/test_message_builder.py` |
| 4 | `config.example.toml`、`launchd/com.weibo.qq-webhook.plist`、`scripts/*`、日志配置 |
| 5 | 联调报告(矩阵 checklist) |

## 风险回滚点

- 阶段 0 失败(3.14 兼容):`.python-version` → 3.13,`uv sync` 重试
- 阶段 2 反爬加剧(432 频发):启用 Playwright Cookie 登录态(`login_cookies=True` + chromium,国内网络安装走 npmmirror 镜像),或降低频率至 15 分钟
- 阶段 5 file 模式路径问题(OneBot 实现不接受裸绝对路径):改 `image.file_uri = true`,或切换 `image.mode = "base64"`
