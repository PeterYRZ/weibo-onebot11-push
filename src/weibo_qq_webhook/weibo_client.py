"""crawl4weibo 封装:增量拉取、文本清洗、客户端构造(见 development/02-architecture.md §4.2/§5)。"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Sequence
from typing import Protocol

from crawl4weibo import CrawlError, WeiboClient

from .config import Config
from .storage import PostLike

logger = logging.getLogger(__name__)


class WeiboAPI(Protocol):
    """crawl4weibo 客户端的最小接口约定,便于测试注入桩。"""

    def get_user_posts(self, uid: str, page: int = 1, expand: bool = True) -> list[PostLike]: ...


def filter_posts(
    posts: Sequence[PostLike], exclude_patterns: Sequence[str]
) -> tuple[list[PostLike], list[PostLike]]:
    """按排除正则过滤:返回 (保留, 排除),顺序保持。

    匹配用 re.search 语义(包含即命中,可用 ^ 锚定开头),
    作用于清洗后的正文;patterns 为空时全部保留。
    """
    if not exclude_patterns:
        return list(posts), []
    compiled = [re.compile(p) for p in exclude_patterns]
    kept: list[PostLike] = []
    excluded: list[PostLike] = []
    for post in posts:
        if any(p.search(post.text) for p in compiled):
            excluded.append(post)
        else:
            kept.append(post)
    return kept, excluded


def fetch_new_posts(
    client: WeiboAPI,
    uid: str,
    known: set[str],
    max_pages: int,
    expand: bool = True,
) -> list[PostLike]:
    """按整页粒度算法拉取新帖(02 §4.2)。

    时间线顺序为 [置顶(若有), 最新, …, 更旧];置顶帖恒在 known 中,
    因此不能用页内"撞见已见即停",只能整页判断:整页无新帖才终止。
    known 为调用方传入的已见 id 集合,拉取过程中实时更新,
    调用方通过前后差集得到本轮新见过的 id(用于持久化到 seen_ids)。
    """
    new_posts: list[PostLike] = []
    for page in range(1, max_pages + 1):
        try:
            posts = client.get_user_posts(uid, page=page, expand=expand)
        except CrawlError as exc:
            # 库内置了 432 退避重试;仍失败则本轮放弃该账户,下轮调度再试
            logger.warning("账户 %s 第 %d 页拉取失败: %s", uid, page, exc)
            break
        if not posts:
            break
        fresh = [p for p in posts if p.id not in known]
        new_posts.extend(fresh)
        known.update(p.id for p in posts)
        if not fresh:
            break
    return new_posts


_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_IMG_ALT_RE = re.compile(r'<img[^>]*alt="([^"]*)"[^>]*>', re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_HWS_RE = re.compile(r"[ \t\r\f\v]+")
# 微博正文尾部的链接残留文字:「查看图片」「查看视频」「{账户名}的微博视频」
_TAIL_LINK_RE = re.compile(r"\s*(?:查看(?:图片|视频)|\S{1,30}的微博视频)\s*$")


def clean_text(text: str) -> str:
    """把微博原始文本清洗为纯文本:
    - <br> → 换行
    - emoji <img alt="[嘻嘻]"> 保留 alt 文本,其余标签去除
    - html.unescape
    - 水平空白压缩为单空格,行首尾空白清理
    - 去掉尾部链接残留文字(「查看图片」「X的微博视频」等)
    """
    if not text:
        return ""
    t = _BR_RE.sub("\n", text)
    t = _IMG_ALT_RE.sub(r"\1", t)
    t = _TAG_RE.sub("", t)
    t = html.unescape(t)
    t = _HWS_RE.sub(" ", t)
    t = "\n".join(line.strip() for line in t.split("\n")).strip()
    return _TAIL_LINK_RE.sub("", t)


def create_client(cfg: Config) -> WeiboClient:
    """按配置构造 crawl4weibo 客户端(登录态复用 storage state)。"""
    return WeiboClient(
        login_cookies=cfg.weibo.login_cookies,
        cookie_storage_path=str(cfg.weibo.cookie_storage_path),
        log_level=cfg.app.log_level,
    )
