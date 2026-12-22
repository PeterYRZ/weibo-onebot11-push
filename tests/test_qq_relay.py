"""qq-webhook-relay 客户端与推送编排测试(mock HTTP,不触网)。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

from weibo_qq_webhook.config import Config, ConfigError, QQRelayConfig, target_key
from weibo_qq_webhook.message_builder import build_relay_text
from weibo_qq_webhook.onebot import OneBotError
from weibo_qq_webhook.push import push_pending
from weibo_qq_webhook.qq_relay import QQRelayError, send_notify
from weibo_qq_webhook.storage import Storage


def make_post(pid: str, **overrides) -> SimpleNamespace:
    defaults = dict(
        id=pid,
        bid=f"b{pid}",
        text=f"正文 {pid}",
        created_at=None,
        pic_urls=["https://wx1.sinaimg.cn/mw2000/a.jpg"],
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def make_relay_cfg(**overrides) -> QQRelayConfig:
    defaults = dict(
        url="https://relay.example.com/",
        token="test-secret",
        target_type="user",
        openid="USER_123",
        timeout=60,
        verify_tls=True,
        image_base_url="https://img.example.com/weibo-images",
    )
    defaults.update(overrides)
    return QQRelayConfig(**defaults)


def make_mock_resp(status_code=200, json_data=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    if json_data is None:
        resp.json.side_effect = ValueError("not json")
    else:
        resp.json.return_value = json_data
    return resp


@pytest.mark.parametrize(
    ("target_type", "openid_field", "openid_val"),
    [
        ("user", "openid", "USER_123"),
        ("group", "group_openid", "GROUP_456"),
    ],
)
def test_send_notify_request_contract(monkeypatch, target_type, openid_field, openid_val):
    mock_post = MagicMock(
        return_value=make_mock_resp(200, {"ok": True, "message_id": "m1"})
    )
    monkeypatch.setattr(requests, "post", mock_post)

    cfg = make_relay_cfg(target_type=target_type, openid=openid_val, verify_tls=False)
    media = [
        {
            "file_type": 1,
            "url": "https://img.example.com/weibo-images/7745672941_1_0.jpg",
            "file_name": "7745672941_1_0.jpg",
        }
    ]
    payload = {
        "text": "hello",
        "markdown": False,
        "media": media,
    }
    assert send_notify(cfg, payload) is True

    mock_post.assert_called_once()
    args, kwargs = mock_post.call_args
    assert args[0] == "https://relay.example.com/notify"
    assert kwargs["timeout"] == 60
    assert kwargs["verify"] is False
    assert kwargs["headers"] == {
        "Content-Type": "application/json; charset=utf-8",
        "Authorization": "Bearer test-secret",
    }
    assert kwargs["json"] == {
        "text": "hello",
        "markdown": False,
        "media": media,
        openid_field: openid_val,
    }
    assert ("group_openid" if target_type == "user" else "openid") not in kwargs["json"]
    # 不污染调用方传入的 payload
    assert openid_field not in payload


def test_send_notify_error_handling(monkeypatch):
    cfg = make_relay_cfg()

    # 401 鉴权失败
    monkeypatch.setattr(
        requests,
        "post",
        lambda *a, **kw: make_mock_resp(
            401, {"ok": False, "err_code": 401, "message": "bad token", "trace_id": "t1"}
        ),
    )
    with pytest.raises(QQRelayError, match="鉴权失败.*bad token.*t1"):
        send_notify(cfg, {"text": "hi"})

    # 502 业务失败带 err_code / trace_id
    monkeypatch.setattr(
        requests,
        "post",
        lambda *a, **kw: make_mock_resp(
            502,
            {
                "ok": False,
                "err_code": 40054005,
                "message": "upstream err",
                "trace_id": "tr-9",
            },
        ),
    )
    with pytest.raises(QQRelayError, match="HTTP 状态码 502.*40054005.*tr-9"):
        send_notify(cfg, {"text": "hi"})

    # 200 非 JSON
    monkeypatch.setattr(
        requests, "post", lambda *a, **kw: make_mock_resp(200, None, text="<html>oops")
    )
    with pytest.raises(QQRelayError, match="响应不是 JSON"):
        send_notify(cfg, {"text": "hi"})

    # 200 ok=false
    monkeypatch.setattr(
        requests,
        "post",
        lambda *a, **kw: make_mock_resp(200, {"ok": False, "message": "partial"}),
    )
    with pytest.raises(QQRelayError, match="推送失败.*partial"):
        send_notify(cfg, {"text": "hi"})

    # 网络/SSL/超时异常
    def raise_ssl(*a, **kw):
        raise requests.exceptions.SSLError("cert verify failed")

    monkeypatch.setattr(requests, "post", raise_ssl)
    with pytest.raises(QQRelayError, match="不可达或请求失败.*cert verify failed"):
        send_notify(cfg, {"text": "hi"})


def test_build_relay_text_formats_and_truncates():
    from weibo_qq_webhook.config import MessageConfig

    text = build_relay_text(
        text="0123456789ABCDEF",
        post_id="5336",
        user_id="7745672941",
        account_name="明日方舟终末地",
        message_cfg=MessageConfig(include_url=True, text_max_len=10),
    )
    assert text == (
        "来自 明日方舟终末地 的最新微博\n\n"
        "0123456789…\n\n"
        "https://weibo.com/7745672941/5336"
    )

    no_url = build_relay_text(
        text="",
        post_id="5336",
        user_id="7745672941",
        account_name="测试",
        message_cfg=MessageConfig(include_url=False, text_max_len=0),
    )
    assert no_url == "来自 测试 的最新微博"


def test_push_pending_qq_relay_downloads_and_uses_hosted_urls(tmp_path, monkeypatch):
    """即使 image.mode = 'url',qq_relay 也必须先本地下载再用 image_base_url 拼公网 URL(不含 file_data)。"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(
        """
[[accounts]]
uid = "7745672941"
name = "明日方舟终末地"

[[qq_relay]]
url = "http://127.0.0.1:8080"
token = "sec"
target_type = "group"
openid = "GRP_1"
image_base_url = "https://img1.example.com/weibo-images/"

[[qq_relay]]
url = "http://127.0.0.1:8080"
token = "sec"
target_type = "user"
openid = "USER_2"
image_base_url = "https://img2.example.com/static"

[image]
mode = "url"
size = "mw690"
cache_dir = "data/images"
""",
        encoding="utf-8",
    )
    cfg = Config.load(tmp_path / "config.toml")
    downloaded_urls = []

    def fake_download(url, dest, timeout=30):
        downloaded_urls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"img")
        return True

    monkeypatch.setattr("weibo_qq_webhook.push._download", fake_download)
    sent = []

    with Storage(tmp_path / "t.db") as storage:
        storage.insert_post(
            make_post(
                "1",
                pic_urls=[
                    "https://wx1.sinaimg.cn/mw2000/first.jpg",
                    "https://wx1.sinaimg.cn/mw2000/second.png?foo=1",
                ],
            ),
            uid="7745672941",
        )
        stats = push_pending(
            cfg, storage, relay_sender=lambda t, p: sent.append((t, p))
        )
        assert stats == {"ok": 1, "failed": 0}
        assert storage.pending_posts() == []

    # 多个目标共享同一次下载,不重复拉取微博图片
    assert downloaded_urls == [
        "https://wx1.sinaimg.cn/mw690/first.jpg",
        "https://wx1.sinaimg.cn/mw690/second.png?foo=1",
    ]
    assert len(sent) == 2
    t1, p1 = sent[0]
    t2, p2 = sent[1]
    assert t1.target_type == "group"
    assert p1["markdown"] is False
    assert p1["text"] == (
        "来自 明日方舟终末地 的最新微博\n\n"
        "正文 1\n\n"
        "https://weibo.com/7745672941/1"
    )
    assert p1["media"] == [
        {
            "file_type": 1,
            "url": "https://img1.example.com/weibo-images/7745672941_1_0.jpg",
            "file_name": "7745672941_1_0.jpg",
        },
        {
            "file_type": 1,
            "url": "https://img1.example.com/weibo-images/7745672941_1_1.png",
            "file_name": "7745672941_1_1.png",
        },
    ]
    assert t2.target_type == "user"
    assert p2["media"] == [
        {
            "file_type": 1,
            "url": "https://img2.example.com/static/7745672941_1_0.jpg",
            "file_name": "7745672941_1_0.jpg",
        },
        {
            "file_type": 1,
            "url": "https://img2.example.com/static/7745672941_1_1.png",
            "file_name": "7745672941_1_1.png",
        },
    ]
    assert all("file_data" not in m for _, p in sent for m in p["media"])


