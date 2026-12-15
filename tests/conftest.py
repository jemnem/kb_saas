"""测试基建：独立测试库 kb_saas_test + 同事件循环夹具。

关键决策——为什么独立测试库而不是"事务回滚"：
引擎（LightRAG）用自己的连接写 LIGHTRAG_* 表，绕开 app 连接池，
事务回滚罩不住引擎写入；独立库每次会话 DROP 重建（业务表跑 migration、
引擎表由引擎自建）才是彻底隔离。结束整个库删除，零残留。

DATABASE_URL 必须在导入 app 之前替换——它是 config 与
rag_registry._apply_pg_env（POSTGRES_DATABASE 推导）的唯一开关。
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")  # 真实 .env 提供 LLM/Embedding key 等非数据库配置

TEST_DB = "kb_saas_test"
# 归一 scheme（app.database._normalize_dsn 同款）：asyncpg 不认 +asyncpg 后缀，
# 测试夹具要直接用 env 建管理连接，必须在源头归一
os.environ["DATABASE_URL"] = os.environ["DATABASE_URL"].replace(
    "postgresql+asyncpg://", "postgresql://", 1
).rsplit("/", 1)[0] + "/" + TEST_DB

import asyncpg  # noqa: E402
import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

# ---------- 测试库生命周期（session 级，同步壳包 asyncio.run） ----------


def _admin_dsn() -> str:
    """管理连接：与主库同 host/port/user，连到 postgres 系统库。"""
    return os.environ["DATABASE_URL"].rsplit("/", 1)[0] + "/postgres"


def _run_migrations(dsn: str) -> None:
    """按序执行 migrations/*.sql（与 scripts/migrate.py 同一顺序语义）。

    测试库每次会话全新重建，无需登记表防重——直接全量执行。
    """
    import app.config  # noqa: F401  # 此刻 DATABASE_URL 已指向测试库

    async def run():
        conn = await asyncpg.connect(dsn=dsn)
        try:
            for f in sorted((ROOT / "migrations").glob("*.sql")):
                await conn.execute(f.read_text(encoding="utf-8"))
        finally:
            await conn.close()

    asyncio.run(run())


@pytest.fixture(scope="session", autouse=True)
def test_database():
    dsn = os.environ["DATABASE_URL"]
    # 引擎工作目录与主服务隔离：本地锚文件（config_storage_anchor.json）绑定
    # 数据库 identity——共用目录会因"测试库是空容器 + 锚属于主库"拒绝启动
    engine_wd = ROOT / "data" / "rag_storage_test"
    import shutil

    shutil.rmtree(engine_wd, ignore_errors=True)

    async def recreate():
        conn = await asyncpg.connect(dsn=_admin_dsn())
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}"')
            await conn.execute(f'CREATE DATABASE "{TEST_DB}"')
        finally:
            await conn.close()

    async def drop():
        conn = await asyncpg.connect(dsn=_admin_dsn())
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}"')
        finally:
            await conn.close()

    asyncio.run(recreate())
    _run_migrations(dsn)
    yield
    asyncio.run(drop())


# ---------- 应用夹具（session 级事件循环，见 pytest.ini） ----------


@pytest_asyncio.fixture(scope="session")
async def app_runtime():
    """手动执行 lifespan 的启动段/关闭段（ASGITransport 不触发 lifespan）。

    与 main.py lifespan 完全同款：init_pool → 构建 registry → start_reaper
    → start_session_manager（Stage 4：mount 不跑子 app lifespan，夹具同款显式拉起）；
    teardown 严格逆序：淘汰任务 → session manager → close_all（实例）→ close_pool。
    """
    from app.database import close_pool, init_pool
    from app.llm_client import unified_embedding, unified_llm
    from app.main import app
    from app.mcp_server import attach_registry, start_session_manager, stop_session_manager
    from app.rag_registry import RagRegistry

    pool = await init_pool()
    registry = RagRegistry(
        unified_llm, unified_embedding, working_dir=ROOT / "data" / "rag_storage_test"
    )
    registry.start_reaper()
    app.state.registry = registry
    attach_registry(registry)  # MCP 工具层桥接（与 main.py lifespan 同款）
    await start_session_manager()
    try:
        yield app, pool
    finally:
        await registry.stop_reaper()
        await stop_session_manager()
        await registry.close_all()
        await close_pool()


@pytest_asyncio.fixture
async def client(app_runtime):
    """直接驱动 app 的 HTTP 客户端（registry/pool 由 app_runtime 管理）。"""
    app, _pool = app_runtime
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


# MVP4 起注册必须邮箱验证码：测试桩固定验证码 + 静默发信，集成测试不真发信。
# 验证码走哈希比对，固定值不影响断言；真实发信链路走 Stage 4 人工 QQ 邮箱走查。
TEST_CODE = "042117"


async def request_email_code(client: httpx.AsyncClient, email: str) -> None:
    """注册前先走真实发码接口（验证码值由 _stub_email_code 固定）。"""
    r = await client.post("/auth/email/code", json={"email": email})
    assert r.status_code == 200, r.text


@pytest.fixture(autouse=True)
def _stub_email_code(monkeypatch):
    from app import email_sender
    from app.services import email_code_service

    monkeypatch.setattr(email_code_service, "generate_code", lambda: TEST_CODE)
    monkeypatch.setattr(
        email_sender, "send_email", lambda to, subject, body: None
    )
    # IP 限频一并旁路：全部测试共用 testclient 一个 IP，真实限频窗口会跨测试
    # 互相消耗额度；限频本身的行为由 test_email_register.py 专用用例恢复真实现验证
    async def _noop_ip_limit(pool, client_ip):
        return None

    monkeypatch.setattr(email_code_service, "_enforce_ip_limit", _noop_ip_limit)


@pytest_asyncio.fixture
async def owner(client, app_runtime):
    """注册一个用户（owner 角色），返回令牌、headers 与库内真实 id。

    id 从库直查而非响应体：测试要断言的是库内事实，不是响应的转述。
    """
    _app, pool = app_runtime
    username = f"u_{uuid.uuid4().hex[:10]}"
    email = f"{username}@example.org"
    await request_email_code(client, email)
    r = await client.post(
        "/auth/register",
        json={"email": email, "code": TEST_CODE, "username": username, "password": "passw0rd123"},
    )
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    row = await pool.fetchrow('SELECT id AS user_id, tenant_id FROM "user" WHERE email=$1', email)
    return {
        "username": username,
        "email": email,
        "token": token,
        "headers": {"Authorization": f"Bearer {token}"},
        "user_id": str(row["user_id"]),
        "tenant_id": str(row["tenant_id"]),
    }


# ---------- 测试数据工具 ----------


def make_pdf(text: str) -> bytes:
    """手写最小合法 PDF（单页 Helvetica；pypdf 只读不写，中文需 CJK 字体
    无法手写——所以 PDF 用英文内容，中文走 .txt，见 integration/test_flow.py）。"""
    content = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1,
        xref,
    )
    return bytes(out)
