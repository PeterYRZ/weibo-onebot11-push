"""storage.py 单元测试:幂等插入、known_ids、保留裁剪边界、推送状态流转。"""

from datetime import datetime
from types import SimpleNamespace

import pytest

from weibo_qq_webhook.storage import SCHEMA, Storage


def make_post(pid: str, **overrides) -> SimpleNamespace:
    """构造 PostLike 桩对象,id 之外均有默认值。"""
    defaults = dict(
        id=pid,
        bid=f"b{pid}",
        text=f"正文 {pid}",
        created_at=None,
        pic_urls=[],
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.fixture
def storage(tmp_path):
    with Storage(tmp_path / "test.db") as s:
        yield s


def test_schema_created(tmp_path):
    db = tmp_path / "test.db"
    with Storage(db):
        assert db.is_file()
    import sqlite3

    conn = sqlite3.connect(db)
    tables = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert "posts" in tables
    conn.close()


def test_insert_and_known_ids(storage):
    storage.insert_post(make_post("1"), uid="A")
    storage.insert_post(make_post("2"), uid="A")
    assert storage.known_ids("A") == {"1", "2"}


def test_mid_globally_unique_across_uids(storage):
    # 微博 mid 全局唯一,同 id 不会出现在两个账户下;第二次插入被忽略,
    # 记录归属首次入库的账户
    assert storage.insert_post(make_post("1"), uid="A") is True
    assert storage.insert_post(make_post("1"), uid="B") is False
    assert storage.known_ids("B") == set()


def test_insert_duplicate_ignored(storage):
    assert storage.insert_post(make_post("1"), uid="A") is True
    assert storage.insert_post(make_post("1"), uid="A") is False
    assert storage.known_ids("A") == {"1"}


def test_pic_urls_roundtrip(storage):
    urls = ["https://a/1.jpg", "https://a/2.jpg"]
    storage.insert_post(make_post("1", pic_urls=urls), uid="A")
    [pending] = storage.pending_posts()
    assert pending["pic_urls"] == urls


def test_created_at_serialized(storage):
    ts = datetime(2026, 8, 26, 11, 30, 0)
    storage.insert_post(make_post("1", created_at=ts), uid="A")
    [pending] = storage.pending_posts()
    assert pending["created_at"] == ts.isoformat()


def test_created_at_none(storage):
    storage.insert_post(make_post("1"), uid="A")
    [pending] = storage.pending_posts()
    assert pending["created_at"] is None


def test_pending_order_by_uid_then_oldest_first(storage):
    storage.insert_post(make_post("new"), uid="A", fetched_at="2026-01-03T00:00:00")
    storage.insert_post(make_post("old"), uid="A", fetched_at="2026-01-01T00:00:00")
    storage.insert_post(make_post("mid"), uid="B", fetched_at="2026-01-02T00:00:00")
    pending = storage.pending_posts()
    # 按 uid 分组,组内按入库时间升序
    assert [p["id"] for p in pending] == ["old", "new", "mid"]


def test_mark_pushed_removes_from_pending(storage):
    storage.insert_post(make_post("1"), uid="A")
    storage.insert_post(make_post("2"), uid="A")
    storage.mark_pushed("1")
    pending = storage.pending_posts()
    assert [p["id"] for p in pending] == ["2"]


def test_mark_failed_increments_attempts(storage):
    storage.insert_post(make_post("1"), uid="A")
    storage.mark_failed("1", "连接超时")
    storage.mark_failed("1", "retcode=100")
    [pending] = storage.pending_posts()
    assert pending["push_attempts"] == 2
    assert pending["push_error"] == "retcode=100"
    # 成功后状态清零
    storage.mark_pushed("1")
    assert storage.pending_posts() == []


def test_retention_keeps_newest_n(storage):
    for i in range(1, 6):  # t1..t5,时间递增
        storage.insert_post(
            make_post(str(i)), uid="A", fetched_at=f"2026-01-0{i}T00:00:00"
        )
        storage.mark_pushed(str(i))
    deleted = storage.retention("A", keep=3, keep_all=False)
    assert set(deleted) == {"1", "2"}
    assert storage.known_ids("A") == {"3", "4", "5"}


def test_retention_never_deletes_unpushed(storage):
    # t1 未推送(最旧),t2..t4 已推送;keep=1 → 只保留最新 1 条已推送 + 全部未推送
    for i in range(1, 5):
        storage.insert_post(
            make_post(str(i)), uid="A", fetched_at=f"2026-01-0{i}T00:00:00"
        )
    for i in ("2", "3", "4"):
        storage.mark_pushed(i)
    deleted = storage.retention("A", keep=1, keep_all=False)
    assert set(deleted) == {"2", "3"}
    assert storage.known_ids("A") == {"1", "4"}


def test_retention_keep_all_deletes_nothing(storage):
    for i in range(1, 6):
        storage.insert_post(
            make_post(str(i)), uid="A", fetched_at=f"2026-01-0{i}T00:00:00"
        )
    assert storage.retention("A", keep=1, keep_all=True) == []
    assert len(storage.known_ids("A")) == 5


def test_retention_scoped_by_uid(storage):
    storage.insert_post(make_post("a"), uid="A", fetched_at="2026-01-01T00:00:00")
    storage.insert_post(make_post("b"), uid="B", fetched_at="2026-01-02T00:00:00")
    storage.mark_pushed("a")
    storage.mark_pushed("b")
    deleted = storage.retention("A", keep=0, keep_all=False)
    assert deleted == ["a"]
    assert storage.known_ids("B") == {"b"}


# ---------- seen_ids(裁剪后旧帖不重现) ----------


def test_known_ids_includes_seen_only_ids(storage):
    storage.record_seen("A", ["1", "2"])
    assert storage.known_ids("A") == {"1", "2"}


def test_record_seen_idempotent(storage):
    storage.record_seen("A", ["1"])
    storage.record_seen("A", ["1", "2"])
    assert storage.known_ids("A") == {"1", "2"}


def test_retention_does_not_resurrect_seen_posts(storage):
    """核心场景:帖子被裁剪后,seen_ids 仍让它算"已知",不会被重推。"""
    storage.insert_post(make_post("1"), uid="A")
    storage.record_seen("A", ["1"])
    storage.mark_pushed("1")
    storage.retention("A", keep=0, keep_all=False)  # posts 里已无 "1"
    assert storage.known_ids("A") == {"1"}


def test_insert_with_pushed_flag(storage):
    """首次建库基线:pushed=1 直接入库,不进入待推队列。"""
    storage.insert_post(make_post("1"), uid="A", pushed=1)
    assert storage.pending_posts() == []


# ---------- pushed_targets(多目标按目标粒度补发) ----------


def test_add_pushed_target(storage):
    storage.insert_post(make_post("1"), uid="A")
    assert storage.add_pushed_target("1", "k1") == {"k1"}
    assert storage.add_pushed_target("1", "k2") == {"k1", "k2"}
    assert storage.add_pushed_target("1", "k1") == {"k1", "k2"}  # 幂等
    [pending] = storage.pending_posts()
    assert pending["pushed_targets"] == ["k1", "k2"]  # 落库为排序后的 JSON 数组


def test_old_db_migrated(tmp_path):
    """旧库(无 pushed_targets 列)打开时自动 ALTER TABLE 补列。"""
    import sqlite3

    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE posts (id TEXT PRIMARY KEY, uid TEXT NOT NULL, bid TEXT NOT NULL,"
        " text TEXT NOT NULL, created_at TEXT, pic_urls TEXT NOT NULL DEFAULT '[]',"
        " fetched_at TEXT NOT NULL, pushed INTEGER NOT NULL DEFAULT 0,"
        " push_attempts INTEGER NOT NULL DEFAULT 0, push_error TEXT)"
    )
    conn.commit()
    conn.close()
    with Storage(db) as s:
        s.insert_post(make_post("1"), uid="A")
        [row] = s.pending_posts()
        assert row["pushed_targets"] == []
        assert s.add_pushed_target("1", "k") == {"k"}