def test_missing_image_base_url_raises_only_when_post_has_images(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(
        """
[[accounts]]
uid = "1"

[[qq_relay]]
url = "http://127.0.0.1:8080"
openid = "U1"
""",
        encoding="utf-8",
    )
    cfg = Config.load(tmp_path / "config.toml")

    # 纯文本帖:无需 image_base_url 也能发送
    with Storage(tmp_path / "text_only.db") as storage:
        storage.insert_post(make_post("1", pic_urls=[]), uid="1")
        sent = []
        stats = push_pending(cfg, storage, relay_sender=lambda t, p: sent.append(p))
        assert stats == {"ok": 1, "failed": 0}
        assert "media" not in sent[0]

    # 含图帖:缺 image_base_url 直接报错阻止无图推送
    with Storage(tmp_path / "with_img.db") as storage:
        storage.insert_post(make_post("2"), uid="1")
        with pytest.raises(ConfigError, match="qq_relay.image_base_url 未配置"):
            push_pending(cfg, storage)


def test_coexist_retry_isolation(tmp_path, monkeypatch):
    """onebot 与 qq_relay 并存:一边失败另一边不重复推送。"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(
        """
[[accounts]]
uid = "7745672941"
name = "测试"

[[onebot]]
host = "127.0.0.1"
port = 5700
message_type = "private"
target_id = 10001

[[qq_relay]]
url = "http://127.0.0.1:8080"
token = "sec"
target_type = "user"
openid = "U1"

[image]
mode = "url"
""",
        encoding="utf-8",
    )
    cfg = Config.load(tmp_path / "config.toml")
    monkeypatch.setattr("weibo_qq_webhook.push._download", lambda *a, **kw: False)

    with Storage(tmp_path / "t.db") as storage:
        storage.insert_post(make_post("1", pic_urls=[]), uid="7745672941")

        # 第 1 轮:onebot 成功,qq_relay 失败
        onebot_calls, relay_calls = [], []

        def fail_relay(t, p):
            relay_calls.append(t)
            raise QQRelayError("relay down")

        stats = push_pending(
            cfg,
            storage,
            sender=lambda t, s: onebot_calls.append(t),
            relay_sender=fail_relay,
        )
        assert stats == {"ok": 0, "failed": 1}
        assert len(onebot_calls) == 1
        assert len(relay_calls) == 1
        [pending] = storage.pending_posts()
        assert pending["pushed_targets"] == [target_key(cfg.onebot[0])]

        # 第 2 轮:qq_relay 恢复,onebot 不重复发送
        onebot_calls.clear()
        relay_calls.clear()
        stats = push_pending(
            cfg,
            storage,
            sender=lambda t, s: onebot_calls.append(t),
            relay_sender=lambda t, p: relay_calls.append(t),
        )
        assert stats == {"ok": 1, "failed": 0}
        assert onebot_calls == []
        assert len(relay_calls) == 1
        assert storage.pending_posts() == []

        # 再测反向:qq_relay 成功,onebot 失败
        storage.insert_post(make_post("2", pic_urls=[]), uid="7745672941")

        def fail_onebot(t, s):
            raise OneBotError("onebot down")

        relay_calls.clear()
        stats = push_pending(
            cfg,
            storage,
            sender=fail_onebot,
            relay_sender=lambda t, p: relay_calls.append(t),
        )
        assert stats == {"ok": 0, "failed": 1}
        assert len(relay_calls) == 1
        [pending] = storage.pending_posts()
        assert pending["pushed_targets"] == [target_key(cfg.qq_relay[0])]

        relay_calls.clear()
        onebot_calls.clear()
        stats = push_pending(
            cfg,
            storage,
            sender=lambda t, s: onebot_calls.append(t),
            relay_sender=lambda t, p: relay_calls.append(t),
        )
        assert stats == {"ok": 1, "failed": 0}
        assert len(onebot_calls) == 1
        assert relay_calls == []


@pytest.mark.parametrize(
    ("relay_block", "match"),
    [
        ('url = ""\nopenid = "U1"', "qq_relay.url 未配置"),
        ('url = "http://127.0.0.1:8080"\nopenid = ""', "qq_relay.openid 未配置"),
    ],
)
def test_unconfigured_qq_relay_raises_when_pending(tmp_path, monkeypatch, relay_block, match):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(
        f'[[accounts]]\nuid = "1"\n\n[[qq_relay]]\n{relay_block}\n',
        encoding="utf-8",
    )
    cfg = Config.load(tmp_path / "config.toml")
    with Storage(tmp_path / "t.db") as storage:
        storage.insert_post(make_post("1", pic_urls=[]), uid="1")
        with pytest.raises(ConfigError, match=match):
            push_pending(cfg, storage)


def test_qq_relay_dry_run_skips_validation_and_download(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(
        """
[app]
dry_run = true

[[accounts]]
uid = "1"

[[qq_relay]]
url = ""
openid = ""
image_base_url = ""
""",
        encoding="utf-8",
    )
    cfg = Config.load(tmp_path / "config.toml")
    dl = MagicMock()
    monkeypatch.setattr("weibo_qq_webhook.push._download", dl)
    sent = []
    with Storage(tmp_path / "t.db") as storage:
        storage.insert_post(make_post("1"), uid="1")
        stats = push_pending(cfg, storage, relay_sender=lambda t, p: sent.append(p))
        assert stats == {"ok": 0, "failed": 0}
        assert len(storage.pending_posts()) == 1
    assert sent == []
    dl.assert_not_called()
