#!/usr/bin/env bash
# MVP6 Stage 7 冒烟：7 步全链路（health / 静态发现层 / REST 闭环 / SSE 问答 / PAT / MCP / 异步 job）。
# 任一步失败即退出非零（沿用 scripts/smoke.sh 的 set -euo pipefail 惯例）；
# 步骤 3~7 的临时资源测完清理：测试账号用独立 test-smoke 邮箱后缀便于识别，kb 在步骤 7 删除。
#
# 前置：
#   1. 后端已启动且为 dev 环境 + EMAIL_CODE_DEBUG_PLAINTEXT=1
#      （验证码明文落 email_verification.debug_plaintext，脚本经主库回读取码）；
#   2. python3 可用 asyncpg + dotenv（取码回读用；conda env kb-saas 全齐，
#      其他环境可用 PYTHON=/path/to/python 覆盖）。
# 用法：bash scripts/smoke_mvp6.sh [base_url]     （默认 http://localhost:8000）
set -euo pipefail

BASE="${1:-http://localhost:8000}"
PY="${PYTHON:-python3}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d /tmp/smoke_mvp6.XXXXXX)"
BODY="$TMP/body"

fail() { echo "[FAIL] $*" >&2; exit 1; }
step() { echo; echo "==== 步骤 $1/7：$2 ===="; }
pass() { echo "  [PASS] $*"; }

# http METHOD URL [curl 附加参数...] → stdout 为状态码；响应体存 $BODY
http() {
  local m="$1" u="$2"; shift 2
  curl -s -X "$m" -o "$BODY" -w '%{http_code}' "$@" "$u"
}

# jget <路径>：从 $BODY 提取 JSON 字段（a.b.0 形式；dict/list 输出 JSON 文本）
jget() {
  "$PY" - "$BODY" "$1" <<'PYEOF'
import json, sys
cur = json.load(open(sys.argv[1]))
for part in sys.argv[2].split("."):
    cur = cur[int(part)] if isinstance(cur, list) else cur[part]
print(cur if not isinstance(cur, (dict, list)) else json.dumps(cur, ensure_ascii=False))
PYEOF
}

# fetch_code <email>：从主库 debug 列回读最新验证码明文（dev 专用，同 check_stage5_e2e.py）
fetch_code() {
  "$PY" - "$1" "$ROOT" <<'PYEOF'
import asyncio, os, sys
import asyncpg
from dotenv import load_dotenv

load_dotenv(sys.argv[2] + "/.env")
dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://", 1)

async def main():
    conn = await asyncpg.connect(dsn=dsn)
    try:
        code = await conn.fetchval(
            "SELECT debug_plaintext FROM email_verification "
            "WHERE debug_plaintext IS NOT NULL ORDER BY created_at DESC LIMIT 1"
        )
    finally:
        await conn.close()
    print(code or "")

asyncio.run(main())
PYEOF
}

trap 'rm -rf "$TMP"' EXIT

step 1 "health"
ST=$(http GET "$BASE/health") || fail "步骤1 curl 不可达 ${BASE}"
[ "$ST" = "200" ] || fail "步骤1 GET /health 预期 200 实际 $ST"
pass "GET /health → 200"

step 2 "静态发现层 + 未知路径 404"
check_doc() { # url 期望CT前缀 名称
  local u="$1" want="$2" name="$3" st ct
  st=$(curl -s -D "$TMP/hdr" -o "$TMP/doc_body" -w '%{http_code}' "$u")
  [ "$st" = "200" ] || fail "步骤2 $name 预期 200 实际 $st"
  ct=$(grep -i '^content-type:' "$TMP/hdr" | tr -d '\r' | head -n1 | awk '{print $2}')
  case "$ct" in
    "$want"*) ;;
    *) fail "步骤2 $name Content-Type 预期 $want* 实际 $ct" ;;
  esac
  pass "$name → 200（${ct}）"
}
check_doc "$BASE/llms.txt" "text/plain" "/llms.txt"
check_doc "$BASE/robots.txt" "text/plain" "/robots.txt"
check_doc "$BASE/sitemap.xml" "application/xml" "/sitemap.xml"
ST=$(http GET "$BASE/docs")
[ "$ST" = "200" ] || fail "步骤2 /docs 预期 200 实际 $ST"
pass "/docs → 200"
ST=$(http GET "$BASE/openapi.json")
[ "$ST" = "200" ] || fail "步骤2 /openapi.json 预期 200 实际 $ST"
"$PY" - "$BODY" <<'PYEOF'
import json, sys
s = json.load(open(sys.argv[1]))
assert "patBearer" in s["components"]["securitySchemes"], "openapi 缺 patBearer 安全方案（D9）"
PYEOF
pass "/openapi.json → 200（含 patBearer 安全方案）"
ST=$(curl -s -D "$TMP/hdr" -o "$BODY" -w '%{http_code}' "$BASE/__smoke_no_such_path__")
[ "$ST" = "404" ] || fail "步骤2 未知路径预期 404 实际 $ST"
"$PY" - "$BODY" "$TMP/hdr" <<'PYEOF'
import json, sys
ct = ""
for line in open(sys.argv[2]):
    if line.lower().startswith("content-type:"):
        ct = line.split(":", 1)[1].strip()
