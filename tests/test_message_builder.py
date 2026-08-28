"""消息组装测试:格式、图片顺序、拆分、URL 开关、截断、尺寸替换。"""

from weibo_qq_webhook.config import ImageConfig, MessageConfig
from weibo_qq_webhook.message_builder import build_messages, resize_image_url


def make_image_cfg(**overrides) -> ImageConfig:
    defaults = dict(
        mode="file",
        cache_dir="/tmp/img",
        size="mw690",
        max_images_per_msg=9,
        max_image_mb=10,
        file_uri=False,
    )
    defaults.update(overrides)
    return ImageConfig(**defaults)


def make_message_cfg(**overrides) -> MessageConfig:
    defaults = dict(include_url=True, text_max_len=0)
    defaults.update(overrides)
    return MessageConfig(**defaults)


def build(text="正文内容", urls=(), fields=(), **kw):
    return build_messages(
        text=text,
        pic_urls=urls,
        post_id="5336125826401521",
        user_id="7745672941",
        account_name="明日方舟终末地",
        image_fields=fields,
        image_cfg=kw.pop("image_cfg", make_image_cfg()),
        message_cfg=kw.pop("message_cfg", make_message_cfg()),
    )


def text_segments(blocks):
    return [s for block in blocks for s in block if s["type"] == "text"]


def image_segments(blocks):
    return [s for block in blocks for s in block if s["type"] == "image"]


def test_format_matches_user_spec():
    """严格对照用户格式:标题 + 空行 + 正文 → 图片序 → 末尾 URL。"""
    blocks = build(
        text="协议通行证 提速任务开启说明",
        urls=["https://a/1.jpg", "https://a/2.jpg"],
        fields=["/local/1.jpg", "/local/2.jpg"],
    )
    assert len(blocks) == 1
    texts = text_segments(blocks)
    assert texts[0]["data"]["text"] == (
        "来自 明日方舟终末地 的最新微博\n\n协议通行证 提速任务开启说明"
    )
    assert texts[1]["data"]["text"] == "\nhttps://weibo.com/7745672941/5336125826401521"
    # 图片严格按顺序、在文本之后
    assert [s["data"]["file"] for s in image_segments(blocks)] == [
        "/local/1.jpg",
        "/local/2.jpg",
    ]
    segs = blocks[0]
    assert segs[0]["type"] == "text"
    assert segs[-1]["type"] == "text"  # URL 在最后


def test_no_images_single_block():
    blocks = build(text="无图", urls=[], fields=[])
    assert len(blocks) == 1
    assert image_segments(blocks) == []


def test_split_when_images_exceed_limit():
    """max=2、5 图 → 3 块:块1 标题+正文+2图,块2 仅2图,块3 1图+URL。"""
    blocks = build(
        urls=[f"u{i}" for i in range(5)],
        fields=[f"f{i}" for i in range(5)],
        image_cfg=make_image_cfg(max_images_per_msg=2),
    )
    assert len(blocks) == 3
    assert [len([s for s in b if s["type"] == "image"]) for b in blocks] == [2, 2, 1]
    assert blocks[0][0]["type"] == "text"  # 第 1 块带标题正文
    assert blocks[1][0]["type"] == "image"  # 中间块纯图片
    assert blocks[2][-1]["type"] == "text"  # URL 在最后一块末尾


def test_url_disabled():
    blocks = build(message_cfg=make_message_cfg(include_url=False))
    assert len(text_segments(blocks)) == 1  # 只有标题块,无 URL


def test_text_truncation():
    blocks = build(
        text="0123456789ABCDEF",
        message_cfg=make_message_cfg(text_max_len=10),
    )
    assert "0123456789…" in text_segments(blocks)[0]["data"]["text"]


def test_no_truncation_when_within_limit():
    blocks = build(text="短", message_cfg=make_message_cfg(text_max_len=10))
    assert "…" not in text_segments(blocks)[0]["data"]["text"]


def test_resize_image_url_mw2000():
    u = "https://wx1.sinaimg.cn/mw2000/008sc3mJgy1ighf29tx7zj30rs3kdkjn.jpg"
    assert resize_image_url(u, "mw690") == u.replace("mw2000", "mw690")


def test_resize_image_url_large():
    u = "https://wx1.sinaimg.cn/large/abc.jpg"
    assert resize_image_url(u, "mw690") == "https://wx1.sinaimg.cn/mw690/abc.jpg"


def test_resize_image_url_non_sina_untouched():
    u = "https://example.com/img.jpg"
    assert resize_image_url(u, "mw690") == u
