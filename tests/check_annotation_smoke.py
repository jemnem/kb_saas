"""Stage 1（D0）溯源标注冒烟：实测自定义 system_prompt 下 [cN]/[eN]/[rN] 标注可行性。

验证三件事（结论决定 Stage 3 主/兜底权重）：
1. 标注遵循率——模型是否在每个结论句末尾挂标注（目标 ≥90%）；
2. 序号对齐——[cN] 是否落在 aquery_data 返回数组的有效下标内（越界 = 瞎编）；
   另做结构性对齐校验：only_need_prompt 渲染出的最终 context 行序
   与 aquery_data 数组逐位一致（两边共享同一份最终 context 的前提）；
3. 标记变体——模型实际输出的标注格式（解析器按实测格式写）。

用法：python tests/check_annotation_smoke.py
前置：.env 可用（LLM/Embedding key、DATABASE_URL 指向 5433 的 kb_saas）。
命名 check_* 避免被 pytest 收集；独立 workspace + 结束直清，零残留。
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from lightrag.base import QueryParam  # noqa: E402
from lightrag.prompt import PROMPTS  # noqa: E402

from app.config import settings  # noqa: E402
from app.llm_client import unified_embedding, unified_llm  # noqa: E402
from app.rag_registry import RagRegistry  # noqa: E402

# ---------- 标注版 system_prompt 模板 ----------
# 引擎把该模板当模板用（.format 填 {context_data}/{response_type}/{user_prompt}），
# 保留 rag_response 原有槽位与结构，仅追加标注规范。
ANNOTATION_RULES = """

---Citation Annotation Rules (experiment)---

The Context contains three JSON blocks. Number the JSON lines inside each block
by their 1-based line position *within that block* (not the reference_id field):
- "Document Chunks" block: 1st JSON line = [c1], 2nd = [c2], ...
- "Knowledge Graph Data (Entity)" block: 1st JSON line = [e1], 2nd = [e2], ...
- "Knowledge Graph Data (Relationship)" block: 1st JSON line = [r1], 2nd = [r2], ...

When writing the answer, append the marker(s) at the END of each conclusion
sentence, immediately BEFORE the closing punctuation, to indicate which lines
directly support that sentence. Multiple markers may be chained: [c2][e3] or
[c1,c4]. Rules:
1. Every factual/conclusion sentence MUST carry at least one marker.
2. NEVER invent line numbers; only cite lines that exist in the Context.
3. Do NOT use the [n] document-level citation format; use [cN]/[eN]/[rN] only.
4. Keep the rest of the answer clean: no markers in headings or list titles.
"""

ANNOTATION_TEMPLATE = PROMPTS["rag_response"].replace(
    "6. Additional Instructions: {user_prompt}",
    "6. Additional Instructions: {user_prompt}\n" + ANNOTATION_RULES,
)

# ---------- 冒烟语料：虚构内容（不依赖模型常识），信息密集、实体/关系清晰 ----------
DOC = """# 流明引擎架构说明

## 限流子系统
流明引擎的限流由 RateLimiter 模块负责，基于 PG 窗口表实现固定分钟窗口计数。
每个请求开始时对计数行执行 UPSERT 自增，被拒绝的请求随事务回滚撤销计数，
因此不存在超卖。限流键为租户 ID，跨实例共享同一张账本表，云上自动扩容安全。
窗口翻转时顺带清理过期行，无需定时任务。

## 配额子系统
QuotaService 负责日配额判定，采用单事务 UPSERT 自增加租户 SUM 判定的两层防线。
计数行带用户 ID 留审计线索，判定按租户维度求和。当租户当日用量超过
DailyQuota 上限时，QuotaService 抛出 429 错误且本次自增随事务回滚。
RateLimiter 与 QuotaService 协作构成请求准入的两道闸门：限流挡突发流量，
配额控全天预算，两者顺序为先限流后配额。

## 流式问答
流式问答通过 SSE 事件流实现，包含 meta、token、done、error 四种事件。
meta 事件下发会话标识，token 事件逐片输出回答内容，done 事件标志流结束，
error 事件在生成失败时告知客户端。SSE 网关由 StreamGateway 模块实现，
它在 HTTP 头发出后只能用事件传递错误。用户消息在开流前落库，
助手回复在流结束后落库，客户端断开时保存已产出的部分。

