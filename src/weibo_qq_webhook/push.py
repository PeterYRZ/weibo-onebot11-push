"""推送编排:图片三模式、pending 重推、多块发送(见 development/02-architecture.md §4.4/§5)。"""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any, Callable

import requests

from .config import Config, ConfigError, OneBotConfig, QQRelayConfig, target_key
from .message_builder import build_messages, build_relay_text, resize_image_url
from .onebot import OneBotError, send_msg
from .qq_relay import QQRelayError, send_notify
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


def _image_cache_path(
    cache_dir: Path, uid: str, pid: str, idx: int, url: str, suffix: str = ""
) -> Path:
    ext = Path(url.split("?", 1)[0]).suffix.lower()
    if ext not in _VALID_EXTS:
        ext = ".jpg"
    return cache_dir / f"{uid}_{pid}_{idx}{suffix}{ext}"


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

        dest = _image_cache_path(cfg.image.cache_dir, uid, pid, i, u)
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


def _download_qq_relay_images(cfg: Config, row: dict[str, Any]) -> list[Path]:
    """下载微博图片到本地缓存(避免腾讯服务器直拉 sinaimg.cn 触发 403)。"""
    uid, pid = row["uid"], row["id"]
    paths: list[Path] = []
    for i, u in enumerate(row["pic_urls"]):
        dest = _image_cache_path(cfg.image.cache_dir, uid, pid, i, u)
        if not dest.exists() and not _download(resize_image_url(u, cfg.image.size), dest):
            continue
        paths.append(dest)
    return paths


def push_pending(
    cfg: Config,
    storage: Storage,
    sender: Callable[[OneBotConfig, list[dict[str, Any]]], bool] | None = None,
    relay_sender: Callable[[QQRelayConfig, dict[str, Any]], bool] | None = None,
) -> dict[str, int]:
    """重推所有 pushed=0 的记录(多目标广播),返回 {"ok": n, "failed": n}。

    - 每条待推帖对每个配置目标(onebot + qq_relay)各发一次;
      全部目标送达才置整帖 pushed=1
    - 按目标粒度补发:某目标失败只记错误,下轮只补发未送达的目标,
      已送达目标不重复发送
    - sender / relay_sender 为注入的发送函数(测试用)
    - dry_run 时只打印组装预览,不下载图片、不发送、不改状态
    """
    pending = storage.pending_posts()
    if not pending:
        return {"ok": 0, "failed": 0}
    onebot_targets = cfg.onebot
    relay_targets = cfg.qq_relay
    total_targets = len(onebot_targets) + len(relay_targets)
    name_by_uid = {a.uid: (a.name or a.uid) for a in cfg.accounts}

    if cfg.app.dry_run:
        # 预览模式:不下载图片、不发送、不改状态,也不要求 target 已配置
        for row in pending:
            account_name = name_by_uid.get(row["uid"], row["uid"])
            if onebot_targets:
                fields = [resize_image_url(u, cfg.image.size) for u in row["pic_urls"]]
                blocks = build_messages(
                    text=row["text"],
                    pic_urls=row["pic_urls"],
                    post_id=row["id"],
                    user_id=row["uid"],
                    account_name=account_name,
                    image_fields=fields,
                    image_cfg=cfg.image,
                    message_cfg=cfg.message,
                )
                logger.info(
                    "[dry-run] 帖子 %s 将向 OneBot 发送 %d 块消息 × %d 个目标",
                    row["id"],
                    len(blocks),
                    len(onebot_targets),
                )
                if logger.isEnabledFor(logging.DEBUG):
                    logger.debug("[dry-run] OneBot 消息内容: %s", blocks)
            if relay_targets:
                relay_text = build_relay_text(
                    text=row["text"],
                    post_id=row["id"],
                    user_id=row["uid"],
                    account_name=account_name,
                    message_cfg=cfg.message,
                )
                logger.info(
                    "[dry-run] 帖子 %s 将向 qq_relay 发送 1 条通知(%d 张图) × %d 个目标",
                    row["id"],
                    len(row["pic_urls"]),
                    len(relay_targets),
                )
                if logger.isEnabledFor(logging.DEBUG):
                    logger.debug("[dry-run] qq_relay 文本内容: %s", relay_text)
        return {"ok": 0, "failed": 0}

    if any(t.target_id == 0 for t in onebot_targets):
        raise ConfigError(
            "onebot.target_id 未配置(0),无法推送;若只想建库请用 --dry-run"
        )
    if any(not t.url for t in relay_targets):
        raise ConfigError(
            "qq_relay.url 未配置,无法推送;若只想建库请用 --dry-run"
        )
    if any(not t.openid for t in relay_targets):
        raise ConfigError(
            "qq_relay.openid 未配置,无法推送;若只想建库请用 --dry-run"
        )
    if (
        any(not t.image_base_url for t in relay_targets)
        and any(row["pic_urls"] for row in pending)
    ):
        raise ConfigError(
            "qq_relay.image_base_url 未配置,无法生成公网图片 URL;若只想建库请用 --dry-run"
        )
    if sender is None:
        sender = lambda target, segs: send_msg(target, segs)  # noqa: E731
    if relay_sender is None:
        relay_sender = lambda target, payload: send_notify(target, payload)  # noqa: E731

    target_keys = {target_key(t) for t in onebot_targets} | {
        target_key(t) for t in relay_targets
    }
    stats = {"ok": 0, "failed": 0}
    for row in pending:
        account_name = name_by_uid.get(row["uid"], row["uid"])
        delivered = set(row["pushed_targets"])
        pending_onebot = [t for t in onebot_targets if target_key(t) not in delivered]
        pending_relay = [t for t in relay_targets if target_key(t) not in delivered]

        if pending_onebot:
            fields = _image_fields(cfg, row)
            blocks = build_messages(
                text=row["text"],
                pic_urls=row["pic_urls"],
                post_id=row["id"],
                user_id=row["uid"],
                account_name=account_name,
                image_fields=fields,
                image_cfg=cfg.image,
                message_cfg=cfg.message,
            )
            for target in pending_onebot:
                key = target_key(target)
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

        if pending_relay:
            relay_text = build_relay_text(
                text=row["text"],
                post_id=row["id"],
                user_id=row["uid"],
                account_name=account_name,
                message_cfg=cfg.message,
            )
            image_paths = _download_qq_relay_images(cfg, row)
            for target in pending_relay:
                key = target_key(target)
                payload: dict[str, Any] = {
                    "text": relay_text,
                    "markdown": False,
                }
                if image_paths:
                    base_url = target.image_base_url.rstrip("/")
                    payload["media"] = [
                        {
                            "file_type": 1,
                            "url": f"{base_url}/{p.name}",
                            "file_name": p.name,
                        }
                        for p in image_paths
                    ]
                try:
                    relay_sender(target, payload)
                except QQRelayError as exc:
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
            logger.info("帖子 %s 推送成功(%d 目标)", row["id"], total_targets)
    return stats


