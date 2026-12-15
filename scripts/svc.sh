#!/usr/bin/env bash
# kb-saas 服务生命周期脚本（Berth svc.sh 契约）
# start/stop 幂等；status 输出 {"running":bool,"pid":?,"port":?,"detail":?}，exit 0=运行/1=未运行
# 后端: uvicorn 8000 (conda env kb-saas) · 前端: vite dev 5173
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY=/Users/jeminem/miniconda3/envs/kb-saas/bin/python
LOG_DIR="$ROOT/logs"
mkdir -p "$LOG_DIR"

_port_up() { lsof -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

_start_one() { # $1=名称 $2=端口 $3=命令...
  if _port_up "$2"; then echo "[$1] 已在运行(端口 $2)，跳过"; return 0; fi
  local name="$1" port="$2"; shift 2
  ( cd "$ROOT" && nohup "$@" >>"$LOG_DIR/$name.out" 2>&1 & )
  for _ in $(seq 1 30); do _port_up "$port" && { echo "[$1] 已启动(端口 $2)"; return 0; }; sleep 0.5; done
  echo "[$1] 启动失败，查看 $LOG_DIR/$name.out" >&2; return 1
}

cmd_start() {
  local rc=0
  _start_one "kb-backend" 8000 "$PY" -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --app-dir src || rc=1
  _start_one "kb-frontend" 5173 npm --prefix "$ROOT/src/web" run dev || rc=1
  return $rc
}

cmd_stop() {
  local rc=0
  for name in kb-frontend kb-backend; do
    local pids
    pids=$(lsof -tiTCP:$([ "$name" = kb-backend ] && echo 8000 || echo 5173) -sTCP:LISTEN 2>/dev/null)
    if [ -n "$pids" ]; then
      echo "$pids" | xargs kill 2>/dev/null
      echo "[$name] 已停止"
    else
      echo "[$name] 未在运行，跳过"
    fi
  done
  return $rc
}

cmd_status() {
  local be=0 fe=0 pid=""
  _port_up 8000 && be=1
  _port_up 5173 && fe=1
  [ "$be" = 1 ] && pid=$(lsof -tiTCP:8000 -sTCP:LISTEN 2>/dev/null | head -1)
  if [ "$be" = 1 ] && [ "$fe" = 1 ]; then
    echo '{"running":true,"pid":"'"$pid"'","port":8000,"detail":"backend:8000 + frontend:5173 both listening"}'
    return 0
  elif [ "$be" = 1 ] || [ "$fe" = 1 ]; then
    echo '{"running":false,"pid":"'"$pid"'","port":8000,"detail":"partial: backend='$be' frontend='$fe'"}'
    return 1
  else
    echo '{"running":false,"pid":null,"port":null,"detail":"nothing listening on 8000/5173"}'
    return 1
  fi
}

cmd_logs() {
  local tail_n=100; [ "${1:-}" = "--tail" ] && tail_n="${2:-100}"
  echo "===== kb-backend (last $tail_n) ====="; tail -n "$tail_n" "$LOG_DIR/kb-backend.out" 2>/dev/null
  echo "===== kb-frontend (last $tail_n) ====="; tail -n "$tail_n" "$LOG_DIR/kb-frontend.out" 2>/dev/null
}

case "${1:-status}" in
  start) cmd_start ;;
  stop) cmd_stop ;;
  status) cmd_status ;;
  logs) shift; cmd_logs "$@" ;;
  *) echo "usage: svc.sh {start|stop|status|logs [--tail N]}" >&2; exit 2 ;;
esac