## 图谱索引
GraphIndexer 模块负责知识图谱构建，从文档中抽取实体与关系。
实体进入实体向量库，关系进入关系向量库，均与文本块向量库并列检索。
混合检索模式会同时召回三类向量并融合排序。
"""

QUESTIONS = [
    ("限流是怎么实现的？", ["RateLimiter", "PG 窗口表"]),
    ("限流与配额两个子系统是怎么协作的？", ["两道闸门", "先限流后配额"]),
    ("SSE 流式问答包含哪些事件？", ["meta", "token", "done", "error"]),
    ("超过日配额后系统会发生什么？", ["429", "回滚"]),
]


def read_status(obj: dict | object) -> str:
    """引擎返回形态不稳定：dict 或对象都可能是 status 载体（1.5.8 实测）。"""
    if isinstance(obj, dict):
        return str(obj.get("status", ""))
    return str(getattr(obj, "status", ""))


async def wait_processed(rag, track_id: str, timeout_s: int = 180) -> str:
    """轮询到 processed，返回真实 doc_id（ainsert 返回值是 track_id）。"""
    deadline = time.monotonic() + timeout_s
    doc_id = None
    while time.monotonic() < deadline:
        docs = await rag.aget_docs_by_track_id(track_id)
        # 返回形态实测：{doc_id: DocProcessingStatus(status 为 str)}
        if isinstance(docs, dict):
            items, doc_id = list(docs.values()), next(iter(docs), None)
        else:
            items = docs if isinstance(docs, list) else [docs]
            first = items[0] if items else None
            doc_id = first.get("id") if isinstance(first, dict) else getattr(first, "id", None)
        if items:
            st = read_status(items[0])
            if st == "processed":
                return doc_id or ""
            if st == "failed":
                raise RuntimeError("文档入库失败")
        await asyncio.sleep(3)
    raise TimeoutError("入库超时")


# ---------- 标注解析 ----------
MARKER_RE = re.compile(r"\[(c|e|r)\s*(\d+(?:\s*[,，、]\s*\d+)*)\]")


def split_sentences(body: str) -> list[str]:
    parts = re.split(r"(?:[。！？；]|\n)+", body)
    return [p.strip() for p in parts if len(p.strip()) >= 15]


def parse_answer(text: str, counts: dict[str, int]) -> dict:
    """剥离标记并统计遵循率/越界/变体。"""
    body = text.split("### References")[0]
    variants: dict[str, int] = {}
    hits: list[dict] = []
    stripped = MARKER_RE.sub("", body)
    for m in MARKER_RE.finditer(body):
        kind, nums_raw = m.group(1), m.group(2)
        nums = [int(n) for n in re.split(r"[,，、]", nums_raw)]
        variants[f"[{kind}]"] = variants.get(f"[{kind}]", 0) + 1
        for n in nums:
            hits.append({"kind": kind, "n": n, "in_range": 1 <= n <= counts.get(kind, 0)})
    residue = len(re.findall(r"\[(?:c|e|r)[^0-9\]]", stripped)) + stripped.count("[c]") \
        + stripped.count("[e]") + stripped.count("[r]")
    sents = split_sentences(body)
    annotated = [s for s in sents if MARKER_RE.search(s)]
    return {
        "sentences": len(sents),
        "annotated_sentences": len(annotated),
        "markers": len(hits),
        "in_range": sum(1 for h in hits if h["in_range"]),
        "out_of_range": [h for h in hits if not h["in_range"]],
        "variants": variants,
        "residue": residue,
        "clean_text": stripped,
        "sample_unannotated": [s[:40] for s in sents if not MARKER_RE.search(s)][:3],
    }


async def verify_render_alignment(rag, query: str, hl: list, ll: list, data: dict) -> str:
    """结构性对齐校验：same keywords 下引擎最终渲染行序 == aquery_data 数组顺序。

    只比对"块内行数 + 首实体名/首块 id"，等价于验证两边拿到同一份最终 context。
    """
    param = QueryParam(mode="mix", hl_keywords=list(hl), ll_keywords=list(ll),
                       only_need_prompt=True, enable_rerank=False)
    prompt = await rag.aquery(query, param=param)
    if not isinstance(prompt, str):
        return "SKIP: only_need_prompt 未返回字符串"
    import itertools

    def block_lines(text: str, header: str) -> list[str]:
        seg = text.split(header, 1)
        if len(seg) < 2:
            return []
        # 取开栏与闭栏之间的内容（split 全量切分后取第 2 段）
        parts = seg[1].split("```")
        raw = parts[1] if len(parts) > 1 else ""
        return [ln for ln in raw.splitlines() if ln.strip().startswith("{")]

    d = data["data"]
    results = {}
    # 锚点用模板原始块头（带冒号/括号），避免匹配到标注规范文字本身
    for key, header, first_key in [
        ("c", "Document Chunks (Each entry", "reference_id"),
        ("e", "Knowledge Graph Data (Entity):", "entity_name"),
        ("r", "Knowledge Graph Data (Relationship):", None),
    ]:
        lines = block_lines(prompt, header)
        arr = d.get("chunks" if key == "c" else ("entities" if key == "e" else "relationships")) or []
        if not lines and not arr:
            results[key] = "both-empty"
            continue
        n_match = len(lines) == len(arr)
        first_match = True
        if lines and arr:
            try:
                first_line = json.loads(lines[0])
                first_arr = arr[0]
                if first_key and first_key in first_line and isinstance(first_arr, dict):
                    first_match = first_line[first_key] == first_arr.get(first_key)
                elif not first_key:
                    first_match = (set(first_line) & set(first_arr if isinstance(first_arr, dict) else {})) != set()
            except Exception:
                first_match = False
        results[key] = "OK" if (n_match and first_match) else f"MISMATCH(lines={len(lines)}, arr={len(arr)})"
    return "; ".join(f"{k}:{v}" for k, v in results.items())


async def cleanup_workspace(pool_dsn: str, workspace: str) -> int:
    """SQL 直清该 workspace 的引擎残留（表名小写，information_schema 匹配）。"""
    import asyncpg
    dsn = pool_dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_name ILIKE 'lightrag%'"
        )
        total = 0
        for r in rows:
            tbl = r["table_name"]
            cols = await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name=$1", tbl,
            )
            if any(c["column_name"] == "workspace" for c in cols):
                res = await conn.execute(f"DELETE FROM {tbl} WHERE workspace=$1", workspace)
                if res != "DELETE 0":
                    total += 1
        return total
    finally:
        await conn.close()


async def main() -> int:
    workspace = "anno_smoke_" + uuid.uuid4().hex[:12]
    registry = RagRegistry(llm_func=unified_llm, embedding_func=unified_embedding)
    track_id = "smoke-" + uuid.uuid4().hex[:8]
    report: list[dict] = []
    rag = None
    try:
        rag = await registry.get(workspace)
        async with registry.busy(workspace):
            doc_id = await rag.ainsert(DOC, file_paths=["annotation-smoke.md"], track_id=track_id)
            doc_id = await wait_processed(rag, track_id) or doc_id
        print(f"[SETUP] workspace={workspace} doc_id={doc_id} 入库完成\n")

        for q, expect_kw in QUESTIONS:
            t0 = time.monotonic()
            param = QueryParam(mode="mix")
            data = await rag.aquery_data(q, param=param)
            kws = (data.get("metadata") or {}).get("keywords") or {}
            hl, ll = kws.get("high_level") or [], kws.get("low_level") or []
            counts = {
                "c": len(data["data"].get("chunks") or []),
                "e": len(data["data"].get("entities") or []),
                "r": len(data["data"].get("relationships") or []),
            }
            align = await verify_render_alignment(rag, q, hl, ll, data)

            param2 = QueryParam(mode="mix", hl_keywords=list(hl), ll_keywords=list(ll), stream=True)
            async with registry.busy(workspace):
                result = await rag.aquery(q, param=param2, system_prompt=ANNOTATION_TEMPLATE)
            if isinstance(result, str):
                answer = result
            else:
                answer = "".join([tok async for tok in result])

            parsed = parse_answer(answer, counts)
            elapsed = time.monotonic() - t0
            report.append({
                "q": q, "counts": counts, "hl": hl, "ll": ll, "align": align,
                "elapsed": round(elapsed, 1), **parsed,
            })
            print(f"Q: {q}")
            print(f"  context: chunks={counts['c']} entities={counts['e']} relations={counts['r']} "
                  f"| keywords hl={hl} ll={ll}")
            print(f"  对齐校验: {align} | 耗时 {elapsed:.1f}s")
            print(f"  句子 {parsed['sentences']} / 已标注 {parsed['annotated_sentences']} "
                  f"| 标记 {parsed['markers']}（越界 {len(parsed['out_of_range'])}）"
                  f"| 变体 {parsed['variants']} | 残留 {parsed['residue']}")
            if parsed["out_of_range"]:
                print(f"  !! 越界标记: {parsed['out_of_range']}")
            if parsed["sample_unannotated"]:
                print(f"  未标注句样例: {parsed['sample_unannotated']}")
            print(f"  回答摘录: {parsed['clean_text'][:150]}...\n")

        # ---------- 汇总 ----------
        total_sents = sum(r["sentences"] for r in report)
        total_annot = sum(r["annotated_sentences"] for r in report)
        total_marks = sum(r["markers"] for r in report)
        total_in = sum(r["in_range"] for r in report)
        residue = sum(r["residue"] for r in report)
        follow_rate = total_annot / total_sents * 100 if total_sents else 0
        in_rate = total_in / total_marks * 100 if total_marks else 0
        print("=" * 60)
        print(f"[SUMMARY] 遵循率 {total_annot}/{total_sents} = {follow_rate:.0f}%"
              f"（目标 ≥90%）")
        print(f"[SUMMARY] 序号在界率 {total_in}/{total_marks} = {in_rate:.0f}% | 残留标记 {residue}")
        verdict = "标注为主、回配兜底" if follow_rate >= 90 else "回配为主、标注为增强"
        print(f"[VERDICT] {verdict}")
        return 0
    finally:
        if rag is not None:
            try:
                await rag.adelete_by_doc_id(doc_id)
            except Exception as exc:
                print(f"[CLEANUP] 引擎删文档失败（SQL 直清兜底）: {exc}")
            await registry.release(workspace, force=True)
            try:
                n = await cleanup_workspace(settings.database_url, workspace)
                print(f"[CLEANUP] workspace 行清理完成（涉及表数 ~{n}）")
            except Exception as exc:
                print(f"[CLEANUP] SQL 直清失败，workspace={workspace} 需手动清理: {exc}")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
