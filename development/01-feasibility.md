# 可行性评估:微博 → OneBot11 推送工具

> 日期:2026-08-27
> 结论:**可行**。核心链路(拉取 → 去重 → 存储 → 推送)均有现成能力支撑,主要风险点(增量机制、反爬、双平台部署)均有明确对策。

## 1. 项目目标

- 定期(建议 5–10 分钟)拉取指定微博账户的新微博
- 本地 SQLite 存储,保留策略可配置(默认每账户保留最近 100 条,可设全部保留)
- 新内容通过 OneBot11 HTTP API 推送到 QQ(私聊/群聊可配置)
- 开发平台 macOS(uv + Python 3.14.4),生产部署 Windows(与 OneBot 服务器同机)

## 2. 事实核实结论

以下结论均经过核实,来源标注于每项之后(均非推测)。

### 2.1 crawl4weibo(数据源)

| # | 结论 | 来源 |
|---|---|---|
| 1 | 最新版 **0.5.2**,`requires_python >=3.9`、**无上界 → Python 3.14 可安装** | PyPI JSON(2026-08-27 实测) |
| 2 | 硬依赖:requests>=2.25.0、lxml>=4.6.0、tqdm>=4.60.0、python-dateutil>=2.8.0、playwright>=1.48.0;playwright 为 py3-none 纯 wheel(浏览器二进制独立下载),无编译产物,3.14 无安装风险 | PyPI JSON |
| 3 | `WeiboClient()` **无 Cookie 即可运行**(自动模拟移动端 UA);可选 Playwright 浏览器登录态:`login_cookies=True` + `playwright install chromium`,登录一次后持久化复用 | reference/crawl4weibo_README_zh.md |
| 4 | `get_user_posts(uid, page=1, expand=False, with_comments=False, comment_limit=10, use_proxy=True) -> list[Post]`,**返回纯列表**(无分页对象);空页返回 `[]` | crawl4weibo GitHub 源码 core/client.py |
| 5 | **无 since_id / 时间增量参数**——分页是 page 制,增量去重必须由本项目在本地完成 | 同上 |
| 6 | `expand=True` 展开长文时,每条长帖额外调用 `get_post_by_bid`,**请求间有 1–3s 随机延迟** → 每轮翻页数必须设上限 | 同上 |
| 7 | Post 模型字段:`id`(mid)、`bid`(base62)、`user_id`、`text`、`created_at`(datetime,带时区)、`pic_urls`(list)、`video_url(s)`、`is_long_text`、`retweeted_status`。**实测修正**:pic_urls 实际为 `sinaimg.cn/mw2000/` 档 URL(非 large);text 实测为纯文本为主(长文在 `expand=False` 时带「 ...全文」截断标记);部分帖解析失败时仅记 ERROR 日志、列表仍返回(实测 12 条中 1 条失败) | crawl4weibo GitHub 源码 models/post.py、utils/parser.py + 阶段 0 实测 |
| 8 | 微博 URL 用 mid 构造:`https://weibo.com/{user_id}/{id}`,与用户示例 `https://weibo.com/7745672941/5336125826401521`(正是实测第 4 条帖子的 id)逐字一致;bid 形式同样可解析 | 阶段 0 实测 |
| 9 | 内置 432 风控处理(指数退避重试);统一异常 `RateLimitError`、`NetworkError`、`UserNotFoundError`;可选代理池(`ProxyPoolConfig`)/ 单请求代理(`add_proxy`) | reference/crawl4weibo_README_zh.md |
| 10 | **用户时间线含置顶帖**:第 1 页顺序实测为 [置顶(更早), 最新, …, 更旧] —— 置顶帖固定排在最前,其余按新→旧。增量算法必须按「整页粒度」判断停止(见 02 §4.2),页内「撞见已见 id 即停」会被置顶帖误伤 | 阶段 0 实测(账户 7745672941 第 1 页 11 条) |
| 11 | 纯 requests 方式(use_browser_cookies=False)实测被 432 反爬拦截 → **必须使用浏览器方式获取 cookie**;默认 `use_browser_cookies=True` 依赖 chromium,国内网络需镜像:`PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright uv run playwright install chromium` | 阶段 0 实测 |

### 2.2 OneBot11(推送通道)

