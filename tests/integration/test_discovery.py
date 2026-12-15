"""MVP6 Stage 1 静态发现层集成测试（stage-1 测试计划 6 条全覆盖）。

ASGI 客户端直打 app，不依赖真实引擎/数据库（discovery 路由与 catch-all
均不触库）。prod 形态用 dataclasses.replace 生成 prod settings（冻结
dataclass 不能直接 setattr）+ tmp dist 目录，monkeypatch 测完自动还原。
"""

from __future__ import annotations

import dataclasses
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import pytest

import app.main as main_module
from app.config import settings

NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


@pytest.fixture
def prod_app(tmp_path: Path, monkeypatch):
    """prod 模式 app：tmp dist 写最小 index.html（含 noscript）+ assets/ 目录。"""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        "<html><body><noscript>知库 kb-saas 无 JS 保底说明</noscript></body></html>",
        encoding="utf-8",
    )
    monkeypatch.setattr(main_module, "settings", dataclasses.replace(settings, app_env="prod"))
    monkeypatch.setattr(main_module, "_PROD_DIST", dist)
    return main_module.create_app()


@pytest.fixture
async def prod_client(prod_app):
    transport = httpx.ASGITransport(app=prod_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


# ---------- 1. /llms.txt ----------


async def test_llms_txt(client: httpx.AsyncClient):
    r = await client.get("/llms.txt")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/plain")
    for section in ("# 知库 kb-saas", "## 产品定位", "## 核心端点", "## 鉴权方式", "## When to use"):
        assert section in r.text, f"llms.txt 缺章节: {section}"


# ---------- 2. /robots.txt ----------


async def test_robots_txt(client: httpx.AsyncClient):
    r = await client.get("/robots.txt")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/plain")
    for ua in ("OAI-SearchBot", "Claude-SearchBot", "ClaudeBot", "PerplexityBot", "GPTBot"):
        assert f"User-agent: {ua}" in r.text, f"robots.txt 缺 UA 段: {ua}"
    assert "User-agent: *" in r.text
    assert "Disallow: /kb" in r.text


# ---------- 3. /sitemap.xml ----------


async def test_sitemap_xml(client: httpx.AsyncClient):
    r = await client.get("/sitemap.xml")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/xml")
    root = ET.fromstring(r.text)  # 可解析性本身就是验收项
    assert root.tag == f"{NS}urlset"
    locs = [e.text or "" for e in root.iter(f"{NS}loc")]
    assert locs, "urlset 为空"
    for loc in locs:
        assert loc.startswith(settings.site_public_url), f"非绝对 URL: {loc}"
    assert f"{settings.site_public_url}/" in locs
    assert f"{settings.site_public_url}/login" in locs


# ---------- 4. 未知路径 = 统一 JSON 404（dev 直打 app，无 HTML 假 200） ----------


async def test_unknown_path_404_json(client: httpx.AsyncClient):
    r = await client.get("/foo-bar")
    assert r.status_code == 404
    assert "text/html" not in r.headers["content-type"]
    assert "<html" not in r.text
    body = r.json()
    assert body["code"] == "NOT_FOUND"
    assert body["message"]
    assert body["requestId"]


# ---------- 5. prod 形态：前端路由回 index.html，未知路径 404 ----------


async def test_prod_spa_fallback(prod_client: httpx.AsyncClient):
    for path in ("/", "/kb/abc"):
        r = await prod_client.get(path)
        assert r.status_code == 200, f"{path} 预期 index.html，实际 {r.status_code}"
        assert "text/html" in r.headers["content-type"]
        assert "<noscript>" in r.text

    r = await prod_client.get("/foo-bar")
    assert r.status_code == 404
    assert "<html" not in r.text
    assert r.json()["code"] == "NOT_FOUND"


# ---------- 6. /docs 存在性：prod/dev 都是 200（D9） ----------


async def test_docs_available_in_both_envs(client: httpx.AsyncClient, prod_client: httpx.AsyncClient):
    r = await client.get("/docs")
    assert r.status_code == 200, r.text
    r = await prod_client.get("/docs")
    assert r.status_code == 200, r.text
    r = await client.get("/openapi.json")
    assert r.status_code == 200
