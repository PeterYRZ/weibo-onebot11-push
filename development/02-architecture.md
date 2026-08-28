# 架构设计:微博 → OneBot11 推送工具

> 前置阅读:[01-feasibility.md](./01-feasibility.md)(事实核实与风险对策)
> 平台策略:**开发 macOS,部署 Windows(与 OneBot 服务器同机)**,代码与调度方案双平台可运行。

## 1. 总体架构与调用链

```
  macOS: launchd ─┐                    ┌──────────────────────────────┐
                  ├──▶  单次运行 CLI(runner.py 编排)  ◀── Windows: 任务计划程序
                  │      ①拉取 ②去重 ③入库 ④裁剪 ⑤推送       (二者二选一,间隔可配置)
                  └──────────────────────────────────────┘
                            │                  │
              ┌─────────────▼───────┐   ┌──────▼──────────────┐
              │ weibo_client.py      │   │ onebot.py            │
              │ (crawl4weibo 封装:   │   │ (requests POST       │
              │  增量拉取/文本清洗/   │   │  send_msg[_rate_    │
              │  图片下载)            │   │  limited])           │
              └─────────────┬───────┘   └──────┬──────────────┘
                            │   message_builder│(消息段组装)
                 ┌──────────▼──────────────────▼─────┐
                 │ storage.py  SQLite(data/weibo.db) │
                 │ 已见 id 集合 / 入库 / 保留裁剪 /    │
                 │ 推送状态(pushed/attempts/error)    │
                 └──────────┬────────────────────────┘
                            │ file 模式图片缓存
                 ┌──────────▼────────┐        ┌─────────────────┐
                 │ data/images/       │──────▶│ OneBot11 服务器   │──▶ QQ
                 │ {uid}_{id}_{i}.jpg │        │ (同机,HTTP :5700)│
                 └───────────────────┘        └─────────────────┘
```

一次运行的主流程(`runner.py`):

```
加载配置 → 逐账户: fetch_new_posts(增量) → insert_post(入库) → retention(裁剪)
        → push_pending(): 逐条 pending 记录 → 下载图片 → build_messages → send_msg
                        → 成功置 pushed=1 / 失败记 push_error(下轮自动重推)
        → 输出本轮摘要日志 → 退出
```

## 2. 目录结构

```
weibo-qq-webhook/
├── pyproject.toml              # hatchling + src 布局 + crawl4weibo==0.5.2 + [project.scripts]
├── .python-version             # 3.14(兜底 3.13)
├── config.example.toml         # 配置模板(入库)
├── config.toml                 # 实际配置(gitignore)
├── scripts/
│   ├── run.sh                  # macOS 手动运行
│   ├── run.ps1                 # Windows 手动运行
│   ├── install_launchd.sh      # macOS 调度安装
│   └── install_schtasks.ps1    # Windows 调度安装
├── launchd/
│   └── com.weibo.qq-webhook.plist
├── src/weibo_qq_webhook/
│   ├── __init__.py
│   ├── __main__.py             # python -m weibo_qq_webhook
│   ├── cli.py                  # argparse: --config / --dry-run / --verbose / --probe
│   ├── config.py               # TOML 加载 + 校验(tomllib + dataclass)
│   ├── weibo_client.py         # crawl4weibo 封装:增量拉取、文本清洗、图片下载
│   ├── storage.py              # SQLite:建表、known_ids、插入、保留裁剪、推送状态
│   ├── message_builder.py      # Post → OneBot 消息段数组
│   ├── onebot.py               # OneBot11 HTTP 客户端(requests)
│   ├── push.py                 # 推送编排:图片三模式、pending 重推、多块发送
│   └── runner.py               # 单次运行主流程
├── tests/                      # pytest + mock_onebot_server.py
├── data/                       # weibo.db、images/(运行时生成,gitignore)
├── logs/                       # stdout/stderr/app 日志(gitignore)
├── development/                # 本文档集
└── reference/                  # 参考资料(gitignore)
```