| # | 结论 | 来源 |
|---|---|---|
| 1 | OneBot11 有 4 种通信方式,**不存在名为 "webhook" 的官方概念**。本项目所需的"主动向服务器发消息"对应 **HTTP 方式:客户端主动 POST `http://<host>:<port>/<action>`**(OneBot 作为 HTTP 服务端,默认 127.0.0.1:5700)。用户所说的"webhook 指令"即此 HTTP API 调用。HTTP POST 是事件上报方向(OneBot → 我们),方向相反,不适用 | reference/onebot-11-reference/communication/README.md、http.md、http-post.md |
| 2 | 发消息 API:`send_msg`(message_type=private/group + user_id/group_id)、`send_private_msg`、`send_group_msg`;`message` 参数可传**消息段数组** | reference/onebot-11-reference/api/public.md |
| 3 | text 段:`{"type":"text","data":{"text":"..."}}`;image 段:`{"type":"image","data":{"file":"..."}}`,`file` 支持:**绝对路径(含 Windows 格式,如 `D:\...\1.jpg`)、`file://` URI、网络 URL、`base64://` 前缀** —— 同机部署下本地文件路径合法 | reference/onebot-11-reference/message/segment.md |
| 4 | 鉴权:请求头 `Authorization: Bearer <access_token>` 或 query `?access_token=`(token 为空则不鉴权) | reference/onebot-11-reference/communication/authorization.md |
| 5 | 响应:`{"status":"ok\|async\|failed","retcode":0\|1\|其他,"data":{"message_id":...}}`;HTTP 401=缺 token、403=错 token、406=Content-Type 错、400=正文格式错、404=API 不存在,其余一律 200 | reference/onebot-11-reference/api/README.md、communication/http.md |
| 6 | 所有 API 支持 `_rate_limited` 后缀(排队限速,`api.rate_limit_interval` 默认 500ms)防 QQ 风控;限速 API 响应 `status="async"`(retcode=1)表示已排队,视为成功 | reference/onebot-11-reference/api/README.md |
| 7 | `send_msg` 参数 `message_type` + (`user_id` 或 `group_id`)与"私聊/群聊均可配置"需求完全匹配 | reference/onebot-11-reference/api/public.md |

### 2.3 双平台(开发 macOS / 部署 Windows)

| # | 结论 |
|---|---|
| 1 | uv、requests、lxml、tqdm、python-dateutil 均有 Windows wheel;playwright 官方支持 Windows |
| 2 | OneBot11 协议文档 image 段示例即含 Windows 路径(`file:///C:\Users\Richard\Pictures\1.png`),同机 file 模式在 Windows 成立 |
| 3 | Windows 下的调度等价物:「任务计划程序」(schtasks),与"单次运行后退出"的 CLI 形态天然匹配(见 02 文档 §7) |
| 4 | 代码层对策:全程 `pathlib`、文件读写显式 `encoding="utf-8"`、日志走 logging 文件 handler,规避 Windows 路径分隔符与 GBK 控制台问题 |

## 3. 风险与对策

| 风险 | 影响 | 对策 | 状态 |
|---|---|---|---|
| 无 since_id,增量只能靠 page 制 | 无法直接"只拉新增" | 本地维护已见 id 集合;逐页拉取,**整页粒度停止**:整页无新帖才终止(置顶帖使页内"撞见即停"失效,见 02 §4.2);页数上限 `poll_pages` | 方案已定(02 §4.2) |
| 反爬/风控(432、限频) | 拉取失败甚至封 IP | 库内置指数退避重试;调度间隔 ≥5 分钟;`poll_pages` 默认 2;必要时启用 Playwright Cookie 登录态;极端情况代理池 | 缓解 |
| 首轮存量刷屏 | 首次运行把历史微博全推给 QQ | 首次运行(`first_run_pages=1`)只建库**不推送**,推送从第二轮增量开始,建库与推送解耦 | 已消除 |
| text 为原始 HTML | 消息里出现 `<br/>` 等标签 | 自建清洗:`<br>`→换行、去标签、`html.unescape`、压缩空白(02 §5) | 方案已定 |
| Python 3.14 兼容 | 依赖装不上/运行异常 | 元数据无上界、无编译型依赖,风险极低;兜底:`.python-version` 改 3.13 后 `uv sync` | 低 |
| OneBot 宕机/离线 | 消息丢失 | `pushed` 状态持久化在 SQLite,每轮重推所有未推送记录,调度器模式下自动恢复(02 §4.4) | 已消除 |
| 图片体积(base64 模式) | 消息过大、发送慢 | 下载 mw690 中图(约 100–300KB/张)而非原图;单图超 `max_image_mb` 自动降级 file 模式;默认 file 模式本身零膨胀 | 缓解 |
| file 模式受同机部署约束 | 换机器后本地路径失效 | 部署架构即同机;若未来拆分部署,切换 `image.mode = "base64"` 即可,无需改代码 | 已接受 |

## 4. 结论

**可行性:高。** 三个关键依赖全部验证通过:

1. **数据源**:crawl4weibo 0.5.2 无 Cookie 可用、Python 3.14 兼容、返回字段满足消息格式的全部需求(正文、图片、URL 均可构造)
2. **存储**:SQLite(标准库 sqlite3)满足去重、保留裁剪、推送状态管理
3. **推送**:OneBot11 HTTP API + 消息段数组完全支持目标消息格式;同机部署下图片本地路径直接可用

需要自研的核心逻辑只有两处:**page 制增量去重** 与 **推送失败重试状态管理**,均为常规逻辑,无技术障碍。