body = json.load(open(sys.argv[1]))
assert "text/html" not in ct, f"未知路径回了 HTML 壳（假 200 家族）: {ct}"
assert body["code"] == "NOT_FOUND" and body["requestId"], body
PYEOF
pass "未知路径 → 404 统一 JSON（非 HTML 壳）"

step 3 "REST 闭环：注册/登录 → 建库 → 上传 txt → 轮询就绪"
USERNAME="smoke_$($PY -c 'import uuid; print(uuid.uuid4().hex[:8])')"
EMAIL="${USERNAME}@test-smoke.example.org"
echo "  测试账号：$EMAIL"

ST=$(http POST "$BASE/auth/email/code" -H 'Content-Type: application/json' -d "{\"email\":\"$EMAIL\"}")
[ "$ST" = "200" ] || fail "步骤3 发码预期 200 实际 $ST: $(cat "$BODY")"
CODE=$(fetch_code "$EMAIL")
[ -n "$CODE" ] || fail "步骤3 取码失败：确认服务端 EMAIL_CODE_DEBUG_PLAINTEXT=1 且 APP_ENV=dev"

ST=$(http POST "$BASE/auth/register" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$EMAIL\",\"code\":\"$CODE\",\"username\":\"$USERNAME\",\"password\":\"passw0rd123\"}")
[ "$ST" = "201" ] || fail "步骤3 注册预期 201 实际 $ST: $(cat "$BODY")"
pass "注册成功"

ST=$(http POST "$BASE/auth/login" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$EMAIL\",\"password\":\"passw0rd123\"}")
[ "$ST" = "200" ] || fail "步骤3 登录预期 200 实际 $ST: $(cat "$BODY")"
TOKEN="$(jget access_token)"
pass "登录获取 JWT"

AUTH=(-H "Authorization: Bearer $TOKEN")

ST=$(http POST "$BASE/kb" "${AUTH[@]}" -H 'Content-Type: application/json' -d '{"name":"Smoke MVP6 闭环库"}')
[ "$ST" = "201" ] || fail "步骤3 建库预期 201 实际 $ST: $(cat "$BODY")"
KB_ID="$(jget id)"
pass "创建知识库 ${KB_ID:0:8}…"

printf 'kb-saas MVP6 smoke 文档。关键词 smokeagentreadiness：本文说明 graph retrieval 与 agent readiness 评审流程。' \
  > "$TMP/smoke_doc.txt"
ST=$(http POST "$BASE/kb/$KB_ID/documents" "${AUTH[@]}" -F "file=@$TMP/smoke_doc.txt;type=text/plain")
case "$ST" in
  200|201) ;;
  *) fail "步骤3 上传预期 200/201 实际 $ST: $(cat "$BODY")" ;;
esac
DOC_ID="$(jget id)"
pass "上传 txt（doc_id=${DOC_ID}）"

DOC_ST=""
for _ in $(seq 1 60); do
  ST=$(http GET "$BASE/kb/$KB_ID/documents/$DOC_ID/status" "${AUTH[@]}")
  [ "$ST" = "200" ] || fail "步骤3 状态轮询预期 200 实际 $ST: $(cat "$BODY")"
  DOC_ST="$(jget status)"
  if [ "$DOC_ST" = "processed" ]; then break; fi
  if [ "$DOC_ST" = "failed" ]; then fail "步骤3 文档处理 failed"; fi
  sleep 3