**跨平台约定**:
- 所有路径经 `pathlib.Path` 处理,不手写路径字符串拼接
- 配置中的相对路径(如 `data/weibo.db`)以 **config.toml 所在目录**为锚解析,保证 macOS/Windows 语义一致
- 文件读写显式 `encoding="utf-8"`;SQLite 连接 `check_same_thread=False` + 单进程访问(调度器保证不并发)

## 3. 配置设计(config.toml)

```toml
[app]
db_path = "data/weibo.db"        # 相对 config.toml 所在目录,或绝对路径
log_level = "INFO"               # DEBUG / INFO / WARNING / ERROR
dry_run = false                  # true = 只抓取入库,不推送(调试)
poll_pages = 2                   # 每账户每轮最多翻页数(常规轮询)
first_run_pages = 1              # 首次(库中无该 uid 记录)拉取页数
first_run_push = false           # 首次是否推送存量(false = 只建库)

[[accounts]]
uid = "7745672941"
name = "明日方舟终末地"           # 展示名;缺省时用接口返回的 screen_name
# exclude_patterns = ["^恭喜@"]  # 可选:正则(匹配清洗后正文),命中则入库但不推送

[weibo]
login_cookies = true             # 使用已登录 cookie(需 Playwright chromium)
cookie_storage_path = "~/.crawl4weibo/weibo_storage_state.json"  # Playwright storage state

[storage]
keep = 100                       # 每账户保留最近 N 条
keep_all = false                 # true = 全部保留,忽略 keep

[[onebot]]                      # 可配置多个目标,每条微博广播到所有目标
host = "127.0.0.1"
port = 5700
token = ""                       # access_token,空 = 不发 Authorization 头
message_type = "private"         # private | group
target_id = 123456789            # 私聊 = QQ 号,群聊 = 群号
rate_limited = true              # true = 用 send_msg_rate_limited(500ms 排队防风控)
timeout = 15                     # HTTP 超时(秒)

[image]
mode = "file"                    # file | base64 | url
cache_dir = "data/images"        # file/base64 模式的下载缓存目录
size = "mw690"                   # 下载/直传尺寸:mw690 | mw2000 | large
max_images_per_msg = 9           # 单条消息最多图片数,超出拆多条
max_image_mb = 10                # base64 单图上限(MB),超限自动降级 file
file_uri = false                 # true = file 模式发 file:// URI(裸绝对路径一般即可)

[message]
include_url = true               # 消息末尾附微博链接
text_max_len = 0                 # 正文最大字符数,0 = 不截断
```

## 4. 数据与算法

### 4.1 SQLite 表结构

```sql
CREATE TABLE IF NOT EXISTS posts (
    id            TEXT PRIMARY KEY,      -- 微博 mid(Post.id),去重主键
    uid           TEXT NOT NULL,         -- 账户 uid
    bid           TEXT NOT NULL,         -- Post.bid,构造 URL 用
    text          TEXT NOT NULL,         -- 清洗后正文
    created_at    TEXT,                  -- 微博发布时间 ISO8601
    pic_urls      TEXT NOT NULL DEFAULT '[]',  -- JSON 数组(large 原图 URL)
    fetched_at    TEXT NOT NULL,         -- 本工具入库时间 ISO8601
    pushed        INTEGER NOT NULL DEFAULT 0,  -- 0 = 待推(至少一个目标未送达),1 = 全部目标送达
    pushed_targets TEXT NOT NULL DEFAULT '[]', -- JSON 数组:已送达的目标 key
    push_attempts INTEGER NOT NULL DEFAULT 0,
    push_error    TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_uid_fetched ON posts(uid, fetched_at DESC);
CREATE INDEX IF NOT EXISTS idx_posts_pushed      ON posts(pushed);

-- 已见过的 id,只增不裁:与 posts 分表,去重与保留裁剪解耦
CREATE TABLE IF NOT EXISTS seen_ids (
    uid TEXT NOT NULL,
    id  TEXT NOT NULL,
    PRIMARY KEY (uid, id)
);
```

要点:保留策略**不裁剪 pushed=0 的记录**(避免"待重推"被裁剪删掉,重试与裁剪互相打架)。

### 4.2 增量去重算法(page 制,无 since_id,含置顶帖)

