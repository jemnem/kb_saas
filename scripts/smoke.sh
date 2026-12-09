#!/usr/bin/env bash
# 冒烟脚本：一条命令按闭环顺序调所有接口，任一失败即退出非零。
# 用法：先起服务（./scripts/dev.sh start），再 bash scripts/smoke.sh [base_url]
set -euo pipefail

BASE="${1:-http://localhost:8010}"
PY=${PYTHON:-python}

echo "[1/2] 健康检查 ${BASE}"
curl -sf "${BASE}/health" > /dev/null || { echo "FAIL: /health 不可达"; exit 1; }

echo "[2/2] 端到端闭环（注册→建库→上传→轮询→SSE 提问→删文档→再问→删库）"
"${PY}" "$(dirname "$0")/../tests/check_stage5_e2e.py" "${BASE}"

echo "SMOKE OK"
