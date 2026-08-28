"""单次运行主流程编排(阶段 2:抓取→去重→入库→裁剪;推送在阶段 3 接入)。

一次运行:加载配置 → 逐账户增量拉取 → 入库 → 记录 seen → 保留裁剪 → 摘要。
"""

from __future__ import annotations

import logging

from .config import Config
from .push import push_pending
from .storage import Storage
from .weibo_client import clean_text, create_client, fetch_new_posts

logger = logging.getLogger(__name__)


def run(cfg: Config) -> int:
    """执行一轮完整流程:逐账户增量拉取入库 → 保留裁剪 → 重推 pending。"""
    client = create_client(cfg)
    with Storage(cfg.app.db_path) as storage:
        for account in cfg.accounts:
            uid = account.uid
            known = storage.known_ids(uid)
            before = set(known)
            first_run = not known
            max_pages = cfg.app.first_run_pages if first_run else cfg.app.poll_pages

            new_posts = fetch_new_posts(client, uid, known, max_pages=max_pages)
            # 首次运行且不推存量:基线直接置 pushed=1,不进待推队列
            pushed = 1 if (first_run and not cfg.app.first_run_push) else 0
            inserted = 0
            for post in new_posts:
                post.text = clean_text(post.text)  # type: ignore[attr-defined]
                if storage.insert_post(post, uid, pushed=pushed):
                    inserted += 1
            storage.record_seen(uid, known - before)
            deleted = storage.retention(uid, cfg.storage.keep, cfg.storage.keep_all)

            name = account.name or uid
            logger.info(
                "账户 %s(%s):本轮新帖 %d 条,入库 %d 条,裁剪 %d 条",
                name,
                uid,
                len(new_posts),
                inserted,
                len(deleted),
            )
        stats = push_pending(cfg, storage)
        targets_n = len(cfg.onebot)
        suffix = f"(目标 {targets_n} 个)" if targets_n > 1 else ""
        logger.info("推送:成功 %d 条,失败 %d 条%s", stats["ok"], stats["failed"], suffix)
    return 0
