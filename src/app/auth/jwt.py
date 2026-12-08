"""令牌签发与验签——访问令牌走无状态 JWT，刷新令牌走服务端存储的 opaque 串。

规则：
- 访问令牌短时效（默认 30 分钟）：泄露损失上限就是一个时效窗口；
  验签纯本地，高频接口不为此查库。
- 刷新令牌是高熵随机串（opaque），只在服务端存 SHA-256 哈希：吊销/轮换
  必须查库，用 JWT 做刷新令牌只会徒增"签发后无法作废"的窗口。
- 验签时算法白名单钉死 HS256：不钉死会被 alg 混淆攻击（改头换算法绕过验签）。
- 载荷只放 sub（用户 id），不放 role/tenant：角色和归属可变，放 JWT 30 分钟内
  过期前是旧值；步骤 4 的依赖链每请求回库读用户（顺带做欠费检查），不依赖旧声明。
- 任何验签失败（过期/篡改/类型不符）一律 401 UnauthorizedError，不带堆栈细节。
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

import jwt

from app.config import settings
from app.errors import UnauthorizedError

ALGORITHM = "HS256"  # 算法白名单：decode 只认这一个，防 alg 混淆
_TYPE_ACCESS = "access"
_REFRESH_RANDOM_BYTES = 32  # 256 位熵：不可暴力猜解，哈希用 SHA-256 即可


def create_access_token(user_id: str, *, expires_minutes: int | None = None) -> str:
    """签发短时效访问令牌。user_id 统一转字符串（JWT sub 规范 + UUID 对象防呆）。"""
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "type": _TYPE_ACCESS,
        "iat": now,
        "exp": now
        + timedelta(minutes=expires_minutes or settings.access_token_expire_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def decode_access_token(token: str) -> str:
    """验签 + 过期检查 + 类型检查。成功返回 user_id，失败一律 401。"""
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("访问令牌已过期，请刷新") from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("访问令牌无效") from exc
    if payload.get("type") != _TYPE_ACCESS:
        # 拿刷新令牌当访问令牌用：类型字段挡住混用
        raise UnauthorizedError("令牌类型错误")
    return payload["sub"]


def new_refresh_token() -> tuple[str, str, datetime]:
    """生成刷新令牌三元组：(明文、SHA-256 哈希、过期时刻)。

    明文只在签发响应里出现一次，服务端只落哈希——库泄露也无法直接冒用。
    """
    raw = secrets.token_urlsafe(_REFRESH_RANDOM_BYTES)
    expires_at = datetime.now(UTC) + timedelta(days=settings.refresh_token_expire_days)
    return raw, hash_refresh_token(raw), expires_at


def hash_refresh_token(raw: str) -> str:
    """高熵串用快速哈希即可：不可暴力猜解，argon2 的慢只拖累自己的校验接口。"""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
