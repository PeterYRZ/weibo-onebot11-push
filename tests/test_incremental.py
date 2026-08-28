"""增量拉取算法与文本清洗测试(fake client 桩,不触网)。"""

from types import SimpleNamespace

from crawl4weibo import NetworkError, RateLimitError

from weibo_qq_webhook.weibo_client import clean_text, fetch_new_posts, filter_posts


def make_post(pid: str, **overrides) -> SimpleNamespace:
    defaults = dict(
        id=pid, bid=f"b{pid}", text=f"正文 {pid}", created_at=None, pic_urls=[]
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class FakeClient:
    """按页返回预置数据,记录调用;可配置某页抛错。"""

    def __init__(self, pages, error_page=None, error_cls=NetworkError):
        self.pages = pages  # {page: [PostLike]}
        self.error_page = error_page
        self.error_cls = error_cls
        self.calls: list[tuple[str, int, bool]] = []

    def get_user_posts(self, uid, page=1, expand=True):
        self.calls.append((uid, page, expand))
        if self.error_page == page:
            raise self.error_cls("模拟失败")
        return list(self.pages.get(page, []))


# ---------- 增量算法 ----------


def test_pinned_post_does_not_stop_collection():
    """关键场景:置顶帖已见时,页内撞见即停会漏掉其后的新帖 → 必须整页判断。"""
    client = FakeClient(
        {
            1: [make_post("pinned"), make_post("n1"), make_post("o1")],
            2: [make_post("o2")],
        }
    )
    known = {"pinned", "o1", "o2"}
    new = fetch_new_posts(client, "u", known, max_pages=3)
    assert [p.id for p in new] == ["n1"]
    # 第 1 页有新帖 → 继续第 2 页;第 2 页整页已知 → 终止,不再翻第 3 页
    assert len(client.calls) == 2


def test_stops_when_full_page_known():
    client = FakeClient({1: [make_post("a"), make_post("b")], 2: [make_post("c")]})
    known = {"a", "b"}
    assert fetch_new_posts(client, "u", known, max_pages=3) == []
    assert len(client.calls) == 1  # 第 2 页根本不会被请求


def test_overlap_between_pages_deduped():
    client = FakeClient({1: [make_post("a")], 2: [make_post("a"), make_post("b")]})
    new = fetch_new_posts(client, "u", set(), max_pages=3)
    assert [p.id for p in new] == ["a", "b"]


def test_empty_page_stops():
    client = FakeClient({1: [make_post("a")], 2: []})
    new = fetch_new_posts(client, "u", set(), max_pages=5)
    assert [p.id for p in new] == ["a"]
    assert len(client.calls) == 2


def test_max_pages_respected():
    client = FakeClient(
        {1: [make_post("a")], 2: [make_post("b")], 3: [make_post("c")]}
    )
    new = fetch_new_posts(client, "u", set(), max_pages=2)
    assert [p.id for p in new] == ["a", "b"]
    assert len(client.calls) == 2


def test_error_breaks_and_keeps_collected():
    client = FakeClient(
        {1: [make_post("a")], 2: [make_post("b")]}, error_page=2
    )
    new = fetch_new_posts(client, "u", set(), max_pages=3)
    assert [p.id for p in new] == ["a"]  # 已收集的保留,下轮调度再试


def test_rate_limit_error_also_breaks():
    client = FakeClient(
        {1: [make_post("a")]}, error_page=1, error_cls=RateLimitError
    )
    assert fetch_new_posts(client, "u", set(), max_pages=3) == []


def test_known_updated_in_place():
    client = FakeClient({1: [make_post("a"), make_post("b")]})
    known: set[str] = set()
    fetch_new_posts(client, "u", known, max_pages=1)
    assert known == {"a", "b"}  # 调用方可用前后差集持久化本轮见过的 id


# ---------- 文本清洗 ----------


def test_clean_text_br_and_tags():
    raw = "第一行<br/>第二行<a href='x'>链接</a>结束"
    assert clean_text(raw) == "第一行\n第二行链接结束"


def test_clean_text_img_alt_preserved():
    raw = '开心<img src="x" alt="[哈哈]"/>呀'
    assert clean_text(raw) == "开心[哈哈]呀"


def test_clean_text_unescape_and_whitespace():
    raw = "  a&amp;b   c  \n   d  "
    assert clean_text(raw) == "a&b c\nd"


def test_clean_text_empty():
    assert clean_text("") == ""
    assert clean_text("   ") == ""


def test_clean_text_preserves_blank_line_between_brs():
    raw = "上<br><br>下"
    assert clean_text(raw) == "上\n\n下"


def test_clean_text_strips_tail_link_labels():
    assert clean_text("正文 查看图片") == "正文"
    assert clean_text("正文 查看视频") == "正文"
    assert clean_text("正文 明日方舟终末地的微博视频") == "正文"


# ---------- 排除正则过滤 ----------


def test_filter_posts_no_patterns_keeps_all():
    posts = [make_post("1"), make_post("2")]
    kept, excluded = filter_posts(posts, [])
    assert [p.id for p in kept] == ["1", "2"]
    assert excluded == []


def test_filter_posts_prefix_match():
    posts = [
        make_post("1", text="恭喜@幸运用户 获得奖品"),
        make_post("2", text="正常推文"),
    ]
    kept, excluded = filter_posts(posts, ["^恭喜@"])
    assert [p.id for p in kept] == ["2"]
    assert [p.id for p in excluded] == ["1"]


def test_filter_posts_multiple_patterns_search_semantics():
    """search 语义(包含即命中)+ 多模式 + 顺序保持。"""
    posts = [
        make_post("1", text="转发本条参与抽奖"),
        make_post("2", text="明日方舟 联动上线"),
        make_post("3", text="恭喜@中奖啦"),
    ]
    kept, excluded = filter_posts(posts, ["抽奖", "^恭喜@"])
    assert [p.id for p in kept] == ["2"]
    assert [p.id for p in excluded] == ["1", "3"]