```
fetch_new_posts(uid):
    known = storage.known_ids(uid)            # posts ∪ seen_ids 的 set(内存)
    pages = first_run_pages if 库中无该 uid 记录 else poll_pages
    new_posts = []
    for page in 1..pages:
        posts = client.get_user_posts(uid, page=page, expand=True)
        if posts 为空: break                   # 拉到底
        fresh = [p for p in posts if p.id not in known]
        new_posts.extend(fresh)
        known.update(p.id for p in posts)      # 防本批页间重复
        if not fresh: break                    # 整页无新帖 → 后续页必然更旧,终止
    return new_posts
```

- **为什么按整页停止而非页内"撞见即停"**:实测时间线顺序为 [置顶帖(时间更早), 最新, …, 更旧]。置顶帖恒在 known 中,若页内第 0 位撞见已见 id 即返回,每轮都会在置顶帖处终止而漏掉其后的新帖
- 正确性:known 是时间线的连续前缀(置顶之后),整页无新帖说明已进入已知前缀,后续页不可能有新帖
- **known = posts ∪ seen_ids**:seen_ids 只增不裁。保留裁剪会删掉 posts 记录,若去重只依赖 posts,被裁的旧帖会在下一轮"重现"并被重推(keep < 每轮页数×页容量时必然发生);seen_ids 使去重与裁剪解耦,实测验证(删 posts 记录后重跑仍 0 新帖)
- 复杂度:每账户每轮 ≤ `poll_pages` 次请求;`expand=True` 展开长文时每帖另有库内 1–3s 延迟
- 首次运行语义:`first_run_pages=1` + `first_run_push=false` → 只把最近 1 页入库,基线直接置 `pushed=1`(不进待推队列),从第二轮开始只推增量
- 容错:单帖解析失败时库仅记 ERROR 日志、其余帖正常返回,不需特殊处理;某页拉取异常(CrawlError)时本轮放弃该账户,已收集的新帖保留,下轮调度自动续拉

### 4.3 保留裁剪(每次入库后执行)

```sql
-- keep_all = false 时,每账户按 fetched_at 保留最近 N 条(只裁已推送的)
DELETE FROM posts WHERE uid = ? AND pushed = 1 AND id NOT IN (
    SELECT id FROM posts WHERE uid = ? AND pushed = 1
    ORDER BY fetched_at DESC LIMIT ?)
```

顺带删除被裁剪记录对应的缓存图片(`cache_dir/{uid}_{id}_{i}.jpg`,删除失败仅告警)。

### 4.4 推送失败重试(调度器模式的核心容错)

```
每轮 push_pending()(多目标广播):
    for post in (SELECT * FROM posts WHERE pushed = 0 ORDER BY uid, fetched_at):
        blocks = 下载图片 + build_messages        # 消息对所有目标相同,只组装一次
        for target in 配置的每个目标:
            if target.key ∈ post.pushed_targets: continue   # 已送达,跳过
            ok = send_msg(target, blocks)
            成功 → add_pushed_target(post, target.key)
            失败 → push_attempts += 1, push_error = <target.key: 原因>,继续下一目标
        全部目标送达 → UPDATE pushed = 1, push_attempts = 0, push_error = NULL
        push_attempts ≥ 10 → WARNING 日志(不放弃,提示人工介入)
```

- 目标键 = `{host}:{port}|{message_type}|{target_id}`,送达状态按目标粒度记录在 `pushed_targets` JSON 列,**部分目标失败时下轮只补发未送达目标,已送达目标不重复**
- OneBot 未启动、401/403 鉴权失败、网络超时均只记状态不崩溃;launchd / schtasks 下一轮触发时自动续推。本轮新帖入库即进入 `pushed=0` 队列,与历史失败记录同轮处理

## 5. 消息组装(严格按用户格式)

用户要求的消息格式:

```
来自 {账户名} 的最新微博
<空行>
{微博全文}
{按顺序输出该微博的所有图片}
<空行>
https://weibo.com/{uid}/{mid}(微博 URL,mid = Post.id,与用户示例格式一致)
```

