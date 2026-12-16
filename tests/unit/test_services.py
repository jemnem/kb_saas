"""服务层单元测试：mock 掉仓储/引擎，毫秒级验证业务规则。

mock 边界（测试金字塔）：只 mock"边界外的东西"（数据库、引擎、LLM），
被测的服务逻辑必须是真的——mock 服务层等于没测。
"""

from __future__ import annotations

import uuid

import asyncpg
import pytest

from app.errors import BadRequestError, ConflictError
from app.services import doc_service, kb_service, query_service
from tests.conftest import make_pdf


# ---------- kb_service：名称规则 + workspace 生成 + 唯一约束转义 ----------


class FakeConn:
    """只记录调用的假连接：单测里任何碰库行为都暴露为测试桩错误。"""

    def __init__(self):
        self.calls: list[tuple] = []

    async def fetchrow(self, *a, **k):
        self.calls.append(("fetchrow", a, k))
        return None

    async def execute(self, *a, **k):
        self.calls.append(("execute", a, k))
        return "OK"


class FakePool:
    def __init__(self):
        self.conn = FakeConn()

    def acquire(self):
        self
        ctx = self

        class _CM:
            async def __aenter__(self_inner):
                return ctx.conn

            async def __aexit__(self_inner, *exc):
                return False

        return _CM()


async def test_create_kb_rejects_blank_and_overlong_name():
    with pytest.raises(BadRequestError):
        await kb_service.create_kb(FakePool(), tenant_id="t", name="   ", language="en")
    with pytest.raises(BadRequestError):
        await kb_service.create_kb(FakePool(), tenant_id="t", name="x" * 101, language="en")


async def test_create_kb_generates_workspace_server_side(monkeypatch):
    """workspace 必须由服务层生成（uuid hex），绝不来自调用方——安全铁律的回归锁。"""
    captured = {}

    async def fake_repo(pool, *, tenant_id, name, language, workspace):
        captured.update(tenant_id=tenant_id, name=name, language=language, workspace=workspace)
        return {"id": uuid.uuid4(), "name": name, "workspace": workspace}

    monkeypatch.setattr(kb_service.kb_repo, "create_kb", fake_repo)
    kb = await kb_service.create_kb(FakePool(), tenant_id="t1", name="  测试库  ", language="zh")
    assert captured["language"] == "zh"  # 语言直传落库（MVP7）
    assert kb["name"] == "测试库"  # 名称被 strip
    assert len(captured["workspace"]) == 32 and all(c in "0123456789abcdef" for c in captured["workspace"])


async def test_create_kb_unique_violation_becomes_409(monkeypatch):
    """DB 唯一约束兜底并发重名——服务层把它转成业务语义 409。"""

    async def fake_repo(pool, **k):
        raise asyncpg.UniqueViolationError("duplicate key")

    monkeypatch.setattr(kb_service.kb_repo, "create_kb", fake_repo)
    with pytest.raises(ConflictError):
        await kb_service.create_kb(FakePool(), tenant_id="t", name="重名库", language="en")


# ---------- doc_service：校验 + 提取 + 兼容层 ----------


def test_extract_text_pdf_and_txt():
    assert "kb-saas e2e" in doc_service._extract_text("a.pdf", make_pdf("kb-saas e2e"))
    assert doc_service._extract_text("b.txt", "中文内容".encode()) == "中文内容"


async def test_upload_rejects_bad_filename_and_empty_file():
    # 入口校验先于任何引擎/库操作：registry 传 None 也应只抛 BadRequestError
    with pytest.raises(BadRequestError):
        await doc_service.upload_document(None, workspace="w", filename="", data=b"x")
    with pytest.raises(BadRequestError):
        await doc_service.upload_document(None, workspace="w", filename="a.exe", data=b"x")
    with pytest.raises(BadRequestError):
        await doc_service.upload_document(None, workspace="w", filename="a.txt", data=b"")


def test_engine_return_compatibility_helper():
    """引擎返回形态不稳定（dict/对象、枚举/字符串）——兼容层是防线，锁死它。"""
    assert doc_service._doc_field({"status": "pending"}, "status") == "pending"

    class Obj:
        status = "processed"

    assert doc_service._doc_field(Obj(), "status") == "processed"
    assert doc_service._doc_field(Obj(), "missing", "d") == "d"
    from lightrag.base import DocStatus

    assert doc_service._status_value(DocStatus.PROCESSED) == "processed"
    assert doc_service._status_value("failed") == "failed"


# ---------- query_service：会话上下文 ----------


async def test_build_context_injects_history_in_order(monkeypatch):
    """历史正序注入 + 会话归属校验（MVP3 会话实体化）。"""
    seen = {}

    async def fake_recent(pool, *, conversation_id, limit=10):
        seen["cid"] = conversation_id
        seen["limit"] = limit
        return [] if conversation_id != "s1" else [
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答"},
        ]

    async def fake_ensure(pool, *, tenant_id, user_id, kb_id, session_id):
        seen["sid"] = session_id
        return session_id or "s_new"  # 缺省 → 登记"新会话行"，id 与旧会话不同

    monkeypatch.setattr(query_service.conversation_repo, "list_recent", fake_recent)
    monkeypatch.setattr(query_service.conversation_repo, "ensure_session", fake_ensure)
    ctx = await query_service.build_context(
        FakePool(), tenant_id="t", user_id="u", kb_id="k", session_id="s1"
    )
    assert seen["sid"] == "s1"  # 指定会话 → 原样校验
    assert seen["limit"] == 10  # 缺省 5 轮 = 10 条（MVP1 行为不变）
    assert [h["role"] for h in ctx.history] == ["user", "assistant"]
    assert ctx.session_id == "s1"

    ctx2 = await query_service.build_context(
        FakePool(), tenant_id="t", user_id="u", kb_id="k", session_id=None
    )
    assert ctx2.session_id == "s_new"  # 缺省 → ensure_session 登记新会话行
    assert ctx2.history == []


async def test_build_context_rejects_foreign_session(monkeypatch):
    """非本人/不存在的会话 → NotFoundError（404），不再悄悄接受。"""
    from app.errors import NotFoundError

    async def fake_ensure(pool, *, tenant_id, user_id, kb_id, session_id):
        return None

    monkeypatch.setattr(
        query_service.conversation_repo, "ensure_session", fake_ensure
    )
    with pytest.raises(NotFoundError):
        await query_service.build_context(
            FakePool(), tenant_id="t", user_id="u", kb_id="k", session_id="ghost"
        )


# ---------- quota_service：不限额短路 ----------


async def test_quota_zero_limit_short_circuits_without_db(monkeypatch):
    """limit<=0 = 不限：连库都不该碰（计费豁免走最便宜路径）。"""

    class ExplodingPool:
        def acquire(self):  # 任何碰库 = 测试失败
            raise AssertionError("不限额时不应访问数据库")

    from app.services import quota_service

    # settings 是 frozen dataclass，patch 模块级配额表更直接
    monkeypatch.setitem(quota_service._KIND_QUOTA, "query", lambda: 0)
    monkeypatch.setitem(quota_service._KIND_QUOTA, "upload", lambda: 0)
    await quota_service.check_and_consume(ExplodingPool(), tenant_id="t", user_id="u", kind="query")
    await quota_service.check_and_consume(ExplodingPool(), tenant_id="t", user_id="u", kind="upload")
