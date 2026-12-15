#!/usr/bin/env bash
# kb-saas 前端服务生命周期脚本（Berth svc.sh 契约）：vite dev 5173
# start/stop 幂等；status 输出 {"running":bool,"pid":?,"port":?,"detail":?}，exit 0=运行/1=未运行
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
WEB="$ROOT/src/web"
LOG="$ROOT/logs/kb-frontend.out"
PORT=5173
mkdir -p "$ROOT/logs"

_port_up() { lsof -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; }

cmd_start() {
  if _port_up; then echo "[kb-frontend] 已在运行(端口 $PORT)，跳过"; return 0; fi
  if [ ! -d "$WEB/node_modules" ]; then
    echo "[kb-frontend] node_modules 缺失，先 npm install..." >&2
    npm --prefix "$WEB" install >>"$LOG" 2>&1
  fi
  ( cd "$ROOT" && nohup npm --prefix "$WEB" run dev >>"$LOG" 2>&1 & )
  for _ in $(seq 1 30); do
    _port_up && { echo "[kb-frontend] 已启动(端口 $PORT)"; return 0; }
    sleep 0.5
  done
  echo "[kb-frontend] 启动失败，查看 $LOG" >&2; return 1
}

cmd_stop() {
  local pids; pids=$(lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null)
  if [ -n "$pids" ]; then
    echo "$pids" | xargs kill 2>/dev/null
    echo "[kb-frontend] 已停止"
  else
    echo "[kb-frontend] 未在运行，跳过"
  fi
  return 0
}

cmd_status() {
  if _port_up; then
    local pid; pid=$(lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null | head -1)
    echo '{"running":true,"pid":"'"$pid"'","port":'"$PORT"',"detail":"vite dev listening on 5173"}'
    return 0
  fi
  echo '{"running":false,"pid":null,"port":null,"detail":"nothing listening on 5173"}'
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
