"""runner 端到端测试:FakeClient 注入,不触网。"""

import sqlite3
from types import SimpleNamespace

from weibo_qq_webhook.config import Config
from weibo_qq_webhook.runner import run
from weibo_qq_webhook.storage import Storage

CONFIG_TPL = """
[[accounts]]
uid = "7745672941"
name = "明日方舟终末地"
exclude_patterns = ["^恭喜@"]

[onebot]
target_id = 0

[app]
dry_run = true
first_run_pages = 2
poll_pages = 2
first_run_push = true
"""


class FakeClient:
    def __init__(self, pages):
        self.pages = pages

    def get_user_posts(self, uid, page=1, expand=True):
        return list(self.pages.get(page, []))


def make_post(pid: str, text: str, **overrides) -> SimpleNamespace:
    defaults = dict(id=pid, bid=f"b{pid}", text=text, created_at=None, pic_urls=[])
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def load_cfg(tmp_path) -> Config:
    (tmp_path / "config.toml").write_text(CONFIG_TPL, encoding="utf-8")
    return Config.load(tmp_path / "config.toml")


def test_run_filters_excluded_posts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = load_cfg(tmp_path)
    client = FakeClient(
        {
            1: [
                make_post("a", "恭喜@你中奖了"),
                make_post("b", "正常推文一"),
                make_post("c", "正常推文二"),
            ],
        }
    )
    assert run(cfg, client=client) == 0

    with Storage(cfg.app.db_path) as storage:
        # 过滤帖与保留帖均入库,seen 全覆盖
        assert storage.known_ids("7745672941") == {"a", "b", "c"}
        # 保留帖待推,过滤帖不进入待推队列
        assert [p["id"] for p in storage.pending_posts()] == ["b", "c"]

    conn = sqlite3.connect(cfg.app.db_path)
    pushed_a = conn.execute("SELECT pushed FROM posts WHERE id = 'a'").fetchone()[0]
    pushed_b = conn.execute("SELECT pushed FROM posts WHERE id = 'b'").fetchone()[0]
    conn.close()
    assert pushed_a == 1  # 过滤帖:入库但直接置已推送
    assert pushed_b == 0  # 保留帖:待推


def test_run_filtered_post_not_reappearing(tmp_path, monkeypatch):
    """第二轮:过滤帖已入库 + 已 seen,不重现、不重复进入待推队列。"""
    monkeypatch.chdir(tmp_path)
    cfg = load_cfg(tmp_path)
    client = FakeClient(
        {1: [make_post("a", "恭喜@你中奖了"), make_post("b", "正常推文一")]}
    )
    assert run(cfg, client=client) == 0
    assert run(cfg, client=client) == 0  # 第二轮

    with Storage(cfg.app.db_path) as storage:
        assert [p["id"] for p in storage.pending_posts()] == ["b"]  # 无重复、无过滤帖
