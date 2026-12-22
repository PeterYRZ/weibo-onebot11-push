"""配置加载与校验(标准库 tomllib,零额外依赖)。

- 所有字段有默认值,config.toml 可只写需要覆盖的部分
- 相对路径以 config.toml 所在目录为锚解析(跨平台约定,见 development/02-architecture.md §2)
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
VALID_IMAGE_MODES = ("file", "base64", "url")
VALID_IMAGE_SIZES = ("mw690", "mw2000", "large")
VALID_MESSAGE_TYPES = ("private", "group")
VALID_QQ_RELAY_TARGET_TYPES = ("user", "group")


class ConfigError(ValueError):
    """配置文件缺失或字段非法。"""


def _resolve(base: Path, value: str | Path) -> Path:
    """相对路径以 config 所在目录为锚;绝对路径原样返回。"""
    p = Path(value)
    return p if p.is_absolute() else base / p


@dataclass(frozen=True)
class AppConfig:
    db_path: Path
    log_level: str
    dry_run: bool
    poll_pages: int
    first_run_pages: int
    first_run_push: bool


@dataclass(frozen=True)
class AccountConfig:
    uid: str
    name: str | None = None
    exclude_patterns: tuple[str, ...] = ()  # 匹配(清洗后正文)的推文入库但不推送


@dataclass(frozen=True)
class WeiboConfig:
    login_cookies: bool
    cookie_storage_path: Path


@dataclass(frozen=True)
class StorageConfig:
    keep: int
    keep_all: bool


@dataclass(frozen=True)
class OneBotConfig:
    host: str
    port: int
    token: str
    message_type: str
    target_id: int
    rate_limited: bool
    timeout: int


@dataclass(frozen=True)
class QQRelayConfig:
    url: str
    token: str
    target_type: str
    openid: str
    timeout: int = 60
    verify_tls: bool = True
    image_base_url: str = ""


def target_key(cfg: OneBotConfig | QQRelayConfig) -> str:
    """推送目标键,用于按目标粒度的送达状态追踪。"""
    if isinstance(cfg, QQRelayConfig):
        return f"qq_relay|{cfg.url.rstrip('/')}|{cfg.target_type}|{cfg.openid}"
    return f"{cfg.host}:{cfg.port}|{cfg.message_type}|{cfg.target_id}"


@dataclass(frozen=True)
class ImageConfig:
    mode: str
    cache_dir: Path
    size: str
    max_images_per_msg: int
    max_image_mb: int
    file_uri: bool
    max_cache_mb: int = 500


@dataclass(frozen=True)
class MessageConfig:
    include_url: bool
    text_max_len: int


@dataclass(frozen=True)
class Config:
    base_dir: Path
    app: AppConfig
    accounts: tuple[AccountConfig, ...]
    weibo: WeiboConfig
    storage: StorageConfig
    onebot: tuple[OneBotConfig, ...]
    image: ImageConfig
    message: MessageConfig
    qq_relay: tuple[QQRelayConfig, ...] = ()

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        p = Path(path)
        if not p.is_file():
            raise ConfigError(f"配置文件不存在: {p}")
        with p.open("rb") as f:
            raw = tomllib.load(f)
        base = p.resolve().parent

        app_raw = raw.get("app", {})
        db_path = _resolve(base, app_raw.get("db_path", "data/weibo.db"))
        log_level = str(app_raw.get("log_level", "INFO")).upper()
        if log_level not in VALID_LOG_LEVELS:
            raise ConfigError(f"app.log_level 非法: {log_level!r}")
        app = AppConfig(
            db_path=db_path,
            log_level=log_level,
            dry_run=bool(app_raw.get("dry_run", False)),
            poll_pages=_require_int(app_raw, "poll_pages", 2, min_value=1),
            first_run_pages=_require_int(app_raw, "first_run_pages", 1, min_value=1),
            first_run_push=bool(app_raw.get("first_run_push", False)),
        )

        accounts_raw = raw.get("accounts", [])
        if not accounts_raw:
            raise ConfigError("accounts 至少需要一个账户(见 config.example.toml)")
        accounts_list = []
        for a in accounts_raw:
            patterns = tuple(str(p) for p in a.get("exclude_patterns", []))
            for p in patterns:
                try:
                    re.compile(p)
                except re.error as exc:
                    raise ConfigError(
                        f"accounts({a.get('uid')}).exclude_patterns 非法正则 "
                        f"{p!r}: {exc}"
                    ) from exc
            accounts_list.append(
                AccountConfig(uid=str(a["uid"]), name=a.get("name"), exclude_patterns=patterns)
            )
        accounts = tuple(accounts_list)
        for a in accounts:
            if not a.uid:
                raise ConfigError("accounts.uid 不能为空")

        weibo_raw = raw.get("weibo", {})
        weibo = WeiboConfig(
            login_cookies=bool(weibo_raw.get("login_cookies", True)),
            cookie_storage_path=_resolve(
                base,
                Path(
                    weibo_raw.get(
                        "cookie_storage_path",
                        "~/.crawl4weibo/weibo_storage_state.json",
                    )
                ).expanduser(),
            ),
        )

        storage_raw = raw.get("storage", {})
        storage = StorageConfig(
            keep=_require_int(storage_raw, "keep", 100, min_value=1),
            keep_all=bool(storage_raw.get("keep_all", False)),
        )

        has_onebot = "onebot" in raw
        has_qq_relay = "qq_relay" in raw
        if has_onebot:
            onebot_raw = raw["onebot"]
            # [[onebot]] 数组 → list;旧的 [onebot] 单表 → dict,包装成单元素列表兼容
            onebot_tables = [onebot_raw] if isinstance(onebot_raw, dict) else onebot_raw
            onebot = tuple(_parse_onebot(t) for t in onebot_tables)
        elif has_qq_relay:
            onebot = ()
        else:
            onebot = (_parse_onebot({}),)

        if has_qq_relay:
            qq_relay_raw = raw["qq_relay"]
            qq_relay_tables = (
                [qq_relay_raw] if isinstance(qq_relay_raw, dict) else qq_relay_raw
            )
            qq_relay = tuple(_parse_qq_relay(t) for t in qq_relay_tables)
        else:
            qq_relay = ()

        if not onebot and not qq_relay:
            raise ConfigError("至少需要一个推送目标(onebot 或 qq_relay)")

        image_raw = raw.get("image", {})
        mode = str(image_raw.get("mode", "file"))
        if mode not in VALID_IMAGE_MODES:
            raise ConfigError(f"image.mode 非法: {mode!r}")
        size = str(image_raw.get("size", "mw690"))
        if size not in VALID_IMAGE_SIZES:
            raise ConfigError(f"image.size 非法: {size!r}")
        image = ImageConfig(
            mode=mode,
            cache_dir=_resolve(base, image_raw.get("cache_dir", "data/images")),
            size=size,
            max_images_per_msg=_require_int(
                image_raw, "max_images_per_msg", 9, min_value=1
            ),
            max_image_mb=_require_int(image_raw, "max_image_mb", 10, min_value=1),
            file_uri=bool(image_raw.get("file_uri", False)),
            max_cache_mb=_require_int(image_raw, "max_cache_mb", 500, min_value=0),
        )

        message_raw = raw.get("message", {})
        message = MessageConfig(
            include_url=bool(message_raw.get("include_url", True)),
            text_max_len=_require_int(message_raw, "text_max_len", 0, min_value=0),
        )

        return cls(
            base_dir=base,
            app=app,
            accounts=accounts,
            weibo=weibo,
            storage=storage,
            onebot=onebot,
            image=image,
            message=message,
            qq_relay=qq_relay,
        )


def _parse_onebot(table: dict) -> OneBotConfig:
    message_type = str(table.get("message_type", "private"))
    if message_type not in VALID_MESSAGE_TYPES:
        raise ConfigError(f"onebot.message_type 非法: {message_type!r}")
    # target_id=0 表示未配置:加载时不报错(允许只建库不推送的用法),
    # 推送阶段(push.py)再校验并给出明确错误
    target_id = _require_int(table, "target_id", 0, min_value=0)
    return OneBotConfig(
        host=str(table.get("host", "127.0.0.1")),
        port=_require_int(table, "port", 5700, min_value=1, max_value=65535),
        token=str(table.get("token", "")),
        message_type=message_type,
        target_id=target_id,
        rate_limited=bool(table.get("rate_limited", True)),
        timeout=_require_int(table, "timeout", 15, min_value=1),
    )


def _parse_qq_relay(table: dict) -> QQRelayConfig:
    target_type = str(table.get("target_type", "user"))
    if target_type not in VALID_QQ_RELAY_TARGET_TYPES:
        raise ConfigError(f"qq_relay.target_type 非法: {target_type!r}")
    url = str(table.get("url", "")).strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        raise ConfigError(f"qq_relay.url 必须以 http:// 或 https:// 开头: {url!r}")
    image_base_url = str(table.get("image_base_url", "")).strip().rstrip("/")
    if image_base_url and not image_base_url.startswith(("http://", "https://")):
        raise ConfigError(
            f"qq_relay.image_base_url 必须以 http:// 或 https:// 开头: {image_base_url!r}"
        )
    verify_tls = table.get("verify_tls", True)
    if not isinstance(verify_tls, bool):
        raise ConfigError(f"qq_relay.verify_tls 必须是布尔值,实际为 {verify_tls!r}")
    return QQRelayConfig(
        url=url,
        token=str(table.get("token", "")),
        target_type=target_type,
        openid=str(table.get("openid", "")).strip(),
        timeout=_require_int(table, "timeout", 60, min_value=1),
        verify_tls=verify_tls,
        image_base_url=image_base_url,
    )


def _require_int(
    table: dict,
    key: str,
    default: int,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    """读取整型配置项,校验类型与范围。"""
    if key not in table or table[key] is None:
        value = default
    else:
        value = table[key]
        if not isinstance(value, int) or isinstance(value, bool):
            raise ConfigError(f"{key} 必须是整数,实际为 {value!r}")
    if min_value is not None and value < min_value:
        raise ConfigError(f"{key} 不能小于 {min_value},实际为 {value}")
    if max_value is not None and value > max_value:
        raise ConfigError(f"{key} 不能大于 {max_value},实际为 {value}")
    return value
