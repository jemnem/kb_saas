"""Stage 5 端到端闭环验证（真实 HTTP，需先启动服务）。

闭环：注册 → 建库 → 上传 PDF → 轮询到 processed → SSE 流式提问
→ 删除文档 → 再问确认答不出来 → 删除知识库。

用法：先起服务（默认 8010），再 python tests/check_stage5_e2e.py [base_url]
命名 check_* 避免被 pytest 收集。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sys
import uuid

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8010"


def _fetch_code_from_server() -> str:
    """从主库 debug 列回读验证码明文（dev 专用）。

    前提：服务端 APP_ENV=dev 且 EMAIL_CODE_DEBUG_PLAINTEXT=1——验证码
    落 email_verification.debug_plaintext。取最新一行的非空明文。
    """
    from pathlib import Path

    import asyncpg
    from dotenv import load_dotenv

    root = Path(__file__).resolve().parent.parent
    load_dotenv(root / ".env")
    dsn = __import__("os").environ["DATABASE_URL"].replace(
        "postgresql+asyncpg://", "postgresql://", 1
    )

    async def read():
        conn = await asyncpg.connect(dsn=dsn)
        try:
            return await conn.fetchval(
                "SELECT debug_plaintext FROM email_verification "
                "WHERE debug_plaintext IS NOT NULL ORDER BY created_at DESC LIMIT 1"
            )
        finally:
            await conn.close()

    code = asyncio.run(read())
    assert code, "取码失败：确认服务端已设 EMAIL_CODE_DEBUG_PLAINTEXT=1 且 APP_ENV=dev"
    return code

# 手写最小 PDF（pypdf 无创建文本页能力，手工构造一行文本的内容流）
PDF_TEXT = "kb-saas e2e document about graph retrieval"
content = b"BT /F1 18 Tf 72 720 Td (kb-saas e2e document about graph retrieval) Tj ET"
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
PDF_BYTES = bytes(out)

PASSED: list[str] = []


def ok(step: str, detail: str = "") -> None:
    PASSED.append(step)
    print(f"  [PASS] {step}" + (f" — {detail}" if detail else ""))


async def sse_query(client: httpx.AsyncClient, token: str, kb_id: str, query: str):
    """发查询并收集 SSE 事件，返回 (session_id, 全文, 是否 done)。"""
    tokens, sid, done = [], None, False
    async with client.stream(
        "POST", f"{BASE}/kb/{kb_id}/query",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": query},
    ) as resp:
        ev = None
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                d = json.loads(line[6:])
                if ev == "meta":
                    sid = d["session_id"]
                elif ev == "token":
                    tokens.append(d["content"])
                elif ev == "done":
                    done = True
    return sid, "".join(tokens), done


async def main() -> int:
    username = f"e2e_{uuid.uuid4().hex[:8]}"
    email = f"{username}@example.org"
    async with httpx.AsyncClient(timeout=300) as client:
        # 1. 注册（隐式租户）。验证码：服务端 APP_ENV=dev 且设置
        #    EMAIL_CODE_DEBUG_PLAINTEXT 时落 debug 列，脚本回读取码
        r = await client.post(f"{BASE}/auth/email/code", json={"email": email})
        assert r.status_code == 200, r.text
        code = _fetch_code_from_server()
        r = await client.post(
            f"{BASE}/auth/register",
            json={"email": email, "code": code, "username": username, "password": "passw0rd123"},
        )
        assert r.status_code == 201, r.text
        token = r.json()["access_token"]
        H = {"Authorization": f"Bearer {token}"}
        ok("注册并获取令牌")

        try:
            # 2. 建库
            r = await client.post(f"{BASE}/kb", headers=H, json={"name": "E2E 闭环库"})
            assert r.status_code == 201, r.text
            kb_id = r.json()["id"]
            ok("创建知识库", kb_id[:8])

            # 3. 上传 PDF
            r = await client.post(
                f"{BASE}/kb/{kb_id}/documents", headers=H,
                files={"file": ("e2e.pdf", io.BytesIO(PDF_BYTES), "application/pdf")},
            )
            assert r.status_code in (200, 201), r.text
            assert r.json()["duplicate"] is False
            doc_id = r.json()["id"]
            expect_id = "doc-" + hashlib.md5(b"e2e.pdf").hexdigest()
            assert doc_id == expect_id, f"doc_id 与文件名哈希不符: {doc_id}"
            ok("上传 PDF（doc_id = mdhash(文件名)）")

            # 4. 轮询到 processed（最多 4 分钟）
            for _ in range(48):
                r = await client.get(f"{BASE}/kb/{kb_id}/documents/{doc_id}/status", headers=H)
                st = r.json()["status"]
                if st in ("processed", "failed"):
                    break
                await asyncio.sleep(5)
            assert st == "processed", f"文档状态 {st}"
            ok("轮询处理状态到 processed")

            # 5. SSE 流式提问
            sid, answer, done = await sse_query(client, token, kb_id, "这份文档讲了什么内容？")
            assert sid and done and len(answer) > 20, f"流不完整: sid={sid} done={done}"
            assert PDF_TEXT.split()[0] in answer or "graph" in answer.lower() or "检索" in answer, \
                f"回答未命中文档内容: {answer[:120]}"
            ok("SSE 流式提问命中文档内容", f"{len(answer)} 字符, session {sid[:8]}")

            # 6. 删除文档
            r = await client.delete(f"{BASE}/kb/{kb_id}/documents/{doc_id}", headers=H)
            assert r.status_code == 204, r.text
            r = await client.get(f"{BASE}/kb/{kb_id}/documents", headers=H)
            assert r.json() == [], "删除后列表非空"
            ok("删除文档并确认列表为空")

            # 7. 再问确认答不出来（空库走 fallback，不含文档原词）
            _, answer2, done2 = await sse_query(client, token, kb_id, "这份文档讲了什么内容？")
            assert done2, "删除后流未正常结束"
            assert "graph retrieval" not in answer2.lower(), "删除后仍答出文档内容！"
            ok("删除后再问确认答不出来", f"fallback {len(answer2)} 字符")

        finally:
            # 8. 删库自清理（无论成败）
            r = await client.delete(f"{BASE}/kb/{kb_id}", headers=H)
            print(f"  [CLEANUP] 删除知识库 → {r.status_code}")

    print(f"\n端到端闭环全部通过（{len(PASSED)} 步）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