done
[ "$DOC_ST" = "processed" ] || fail "步骤3 轮询超时：文档状态仍为 $DOC_ST"
pass "轮询处理状态到 processed"

step 4 "SSE 问答（引用 + 会话历史）"
QUERY4="文档中 smokeagentreadiness 这个关键词说明了什么？"
SSE_OUT="$TMP/sse.txt"
ST=$(curl -s -N --max-time 60 -X POST "$BASE/kb/$KB_ID/query" "${AUTH[@]}" \
  -H 'Content-Type: application/json' -d "{\"query\":\"$QUERY4\"}" \
  -o "$SSE_OUT" -w '%{http_code}')
[ "$ST" = "200" ] || fail "步骤4 SSE 查询预期 200 实际 $ST: $(cat "$SSE_OUT")"
"$PY" - "$SSE_OUT" "$TMP/sse_state.json" <<'PYEOF'
import json, sys

meta, citations, tokens, done = None, None, [], False
ev = None
for line in open(sys.argv[1]):
    line = line.strip()
    if line.startswith("event:"):
        ev = line[6:].strip()
    elif line.startswith("data:"):
        d = json.loads(line[5:].strip())
        if ev == "meta":
            meta = d["session_id"]
        elif ev == "citations":
            citations = d
        elif ev == "token":
            tokens.append(d["content"])
        elif ev == "done":
            done = True
        elif ev == "error":
            raise SystemExit(f"SSE error 事件: {d}")
assert meta, "缺少 meta 事件"
assert done, "缺少 done 事件（流未正常结束）"
assert tokens, "缺少 token 事件"
answer = "".join(tokens)
assert len(answer) > 10, f"回答过短: {answer!r}"
assert citations and citations.get("chunks"), "缺少 citations 事件或 chunks 为空"
json.dump({"session_id": meta, "answer": answer}, open(sys.argv[2], "w"), ensure_ascii=False)
print(f"    meta={meta[:8]}… token 事件={len(tokens)} 回答={len(answer)} 字 引用 chunks={len(citations['chunks'])}")
PYEOF
pass "SSE 流完整（meta/citations/token/done），回答含引用"

SID="$($PY -c "import json; print(json.load(open('$TMP/sse_state.json'))['session_id'])")"
ST=$(http GET "$BASE/kb/$KB_ID/sessions/$SID/messages" "${AUTH[@]}")
[ "$ST" = "200" ] || fail "步骤4 会话历史预期 200 实际 $ST: $(cat "$BODY")"
"$PY" - "$BODY" "$TMP/sse_state.json" "$QUERY4" <<'PYEOF'
import json, sys
msgs = json.load(open(sys.argv[1]))
state = json.load(open(sys.argv[2]))
assert [m["role"] for m in msgs] == ["user", "assistant"], [m["role"] for m in msgs]
assert msgs[0]["content"] == sys.argv[3], "user 消息与提问不一致"
assert msgs[1]["content"] == state["answer"], "assistant 消息与 SSE 拼接不一致"
assert msgs[1]["citations"], "历史 assistant 消息缺 citations 快照"
PYEOF
pass "会话历史完整（user/assistant + citations 快照）"

step 5 "PAT 链路：只读 Key 列库 200 → 写端点 403 → 吊销后 401"
ST=$(http POST "$BASE/auth/api-keys" "${AUTH[@]}" -H 'Content-Type: application/json' \
  -d '{"name":"smoke 只读","scope":"read_only"}')
[ "$ST" = "201" ] || fail "步骤5 建只读 Key 预期 201 实际 $ST: $(cat "$BODY")"
RO_KEY="$(jget key)"
RO_ID="$(jget id)"
pass "API 创建只读 Key（${RO_KEY:0:12}…）"

ST=$(curl -s -o "$BODY" -w '%{http_code}' "$BASE/kb" -H "Authorization: Bearer $RO_KEY")
[ "$ST" = "200" ] || fail "步骤5 只读 PAT 列库预期 200 实际 $ST: $(cat "$BODY")"
pass "curl -H \"Authorization: Bearer kb_…\" GET /kb → 200"

ST=$(http POST "$BASE/kb" -H "Authorization: Bearer $RO_KEY" \
  -H 'Content-Type: application/json' -d '{"name":"越权建库"}')
