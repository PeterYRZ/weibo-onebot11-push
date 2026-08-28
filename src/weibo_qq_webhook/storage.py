"""SQLite 存储层:已见 id 去重、入库、保留裁剪、推送状态(见 development/02-architecture.md §4)。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id            TEXT PRIMARY KEY,      -- 微博 mid(Post.id),去重主键
    uid           TEXT NOT NULL,         -- 账户 uid
    bid           TEXT NOT NULL,         -- Post.bid
    text          TEXT NOT NULL,         -- 清洗后正文
    created_at    TEXT,                  -- 微博发布时间 ISO8601
    pic_urls      TEXT NOT NULL DEFAULT '[]',  -- JSON 数组
    fetched_at    TEXT NOT NULL,         -- 本工具入库时间 ISO8601
    pushed        INTEGER NOT NULL DEFAULT 0,  -- 0 = 待推,1 = 已推(全部目标送达)
    pushed_targets TEXT NOT NULL DEFAULT '[]', -- JSON 数组:已送达的目标 key
    push_attempts INTEGER NOT NULL DEFAULT 0,
    push_error    TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_uid_fetched ON posts(uid, fetched_at DESC);
CREATE INDEX IF NOT EXISTS idx_posts_pushed      ON posts(pushed);

-- 已见过的 id,只增不裁:保留裁剪可能删掉 posts 记录,
-- 但已见过的 id 仍算"已知",防止旧帖被裁剪后再次当作新帖重推
CREATE TABLE IF NOT EXISTS seen_ids (
    uid TEXT NOT NULL,
    id  TEXT NOT NULL,
    PRIMARY KEY (uid, id)
);
"""


class PostLike(Protocol):
    """crawl4weibo Post 的最小结构约定,便于测试用桩对象代替。"""

    id: str
    bid: str
    text: str
    created_at: datetime | None
    pic_urls: Sequence[str]


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


class Storage:
    """posts 表的读写封装。单进程单连接使用(调度器保证不并发)。"""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """旧库迁移:为已存在的 posts 表补充新增列。"""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(posts)")}
        if "pushed_targets" not in cols:
            self._conn.execute(
                "ALTER TABLE posts ADD COLUMN pushed_targets"
                " TEXT NOT NULL DEFAULT '[]'"
            )

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ---------- 去重与入库 ----------

    def known_ids(self, uid: str) -> set[str]:
        """该账户已见过的全部 id = posts 表 ∪ seen_ids 表,供增量算法做内存去重。"""
        ids = {
            r["id"]
            for r in self._conn.execute("SELECT id FROM posts WHERE uid = ?", (uid,))
        }
        ids |= {
            r["id"]
            for r in self._conn.execute("SELECT id FROM seen_ids WHERE uid = ?", (uid,))
        }
        return ids

    def record_seen(self, uid: str, ids: Iterable[str]) -> None:
        """把本轮拉取到的 id 记入 seen_ids(已存在则忽略)。"""
        self._conn.executemany(
            "INSERT OR IGNORE INTO seen_ids (uid, id) VALUES (?, ?)",
            [(uid, i) for i in ids],
        )
        self._conn.commit()

    def insert_post(
        self,
        post: PostLike,
        uid: str,
        fetched_at: str | None = None,
        pushed: int = 0,
    ) -> bool:
        """入库一条微博;id 已存在时忽略。返回是否为新插入。

        fetched_at 仅供测试注入固定时间,生产用当前时间。
        pushed=1 用于首次建库基线(first_run_push=false 时首轮存量不推送)。
        """
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO posts "
            "(id, uid, bid, text, created_at, pic_urls, fetched_at, pushed) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                post.id,
                uid,
                post.bid,
                post.text,
                post.created_at.isoformat() if post.created_at else None,
                json.dumps(list(post.pic_urls), ensure_ascii=False),
                fetched_at if fetched_at is not None else _now_iso(),
                pushed,
            ),
        )
        self._conn.commit()
        return cur.rowcount == 1

    # ---------- 保留裁剪 ----------

    def retention(self, uid: str, keep: int, keep_all: bool) -> list[str]:
        """按 fetched_at 保留该账户最近 keep 条(pushed=1 的)。

        pushed=0 的记录一律不裁(待重推与裁剪互不干扰)。返回被删记录的 id,
        供上层清理对应缓存图片。
        """
        if keep_all:
            return []
        rows = self._conn.execute(
            "SELECT id FROM posts WHERE uid = ? AND pushed = 1 AND id NOT IN ("
            "  SELECT id FROM posts WHERE uid = ? AND pushed = 1"
            "  ORDER BY fetched_at DESC LIMIT ?)",
            (uid, uid, keep),
        ).fetchall()
        ids = [r["id"] for r in rows]
        if ids:
            self._conn.executemany(
                "DELETE FROM posts WHERE id = ?", [(i,) for i in ids]
            )
            self._conn.commit()
        return ids

    # ---------- 推送状态 ----------

    def pending_posts(self) -> list[dict[str, Any]]:
        """所有待推记录(至少一个目标未送达),按 uid、入库时间升序(先入先推,历史失败优先)。"""
        rows = self._conn.execute(
            "SELECT * FROM posts WHERE pushed = 0 ORDER BY uid, fetched_at"
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["pic_urls"] = json.loads(d["pic_urls"])
            d["pushed_targets"] = json.loads(d["pushed_targets"] or "[]")
            result.append(d)
        return result

    def add_pushed_target(self, post_id: str, target_key: str) -> set[str]:
        """追加一个已送达的目标 key,返回该帖当前已送达的完整集合。"""
        row = self._conn.execute(
            "SELECT pushed_targets FROM posts WHERE id = ?", (post_id,)
        ).fetchone()
        delivered = set(json.loads(row["pushed_targets"] or "[]"))
        delivered.add(target_key)
        self._conn.execute(
            "UPDATE posts SET pushed_targets = ? WHERE id = ?",
            (json.dumps(sorted(delivered), ensure_ascii=False), post_id),
        )
        self._conn.commit()
        return delivered

    def mark_pushed(self, post_id: str) -> None:
        self._conn.execute(
            "UPDATE posts SET pushed = 1, push_attempts = 0, push_error = NULL"
            " WHERE id = ?",
            (post_id,),
        )
        self._conn.commit()

    def mark_failed(self, post_id: str, error: str) -> None:
        self._conn.execute(
            "UPDATE posts SET push_attempts = push_attempts + 1, push_error = ?"
            " WHERE id = ?",
            (error, post_id),
        )
        self._conn.commit()
