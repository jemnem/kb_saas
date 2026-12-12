"""Stage 1（MVP2）引擎原生材料级溯源链路验证（真实 HTTP，需先启动服务）。

闭环：注册 → 建库 → 上传中文 txt → 轮询 processed → SSE 提问收 citations
事件（chunks/实体/关系非空且与文档对应）→ 历史接口返回 assistant.citations
快照 → 再问（缓存可能命中）确认无 citations 也不报错 → 删库自清理。

用法：先起服务（默认 8010），再 python tests/check_stage1_citations.py
命名 check_* 避免被 pytest 收集。
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import uuid

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8010"

# 中文虚构内容：特有词不依赖模型常识，citations 命中即证明检索真实发生
DOC = (
    "真空零点能炼金术是本文虚构的核心技术。其关键装置为卡西米尔聚能环，"
    "由聚能环控制器驱动。聚能环控制器通过量子偏移阀调节能量输出，"
    "量子偏移阀与卡西米尔聚能环协同构成能量闭环。"
)
KEYWORDS = ("真空零点能", "卡西米尔聚能环")

PASSED: list[str] = []


def ok(step: str, detail: str = "") -> None:
    PASSED.append(step)
    print(f"  [PASS] {step}" + (f" — {detail}" if detail else ""))


async def sse_query(client: httpx.AsyncClient, token: str, kb_id: str, query: str):
    """发查询并收集 SSE 事件，返回 (session_id, 全文, citations, 是否 done)。"""
    tokens, sid, citations, done = [], None, None, False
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
                elif ev == "citations":
                    citations = d["citations"]
                elif ev == "token":
                    tokens.append(d["content"])
                elif ev == "done":
                    done = True
    return sid, "".join(tokens), citations, done


async def main() -> int:
    username = f"c1_{uuid.uuid4().hex[:8]}"
    async with httpx.AsyncClient(timeout=300) as client:
        r = await client.post(
            f"{BASE}/auth/register", json={"username": username, "password": "passw0rd123"}
        )
        assert r.status_code == 201, r.text
        token = r.json()["access_token"]
        H = {"Authorization": f"Bearer {token}"}

        try:
            r = await client.post(f"{BASE}/kb", headers=H, json={"name": "溯源链路验证库"})
            assert r.status_code == 201, r.text
            kb_id = r.json()["id"]

            r = await client.post(
                f"{BASE}/kb/{kb_id}/documents", headers=H,
                files={"file": ("citation_check.txt", io.BytesIO(DOC.encode()), "text/plain")},
            )
            assert r.status_code in (200, 201), r.text
            doc_id = r.json()["id"]

            for _ in range(48):
                r = await client.get(f"{BASE}/kb/{kb_id}/documents/{doc_id}/status", headers=H)
                st = r.json()["status"]
                if st in ("processed", "failed"):
                    break
                await asyncio.sleep(5)
            assert st == "processed", f"文档状态 {st}"
            ok("上传并处理完成", doc_id[:16])

            # 1. 首问：citations 事件必须出现且材料非空
            sid, answer, citations, done = await sse_query(client, token, kb_id, "卡西米尔聚能环是什么？")
            assert done, "流未正常结束"
            assert citations is not None, "未收到 citations 事件（或为 null）"
            assert citations["chunks"], "citations.chunks 为空"
            assert any(KEYWORDS[1] in c["snippet"] or KEYWORDS[0] in c["snippet"] for c in citations["chunks"]), \
                f"chunk 片段未命中文档特有词: {citations['chunks'][:1]}"
            assert citations["entities"] or citations["relationships"], "实体与关系均为空"
            ok("citations 事件材料级溯源", f"chunks={len(citations['chunks'])} "
               f"entities={len(citations['entities'])} relations={len(citations['relationships'])}")

            # 2. 落库快照：历史接口 assistant 消息带 citations
            r = await client.get(f"{BASE}/kb/{kb_id}/sessions/{sid}/messages", headers=H)
            assert r.status_code == 200, r.text
            msgs = r.json()
            asst = [m for m in msgs if m["role"] == "assistant"]
            assert asst and asst[-1]["citations"], "assistant 消息未落 citations 快照"
            assert asst[-1]["citations"]["chunks"], "快照 chunks 为空"
            ok("citations 快照落库并可回放", f"{len(msgs)} 条消息")

            # 3. 再问（回答可能缓存命中）：流完整、无 citations 也不报错
            _, answer2, cit2, done2 = await sse_query(client, token, kb_id, "卡西米尔聚能环是什么？")
            assert done2, "第二次流未正常结束"
            ok("缓存命中路径正常", f"citations={'有' if cit2 else 'null'} chars={len(answer2)}")

        finally:
            r = await client.delete(f"{BASE}/kb/{kb_id}", headers=H)
            print(f"  [CLEANUP] 删除知识库 → {r.status_code}")

    print(f"\n溯源链路验证全部通过（{len(PASSED)} 步）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
