"""命令行入口。

阶段 0 仅提供 --probe 摸底子命令,用于验证 crawl4weibo 的事实结论
(见 development/01-feasibility.md §2.1)。完整流程在阶段 2/3 实现。
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from logging.handlers import RotatingFileHandler

# 微博图床尺寸段:原图 large / 数字档 mw2000,mw690... / 其他档位
_SINAIMG_SIZE_RE = re.compile(
    r"sinaimg\.cn/(?:large|mw\d+|orj360|bmiddle|small|thumb150|woriginal)"
)


def probe(
    uid: str,
    expand: bool,
    count: int,
    use_browser_cookies: bool,
    login_cookies: bool,
    cookie_storage_path: str | None,
) -> int:
    """拉取指定 uid 第 1 页并打印前 count 条 Post 的关键字段。"""
    from crawl4weibo import WeiboClient

    client = WeiboClient(
        use_browser_cookies=use_browser_cookies,
        login_cookies=login_cookies,
        cookie_storage_path=cookie_storage_path,
    )
    try:
        posts = client.get_user_posts(uid, page=1, expand=expand)
    except Exception as exc:  # NetworkError / RateLimitError 等
        print(f"拉取失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    if not posts:
        print("该账户第 1 页无微博")
        return 0

    print(f"第 1 页共 {len(posts)} 条\n")
    for i, p in enumerate(posts[:count], 1):
        print(f"--- 第 {i} 条 ---")
        print(f"id:         {p.id}")
        print(f"bid:        {p.bid}")
        print(f"user_id:    {p.user_id}")
        print(f"created_at: {p.created_at}")
        print(f"text[:80]:  {p.text[:80]!r}")
        print(f"pic_urls({len(p.pic_urls)}):")
        for u in p.pic_urls[:3]:
            print(f"  原图:   {u}")
            print(f"  mw690:  {_SINAIMG_SIZE_RE.sub('sinaimg.cn/mw690', u)}")
        print(f"URL 构造:   https://weibo.com/{p.user_id}/{p.id}(mid,与用户示例格式一致)")
        print()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="weibo-qq-webhook",
        description="微博 → OneBot11 推送工具",
    )
    parser.add_argument("--probe", metavar="UID", help="摸底:拉取指定 uid 第 1 页并打印 Post 字段")
    parser.add_argument("--expand", action="store_true", help="probe 时展开长文(每帖有 1-3s 库内延迟)")
    parser.add_argument("--count", type=int, default=3, help="probe 打印的条数(默认 3)")
    parser.add_argument(
        "--no-browser-cookies",
        action="store_true",
        help="probe 时用纯 requests 获取访客 cookie(不需要 Playwright chromium)",
    )
    parser.add_argument(
        "--login-cookies",
        action="store_true",
        help="probe 时使用已登录的 Playwright storage state(需已装 chromium)",
    )
    parser.add_argument(
        "--cookie-storage",
        metavar="PATH",
        default=None,
        help="storage state 文件路径(缺省 ~/.crawl4weibo/weibo_storage_state.json)",
    )
    parser.add_argument("--config", metavar="PATH", default="config.toml", help="配置文件路径(阶段 1 起使用)")
    parser.add_argument("--dry-run", action="store_true", help="只抓取入库,不推送(阶段 3 起使用)")
    parser.add_argument("--verbose", action="store_true", help="输出调试信息")
    args = parser.parse_args(argv)

    if args.probe:
        return probe(
            args.probe,
            expand=args.expand,
            count=args.count,
            use_browser_cookies=not args.no_browser_cookies,
            login_cookies=args.login_cookies,
            cookie_storage_path=args.cookie_storage,
        )

    import dataclasses

    from .config import Config, ConfigError
    from .runner import run

    try:
        cfg = Config.load(args.config)
    except ConfigError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        cfg = dataclasses.replace(
            cfg, app=dataclasses.replace(cfg.app, dry_run=True)
        )

    level = logging.DEBUG if args.verbose else getattr(logging, cfg.app.log_level)
    log_format = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"
    date_format = "%Y-%m-%d %H:%M:%S"
    logging.basicConfig(level=level, format=log_format, datefmt=date_format)
    # 文件日志:logs/app.log,5MB × 3 轮转,UTF-8(02 文档 §8)
    log_dir = cfg.base_dir / "logs"
    log_dir.mkdir(exist_ok=True)
    file_handler = RotatingFileHandler(
        log_dir / "app.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(logging.Formatter(log_format, datefmt=date_format))
    logging.getLogger().addHandler(file_handler)
    # crawl4weibo 自带 handler,禁止向上传播避免日志重复
    logging.getLogger("crawl4weibo").propagate = False
    return run(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
