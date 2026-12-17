"""集中读取环境变量、启动时校验、快速失败。

规则：
- 所有配置只从这里读，禁止在业务模块里直接 os.environ。
- 缺关键项立刻抛错退出，绝不带病启动。
- 密钥只进 .env，不进代码、不进日志。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# 项目根目录 = src/app/ 的上两级（config.py 位于 src/app/config.py）
BASE_DIR = Path(__file__).resolve().parents[2]

# 本地 .env 存在才加载；CI/容器里直接用环境变量
load_dotenv(BASE_DIR / ".env")

# 必填项：缺任何一个直接报错退出
REQUIRED_KEYS = (
    "DATABASE_URL",
    "OPENAI_API_KEY",
    "JWT_SECRET",
)

# 禁止出现的环境变量：绝不让请求/环境自带 workspace 选库，
# workspace 只能由认证后的租户归属推导（Stage 4）
FORBIDDEN_KEYS = ("POSTGRES_WORKSPACE",)


class ConfigError(RuntimeError):
    """配置缺失或非法——启动期快速失败。"""


@dataclass(frozen=True)
class LLMChannelConfig:
    """单路 LLM 角色通道配置（MVP7.5）：按角色覆盖主配置的 provider。

    仅在 {ROLE}_LLM_BINDING 已设时构造——未配置角色不出现在
    settings.llm_channels，调用方整体回落主配置（零配置零行为变化）。
    """

    role: str            # extract / keyword / query（vlm 本期不做，不读不接线）
    binding: str
    model: str
    api_base: str
    api_key: str
    timeout: int | None      # None → 引擎默认（Stage 2 传给 RoleLLMConfig）
    max_async: int | None    # None → 引擎默认（{ROLE}_MAX_ASYNC_LLM 语义一致）


@dataclass(frozen=True)
class Settings:
    app_env: str
    host: str
    port: int

    database_url: str

    # HS256 签名密钥：泄露 = 任何人可伪造任意用户，必填无默认
    jwt_secret: str

    llm_binding: str
    llm_model: str
    openai_api_base: str
    openai_api_key: str
    embedding_model: str
    embedding_dim: int
    # 向量可走独立供应商（不同 host/key）：默认回落到主 LLM 接入点
    embedding_api_base: str
    embedding_api_key: str

    # CORS 显式来源（Stage 3）：生产必须列出真实前端域名，绝不用通配符
    cors_origins: tuple[str, ...] = field(default=("http://localhost:5173",))

    # 有默认值的可选项放 field
    llm_timeout_seconds: int = field(default=120)
    # 令牌时效（Stage 4）：访问令牌短时效，刷新令牌长时效
    access_token_expire_minutes: int = field(default=30)
    refresh_token_expire_days: int = field(default=14)
    # 统一模型入口的并发闸门与重试（Stage 2 任务⑤）
    llm_max_concurrency: int = field(default=8)
    llm_retry_attempts: int = field(default=2)
    llm_retry_backoff_seconds: float = field(default=1.0)
    # doubao-seed 系列深度思考开关（enabled/disabled）：思考输出会显著拖慢首 token
    llm_thinking: str = field(default="disabled")
    # 配额与限流（Stage 5）：0 表示不限制
    quota_query_per_day: int = field(default=100)
    quota_upload_per_day: int = field(default=50)
    rate_limit_query_per_minute: int = field(default=10)
    rate_limit_upload_per_minute: int = field(default=30)
    # 查询结果轮询（GET /queries/{job_id}）：归属校验（404）先于限流，独立 poll 窗口
    rate_limit_poll_per_minute: int = field(default=30)
    # SMTP 发信（注册验证码）：飞书企业邮箱；host/user/password 留空则回落控制台 mock
    smtp_host: str = field(default="")
    smtp_port: int = field(default=465)
    smtp_user: str = field(default="")
    smtp_password: str = field(default="")
    smtp_sender: str = field(default="")
    smtp_sender_name: str = field(default="KB SaaS")

    # 邮箱验证码（MVP4）：有效期/错码上限/重发间隔/每日上限/IP 限频
    email_code_ttl_minutes: int = field(default=10)
    email_code_max_attempts: int = field(default=5)
    email_code_resend_seconds: int = field(default=60)
    email_code_daily_limit: int = field(default=5)
    rate_limit_email_code_per_minute: int = field(default=5)
    # 验证码明文落 debug 列（dev smoke/e2e 取码用）：非 dev 环境强制无效
    email_code_debug_plaintext: bool = field(default=False)

    # 站点公网地址（MVP6 Stage 1）：sitemap/canonical/og:url 的单一配置源。
    # prod 必须配真实公网域名——Stage 7 公网 audit 的前置
    site_public_url: str = field(default="http://localhost:8000")

    # LLM 角色通道（MVP7.5 Stage 1）：仅环境变量、启动期 fail-fast 校验，
    # 改配置需重启。未配置角色不出现——回落主配置，行为与零配置现状一致
    llm_channels: tuple[LLMChannelConfig, ...] = field(default=())


def _get(key: str, default: str | None = None) -> str:
    value = os.getenv(key, default)
    if value is None:
        raise ConfigError(f"缺少必需环境变量: {key}（对照 .env.example 补齐后重试）")
    return value


# 本期接线的角色通道（D2）：vlm 不做——连读取都跳过
_LLM_CHANNEL_ROLES = ("extract", "keyword", "query")

# 通道必填三项（D4）：binding 开关已设时缺任一项即启动失败
_CHANNEL_REQUIRED = ("_LLM_MODEL", "_LLM_BINDING_HOST", "_LLM_BINDING_API_KEY")


def _parse_optional_int(env_name: str, raw: str | None) -> int | None:
    """通道可缺省整数（timeout/max_async）：缺省/空白 → None（用引擎默认语义）。"""
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError:
        raise ConfigError(f"环境变量 {env_name} 必须是整数，当前值: {raw!r}") from None


def _load_llm_channels() -> tuple[LLMChannelConfig, ...]:
    """按角色读通道 env（MVP7.5，命名沿用引擎官方 {ROLE}_LLM_*）。

    binding 是通道开关：未设（含全空白）→ 该角色整体不构造配置，回落主配置；
    已设 → model/host/key 三项必须显式配置，缺一 fail-fast——防"host 换了
    key 还是旧 provider"类半配置事故（错误信息指名角色与缺失 env）。
    """
    channels: list[LLMChannelConfig] = []
    for role in _LLM_CHANNEL_ROLES:
        prefix = role.upper()
        binding = os.getenv(f"{prefix}_LLM_BINDING")
        if binding is None or not binding.strip():
            continue
        values = {f"{prefix}{suffix}": os.getenv(f"{prefix}{suffix}") for suffix in _CHANNEL_REQUIRED}
        missing = [name for name, raw in values.items() if raw is None or not raw.strip()]
        if missing:
            raise ConfigError(
                f"LLM 通道 {role} 配置不完整: 缺少 {', '.join(missing)}"
                f"（{prefix}_LLM_BINDING 已设时 model/host/key 必须全部显式配置，"
                "不允许半配置回落旧 provider；要么配齐，要么删掉 "
                f"{prefix}_LLM_BINDING 整体回落主配置）"
            )
        channels.append(LLMChannelConfig(
            role=role,
            binding=binding.strip(),
            model=values[f"{prefix}_LLM_MODEL"].strip(),
            api_base=values[f"{prefix}_LLM_BINDING_HOST"].strip(),
            api_key=values[f"{prefix}_LLM_BINDING_API_KEY"].strip(),
            timeout=_parse_optional_int(f"{prefix}_LLM_TIMEOUT", os.getenv(f"{prefix}_LLM_TIMEOUT")),
            max_async=_parse_optional_int(f"{prefix}_MAX_ASYNC_LLM", os.getenv(f"{prefix}_MAX_ASYNC_LLM")),
        ))
    return tuple(channels)


def load_settings() -> Settings:
    # 禁用项检查：现在多报一行错，Stage 4 少查一晚数据串味
    leaked = [k for k in FORBIDDEN_KEYS if k in os.environ]
    if leaked:
        raise ConfigError(f"禁止设置的环境变量: {', '.join(leaked)}（workspace 由服务端推导，不来自环境/请求）")

    missing = [k for k in REQUIRED_KEYS if not os.getenv(k)]
    if missing:
        raise ConfigError(f"缺少必需环境变量: {', '.join(missing)}（对照 .env.example 补齐后重试）")

    return Settings(
        app_env=_get("APP_ENV", "dev"),
        host=_get("HOST", "0.0.0.0"),
        port=int(_get("PORT", "8000")),
        # CORS_ORIGINS 逗号分隔：http://a.com,https://b.com；空白项丢弃
        cors_origins=tuple(
            origin.strip()
            for origin in _get("CORS_ORIGINS", "http://localhost:5173").split(",")
            if origin.strip()
        ),
        database_url=_get("DATABASE_URL"),
        jwt_secret=_get("JWT_SECRET"),
        access_token_expire_minutes=int(_get("ACCESS_TOKEN_EXPIRE_MINUTES", "30")),
        refresh_token_expire_days=int(_get("REFRESH_TOKEN_EXPIRE_DAYS", "14")),
        llm_binding=_get("LLM_BINDING", "openai"),
        llm_model=_get("LLM_MODEL", "gpt-4o-mini"),
        openai_api_base=_get("OPENAI_API_BASE", "https://api.openai.com/v1"),
        openai_api_key=_get("OPENAI_API_KEY"),
        embedding_model=_get("EMBEDDING_MODEL", "text-embedding-3-small"),
        embedding_dim=int(_get("EMBEDDING_DIM", "1536")),
        embedding_api_base=_get("EMBEDDING_BINDING_HOST", _get("OPENAI_API_BASE", "https://api.openai.com/v1")),
        embedding_api_key=_get("EMBEDDING_BINDING_API_KEY", _get("OPENAI_API_KEY")),
        llm_max_concurrency=int(_get("LLM_MAX_CONCURRENCY", "8")),
        llm_retry_attempts=int(_get("LLM_RETRY_ATTEMPTS", "2")),
        llm_retry_backoff_seconds=float(_get("LLM_RETRY_BACKOFF_SECONDS", "1.0")),
        llm_thinking=_get("LLM_THINKING", "disabled"),
        quota_query_per_day=int(_get("QUOTA_QUERY_PER_DAY", "100")),
        quota_upload_per_day=int(_get("QUOTA_UPLOAD_PER_DAY", "50")),
        rate_limit_query_per_minute=int(_get("RATE_LIMIT_QUERY_PER_MINUTE", "10")),
        rate_limit_upload_per_minute=int(_get("RATE_LIMIT_UPLOAD_PER_MINUTE", "30")),
        rate_limit_poll_per_minute=int(_get("RATE_LIMIT_POLL_PER_MINUTE", "30")),
        smtp_host=_get("SMTP_HOST", ""),
        smtp_port=int(_get("SMTP_PORT", "465")),
        smtp_user=_get("SMTP_USER", ""),
        smtp_password=_get("SMTP_PASSWORD", ""),
        smtp_sender=_get("SMTP_SENDER", ""),
        smtp_sender_name=_get("SMTP_SENDER_NAME", "KB SaaS"),
        email_code_ttl_minutes=int(_get("EMAIL_CODE_TTL_MINUTES", "10")),
        email_code_max_attempts=int(_get("EMAIL_CODE_MAX_ATTEMPTS", "5")),
        email_code_resend_seconds=int(_get("EMAIL_CODE_RESEND_SECONDS", "60")),
        email_code_daily_limit=int(_get("EMAIL_CODE_DAILY_LIMIT", "5")),
        rate_limit_email_code_per_minute=int(_get("RATE_LIMIT_EMAIL_CODE_PER_MINUTE", "5")),
        email_code_debug_plaintext=_get("EMAIL_CODE_DEBUG_PLAINTEXT", "").lower() in ("1", "true", "yes"),
        site_public_url=_get("SITE_PUBLIC_URL", "http://localhost:8000"),
        llm_channels=_load_llm_channels(),
    )


# 模块级单例：import 即校验，配置不对进程起不来
settings = load_settings()
