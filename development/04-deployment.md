# Windows 部署与真实联调指南

> 前置阅读:[01-feasibility.md](./01-feasibility.md)、[02-architecture.md](./02-architecture.md)、[03-implementation-steps.md](./03-implementation-steps.md)
> 适用场景:把本项目部署到装有 OneBot11 的 Windows 机器上,完成真实 QQ 收发验证(03 文档阶段 5)。

## 1. 准备清单

在 Windows 部署机上准备:

| # | 事项 | 说明 |
|---|---|---|
| 1 | 拷贝代码 | 把项目目录整体拷到 Windows(建议排除 `.venv/`、`data/`、`logs/`、`.git/`;或直接 git clone + 拷贝 config.toml) |
| 2 | 环境前提 | 安装 Python 3.10+(3.14 亦可,已实测);可选安装 uv;OneBot11 实现(go-cqhttp / NapCat 等)已运行 |
| 3 | 登录态 | 把 `weibo_storage_state.json` 拷到 Windows 默认位置 `%USERPROFILE%\.crawl4weibo\weibo_storage_state.json`,**或在 config.toml 的 `[weibo].cookie_storage_path` 指向实际路径**(注意反斜杠转义或用正斜杠)。登录态无法跨设备转移时,可在 Windows 上重新登录获取:跑 `uv run python -m weibo_qq_webhook --probe <uid> --login-cookies` 会弹出浏览器登录(先把 `cookie_storage_path` 指向一个不存在的路径并临时加 `--verbose` 观察;更简单的方式是参考 crawl4weibo README 的 `WeiboClient(login_cookies=True, cookie_storage_path=...)` 用法写个小脚本) |
| 4 | 编辑 config.toml | `[[onebot]]` 数组:每项一个推送目标,可配多个(每条微博广播到所有目标);`target_id` = 真实 QQ 号(私聊)或群号(群聊),`message_type` 对应 private/group;OneBot 配了 access_token 就填 `token`;`image.mode` 默认 file(同机);账户可加 `exclude_patterns = ["^恭喜@"]` 过滤不关注的推文(命中则入库但不推送) |

## 2. 部署步骤

```powershell
# 1) 环境准备(venv/依赖/chromium,国内网络自动走镜像)
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1

# 2) 试运行:只抓取入库,不推送(首次建库基线)
powershell -ExecutionPolicy Bypass -File scripts\run.ps1 --dry-run

# 3) 真实跑一轮(推送到 OneBot)
powershell -ExecutionPolicy Bypass -File scripts\run.ps1

# 4) 安装定时任务(每 10 分钟;可 -Interval 调整)
powershell -ExecutionPolicy Bypass -File scripts\install_schtasks.ps1

# 5) 手动触发验证调度
schtasks /run /tn weibo-qq-webhook
schtasks /query /tn weibo-qq-webhook
```

日志落盘:`logs\app.log`(5MB × 3 轮转)。调度输出:`schtasks` 不捕获 stdout,以 app.log 为准。

## 2.1 代码更新(部署后)

项目以 **editable 模式**安装(setup_windows.ps1 已统一,uv 路径亦然),因此:

| 场景 | 操作 |
|---|---|
| 日常更新代码 | 直接覆盖/拉取代码文件即可,**无需重装**,下一次任务触发自动用新代码;也可一条命令:`powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1`(git pull + 同步依赖) |
| 依赖变化(如升级 crawl4weibo、pyproject 改动) | 运行 `scripts\update_windows.ps1`(或重跑 setup_windows.ps1) |
| 不需要动的 | 计划任务(仍指向同一 python.exe)、config.toml、`data\weibo.db`、登录态 |
| 更新后验证 | `schtasks /run /tn weibo-qq-webhook`,然后查看 `logs\app.log` |

> 注意:如果安装时用的是无 uv 的 `pip install .` 旧路径(非 editable),首次更新前请重跑一次 setup_windows.ps1,此后即转为 editable 模式。

## 3. 阶段 5 真实联调 checklist

| # | 项目 | 操作 | 预期 |
|---|---|---|---|
| 1 | 私聊消息 | `message_type="private"` + 真实 QQ 号,等一条新微博或手动把某帖翻回待推(`sqlite3` 不可用时用 DB 工具执行 `UPDATE posts SET pushed=0 WHERE id='...'`) | QQ 收到:标题+空行+正文+图片+URL,与用户给定格式一致 |
| 2 | 群聊消息 | `message_type="group"` + 群号 | 同上,群内收到 |
| 3 | 图片 file 模式 | `image.mode="file"` | 图片正常显示;`data\images\` 有缓存文件 |
| 4 | 图片 base64 模式 | `image.mode="base64"` | 图片正常显示,消息体积较大 |
| 5 | 图片 url 模式 | `image.mode="url"` | 依赖 OneBot 端访问微博图床;失败则切回 base64 |
| 6 | 保留裁剪 | 临时 `storage.keep=5`,跑几轮 | 库内每账户 ≤5 条(pushed=0 不裁);不重复推送 |
| 7 | 失败重试 | 停掉 OneBot → 触发一轮 → 重启 OneBot → 再触发 | 停期间 `push_error` 有值、`push_attempts` 递增;恢复后自动补推 |
| 8 | 连续观察 | 正常间隔跑 3 轮以上 | 无重复、无漏推、日志摘要正常 |

## 4. 问题排查表

| 现象 | 排查 |
|---|---|
| `推送失败(第 N 次): OneBot 不可达或超时` | OneBot 未启动 / host、port 配置错误;恢复后自动补推,无需干预 |
| `鉴权失败(HTTP 401/403)` | OneBot 配了 access_token → 填 `onebot.token`;或 token 填错 |
| QQ 收到消息但图片显示异常 | file 模式路径问题 → 试 `image.file_uri=true`;仍不行 → `image.mode="base64"` |
| 一轮耗时很长 | `expand=True` 长文有库内 1–3s/帖延迟,正常;多个账户可考虑减少 `poll_pages` |
| 拉取 432 频发 | 降低调度频率(≥10 分钟);确认登录态有效(登录态过期需在 Windows 上重新登录获取) |
| 中文乱码 | 确认日志/配置为 UTF-8;程序内部已统一 UTF-8,无需额外设置 |
| 任务未触发 | `schtasks /query /tn weibo-qq-webhook` 查状态;确认 python.exe 路径正确(`.venv\Scripts\`);必要时管理员权限重建任务 |

## 5. 与开发机(macOS)的差异对照

| 项 | macOS(开发) | Windows(部署) |
|---|---|---|
| 调度 | `scripts/install_launchd.sh`(launchd) | `scripts/install_schtasks.ps1`(任务计划程序) |
| 手动运行 | `scripts/run.sh` | `scripts\run.ps1` |
| 图片路径 | `/Users/.../data/images/x.jpg` | `C:\...\data\images\x.jpg`(裸绝对路径同样合法) |
| 登录态默认位置 | `~/.crawl4weibo/weibo_storage_state.json` | `%USERPROFILE%\.crawl4weibo\weibo_storage_state.json` |
| 依赖安装 | `uv sync` | `setup_windows.ps1`(uv 或 venv+pip 自动选择) |

## 6. 回滚点(来自 03 文档)

- 反爬加剧:降低频率至 15 分钟;重新获取登录态
- file 路径问题:`image.file_uri=true` 或 `image.mode="base64"`
- 想停推送只建库:`scripts\run.ps1 --dry-run`,或卸载任务 `install_schtasks.ps1 -Uninstall`