实现(`message_builder.build_messages(post, account_name, cfg) -> list[list[segment]]`):

```python
header = f"来自 {account_name} 的最新微博\n\n{clean_text}"
segs = [{"type": "text", "data": {"text": header}}]
for i, u in enumerate(urls):                       # 严格按 pic_urls 数组序
    segs.append({"type": "image", "data": {"file": image_field(u, i)}})
if cfg.message.include_url:
    segs.append({"type": "text",
                 "data": {"text": f"\nhttps://weibo.com/{post.user_id}/{post.id}"}})
```

规则与边界:

| 项 | 规则 |
|---|---|
| 文本清洗 | 实测 text 以纯文本为主,但保留清洗层以防个别帖含 HTML:`<br>`/`<br/>` → `\n`;去除其余标签(emoji `<img>` 保留 alt 文本或丢弃);`html.unescape`;压缩连续空白;超过 `text_max_len` 截断加「…」。**必须 `expand=True` 拉取**,否则长文带「 ...全文」截断标记 |
| 图片拆分 | 图片数 > `max_images_per_msg` 时拆多条:第 1 条 = 标题+正文+前 N 图,后续条 = 仅剩余图片段,URL 附最后一条;返回 `list[list[segment]]` |
| 发送语义 | **全部块成功才置 pushed=1**;任一块失败整帖下轮重推(顺序确定,重复风险可接受,日志可观测) |
| 尺寸替换 | `pic_urls` 实测为 `sinaimg.cn/mw2000/` 档 URL;正则替换尺寸段 `sinaimg.cn/(large\|mw\d+\|orj360\|bmiddle\|small\|thumb150\|woriginal)` → `sinaimg.cn/{image.size}`(base64/url 模式按 `image.size` 配置,默认 mw690) |

`image_field` 三模式(配置 `image.mode`):

| 模式 | 行为 | 适用 |
|---|---|---|
| `file`(默认) | 下载到 `cache_dir/{uid}_{id}_{i}.jpg`,发**裸绝对路径**(macOS `/Users/...`、Windows `D:\...` 均合法);`file_uri=true` 时发 `file://` 前缀 | 同机部署,最稳、零体积膨胀 |
| `base64` | 下载 mw690 中图 → `base64://` 前缀;单图超 `max_image_mb` 自动降级 file | 跨机部署、OneBot 无法访问本地文件时 |
| `url` | 不下载,URL 尺寸后缀替换后直传 | 依赖 OneBot 端能访问微博图床 |

## 6. OneBot11 客户端契约(onebot.py)

```
POST http://{host}:{port}/{action}
Header: Content-Type: application/json
        [Authorization: Bearer {token}](token 非空时)
Body:   {
          "message_type": "private" | "group",
          "user_id" | "group_id": {target_id},     -- 按 message_type 二选一
          "message": [{segment}, ...]
        }
action: send_msg_rate_limited(rate_limited = true)| send_msg(false)
```

成功判定:`HTTP 200` 且 `status ∈ {"ok","async"}` 且 `retcode ∈ {0,1}`(`async` 是限速排队的正常响应)。
失败分类:401/403 → 配置错误,告警日志;连接失败/超时/非 200 → 标记失败留待重推;其余 retcode → 记入 `push_error`。

## 7. 调度器双平台方案

核心形态:**单次运行后退出的 CLI**,与两种调度器天然匹配;调度间隔建议 ≥5 分钟(规避微博风控)。

### 7.1 macOS(开发期):launchd

`launchd/com.weibo.qq-webhook.plist`(模板,绝对路径按实际替换):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.weibo.qq-webhook</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/youhuang/Codes/weibo-qq-webhook/.venv/bin/python</string>
    <string>-m</string><string>weibo_qq_webhook</string>
    <string>--config</string>
    <string>/Users/youhuang/Codes/weibo-qq-webhook/config.toml</string>
  </array>
  <key>WorkingDirectory</key><string>/Users/youhuang/Codes/weibo-qq-webhook</string>
  <key>StartInterval</key><integer>600</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>/Users/youhuang/Codes/weibo-qq-webhook/logs/stdout.log</string>
  <key>StandardErrorPath</key><string>/Users/youhuang/Codes/weibo-qq-webhook/logs/stderr.log</string>
