"""Post → OneBot11 消息段数组(见 development/02-architecture.md §5)。

严格按用户给定格式:标题 + 空行 + 正文 → 按顺序插入图片段 → 末尾 URL。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from .config import ImageConfig, MessageConfig

# 微博图床尺寸段:原图 large / 数字档 mw2000、mw690… / 其他档位
SINAIMG_SIZE_RE = re.compile(
    r"sinaimg\.cn/(?:large|mw\d+|orj360|bmiddle|small|thumb150|woriginal)"
)


def resize_image_url(url: str, size: str) -> str:
    """把微博图床 URL 的尺寸段替换为指定档位;非新浪图床 URL 原样返回。"""
    return SINAIMG_SIZE_RE.sub(f"sinaimg.cn/{size}", url)


def build_messages(
    text: str,
    pic_urls: Sequence[str],
    post_id: str,
    user_id: str,
    account_name: str,
    image_fields: Sequence[str],
    image_cfg: ImageConfig,
    message_cfg: MessageConfig,
) -> list[list[dict[str, Any]]]:
    """构造一条微博的消息段数组;图片数超 max_images_per_msg 时拆多条。

    - image_fields: 已按图片模式解析好的 image 段 file 值,与 pic_urls 同序
    - 第 1 条 = 标题 + 空行 + 正文 + 前 N 图;后续条 = 仅剩余图片;URL 附最后一条
    """
    title = f"来自 {account_name} 的最新微博"
    if message_cfg.text_max_len and len(text) > message_cfg.text_max_len:
        text = text[: message_cfg.text_max_len] + "…"
    header = f"{title}\n\n{text}"

    blocks: list[list[dict[str, Any]]] = []
    segs: list[dict[str, Any]] = [{"type": "text", "data": {"text": header}}]
    img_count = 0
    for field in image_fields:
        if img_count >= image_cfg.max_images_per_msg:
            blocks.append(segs)
            segs = []
            img_count = 0
        segs.append({"type": "image", "data": {"file": field}})
        img_count += 1

    if message_cfg.include_url:
        segs.append(
            {
                "type": "text",
                "data": {"text": f"\nhttps://weibo.com/{user_id}/{post_id}"},
            }
        )
    blocks.append(segs)
    return blocks


def build_relay_text(
    text: str,
    post_id: str,
    user_id: str,
    account_name: str,
    message_cfg: MessageConfig,
) -> str:
    """构造 qq-webhook-relay 文本正文:标题 + 空行 + 正文 + 可选末尾 URL。"""
    title = f"来自 {account_name} 的最新微博"
    if message_cfg.text_max_len and len(text) > message_cfg.text_max_len:
        text = text[: message_cfg.text_max_len] + "…"
    parts = [title]
    if text:
        parts.append(text)
    if message_cfg.include_url:
        parts.append(f"https://weibo.com/{user_id}/{post_id}")
    return "\n\n".join(parts)
