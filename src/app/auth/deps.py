"""认证依赖链——文档死链的代码化：①验令牌 → 当前用户 → ②查归属 → 租户/工作区。

规则（顺序是死的，任何一步乱序就是数据串味）：
- 令牌只从 Authorization 头取，永远不从请求参数/查询串取（进 URL 的令牌
  会落日志和浏览器历史；请求参数里的 workspace 是调用方可伪造的字段）。
- current_user 每请求回库读用户与租户状态：角色/归属/欠费都是会变的实时事实，
  绝不信任 JWT 里的旧声明；顺带把 suspended/closed 租户挡在门外。
- workspace 只能从 kb 行读出，且必须校验 kb.tenant_id == 当前用户 tenant_id：
  依赖签名里根本没有 workspace 参数，注入攻击在结构上不成立。
- require_role 用等级制：owner > admin > member > viewer，
  require_role("admin") 语义是"admin 及以上"，调用点不写枚举全家桶。
- FastAPI 依赖结果按请求缓存：路由同时声明多个依赖时 current_user 只查一次库。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Callable

from fastapi import Depends, Request

from app.auth.jwt import decode_access_token
from app.database import get_pool
from app.errors import ForbiddenError, NotFoundError, UnauthorizedError
from app.logging import get_logger
from app.repos import kb_repo, user_repo

logger = get_logger(__name__)

# 角色等级：数值越大权限越高（RBAC 的最小实现，够 MVP 用）
_ROLE_RANK = {"viewer": 0, "member": 1, "admin": 2, "owner": 3}


@dataclass(frozen=True)
class CurrentUser:
    """认证链①②的产物：你是谁 + 属于哪个客户。路由声明的第一个依赖。"""

    id: str
    email: str
    username: str
    role: str
    tenant_id: str
    tenant_name: str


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


async def current_user(request: Request) -> CurrentUser:
    """依赖①②合体：验签 → 回库查用户与租户 → 实时角色与归属。

    每一步的失败语义：
    - 无令牌/格式错/验签失败/过期 → 401（没登录）
    - 令牌有效但用户已删 → 401（会话失效）
    - 租户 suspended/closed → 403（已登录但服务被停）
    """
    token = _parse_bearer(request)
    user_id = decode_access_token(token)

    row = await user_repo.get_user_with_tenant(get_pool(), user_id)
    if row is None:
        raise UnauthorizedError("账号不存在或已删除")
    if row["tenant_status"] != "active":
        # 欠费/违规停机在这里挡掉：越早拒绝越省下游资源
        raise ForbiddenError("所属租户已暂停服务，请联系管理员")

    return CurrentUser(
        id=str(row["id"]),
        email=row["email"],
        username=row["username"],
        role=row["role"],
        tenant_id=str(row["tenant_id"]),
        tenant_name=row["tenant_name"],
    )


async def tenant_workspace(
    kb_id: str, user: CurrentUser = Depends(current_user)
) -> TenantScope:
    """依赖②的具体化：按 kb_id 查元数据 → 校验归属 → 产出已授权的 workspace。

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