[ "$ST" = "403" ] || fail "步骤5 只读 PAT 建库预期 403 实际 $ST: $(cat "$BODY")"
"$PY" - "$BODY" <<'PYEOF'
import json, sys
body = json.load(open(sys.argv[1]))
assert body["code"] == "INSUFFICIENT_SCOPE", body
assert body["details"] == {"scope": "read_only", "required": "read_write"}, body
PYEOF
pass "只读 PAT 调写端点 → 403 INSUFFICIENT_SCOPE"

ST=$(http DELETE "$BASE/auth/api-keys/$RO_ID" "${AUTH[@]}")
[ "$ST" = "204" ] || fail "步骤5 吊销预期 204 实际 $ST: $(cat "$BODY")"
ST=$(curl -s -o "$BODY" -w '%{http_code}' "$BASE/kb" -H "Authorization: Bearer $RO_KEY")
[ "$ST" = "401" ] || fail "步骤5 吊销后预期 401 实际 $ST: $(cat "$BODY")"
"$PY" - "$BODY" <<'PYEOF'
import json, sys
assert json.load(open(sys.argv[1]))["code"] == "UNAUTHORIZED"
PYEOF
pass "吊销后原 PAT → 401 UNAUTHORIZED"

step 6 "MCP 链路：initialize → tools/list 恰好 4 工具 → kb_query"
ST=$(http POST "$BASE/auth/api-keys" "${AUTH[@]}" -H 'Content-Type: application/json' \
  -d '{"name":"smoke 读写","scope":"read_write"}')
[ "$ST" = "201" ] || fail "步骤6 建读写 Key 预期 201 实际 $ST: $(cat "$BODY")"
RW_KEY="$(jget key)"
RW_ID="$(jget id)"
MCP_AUTH=(-H "Authorization: Bearer $RW_KEY"
          -H 'Content-Type: application/json'
          -H 'Accept: application/json, text/event-stream')

# JSON-RPC 响应解析：SSE（event: message / data: {...}）形态，按 id 抽 result 存文件
mcp_result() { # <响应文件> <id> <结果输出文件>
  "$PY" - "$1" "$2" "$3" <<'PYEOF'
import json, sys
resp = None
for line in open(sys.argv[1]):
    line = line.strip()
    if line.startswith("data:"):
        payload = line[5:].strip()
        if not payload:
            continue
        try:
            d = json.loads(payload)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("id") == int(sys.argv[2]) and ("result" in d or "error" in d):
            resp = d
            break
if resp is None:
    raise SystemExit("未找到对应 id 的 JSON-RPC 响应")
if "error" in resp:
    raise SystemExit(f"JSON-RPC error: {resp['error']}")
json.dump(resp["result"], open(sys.argv[3], "w"), ensure_ascii=False)
PYEOF
}

# 注意：mount("/mcp") 下精确路径 /mcp（无斜杠）会被子 app redirect_slashes 回 307 → /mcp/。
# 官方 SDK 客户端按规范跟随同源 307（保留方法与请求体）；curl 用 -L 等价模拟。
ST=$(curl -s -L --max-time 30 -X POST "$BASE/mcp" "${MCP_AUTH[@]}" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"smoke_mvp6","version":"0"}}}' \
  -o "$TMP/mcp_init.txt" -w '%{http_code}')
[ "$ST" = "200" ] || fail "步骤6 initialize 预期 200 实际 $ST: $(cat "$TMP/mcp_init.txt")"
mcp_result "$TMP/mcp_init.txt" 1 "$TMP/mcp_init.json"
"$PY" - "$TMP/mcp_init.json" <<'PYEOF'
import json, sys
r = json.load(open(sys.argv[1]))
assert r["serverInfo"]["name"] == "kb-saas", r["serverInfo"]
assert r["serverInfo"]["version"], "serverInfo.version 为空"
assert r.get("instructions"), "instructions 为空"
PYEOF
pass "initialize 握手（serverInfo.name=kb-saas）"

ST=$(curl -s -L --max-time 30 -X POST "$BASE/mcp" "${MCP_AUTH[@]}" \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  -o /dev/null -w '%{http_code}')
[ "$ST" = "202" ] || fail "步骤6 initialized 通知预期 202 实际 $ST"

