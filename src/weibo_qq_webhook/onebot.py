"""OneBot11 HTTP 客户端(见 development/02-architecture.md §6)。"""

from __future__ import annotations

import logging
from typing import Any

import requests

from .config import OneBotConfig

logger = logging.getLogger(__name__)


class OneBotError(Exception):
    """OneBot 调用失败(网络/鉴权/协议错误),message 为可读原因。"""


def send_msg(cfg: OneBotConfig, segments: list[dict[str, Any]]) -> bool:
    """发送一条消息(单个消息块)。

    成功返回 True(含 rate_limited 排队的 async 响应);
    任何失败抛 OneBotError,由上层记入 push_error 留待重推。
    """
    action = "send_msg_rate_limited" if cfg.rate_limited else "send_msg"
    url = f"http://{cfg.host}:{cfg.port}/{action}"
    body: dict[str, Any] = {
        "message_type": cfg.message_type,
        "message": segments,
    }
    body["user_id" if cfg.message_type == "private" else "group_id"] = cfg.target_id
    headers = {"Authorization": f"Bearer {cfg.token}"} if cfg.token else {}

    try:
        resp = requests.post(url, json=body, timeout=cfg.timeout, headers=headers)
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise OneBotError(f"OneBot 不可达或超时: {exc}") from exc
    if resp.status_code in (401, 403):
        raise OneBotError(f"鉴权失败(HTTP {resp.status_code}),请检查 onebot.token")
    if resp.status_code != 200:
        raise OneBotError(f"HTTP 状态码 {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise OneBotError(f"响应不是 JSON: {resp.text[:200]}") from exc

    status = data.get("status")
    retcode = data.get("retcode")
    if status in ("ok", "async") and retcode in (0, 1):
        return True
    raise OneBotError(f"status={status!r} retcode={retcode!r}")