</dict>
</plist>
```

```bash
cp launchd/com.weibo.qq-webhook.plist ~/Library/LaunchAgents/
launchctl load    ~/Library/LaunchAgents/com.weibo.qq-webhook.plist   # 安装
launchctl unload  ~/Library/LaunchAgents/com.weibo.qq-webhook.plist   # 卸载
launchctl kickstart -k gui/$(id -u)/com.weibo.qq-webhook              # 立即手动触发一次
```

### 7.2 Windows(部署):任务计划程序

```powershell
schtasks /create /tn weibo-qq-webhook `
  /tr "\"C:\path\weibo-qq-webhook\.venv\Scripts\python.exe\" -m weibo_qq_webhook --config C:\path\weibo-qq-webhook\config.toml" `
  /sc minute /mo 10
schtasks /run /tn weibo-qq-webhook      # 手动触发
schtasks /query /tn weibo-qq-webhook    # 查看状态
schtasks /delete /tn weibo-qq-webhook   # 删除
```

要点:直接调 venv 内 python.exe **绝对路径**,不依赖 PATH;launchd `StartInterval` 与 schtasks `/mo` 均在上次运行**结束后**重新计时,不会并发重入;机器休眠期间的触发顺延执行,可接受。

## 8. 日志

- 双 handler,级别均为 `app.log_level`(默认 INFO):控制台 + `logs/app.log`(RotatingFileHandler 5MB × 3,UTF-8,目录自动创建)
- 关键事件:每账户新帖数、每次推送成功/失败(retcode 与错误)、重推、裁剪条数、dry-run 预览
- 格式统一:`2026-08-28 10:30:00 [INFO] [runner] 账户 明日方舟终末地:本轮新帖 2 条,入库 2 条,裁剪 0 条`

## 9. 决策记录(ADR)

| # | 决策 | 理由 | 未采纳的备选 |
|---|---|---|---|
| 1 | HTTP 客户端复用 requests | crawl4weibo 已依赖,零新增 | httpx(无必要新依赖) |
| 2 | 配置用 TOML + 标准库 tomllib | Py 3.14 标准库,零依赖 | YAML(需 PyYAML) |
| 3 | src 布局 + hatchling | uv 生态标准,可安装、可测试导入 | 平铺脚本(不利于 pytest) |
| 4 | 单次运行式 CLI | 与 launchd / schtasks 天然匹配,崩溃自愈 | 常驻进程(需服务管理,高频拉取易触发风控) |
| 5 | 推送状态持久化在 SQLite | 进程无状态,调度器模式下唯一可靠的跨轮重试载体 | 内存队列(进程退出即丢) |
| 6 | 整帖重推(多块消息) | 状态模型简单;重复推送可接受且有日志可观测 | 逐块状态(复杂度不值) |
| 7 | 默认 file 图片模式 | 同机部署最稳、零体积膨胀 | base64(体积 +33%)/ url(依赖 OneBot 端网络) |
| 8 | 保留策略不裁 pushed=0 | 重试与裁剪互不干扰 | 一刀切裁剪(会丢待推消息) |
| 9 | seen_ids 只增不裁,与 posts 分表 | 去重与保留裁剪解耦:被裁的旧帖不会"重现"为重推;体积极小(每账户约每年万行量级) | known 仅从 posts 取(裁剪后旧帖重推);时间水位线(同秒帖漏判) |
| 10 | 多目标按目标粒度送达追踪(pushed_targets JSON 列) | 部分目标失败时,下轮只补发未送达目标,已送达目标不重复 | 整帖级重推(部分失败造成重复消息);独立 deliveries 表(改动面更大) |
| 11 | 排除正则按账户配置,过滤帖入库但置 pushed=1 | 过滤帖信息完整保留、永不推送;入库后自然被 known 覆盖,不重现、不干扰翻页 | 过滤帖不入库(信息丢失);过滤帖仅记 seen(同样丢失) |