ST=$(curl -s -L --max-time 30 -X POST "$BASE/mcp" "${MCP_AUTH[@]}" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  -o "$TMP/mcp_tools.txt" -w '%{http_code}')
[ "$ST" = "200" ] || fail "步骤6 tools/list 预期 200 实际 $ST: $(cat "$TMP/mcp_tools.txt")"
mcp_result "$TMP/mcp_tools.txt" 2 "$TMP/mcp_tools.json"
"$PY" - "$TMP/mcp_tools.json" <<'PYEOF'
import json, sys
names = sorted(t["name"] for t in json.load(open(sys.argv[1]))["tools"])
assert names == ["kb_list_documents", "kb_list_kbs", "kb_query", "kb_upload_document"], names
assert not any("delete" in n.lower() or "remove" in n.lower() for n in names)
PYEOF
pass "tools/list = 恰好 4 工具（无删除类）"

QUERY6="smokeagentreadiness 出现在文档的什么位置？"
ST=$(curl -s -L --max-time 60 -X POST "$BASE/mcp" "${MCP_AUTH[@]}" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"kb_query\",\"arguments\":{\"kb_id\":\"$KB_ID\",\"query\":\"$QUERY6\"}}}" \
  -o "$TMP/mcp_call.txt" -w '%{http_code}')
[ "$ST" = "200" ] || fail "步骤6 tools/call 预期 200 实际 $ST: $(cat "$TMP/mcp_call.txt")"
mcp_result "$TMP/mcp_call.txt" 3 "$TMP/mcp_call.json"
"$PY" - "$TMP/mcp_call.json" <<'PYEOF'
import json, sys
r = json.load(open(sys.argv[1]))
assert r.get("isError") is not True, r
text = next(c["text"] for c in r["content"] if c.get("type") == "text")
payload = json.loads(text)
assert payload["answer"], "kb_query answer 为空"
assert payload["citations"], "kb_query citations 为空"
assert payload["conversation_id"], "conversation_id 为空"
print(f"    answer={len(payload['answer'])} 字，chunks={len(payload['citations'].get('chunks') or [])}")
PYEOF
pass "kb_query 成功返回带引用答案"

step 7 "异步 job：202 → 轮询 completed → 清理删库"
ST=$(curl -s --max-time 60 -X POST "$BASE/kb/$KB_ID/query/job" "${AUTH[@]}" \
  -H 'Content-Type: application/json' -d '{"query":"用一句话概括这份文档的主题"}' \
  -o "$BODY" -w '%{http_code}')
[ "$ST" = "202" ] || fail "步骤7 提交 job 预期 202 实际 $ST: $(cat "$BODY")"
JOB_ID="$(jget job_id)"
pass "提交 job → 202（job_id=${JOB_ID:0:8}…）"

JOB_ST=""
for _ in $(seq 1 30); do
  ST=$(curl -s --max-time 30 "$BASE/queries/$JOB_ID" "${AUTH[@]}" -o "$BODY" -w '%{http_code}')
  [ "$ST" = "200" ] || fail "步骤7 轮询预期 200 实际 $ST: $(cat "$BODY")"
  JOB_ST="$(jget status)"
  if [ "$JOB_ST" = "completed" ]; then break; fi
  if [ "$JOB_ST" = "failed" ]; then fail "步骤7 job failed: $(cat "$BODY")"; fi
  sleep 2
done
[ "$JOB_ST" = "completed" ] || fail "步骤7 轮询超时：job 状态仍为 $JOB_ST"
ANSWER_LEN="$($PY - "$BODY" <<'PYEOF'
import json, sys
d = json.load(open(sys.argv[1]))
assert d["answer"], "completed 但 answer 为空"
assert d["citations"], "completed 但 citations 为空"
print(len(d["answer"]))
PYEOF
)"
pass "轮询到 completed（answer=${ANSWER_LEN} 字，非空）"

ST=$(http DELETE "$BASE/kb/$KB_ID" "${AUTH[@]}")
[ "$ST" = "204" ] || fail "步骤7 清理删库预期 204 实际 $ST: $(cat "$BODY")"
pass "清理：删除知识库 → 204"
ST=$(http DELETE "$BASE/auth/api-keys/$RW_ID" "${AUTH[@]}")
[ "$ST" = "204" ] || fail "步骤7 清理读写 PAT 预期 204 实际 $ST"
pass "清理：吊销读写 PAT → 204"

echo
echo "SMOKE MVP6 OK（7/7 PASS）— BASE=${BASE}，测试账号 ${EMAIL}"
