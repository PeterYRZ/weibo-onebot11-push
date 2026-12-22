"""QQ 官方机器人中转服务(qq-webhook-relay) HTTP 客户端。"""

from __future__ import annotations

from typing import Any

import requests

from .config import QQRelayConfig


class QQRelayError(Exception):
    """QQ Relay 调用失败(网络/TLS/鉴权/业务错误),message 为可读原因。"""


def _format_error(data: Any) -> str:
    if not isinstance(data, dict):
        return str(data)[:200]
    parts = []
    if data.get("err_code") is not None:
        parts.append(f"err_code={data['err_code']}")
    if data.get("message"):
        parts.append(str(data["message"]))
    if data.get("trace_id"):
        parts.append(f"trace_id={data['trace_id']}")
    return " ".join(parts) or str(data)[:200]


def send_notify(cfg: QQRelayConfig, payload: dict[str, Any]) -> bool:
    """向 qq-webhook-relay 发送一条通知(POST /notify)。

    payload 应包含 text / markdown / 可选 media(不含目标字段,由此函数按配置填充)。
    成功返回 True;任何失败抛 QQRelayError,由上层记入 push_error 留待重推。
    """
    url = f"{cfg.url.rstrip('/')}/notify"
    body = dict(payload)
    body["openid" if cfg.target_type == "user" else "group_openid"] = cfg.openid
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if cfg.token:
        headers["Authorization"] = f"Bearer {cfg.token}"

    try:
        resp = requests.post(
            url,
            json=body,
            headers=headers,
            timeout=cfg.timeout,
            verify=cfg.verify_tls,
        )
    except requests.RequestException as exc:
        raise QQRelayError(f"QQ 中转服务不可达或请求失败: {exc}") from exc

    try:
        data = resp.json()
    except ValueError:
        data = None

    detail = _format_error(data) if data is not None else resp.text[:200]
    if resp.status_code == 401:
        raise QQRelayError(f"鉴权失败(HTTP 401),请检查 qq_relay.token: {detail}")
    if resp.status_code != 200:
        raise QQRelayError(f"HTTP 状态码 {resp.status_code}: {detail}")
    if data is None:
        raise QQRelayError(f"响应不是 JSON: {resp.text[:200]}")
    if data.get("ok") is True:
        return True
    raise QQRelayError(f"推送失败: {detail}")
