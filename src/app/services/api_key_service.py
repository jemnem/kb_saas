"""PAT 业务规则：生成（明文唯一出现点）/ 上限校验。

规则：
- 明文 = "kb_" 前缀 + secrets.token_urlsafe(32)：前缀是 deps 层凭证分流依据
  （JWT 是三段点分，PAT 一律 kb_ 开头，startswith 一行判定，不用"是否含点"判）；
- 哈希/前缀在本层算好交给仓储：key_hash = sha256 hex（高熵 token 用快速哈希
  的理由见 api_key_repo 文件头），prefix = 明文前 12 字符（只存不猜，无法从
  hash 反推）；
- 明文只在 generate 返回值出现这一次，进响应体后永不回显（D8 契约）；
- 单用户活跃 Key 上限 20：超出 409（生成前 count_active 检查，非约束兜底）。
"""

from __future__ import annotations

import hashlib
import secrets

import asyncpg

from app.errors import BadRequestError, ConflictError
from app.repos import api_key_repo

SCOPES = ("read_only", "read_write")
ACTIVE_KEY_LIMIT = 20

_KEY_PREFIX = "kb_"
_PREFIX_LEN = 12  # 明文前 12 字符入库，列表识别用（"kb_" + 9 位随机串）


def hash_key(plain: str) -> str:
    """PAT 明文的 SHA-256 hex（与 refresh_token 同款快速哈希思路）。"""
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()


async def generate(
    pool: asyncpg.Pool, *, user_id: str, name: str, scope: str
) -> tuple[str, asyncpg.Record]:
    """生成一把 PAT：返回 (明文, 库行)。明文仅此一次，调用方直接进 201 响应。

    name 边界：空白 400（业务性拒绝）；超 50 字由路由层 Pydantic 422 挡，
    这里不再重复校验长度。
    """
    cleaned = name.strip()
    if not cleaned:
        raise BadRequestError("Key 名称不能为空")
    if scope not in SCOPES:
        raise BadRequestError(f"scope 取值非法（可选: {'/'.join(SCOPES)}）")

    active = await api_key_repo.count_active(pool, user_id)
    if active >= ACTIVE_KEY_LIMIT:
        raise ConflictError("密钥数量已达上限，请先吊销不再使用的 Key")

    plain = _KEY_PREFIX + secrets.token_urlsafe(32)
    row = await api_key_repo.create(
        pool,
        user_id=user_id,
        name=cleaned,
        scope=scope,
        key_hash=hash_key(plain),
        prefix=plain[:_PREFIX_LEN],
    )
    return plain, row
