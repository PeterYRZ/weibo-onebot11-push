"""推送编排测试:重推、成功/失败标记、多块原子性、dry-run、未配置 target 报错。"""

from types import SimpleNamespace

import pytest

from weibo_qq_webhook.config import Config, ConfigError
from weibo_qq_webhook.onebot import OneBotError
from weibo_qq_webhook.push import push_pending
from weibo_qq_webhook.storage import Storage

CONFIG_TPL = """
[[accounts]]
uid = "7745672941"
name = "明日方舟终末地"

[onebot]
host = "127.0.0.1"
port = 5700
message_type = "private"
target_id = {target_id}

[image]
mode = "url"
size = "mw690"
"""


def make_post(pid: str, **overrides) -> SimpleNamespace:
    defaults = dict(
        id=pid,
        bid=f"b{pid}",
        text=f"正文 {pid}",
        created_at=None,
        pic_urls=["https://wx1.sinaimg.cn/mw2000/x.jpg"],
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(
        CONFIG_TPL.format(target_id=10001), encoding="utf-8"
    )
    return Config.load(tmp_path / "config.toml")


@pytest.fixture
def storage(tmp_path):
    with Storage(tmp_path / "test.db") as s:
        yield s


def test_push_marks_pushed_on_success(cfg, storage):
    sent = []
    storage.insert_post(make_post("1"), uid="7745672941")
    stats = push_pending(cfg, storage, sender=lambda target, segs: sent.append(segs))
    assert stats == {"ok": 1, "failed": 0}
    assert len(sent) == 1
    assert storage.pending_posts() == []
    # 消息结构:标题文本 + 图片 + URL 文本
    segs = sent[0]
    assert segs[0]["type"] == "text"
    assert "来自 明日方舟终末地 的最新微博" in segs[0]["data"]["text"]
    assert segs[1]["type"] == "image"
    assert segs[1]["data"]["file"].endswith("mw690/x.jpg")
    assert segs[-1]["data"]["text"] == "\nhttps://weibo.com/7745672941/1"


def test_failure_marks_failed_and_retries_next_round(cfg, storage):
    storage.insert_post(make_post("1"), uid="7745672941")

    def fail_sender(target, segs):
        raise OneBotError("模拟失败")

    stats = push_pending(cfg, storage, sender=fail_sender)
    assert stats == {"failed": 1, "ok": 0}
    [pending] = storage.pending_posts()
    assert pending["push_attempts"] == 1
    assert pending["push_error"] == "127.0.0.1:5700|private|10001: 模拟失败"

    # 下一轮恢复 → 自动补推并清空状态
    stats = push_pending(cfg, storage, sender=lambda target, segs: None)
    assert stats == {"ok": 1, "failed": 0}
    assert storage.pending_posts() == []


def test_multi_block_atomicity(cfg, storage):
    """任一块失败 → 整帖标记失败,下轮重推全部块。"""
    storage.insert_post(
        make_post("1", pic_urls=[f"u{i}" for i in range(3)]), uid="7745672941"
    )
    cfg = _with_max_images(cfg, 2)
    calls = []

    def flaky_sender(target, segs):
        calls.append(segs)
        if len(calls) == 2:
            raise OneBotError("第二块失败")

    push_pending(cfg, storage, sender=flaky_sender)
    assert len(calls) == 2
    [pending] = storage.pending_posts()
    assert pending["push_attempts"] == 1

    # 重推:全部 2 块重新发送
    calls.clear()
    push_pending(cfg, storage, sender=lambda target, segs: calls.append(segs))
    assert len(calls) == 2
    assert storage.pending_posts() == []


def test_dry_run_sends_nothing_and_keeps_pending(cfg, storage):
    import dataclasses

    storage.insert_post(make_post("1"), uid="7745672941")
    dry_cfg = dataclasses.replace(cfg, app=dataclasses.replace(cfg.app, dry_run=True))
    sent = []
    stats = push_pending(dry_cfg, storage, sender=lambda target, segs: sent.append(segs))
    assert sent == []
    assert stats == {"ok": 0, "failed": 0}
    assert len(storage.pending_posts()) == 1  # 状态不变,下轮真跑时推送


def test_no_pending_is_noop_even_without_target(cfg, storage):
    """无待推记录时不检查 target_id(纯建库用法不报错)。"""
    stats = push_pending(cfg, storage)
    assert stats == {"ok": 0, "failed": 0}


def test_unconfigured_target_with_pending_raises(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(
        CONFIG_TPL.format(target_id=0), encoding="utf-8"
    )
    cfg = Config.load(tmp_path / "config.toml")
    with Storage(tmp_path / "t.db") as storage:
        storage.insert_post(make_post("1"), uid="7745672941")
        with pytest.raises(ConfigError, match="target_id 未配置"):
            push_pending(cfg, storage)


def _with_max_images(cfg: Config, n: int) -> Config:
    import dataclasses

    return dataclasses.replace(
        cfg, image=dataclasses.replace(cfg.image, max_images_per_msg=n)
    )


# ---------- 多目标广播 ----------

MULTI_TARGET_TPL = """
[[accounts]]
uid = "7745672941"
name = "明日方舟终末地"

[[onebot]]
host = "127.0.0.1"
port = 5700
message_type = "private"
target_id = 10001

[[onebot]]
host = "127.0.0.1"
port = 5701
message_type = "group"
target_id = 20002

[image]
mode = "url"
size = "mw690"
"""


@pytest.fixture
def multi_cfg(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(MULTI_TARGET_TPL, encoding="utf-8")
    return Config.load(tmp_path / "config.toml")


def test_multi_target_broadcast(multi_cfg, storage):
    storage.insert_post(make_post("1"), uid="7745672941")
    sent = []
    stats = push_pending(
        multi_cfg,
        storage,
        sender=lambda t, segs: sent.append((t.message_type, t.target_id)),
    )
    assert stats == {"ok": 1, "failed": 0}
    assert sorted(sent) == [("group", 20002), ("private", 10001)]  # 每个目标各一次
    assert storage.pending_posts() == []  # 全部目标送达 → 整帖 pushed=1


def test_partial_failure_retries_only_failed_target(multi_cfg, storage):
    """目标 A 失败、B 成功 → 下轮只补发 A,B 不重复。"""
    storage.insert_post(make_post("1"), uid="7745672941")

    def flaky(target, segs):
        if target.target_id == 10001:
            raise OneBotError("目标A失败")

    push_pending(multi_cfg, storage, sender=flaky)
    [pending] = storage.pending_posts()
    assert pending["push_attempts"] == 1
    assert pending["pushed_targets"] == ["127.0.0.1:5701|group|20002"]  # B 已送达

    sent = []
    push_pending(multi_cfg, storage, sender=lambda t, segs: sent.append(t.target_id))
    assert sent == [10001]  # 只补发 A
    assert storage.pending_posts() == []