def prune_image_cache(
    cfg: Config, protected_post_ids: set[str] | None = None
) -> tuple[int, int]:
    """按条目(uid_pid)淘汰最旧缓存图片,使 cache_dir 总大小 <= image.max_cache_mb。

    返回 (删除条目数, 释放字节数)。dry_run 或 max_cache_mb=0 时不执行删除;
    protected_post_ids 中的待推帖(pushed=0)会被跳过。
    """
    if cfg.app.dry_run or cfg.image.max_cache_mb <= 0:
        return (0, 0)
    cache_dir = cfg.image.cache_dir
    if not cache_dir.is_dir():
        return (0, 0)

    limit = cfg.image.max_cache_mb * 1024 * 1024
    groups: dict[tuple[str, str], list[tuple[Path, int, float]]] = {}
    total = 0
    for entry in cache_dir.iterdir():
        if not entry.is_file():
            continue
        parts = entry.stem.split("_")
        if len(parts) < 3:
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        groups.setdefault((parts[0], parts[1]), []).append((entry, st.st_size, st.st_mtime))
        total += st.st_size

    if total <= limit:
        return (0, 0)

    protected = protected_post_ids or set()
    ordered = sorted(
        groups.items(), key=lambda item: max(mtime for _, _, mtime in item[1])
    )
    deleted_entries = 0
    freed_bytes = 0
    for (_, pid), files in ordered:
        if total <= limit:
            break
        if pid in protected:
            continue
        entry_freed = 0
        for path, size, _ in files:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("删除缓存图片失败 %s: %s", path, exc)
                continue
            entry_freed += size
        if entry_freed:
            total -= entry_freed
            freed_bytes += entry_freed
            deleted_entries += 1

    if deleted_entries:
        logger.info(
            "图片缓存清理:删除 %d 条(释放 %.2fMB),当前约 %.2fMB(上限 %dMB)",
            deleted_entries,
            freed_bytes / (1024 * 1024),
            total / (1024 * 1024),
            cfg.image.max_cache_mb,
        )
    return (deleted_entries, freed_bytes)
