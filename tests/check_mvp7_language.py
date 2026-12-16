"""MVP7 中文抽取 smoke（真实 HTTP + 真实 LLM，需先启动 dev 服务）。

闭环：注册 → 建 zh KB → 上传中文文档 → 轮询到 processed → 图谱总览断言
实体名/关系关键词为中文 → 删库自清理。

用法：python tests/check_mvp7_language.py [base_url]（默认 http://localhost:8000）
命名 check_* 避免被 pytest 收集。跑一次花一次 LLM 抽取费用，勿高频执行。
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import uuid
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"

# 实体密集的短中文文档：公司/人物/产品/机构/时间，抽取后实体应为中文
DOC_MD = """# 星尘科技简介

星尘科技是一家总部位于杭州的人工智能公司，由李明于2021年创立。

星尘科技的核心产品是「知源」知识库引擎。知源采用向量检索与图谱推理相结合的混合架构，
主要面向企业知识管理场景。

2023年，星尘科技与西湖大学达成合作，共同建设认知计算实验室。实验室由首席科学家王芳
负责，她此前在西湖大学担任教授。

2024年，知源2.0发布，新增多租户权限体系，由技术负责人陈磊主导设计。
"""

PASSED: list[str] = []


def ok(step: str, detail: str = "") -> None:
    PASSED.append(step)
    print(f"  [PASS] {step}" + (f" — {detail}" if detail else ""))


def cjk_ratio(s: str) -> float:
    """CJK 字符占比（按非空白字符数归一）。"""
    s2 = re.sub(r"\s", "", s)
    if not s2:
        return 0.0
    cjk = sum(1 for c in s2 if "\u4e00" <= c <= "\u9fff")
    return cjk / len(s2)


async def _fetch_code_from_server() -> str:
    """从主库 debug 列回读验证码明文（dev 专用，同 check_stage5_e2e）。"""
    import asyncpg
    from dotenv import load_dotenv

    root = Path(__file__).resolve().parent.parent
    load_dotenv(root / ".env")
    dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn=dsn)
    try:
        return await conn.fetchval(
            "SELECT debug_plaintext FROM email_verification "
            "WHERE debug_plaintext IS NOT NULL ORDER BY created_at DESC LIMIT 1"
        )
    finally:
        await conn.close()


async def main() -> int:
    username = f"m7_{uuid.uuid4().hex[:8]}"
    email = f"{username}@example.org"
    kb_id = ""
    async with httpx.AsyncClient(timeout=300) as client:
        # 1. 注册
        r = await client.post(f"{BASE}/auth/email/code", json={"email": email})
        assert r.status_code == 200, r.text
        code = await _fetch_code_from_server()
        r = await client.post(
            f"{BASE}/auth/register",
            json={"email": email, "code": code, "username": username, "password": "passw0rd123"},
        )
        assert r.status_code == 201, r.text
        H = {"Authorization": f"Bearer {r.json()['access_token']}"}
        ok("注册并获取令牌")

        try:
            # 2. 建 zh KB（D1：language 必填）
            r = await client.post(f"{BASE}/kb", headers=H, json={"name": "MVP7 中文语言库", "language": "zh"})
            assert r.status_code == 201, r.text
            assert r.json()["language"] == "zh"
            kb_id = r.json()["id"]
            ok("创建 zh KB 并回显 language", kb_id[:8])

            # 3. 上传中文文档
            r = await client.post(
                f"{BASE}/kb/{kb_id}/documents", headers=H,
                files={"file": ("xingchen_intro.txt", DOC_MD.encode("utf-8"), "text/plain")},
            )
            assert r.status_code in (200, 201), r.text
            doc_id = r.json()["id"]
            ok("上传中文文档", doc_id[:12])

            # 4. 轮询到 processed（最多 4 分钟，真实 LLM 抽取）
            st = ""
            for _ in range(48):
                r = await client.get(f"{BASE}/kb/{kb_id}/documents/{doc_id}/status", headers=H)
                st = r.json()["status"]
                if st in ("processed", "failed"):
                    break
                await asyncio.sleep(5)
            assert st == "processed", f"文档状态 {st}"
            ok("抽取完成（processed）")

            # 5. 图谱总览断言：实体名与关系关键词为中文（验收标准 #2）
            r = await client.get(f"{BASE}/kb/{kb_id}/graph/overview?limit=20", headers=H)
            assert r.status_code == 200, r.text
            nodes = r.json()["nodes"]
            edges = r.json()["edges"]
            print(f"    抽取结果：{len(nodes)} 实体 / {len(edges)} 关系")
            print("    实体样例：", "、".join(n["id"] for n in nodes[:8]))
            zh_entities = [n["id"] for n in nodes if cjk_ratio(n["id"]) >= 0.3]
            assert len(nodes) >= 5, f"实体过少: {len(nodes)}"
            assert len(zh_entities) >= 3, f"中文实体不足 3 个: {nodes}"
            ok(f"实体名为中文（{len(zh_entities)}/{len(nodes)}）")
            zh_edges = [e for e in edges if cjk_ratio(e.get("keywords") or "") >= 0.3]
            assert edges, "无关系边"
            assert len(zh_edges) >= 1, f"无中文关键词边: {[e['keywords'] for e in edges[:5]]}"
            ok(f"关系关键词为中文（{len(zh_edges)}/{len(edges)}）")

        finally:
            # 6. 删库自清理（无论成败）
            if kb_id:
                r = await client.delete(f"{BASE}/kb/{kb_id}", headers=H)
                print(f"  [CLEANUP] 删除知识库 → {r.status_code}")

    print(f"\nMVP7 中文抽取 smoke 全部通过（{len(PASSED)} 步）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
