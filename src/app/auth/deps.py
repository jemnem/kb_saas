"""认证依赖链——文档死链的代码化：①验令牌 → 当前用户 → ②查归属 → 租户/工作区。

规则（顺序是死的，任何一步乱序就是数据串味）：
- 令牌只从 Authorization 头取，永远不从请求参数/查询串取（进 URL 的令牌
  会落日志和浏览器历史；请求参数里的 workspace 是调用方可伪造的字段）。
- 三类凭证（MVP6 Stage 3）：JWT（三段点分）与 PAT（kb_ 前缀）在 deps 层按
  前缀分流——PAT 分流必须发生在 decode_access_token 之前，否则非法 JWT
  验签先炸，kb_ 串根本轮不到 PAT 路径。前缀判定只用 startswith("kb_")，
  不用"是否含点"判 JWT（自定义 token 变体会误伤）。
- PAT 失败统一 401 不区分原因（不存在/哈希不匹配/已吊销同一文案）——区分
  原因等于给枚举攻击递梯子。PAT 复用 JWT 的"实时回库"段：令牌有效但用户
  已删 → 401、租户 suspended → 403，语义与 JWT 完全一致。
- current_user 每请求回库读用户与租户状态：角色/归属/欠费都是会变的实时事实，
  绝不信任 JWT 里的旧声明；key 行同样每请求回库查（吊销立即 401 是契约）。
- workspace 只能从 kb 行读出，且必须校验 kb.tenant_id == 当前用户 tenant_id：
  依赖签名里根本没有 workspace 参数，注入攻击在结构上不成立。
- require_role 用等级制：owner > admin > member > viewer，
  require_role("admin") 语义是"admin 及以上"，调用点不写枚举全家桶。
- require_scope_write（D6）：JWT（auth_scope=None）与读写 PAT 放行写操作，
  只读 PAT 403 INSUFFICIENT_SCOPE——"只读 PAT 调写工具 403"的地基，
  Stage 4 MCP 工具层复用同一判断（不依赖 FastAPI Depends）。
- FastAPI 依赖结果按请求缓存：路由同时声明多个依赖时 current_user 只查一次库。
- 日志红线：明文 PAT 绝不落日志，认证上下文只允许出现 prefix（前 12 字符）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Callable

from fastapi import Depends, Request

from app.auth.jwt import decode_access_token
from app.database import get_pool
from app.errors import ForbiddenError, InsufficientScopeError, NotFoundError, UnauthorizedError
from app.logging import get_logger
from app.repos import api_key_repo, kb_repo, user_repo
from app.services import api_key_service

logger = get_logger(__name__)

# 角色等级：数值越大权限越高（RBAC 的最小实现，够 MVP 用）
_ROLE_RANK = {"viewer": 0, "member": 1, "admin": 2, "owner": 3}

# PAT 固定前缀：deps 层凭证分流依据（与 api_key_service._KEY_PREFIX 同源约定）
PAT_PREFIX = "kb_"


@dataclass(frozen=True)
class CurrentUser:
    """认证链①②的产物：你是谁 + 属于哪个客户 + 凭什么来的。路由声明的第一个依赖。

    auth_scope：JWT 路径 = None（完整权限）；PAT = "read_only"/"read_write"。
    """

    id: str
    email: str
    username: str
    role: str
    tenant_id: str
    tenant_name: str
    auth_scope: str | None = None


@dataclass(frozen=True)
class TenantScope:
    """对某个知识库的授权上下文：workspace 已验证归属，可直接交给注册表。"""

    user: CurrentUser
    kb_id: str
    workspace: str


def _parse_bearer(request: Request) -> str:
    """只认 Authorization: Bearer <token>，其余一切来源拒绝。"""
    auth = request.headers.get("authorization")
    if not auth:
        raise UnauthorizedError("缺少认证信息，请先登录")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise UnauthorizedError("认证信息格式错误，应为 Bearer <token>")
    return token


def _user_from_row(row) -> CurrentUser:
    """get_user_with_tenant 的行 → CurrentUser（JWT/PAT 两路共用）。"""
    return CurrentUser(
        id=str(row["id"]),
        email=row["email"],
        username=row["username"],
        role=row["role"],
        tenant_id=str(row["tenant_id"]),
        tenant_name=row["tenant_name"],
    )


async def _user_with_tenant_checked(user_id: str) -> CurrentUser:
    """认证链②段共用：实时回库查用户与租户（JWT/PAT 语义完全一致）。

    - 用户不存在 → 401（令牌还有效但账号已删）；
    - 租户 suspended/closed → 403（已登录但服务被停）。
    """
    row = await user_repo.get_user_with_tenant(get_pool(), user_id)
    if row is None:
        raise UnauthorizedError("账号不存在或已删除")
    if row["tenant_status"] != "active":
        # 欠费/违规停机在这里挡掉：越早拒绝越省下游资源
        raise ForbiddenError("所属租户已暂停服务，请联系管理员")
    return _user_from_row(row)


async def _user_by_pat(token: str) -> CurrentUser:
    """PAT 路径：sha256(明文) 回库查 key 行 → 复用 JWT 的回库校验段。

    - key 行不存在/已吊销 → 401（统一文案，不区分原因，防枚举）；
    - 日志只出现 prefix（明文 key 绝不落日志——日志红线）。
    """
    row = await api_key_repo.get_by_hash(get_pool(), api_key_service.hash_key(token))
    if row is None or row["revoked_at"] is not None:
        raise UnauthorizedError("令牌无效或已吊销")

    # last_used_at 节流更新（repo 内 SQL 条件 >60s 才写）；失败不阻塞鉴权
    await api_key_repo.touch_last_used(get_pool(), str(row["id"]))

    logger.info(
        "PAT 认证通过",
        extra={"key_id": str(row["id"]), "prefix": row["prefix"], "scope": row["scope"]},
    )
    user = await _user_with_tenant_checked(str(row["user_id"]))
    return _with_scope(user, row["scope"])


def _with_scope(user: CurrentUser, auth_scope: str) -> CurrentUser:
    """frozen dataclass 的字段追加：PAT 路径带上 scope。"""
    return CurrentUser(
        id=user.id,
        email=user.email,
        username=user.username,
        role=user.role,
        tenant_id=user.tenant_id,
        tenant_name=user.tenant_name,
        auth_scope=auth_scope,
    )


async def user_by_pat(token: str) -> CurrentUser:
    """PAT 校验公共入口（不依赖 Request，MVP6 Stage 4 /mcp 鉴权中间件复用）。

    sha256(明文) 回库查 key 行 → 实时回库用户链（用户已删 401、租户
    suspended 403）→ 附 scope。失败抛 UnauthorizedError/ForbiddenError，
    语义与 current_user 的 PAT 路径完全一致。
    """
    return await _user_by_pat(token)


async def current_user(request: Request) -> CurrentUser:
    """依赖①②合体：验令牌 → 回库查用户与租户 → 实时角色与归属。

    凭证分流（顺序是死的）：kb_ 前缀走 PAT 路径，其余走 JWT 验签——分流
    必须在 decode_access_token 之前，否则非法 JWT 验签先抛 401。

    每一步的失败语义：
    - 无令牌/格式错/验签失败/过期/PAT 无效或已吊销 → 401（没登录）
    - 令牌有效但用户已删 → 401（会话失效）
    - 租户 suspended/closed → 403（已登录但服务被停）
    """
    token = _parse_bearer(request)
    if token.startswith(PAT_PREFIX):
        return await _user_by_pat(token)

    user_id = decode_access_token(token)
    return await _user_with_tenant_checked(user_id)


async def resolve_tenant_workspace(user: CurrentUser, kb_id: str) -> TenantScope:
    """依赖②的核心实现（不依赖 FastAPI Depends，MVP6 Stage 4 MCP 工具层复用）。

    按 kb_id 查元数据 → 校验归属 → 产出已授权的 workspace。
    workspace 从库里读，不是从请求里收——这是 Stage 4 最关键的一条防线。
    """
    try:
        uuid.UUID(kb_id)  # 非法 UUID 直接按不存在处理，不让 asyncpg 报 500
    except ValueError as exc:
        raise NotFoundError("知识库不存在") from exc

    kb = await kb_repo.get_kb_by_id(get_pool(), kb_id)
    if kb is None:
        raise NotFoundError("知识库不存在")
    if str(kb["tenant_id"]) != user.tenant_id:
        # 他人租户的资源统一 403（Stage 2 决策：越权不回 404，避免状态码侧信道）
        logger.warning(
            "跨租户访问被拒绝",
            extra={"kb_id": kb_id, "user_tenant": user.tenant_id, "kb_tenant": str(kb["tenant_id"])},
        )
        raise ForbiddenError("无权访问该知识库")

    return TenantScope(user=user, kb_id=str(kb["id"]), workspace=kb["workspace"])


async def tenant_workspace(
    kb_id: str, user: CurrentUser = Depends(current_user)
) -> TenantScope:
    """依赖②的具体化：核心实现见 resolve_tenant_workspace（REST 与 MCP 共用）。"""
    return await resolve_tenant_workspace(user, kb_id)


def ensure_scope_write(user: CurrentUser) -> None:
    """写操作作用域门槛的核心判断（不依赖 FastAPI Depends，MVP6 Stage 4 MCP 工具层复用）。

    JWT（auth_scope=None）或读写 PAT 放行；只读 PAT → 403 INSUFFICIENT_SCOPE，
    message 含当前 scope 与所需 scope。require_scope_write 依赖与 MCP 工具层
    调用同一份判断，保证 REST 与 MCP 的 scope 语义永不漂移。
    """
    if user.auth_scope not in (None, "read_write"):
        raise InsufficientScopeError(
            f"当前令牌为只读作用域（{user.auth_scope}），该操作需要 read_write 权限",
            details={"scope": user.auth_scope, "required": "read_write"},
        )


def require_scope_write(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    """写操作作用域门槛依赖（D6）：核心判断见 ensure_scope_write。

    用法：写端点追加 `_w: CurrentUser = Depends(require_scope_write)`；
    只读端点一律不加。FastAPI 依赖缓存保证 current_user 不重复查库。
    """
    ensure_scope_write(user)
    return user


def require_role(minimum: str) -> Callable[..., CurrentUser]:
    """依赖工厂：返回"角色达到 minimum 及以上才放行"的依赖。

    用法：deps=[Depends(require_role("admin"))] —— owner/admin 可过，member/viewer 403。
    """
    if minimum not in _ROLE_RANK:
        raise ValueError(f"未知角色: {minimum}（可选: {sorted(_ROLE_RANK)}）")

    def check(user: CurrentUser = Depends(current_user)) -> CurrentUser:
        if _ROLE_RANK[user.role] < _ROLE_RANK[minimum]:
            raise ForbiddenError(
                "权限不足",
                details={"required": minimum, "current": user.role},
            )
        return user

    return check
