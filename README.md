# weibo-qq-webhook

定期拉取指定微博账户的新微博,通过 OneBot11 或 QQ 官方机器人中转服务(`qq-webhook-relay`)推送到 QQ 的轻量工具。

- **数据源**:[crawl4weibo](https://pypi.org/project/crawl4weibo/)(0.5.2,无 Cookie 可跑,可选登录态)
- **存储**:SQLite 单文件,每账户默认保留最近 100 条(可配 `keep_all` 全部保留),增量去重与保留裁剪解耦
- **推送**:支持 OneBot11 HTTP API(`send_msg_rate_limited`)与 `qq-webhook-relay`(`POST /notify`),两者可单独启用或共存,按目标粒度独立补发
- **调度**:单次运行式 CLI,开发机 macOS 用 launchd,部署机 Windows 用任务计划程序

推送的消息格式:

```
来自 明日方舟终末地 的最新微博

<微博全文>
<按顺序输出所有图片>

https://weibo.com/7745672941/5336125826401521
```

## 快速开始(macOS 开发机)

```bash
# 1. 安装依赖(Python 3.14,uv)
uv sync

# 2. 安装 Playwright chromium(国内网络走镜像)
PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright uv run playwright install chromium

# 3. 准备微博登录态:第一次手动登录(弹出浏览器),持久化到默认位置
uv run python -c "
from crawl4weibo import WeiboClient
WeiboClient(login_cookies=True, cookie_storage_path='reference/weibo_storage_state.json')
"

# 4. 配置
cp config.example.toml config.toml   # 修改 accounts / onebot 等

# 5. 摸底验证(拉取指定 uid 第 1 页并打印字段)
uv run python -m weibo_qq_webhook --probe 7745672941 --login-cookies --cookie-storage reference/weibo_storage_state.json

# 6. 跑一轮(--dry-run 只抓取入库不推送)
uv run python -m weibo_qq_webhook --config config.toml --dry-run
uv run python -m weibo_qq_webhook --config config.toml

# 7. 安装定时调度(每 10 分钟,默认 600s)
./scripts/install_launchd.sh                 # 可加 --interval <秒>
launchctl kickstart -k gui/$(id -u)/com.weibo.qq-webhook   # 立即触发一次
./scripts/install_launchd.sh --uninstall     # 卸载
```

## Docker 部署(云服务器 + `qq-webhook-relay`)

容器内常驻轮询(默认 `POLL_INTERVAL=600` 秒),默认 `network_mode: host` 直连宿主机 `127.0.0.1` 的 `qq-webhook-relay`:

```bash
# 1. 准备挂载目录与配置文件
mkdir -p data/images logs state
cp config.example.toml config.toml
# 编辑 config.toml:
#   - [weibo].cookie_storage_path = "state/weibo_storage_state.json"
#   - 启用 [[qq_relay]] (url = "http://127.0.0.1:8080", 填 token / openid / image_base_url)
#   - 注释或删除 [[onebot]]

# 2. 从 PC/Mac 迁移旧数据
#    - 停掉 PC 端定时任务,避免重复推送
#    - 拷贝 data/weibo.db 到 ./data/weibo.db(含 seen_ids,不会重推历史帖)
#    - 拷贝登录态到 ./state/weibo_storage_state.json(云服务器无 GUI 无法弹窗登录)

# 3. 构建并先试运行一轮(传入参数时单次执行后退出)
docker compose build
docker compose run --rm weibo-qq-webhook --dry-run

# 4. 启动常驻轮询并查看日志
docker compose up -d
docker compose logs -f
```

宿主机 Nginx 只需暴露 `./data/images/` 供腾讯服务器拉取 `media[].url`,图片缓存上限由 `[image].max_cache_mb`(默认 `500`,按条目从旧到新清理,跳过待推帖)自动控制。

## Windows 部署

生产部署在 Windows(与 OneBot11 服务器同机)。完整步骤、联调 checklist 与排查表见 [development/04-deployment.md](development/04-deployment.md):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1      # 环境准备(依赖 + chromium)
# 编辑 config.toml:onebot.target_id = 真实 QQ 号/群号,token 按需填写
powershell -ExecutionPolicy Bypass -File scripts\run.ps1 --dry-run      # 试运行
powershell -ExecutionPolicy Bypass -File scripts\run.ps1                # 真实推送一轮
powershell -ExecutionPolicy Bypass -File scripts\install_schtasks.ps1   # 安装定时任务(每 10 分钟)
schtasks /run /tn weibo-qq-webhook                                     # 手动触发
```

部署后更新代码:项目以 editable 模式安装,**覆盖代码文件即生效**(无需重装);依赖变化时跑 `scripts\update_windows.ps1`。详见 [development/04-deployment.md](development/04-deployment.md) §2.1。

## 配置(config.toml)

```toml
[app]
db_path = "data/weibo.db"        # 相对 config.toml 所在目录
log_level = "INFO"
dry_run = false                  # true = 只抓取入库,不推送
poll_pages = 2                   # 每账户每轮最多翻页数
first_run_pages = 1              # 首次建库拉取页数
first_run_push = false           # 首次不推送存量(建议保持 false)

[[accounts]]                     # 可配置多个账户,各自独立去重/裁剪
uid = "7745672941"
name = "明日方舟终末地"
# exclude_patterns = ["^恭喜@"]  # 可选:正则(匹配清洗后正文),命中则入库但不推送

[weibo]
login_cookies = true             # 已登录 cookie(需 chromium)
cookie_storage_path = "~/.crawl4weibo/weibo_storage_state.json"

[storage]
keep = 100                       # 每账户保留最近 N 条
keep_all = false                 # true = 全部保留

[[onebot]]                      # 可配置多个目标;可与 [[qq_relay]] 共存或只保留其一
host = "127.0.0.1"
port = 5700
token = ""                       # OneBot 的 access_token,空 = 不鉴权
message_type = "private"         # private | group
target_id = 123456789            # 私聊 = QQ 号,群聊 = 群号
rate_limited = true              # send_msg_rate_limited(500ms 排队防风控)
timeout = 15

# [[qq_relay]]                    # 可选:QQ 官方机器人中转服务(qq-webhook-relay)
# url = "http://127.0.0.1:8080"   # 同机部署直连回环地址;远程部署填公网 HTTPS 地址
# token = ""                      # Authorization: Bearer <token>
# target_type = "user"            # user(单聊) | group(群聊)
# openid = ""                     # 通过中转仓库 scripts/get_openid.py 获取
# image_base_url = "https://example.com/weibo-images"  # 托管 image.cache_dir 的公网基地址
# timeout = 60                    # 建议 >= 60s(中转端上传超时默认 30s)
# verify_tls = true               # OpenFrp/反代证书异常时可设为 false

[image]
mode = "file"                    # file | base64 | url
cache_dir = "data/images"
size = "mw690"                   # mw690 | mw2000 | large
max_images_per_msg = 9           # 超出拆多条
max_image_mb = 10                # base64 单图上限,超限降级 file
file_uri = false
max_cache_mb = 500               # 图片缓存目录上限(MB),超限按条目删最旧(0 = 不限制)

[message]
include_url = true
text_max_len = 0                 # 0 = 不截断
```

完整说明见 [development/02-architecture.md](development/02-architecture.md) §3。

### 使用 `qq-webhook-relay` 说明

- **平滑切换或并存**:删除/注释 `[[onebot]]` 仅留 `[[qq_relay]]` 即可切换;两者同时配置时每条微博会向所有目标广播,且按目标键独立追踪送达状态与失败补发。
- **防盗链与图片托管(无 Base64)**:`qq_relay` 会忽略 `image.mode = "url"`,始终复用本地下载缓存(`image.cache_dir`)避免腾讯服务器直拉 `sinaimg.cn` 触发 403,然后按 `{image_base_url}/{文件名}` 构造公网 URL 通过 `media[].url` 传给中转服务(不使用 `file_data` Base64)。部署时只需用 Nginx 等静态服务把 `image.cache_dir` 暴露到公网即可:
  ```nginx
  location /weibo-images/ {
      alias /path/to/weibo-qq-webhook/data/images/;
  }
  ```
  注意必须是**公网**可访问的 URL(供腾讯服务器拉取,`127.0.0.1` 不行);QQ 官方文档标注 `file_type=1` 仅支持 `png/jpg`,若遇 `.gif`/`.webp` 需在部署联调时留意是否触发 `850019`。
- **获取 `openid` / `group_openid`**:在中转仓库运行 `scripts/get_openid.py`(同时监听 `C2C_MESSAGE_CREATE` 和 `GROUP_AT_MESSAGE_CREATE`),填入 `openid` 字段即可。
- **超时与 TLS**:服务端默认上传超时为 30s,`qq_relay.timeout` 默认 60s;同机部署时 `url` 可直连 `http://127.0.0.1:<端口>`,跨机走 OpenFrp 等 HTTPS 转发若遇证书校验问题可将 `verify_tls` 设为 `false`(默认 `true`)。

## 命令行

```
uv run python -m weibo_qq_webhook --config config.toml [--dry-run] [--verbose]
uv run python -m weibo_qq_webhook --probe <uid> [--login-cookies] [--cookie-storage PATH] [--count N]
```

日志:控制台 + `logs/app.log`(5MB × 3 轮转)。

## 工作原理

1. **增量拉取**:crawl4weibo 无 since_id 参数,按页拉取、本地去重——已见 id 集合 = `posts ∪ seen_ids`(seen_ids 只增不裁,防止被裁剪的旧帖"重现"),整页粒度判断停止(兼容置顶帖)
2. **推送容错**:推送状态持久化在 SQLite(`pushed/push_attempts/push_error`),每轮重推所有未成功记录,OneBot 宕机不丢消息
3. **调度**:单次运行后退出,launchd / 任务计划程序按间隔触发,崩溃自动恢复,不会并发重入

## 开发

```bash
uv run pytest                      # 64 个测试
uv run python tests/mock_onebot_server.py   # 假 OneBot11 服务器(无需真实 QQ 联调)
uv run python tests/mock_onebot_server.py --fail   # 失败模式(验证重试)
```

设计文档:

- [development/01-feasibility.md](development/01-feasibility.md) —— 可行性评估(事实核实与风险对策)
- [development/02-architecture.md](development/02-architecture.md) —— 架构设计(表结构、算法、消息组装、调度)
- [development/03-implementation-steps.md](development/03-implementation-steps.md) —— 分阶段实施步骤与验收
- [development/04-deployment.md](development/04-deployment.md) —— Windows 部署与真实联调指南

## 目录结构

```
src/weibo_qq_webhook/
├── cli.py               # 命令行入口(--probe / --config / --dry-run)
├── config.py            # TOML 配置加载与校验
├── weibo_client.py      # crawl4weibo 封装:增量拉取、文本清洗
├── storage.py           # SQLite:去重、保留裁剪、推送状态
├── message_builder.py   # Post → OneBot11 消息段 / qq_relay 文本
├── onebot.py            # OneBot11 HTTP 客户端
├── qq_relay.py          # qq-webhook-relay HTTP 客户端
├── push.py              # 推送编排:图片下载/URL 托管、多目标广播、pending 重推
└── runner.py            # 单次运行主流程
scripts/                 # macOS(launchd)/ Windows(schtasks)调度与运行脚本
launchd/                 # launchd plist 模板
tests/                   # pytest + mock_onebot_server.py
```
