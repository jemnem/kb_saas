"""认证路由：注册（隐式租户）/ 登录 / 刷新 / 当前用户 / 忘记密码重置（MVP5）/ PAT 管理（MVP6 Stage 3）。

规则：
- 入参一律 Pydantic 边界校验（长度/格式），不信任客户端数据。
- 登录失败不区分"用户不存在"和"密码错误"（统一 401 文案），并对不存在的
  用户也做一次哈希校验（dummy hash），抹平响应时间差——防止枚举用户名。
- 刷新令牌轮换：旧令牌标记 used_at 后发新对；已用令牌再次出现 = 重放嫌疑，
  吊销该用户全部会话（OAuth2 最佳实践，宁可全下线不可放过盗用）。
- Stage 7 已接入前端：刷新令牌随 Set-Cookie 写入 HttpOnly Cookie（JS 不可读），
  /auth/refresh 优先读 Cookie；body 传参保留兼容 curl/Postman。localStorage 会被
  XSS 偷走，所以前端 access token 只存内存。
- PAT（MVP6 Stage 3）：明文只在生成响应里出现一次，列表只回 prefix 元数据；
  吊销他人/不存在的 Key 统一 404（不暴露存在性），已吊销再吊销 409。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, EmailStr, Field

from app.auth.deps import CurrentUser, current_user, require_scope_write
from app.auth.jwt import (
    create_access_token,
    hash_refresh_token,
    new_refresh_token,
)
from app.config import settings
from app.database import get_pool
from app.errors import ConflictError, NotFoundError, UnauthorizedError, err_responses
from app.logging import get_logger
from app.repos import api_key_repo, user_repo
from app.security import password_hasher
from app.services import api_key_service, email_code_service

logger = get_logger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


# ---------- 请求/响应模型（边界校验只在这里做） ----------


class EmailCodeIn(BaseModel):
    email: EmailStr = Field(max_length=254)


class EmailCodeOut(BaseModel):
    message: str


class RegisterIn(BaseModel):
    # MVP4 起邮箱是唯一登录账号，注册必须携带邮箱验证码（两步式，设计方案 D4）
    email: EmailStr = Field(max_length=254)
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    username: str = Field(min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")
    # 明文密码只在内存存在数百毫秒（够算一次哈希），永不落库/进日志
    password: str = Field(min_length=8, max_length=64)


class LoginIn(BaseModel):
    email: EmailStr = Field(max_length=254)
    password: str = Field(min_length=1, max_length=64)


class PasswordResetIn(BaseModel):
    """MVP5 忘记密码：邮箱 + 验证码 + 新密码（8-64，与注册口径一致）。"""
    email: EmailStr = Field(max_length=254)
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    new_password: str = Field(min_length=8, max_length=64)


class RefreshIn(BaseModel):
    # Stage 7 起令牌主要来自 HttpOnly Cookie，body 字段退化为可选兼容项
    refresh_token: str | None = Field(default=None, min_length=16, max_length=256)


class ApiKeyCreateIn(BaseModel):
    """PAT 生成入参：name 去空格后 1~50 字；scope 二选一（Literal 挡非法值 → 422）。"""

    name: str = Field(min_length=1, max_length=50)
    scope: Literal["read_only", "read_write"]


class ApiKeyCreatedOut(BaseModel):
    """生成响应：key 明文仅在这一次响应出现（D8），之后永不回显。"""

    id: str
    name: str
    scope: str
    key: str
    prefix: str
    created_at: datetime


class ApiKeyOut(BaseModel):
    """列表项：只有元数据，无 key_hash 也无明文。"""

    id: str
    name: str
    scope: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


# 刷新令牌的 HttpOnly Cookie（Stage 7）：path 限定到 /auth，JS 不可读
REFRESH_COOKIE = "kb_refresh_token"


def _set_refresh_cookie(response: Response, raw: str) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=raw,
        httponly=True,
        samesite="lax",
        path="/auth",
        max_age=settings.refresh_token_expire_days * 24 * 3600,
        secure=settings.app_env == "prod",
    )


class UserOut(BaseModel):
    id: str
    email: str
    username: str
    role: str
    tenant_id: str
    tenant_name: str


class TokenPairOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserOut


class RefreshedOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


# ---------- 接口 ----------


def _client_ip(request: Request) -> str:
    """取发码请求来源 IP。

    X-Forwarded-For 仅在 prod（部署于可信反代之后）信任——直连场景下该头
    可被客户端任意伪造，轮换伪造 IP 即绕过发码限频；dev 直连一律用真实
    连接地址。
    """
    if settings.app_env == "prod":
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.post(
    "/email/code",
    response_model=EmailCodeOut,
    responses=err_responses(422, 429),
)
async def request_email_code(body: EmailCodeIn, request: Request) -> EmailCodeOut:
    """发送注册验证码。

    防枚举：成功与"邮箱已注册"返回同一句文案；频控（IP 限频/60s 重发/
    每日上限）由服务层抛 429。email 落库统一小写。
    """
    await email_code_service.send_register_code(
        get_pool(), body.email.lower(), _client_ip(request)
    )
    return EmailCodeOut(message=email_code_service.MSG_CODE_SENT)


@router.post(
    "/register",
    response_model=TokenPairOut,
    status_code=status.HTTP_201_CREATED,
    responses=err_responses(400, 409, 422),
)
async def register(body: RegisterIn, response: Response) -> TokenPairOut:
    """验证码注册（成功即登录）：消费验证码 + 建租户 + 建用户同事务。

    注册即建默认租户（隐式租户模式），注册者是 owner，直接返回令牌对；
    access 进内存、refresh 走 HttpOnly Cookie（与登录同一条令牌路径）。
    """
    pool = get_pool()
    user = await email_code_service.register(
        pool,
        email=body.email.lower(),
        code=body.code,
        username=body.username,
        password=body.password,
    )
    tokens = await _issue_tokens(pool, user)
    _set_refresh_cookie(response, tokens.refresh_token)
    return tokens


@router.post(
    "/password/reset/code",
    response_model=EmailCodeOut,
    responses=err_responses(422, 429),
)
async def request_password_reset_code(body: EmailCodeIn, request: Request) -> EmailCodeOut:
    """发送密码重置验证码（MVP5）。

    防枚举方向与注册相反：只给已注册邮箱发码，未注册静默返回统一文案
    （不泄露注册状态 + 防任意邮箱轰炸）。频控由服务层抛 429。
    """
    await email_code_service.send_reset_code(
        get_pool(), body.email.lower(), _client_ip(request)
    )
    return EmailCodeOut(message=email_code_service.MSG_RESET_CODE_SENT)


@router.post(
    "/password/reset",
    response_model=TokenPairOut,
    responses=err_responses(400, 422),
)
async def reset_password(body: PasswordResetIn, response: Response) -> TokenPairOut:
    """验证码重置密码（MVP5）：成功 = 消费码 + 改密码 + 吊销全部旧会话（同事务）。

    返回新令牌对并写 refresh Cookie（自动登录）；旧 access 令牌未吊销但旧
    refresh 已全下线，且新令牌对立即可用。未注册邮箱无活跃码 → 400 统一文案。
    """
    pool = get_pool()
    user = await email_code_service.reset_password(
        pool,
        email=body.email.lower(),
        code=body.code,
        new_password=body.new_password,
    )
    tokens = await _issue_tokens(pool, user)
    _set_refresh_cookie(response, tokens.refresh_token)
    return tokens


@router.post("/login", response_model=TokenPairOut, responses=err_responses(401, 422))
async def login(body: LoginIn, response: Response) -> TokenPairOut:
    pool = get_pool()
    user = await user_repo.get_user_by_email(pool, body.email.lower())
    if user is None:
        # 用户不存在也做一次哈希校验：响应耗时与"密码错"对齐，堵邮箱枚举
        password_hasher.verify(body.password, _DUMMY_HASH)
        raise UnauthorizedError("邮箱或密码错误")
    if not password_hasher.verify(body.password, user["password_hash"]):
        raise UnauthorizedError("邮箱或密码错误")
    tokens = await _issue_tokens(pool, user)
    _set_refresh_cookie(response, tokens.refresh_token)
    return tokens


@router.post("/refresh", response_model=RefreshedOut, responses=err_responses(401, 422))
async def refresh(
    request: Request,
    response: Response,
    body: RefreshIn | None = None,
) -> RefreshedOut:
    """刷新令牌对：优先读 HttpOnly Cookie，兼容 body 传参（curl/Postman 可测）。"""
    raw_token = request.cookies.get(REFRESH_COOKIE) or (body.refresh_token if body else None)
    if raw_token is None:
        raise UnauthorizedError("缺少刷新令牌")

    pool = get_pool()
    row = await user_repo.get_refresh_token_row(pool, hash_refresh_token(raw_token))
    if row is None:
        raise UnauthorizedError("刷新令牌无效")

    now = datetime.now(UTC)
    expired = row["expires_at"] <= now
    # 已轮换的令牌再次出现 = 原始令牌可能被盗：全端下线，宁可错杀不可放过
    if row["was_used"] and not row["was_revoked"] and not expired:
        await user_repo.revoke_all_refresh_tokens(pool, str(row["user_id"]))
        logger.warning(
            "检测到刷新令牌重放，已吊销该用户全部会话",
            extra={"user_id": str(row["user_id"])},
        )
        raise UnauthorizedError("刷新令牌已失效，请重新登录")
    if row["was_used"] or row["was_revoked"] or expired:
        raise UnauthorizedError("刷新令牌已失效，请重新登录")

    # 轮换：旧令牌作废 → 签发新令牌对
    await user_repo.mark_refresh_token_used(pool, str(row["id"]))
    raw, token_hash, expires_at = new_refresh_token()
    await user_repo.insert_refresh_token(
        pool, user_id=str(row["user_id"]), token_hash=token_hash, expires_at=expires_at
    )
    _set_refresh_cookie(response, raw)
    return RefreshedOut(
        access_token=create_access_token(str(row["user_id"])),
        refresh_token=raw,
    )


@router.get("/me", response_model=UserOut, responses=err_responses(401))
async def me(user: CurrentUser = Depends(current_user)) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        username=user.username,
        role=user.role,
        tenant_id=user.tenant_id,
        tenant_name=user.tenant_name,
    )


# ---------- PAT 管理（MVP6 Stage 3，凭证矩阵见 docs/mvp6-stages/stage-3-PAT鉴权.md） ----------


@router.post(
    "/api-keys",
    response_model=ApiKeyCreatedOut,
    status_code=status.HTTP_201_CREATED,
    responses=err_responses(400, 401, 403, 409, 422),
)
async def create_api_key(
    body: ApiKeyCreateIn,
    user: CurrentUser = Depends(current_user),
    _w: CurrentUser = Depends(require_scope_write),
) -> ApiKeyCreatedOut:
    """生成 PAT：明文 key 仅在本响应出现一次；活跃 Key 上限 20 → 409。

    写操作接线 require_scope_write（stage-3 蓝本"一切非 GET"）：只读 PAT 生成
    读写 Key = 一跳自我提权，必须 403 INSUFFICIENT_SCOPE 堵死。
    """
    plain, row = await api_key_service.generate(
        get_pool(), user_id=user.id, name=body.name, scope=body.scope
    )
    logger.info(
        "PAT 已生成",
        extra={"user_id": user.id, "key_id": str(row["id"]), "prefix": row["prefix"], "scope": body.scope},
    )
    return ApiKeyCreatedOut(
        id=str(row["id"]),
        name=row["name"],
        scope=row["scope"],
        key=plain,
        prefix=row["prefix"],
        created_at=row["created_at"],
    )


@router.get("/api-keys", response_model=list[ApiKeyOut], responses=err_responses(401))
async def list_api_keys(user: CurrentUser = Depends(current_user)) -> list[ApiKeyOut]:
    """本人 Key 列表（含已吊销）：只回元数据，不回 key_hash 也不回明文。"""
    rows = await api_key_repo.list_by_user(get_pool(), user.id)
    return [
        ApiKeyOut(
            id=str(r["id"]),
            name=r["name"],
            scope=r["scope"],
            prefix=r["prefix"],
            created_at=r["created_at"],
            last_used_at=r["last_used_at"],
            revoked_at=r["revoked_at"],
        )
        for r in rows
    ]


@router.delete(
    "/api-keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=err_responses(401, 403, 404, 409),
)
async def revoke_api_key(
    key_id: str,
    user: CurrentUser = Depends(current_user),
    _w: CurrentUser = Depends(require_scope_write),
) -> None:
    """吊销 PAT：即时生效（每请求回库查 key 行，下一条请求即 401）。

    写操作接线 require_scope_write：只读 PAT 可吊销用户的读写 Key（对其 Agent
    的 DoS），与"一切非 GET 接线"的蓝本契约一致。不存在/非本人 → 404（统一，
    不暴露存在性）；已吊销再吊销 → 409（非法状态迁移）；非法 UUID 按不存在
    处理（仓库既有约定，防 asyncpg DataError 500）。
    """
    try:
        uuid.UUID(key_id)
    except ValueError:
        raise NotFoundError("Key 不存在")
    row = await api_key_repo.find_owned(get_pool(), key_id=key_id, user_id=user.id)
    if row is None:
        raise NotFoundError("Key 不存在")
    if not await api_key_repo.revoke(get_pool(), key_id=key_id, user_id=user.id):
        raise ConflictError("该 Key 已被吊销，无需重复操作")
    logger.info(
        "PAT 已吊销", extra={"user_id": user.id, "key_id": key_id, "revoked_at": datetime.now(UTC).isoformat()}
    )


# ---------- 内部 ----------

# 登录路径的时序对齐用哑哈希（模块加载时算一次，argon2 的耗时集中在启动期）
_DUMMY_HASH = password_hasher.hash("timing-equalization-dummy")


async def _issue_tokens(pool, user) -> TokenPairOut:
    """签发令牌对并登记刷新令牌。注册与登录共用；租户名经联查补全。"""
    full = await user_repo.get_user_with_tenant(pool, str(user["id"]))
    raw, token_hash, expires_at = new_refresh_token()
    await user_repo.insert_refresh_token(
        pool, user_id=str(user["id"]), token_hash=token_hash, expires_at=expires_at
    )
    return TokenPairOut(
        access_token=create_access_token(str(user["id"])),
        refresh_token=raw,
        user=UserOut(
            id=str(full["id"]),
            email=full["email"],
            username=full["username"],
            role=full["role"],
            tenant_id=str(full["tenant_id"]),
            tenant_name=full["tenant_name"],
        ),
    )
