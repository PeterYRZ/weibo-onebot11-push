"""config.py 单元测试:默认值、路径锚定、校验错误。"""

from pathlib import Path

import pytest

from weibo_qq_webhook.config import Config, ConfigError

REPO_ROOT = Path(__file__).resolve().parents[1]


def write_config(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_load_minimal_applies_defaults(tmp_path):
    p = write_config(
        tmp_path,
        """
[[accounts]]
uid = "7745672941"
""",
    )
    cfg = Config.load(p)
    assert cfg.base_dir == tmp_path
    assert cfg.app.db_path == tmp_path / "data" / "weibo.db"
    assert cfg.app.poll_pages == 2
    assert cfg.app.first_run_pages == 1
    assert cfg.app.first_run_push is False
    assert cfg.app.dry_run is False
    assert cfg.storage.keep == 100
    assert cfg.storage.keep_all is False
    assert len(cfg.onebot) == 1
    assert cfg.onebot[0].host == "127.0.0.1"
    assert cfg.onebot[0].port == 5700
    assert cfg.onebot[0].target_id == 0  # 未配置时加载不报错,推送阶段再校验
    assert cfg.onebot[0].message_type == "private"
    assert cfg.onebot[0].rate_limited is True
    assert cfg.image.mode == "file"
    assert cfg.image.size == "mw690"
    assert cfg.image.max_images_per_msg == 9
    assert cfg.image.max_cache_mb == 500
    assert cfg.message.include_url is True
    assert cfg.message.text_max_len == 0


def test_load_full_example(tmp_path):
    cfg = Config.load(REPO_ROOT / "config.example.toml")
    assert [a.uid for a in cfg.accounts] == ["7745672941"]
    assert cfg.accounts[0].name == "明日方舟终末地"
    assert cfg.onebot[0].target_id == 123456789
    assert cfg.onebot[0].message_type == "private"
    assert cfg.image.cache_dir == REPO_ROOT / "data" / "images"


def test_relative_paths_resolved_against_config_dir(tmp_path):
    p = write_config(
        tmp_path,
        """
[[accounts]]
uid = "1"

[app]
db_path = "db/x.db"

[image]
cache_dir = "img"
""",
    )
    cfg = Config.load(p)
    assert cfg.app.db_path == tmp_path / "db" / "x.db"
    assert cfg.image.cache_dir == tmp_path / "img"


def test_absolute_path_kept(tmp_path):
    p = write_config(
        tmp_path,
        """
[[accounts]]
uid = "1"

[app]
db_path = "/abs/data.db"
""",
    )
    cfg = Config.load(p)
    assert cfg.app.db_path == Path("/abs/data.db")


def test_weibo_defaults(tmp_path):
    p = write_config(tmp_path, "[[accounts]]\nuid = '1'\n")
    cfg = Config.load(p)
    assert cfg.weibo.login_cookies is True
    assert (
        cfg.weibo.cookie_storage_path
        == Path.home() / ".crawl4weibo" / "weibo_storage_state.json"
    )


def test_weibo_custom_relative_path(tmp_path):
    p = write_config(
        tmp_path,
        "[[accounts]]\nuid = '1'\n[weibo]\ncookie_storage_path = 'ref/state.json'\n",
    )
    cfg = Config.load(p)
    assert cfg.weibo.cookie_storage_path == tmp_path / "ref" / "state.json"


def test_multiple_onebot_targets(tmp_path):
    p = write_config(
        tmp_path,
        """
[[accounts]]
uid = "1"

[[onebot]]
message_type = "private"
target_id = 10001

[[onebot]]
host = "192.168.1.10"
port = 6700
message_type = "group"
target_id = 20002
""",
    )
    from weibo_qq_webhook.config import target_key

    cfg = Config.load(p)
    assert len(cfg.onebot) == 2
    assert cfg.onebot[0].message_type == "private"
    assert cfg.onebot[1].port == 6700
    assert target_key(cfg.onebot[0]) == "127.0.0.1:5700|private|10001"
    assert target_key(cfg.onebot[1]) == "192.168.1.10:6700|group|20002"
    # 目标键互不相同
    assert len({target_key(t) for t in cfg.onebot}) == 2


def test_legacy_single_onebot_table_wrapped(tmp_path):
    """旧格式 [onebot] 单表兼容:自动包装为单元素数组。"""
    p = write_config(
        tmp_path,
        """
[[accounts]]
uid = "1"

[onebot]
message_type = "group"
target_id = 888
""",
    )
    cfg = Config.load(p)
    assert len(cfg.onebot) == 1
    assert cfg.onebot[0].message_type == "group"
    assert cfg.onebot[0].target_id == 888


def test_qq_relay_standalone_and_defaults(tmp_path):
    p = write_config(
        tmp_path,
        """
[[accounts]]
uid = "1"

[[qq_relay]]
url = "https://relay.example.com/"
token = "sec"
openid = "USER_OPENID"
image_base_url = "https://img.example.com/weibo-images/"
""",
    )
    from weibo_qq_webhook.config import target_key

    cfg = Config.load(p)
    assert cfg.onebot == ()
    assert len(cfg.qq_relay) == 1
    relay = cfg.qq_relay[0]
    assert relay.url == "https://relay.example.com"
    assert relay.token == "sec"
    assert relay.target_type == "user"
    assert relay.openid == "USER_OPENID"
    assert relay.image_base_url == "https://img.example.com/weibo-images"
    assert relay.timeout == 60
    assert relay.verify_tls is True
    assert target_key(relay) == "qq_relay|https://relay.example.com|user|USER_OPENID"


def test_onebot_and_qq_relay_coexist(tmp_path):
    p = write_config(
        tmp_path,
        """
[[accounts]]
uid = "1"

[[onebot]]
target_id = 10001

[[qq_relay]]
url = "http://127.0.0.1:8080"
token = "tok"
target_type = "group"
openid = "GRP_OPENID"
verify_tls = false
timeout = 90
""",
    )
    from weibo_qq_webhook.config import target_key

    cfg = Config.load(p)
    assert len(cfg.onebot) == 1
    assert len(cfg.qq_relay) == 1
    assert cfg.qq_relay[0].verify_tls is False
    assert cfg.qq_relay[0].timeout == 90
    assert target_key(cfg.onebot[0]) != target_key(cfg.qq_relay[0])


def test_single_qq_relay_table_wrapped(tmp_path):
    p = write_config(
        tmp_path,
        """
[[accounts]]
uid = "1"

[qq_relay]
url = "https://relay.example.com"
openid = "ABC"
""",
    )
    cfg = Config.load(p)
    assert len(cfg.qq_relay) == 1
    assert cfg.qq_relay[0].openid == "ABC"


def test_missing_file_raises(tmp_path):
    with pytest.raises(ConfigError, match="配置文件不存在"):
        Config.load(tmp_path / "nope.toml")


def test_missing_accounts_raises(tmp_path):
    p = write_config(tmp_path, "[app]\ndb_path = 'x.db'\n")
    with pytest.raises(ConfigError, match="accounts 至少需要一个账户"):
        Config.load(p)


def test_empty_uid_raises(tmp_path):
    p = write_config(tmp_path, "[[accounts]]\nuid = \"\"\n")
    with pytest.raises(ConfigError, match="uid 不能为空"):
        Config.load(p)


def test_exclude_patterns_parsed(tmp_path):
    p = write_config(
        tmp_path,
        """
[[accounts]]
uid = "1"
exclude_patterns = ["^恭喜@", "抽奖"]

[[accounts]]
uid = "2"
""",
    )
    cfg = Config.load(p)
    assert cfg.accounts[0].exclude_patterns == ("^恭喜@", "抽奖")
    assert cfg.accounts[1].exclude_patterns == ()


def test_invalid_exclude_pattern_raises(tmp_path):
    p = write_config(
        tmp_path,
        '[[accounts]]\nuid = "1"\nexclude_patterns = ["^恭喜@", "[未闭合"]\n',
    )
    with pytest.raises(ConfigError, match="非法正则"):
        Config.load(p)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("[[accounts]]\nuid = '1'\n[image]\nmode = 'ftp'\n", "image.mode 非法"),
        (
            "[[accounts]]\nuid = '1'\n[image]\nsize = 'tiny'\n",
            "image.size 非法",
        ),
        (
            "[[accounts]]\nuid = '1'\n[onebot]\nmessage_type = 'channel'\n",
            "onebot.message_type 非法",
        ),
        (
            "[[accounts]]\nuid = '1'\n[app]\npoll_pages = 0\n",
            "poll_pages 不能小于 1",
        ),
        (
            "[[accounts]]\nuid = '1'\n[app]\npoll_pages = 'two'\n",
            "poll_pages 必须是整数",
        ),
        (
            "[[accounts]]\nuid = '1'\n[storage]\nkeep = 0\n",
            "keep 不能小于 1",
        ),
        (
            "[[accounts]]\nuid = '1'\n[onebot]\nport = 99999\n",
            "port 不能大于 65535",
        ),
        (
            "[[accounts]]\nuid = '1'\n[message]\ntext_max_len = -1\n",
            "text_max_len 不能小于 0",
        ),
        (
            "[[accounts]]\nuid = '1'\n[image]\nmax_cache_mb = -1\n",
            "max_cache_mb 不能小于 0",
        ),
        (
            "[[accounts]]\nuid = '1'\n[[qq_relay]]\ntarget_type = 'channel'\n",
            "qq_relay.target_type 非法",
        ),
        (
            "[[accounts]]\nuid = '1'\n[[qq_relay]]\nurl = 'relay.example.com'\n",
            "qq_relay.url 必须以 http:// 或 https:// 开头",
        ),
        (
            "[[accounts]]\nuid = '1'\n[[qq_relay]]\nimage_base_url = 'img.example.com'\n",
            "qq_relay.image_base_url 必须以 http:// 或 https:// 开头",
        ),
        (
            "[[accounts]]\nuid = '1'\n[[qq_relay]]\nverify_tls = 'false'\n",
            "qq_relay.verify_tls 必须是布尔值",
        ),
        (
            "onebot = []\nqq_relay = []\n[[accounts]]\nuid = '1'\n",
            "至少需要一个推送目标",
        ),
    ],
)
def test_invalid_fields_raise(tmp_path, body, message):
    p = write_config(tmp_path, body)
    with pytest.raises(ConfigError, match=message):
        Config.load(p)
