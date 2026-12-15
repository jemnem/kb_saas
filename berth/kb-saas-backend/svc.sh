#!/usr/bin/env bash
# kb-saas 后端服务生命周期脚本（Berth svc.sh 契约）：uvicorn 8000
# start/stop 幂等；status 输出 {"running":bool,"pid":?,"port":?,"detail":?}，exit 0=运行/1=未运行
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY=/Users/jeminem/miniconda3/envs/kb-saas/bin/python
LOG="$ROOT/logs/kb-backend.out"
PORT=8000
mkdir -p "$ROOT/logs"

_port_up() { lsof -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; }

cmd_start() {
  if _port_up; then echo "[kb-backend] 已在运行(端口 $PORT)，跳过"; return 0; fi
  ( cd "$ROOT" && EMAIL_CODE_DEBUG_PLAINTEXT=1 nohup "$PY" -m uvicorn app.main:app \
      --host 0.0.0.0 --port $PORT --app-dir src >>"$LOG" 2>&1 & )
  for _ in $(seq 1 30); do
    _port_up && { echo "[kb-backend] 已启动(端口 $PORT)"; return 0; }
    sleep 0.5
  done
  echo "[kb-backend] 启动失败，查看 $LOG" >&2; return 1
}

cmd_stop() {
  local pids; pids=$(lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null)
  if [ -n "$pids" ]; then
    echo "$pids" | xargs kill 2>/dev/null
    echo "[kb-backend] 已停止"
  else
    echo "[kb-backend] 未在运行，跳过"
  fi
  return 0
}

cmd_status() {
  if _port_up; then
    local pid; pid=$(lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null | head -1)
    echo '{"running":true,"pid":"'"$pid"'","port":'"$PORT"',"detail":"uvicorn listening on 8000"}'
    return 0
  fi
  echo '{"running":false,"pid":null,"port":null,"detail":"nothing listening on 8000"}'
  return 1
}

cmd_logs() {
  local tail_n=100; [ "${1:-}" = "--tail" ] && tail_n="${2:-100}"
  tail -n "$tail_n" "$LOG" 2>/dev/null
}

case "${1:-status}" in
  start) cmd_start ;;
  stop) cmd_stop ;;
  status) cmd_status ;;
  logs) shift; cmd_logs "$@" ;;
  *) echo "usage: svc.sh {start|stop|status|logs [--tail N]}" >&2; exit 2 ;;
esac
