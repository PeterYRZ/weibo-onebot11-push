"""推送编排:图片三模式、pending 重推、多块发送(见 development/02-architecture.md §4.4/§5)。"""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any, Callable

import requests

from .config import Config, ConfigError, OneBotConfig, target_key
from .message_builder import build_messages, resize_image_url
from .onebot import OneBotError, send_msg
from .storage import Storage

logger = logging.getLogger(__name__)

_VALID_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp")


def _download(url: str, dest: Path, timeout: int = 30) -> bool:
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("图片下载失败 %s: %s", url, exc)
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(resp.content)
    return True


def _as_uri(path: Path) -> str:
    return path.resolve().as_uri()


def _image_fields(cfg: Config, row: dict[str, Any]) -> list[str]:
    """把 pic_urls 按 image.mode 解析为 OneBot image 段的 file 值。

    - file:下载到 cache_dir 后返回绝对路径(或 file:// URI)
    - base64:下载后 base64 内嵌;单图超 max_image_mb 自动降级 file
    - url:不下载,URL 尺寸段替换后直传
    下载失败的图片跳过(记 WARNING),不阻塞其余图片与文本。
    """
    mode = cfg.image.mode
    uid, pid = row["uid"], row["id"]
    fields: list[str] = []
    for i, u in enumerate(row["pic_urls"]):
        if mode == "url":
            fields.append(resize_image_url(u, cfg.image.size))
            continue

        ext = Path(u.split("?", 1)[0]).suffix.lower()
        if ext not in _VALID_EXTS:
            ext = ".jpg"
        dest = cfg.image.cache_dir / f"{uid}_{pid}_{i}{ext}"
        if not dest.exists():
            if not _download(resize_image_url(u, cfg.image.size), dest):
                continue
        if mode == "file":
            fields.append(_as_uri(dest) if cfg.image.file_uri else str(dest))
        else:  # base64
            content = dest.read_bytes()
            if len(content) > cfg.image.max_image_mb * 1024 * 1024:
                logger.info(
                    "图片 %s 超过 %dMB,降级 file 模式", dest.name, cfg.image.max_image_mb
                )
                fields.append(_as_uri(dest) if cfg.image.file_uri else str(dest))
            else:
                fields.append("base64://" + base64.b64encode(content).decode("ascii"))
    return fields


def push_pending(
    cfg: Config,
    storage: Storage,
    sender: Callable[[OneBotConfig, list[dict[str, Any]]], bool] | None = None,
) -> dict[str, int]:
    """重推所有 pushed=0 的记录(多目标广播),返回 {"ok": n, "failed": n}。

    - 每条待推帖对每个配置目标各发一次(消息块相同,只组装一次);
      全部目标送达才置整帖 pushed=1
    - 按目标粒度补发:某目标失败只记错误,下轮只补发未送达的目标,
      已送达目标不重复发送
    - sender 为注入的发送函数(测试用),签名 (target, segments),
      默认 onebot.send_msg
    - dry_run 时只打印组装预览,不下载图片、不发送、不改状态
    """
    pending = storage.pending_posts()
    if not pending:
        return {"ok": 0, "failed": 0}
    targets = cfg.onebot
    name_by_uid = {a.uid: (a.name or a.uid) for a in cfg.accounts}

    if cfg.app.dry_run:
        # 预览模式:不下载图片、不发送、不改状态,也不要求 target_id 已配置
        for row in pending:
            fields = [resize_image_url(u, cfg.image.size) for u in row["pic_urls"]]
            blocks = build_messages(
                text=row["text"],
                pic_urls=row["pic_urls"],
                post_id=row["id"],
                user_id=row["uid"],
                account_name=name_by_uid.get(row["uid"], row["uid"]),
                image_fields=fields,
                image_cfg=cfg.image,
                message_cfg=cfg.message,
            )
            logger.info(
                "[dry-run] 帖子 %s 将发送 %d 块消息 × %d 个目标",
                row["id"],
                len(blocks),
                len(targets),
            )
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug("[dry-run] 消息内容: %s", blocks)
        return {"ok": 0, "failed": 0}

    if any(t.target_id == 0 for t in targets):
        raise ConfigError(
            "onebot.target_id 未配置(0),无法推送;若只想建库请用 --dry-run"
        )
    if sender is None:
        sender = lambda target, segs: send_msg(target, segs)  # noqa: E731

    target_keys = {target_key(t) for t in targets}
    stats = {"ok": 0, "failed": 0}
    for row in pending:
        fields = _image_fields(cfg, row)
        blocks = build_messages(
            text=row["text"],
            pic_urls=row["pic_urls"],
            post_id=row["id"],
            user_id=row["uid"],
            account_name=name_by_uid.get(row["uid"], row["uid"]),
            image_fields=fields,
            image_cfg=cfg.image,
            message_cfg=cfg.message,
        )
        delivered = set(row["pushed_targets"])
        for target in targets:
            key = target_key(target)
            if key in delivered:
                continue
            try:
                for segs in blocks:
                    sender(target, segs)
            except OneBotError as exc:
                storage.mark_failed(row["id"], f"{key}: {exc}")
                stats["failed"] += 1
                logger.error(
                    "帖子 %s 推送到目标 %s 失败(第 %d 次): %s",
                    row["id"],
                    key,
                    row["push_attempts"] + 1,
                    exc,
                )
                continue
            delivered = storage.add_pushed_target(row["id"], key)
        if target_keys <= delivered:
            storage.mark_pushed(row["id"])
            stats["ok"] += 1
            logger.info(
                "帖子 %s 推送成功(%d 块 × %d 目标)",
                row["id"],
                len(blocks),
                len(targets),
            )
    return stats
