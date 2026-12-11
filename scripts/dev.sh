#!/usr/bin/env bash
# kb-saas 开发服务管理（conda env: kb-saas，后台运行）
# 一键并行启动后端(uvicorn:8000) + 前端(vite:5173)
# 用法:
#   ./scripts/dev.sh              后台启动（默认 --reload，日志见 logs/）
#   ./scripts/dev.sh --no-reload  后台启动，改代码不自动重启
#   ./scripts/dev.sh stop         停止服务（外部占用进程一并 kill -9 清扫）
#   ./scripts/dev.sh restart      重启（stop + start）
#   ./scripts/dev.sh status       查看运行状态和最近日志
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UVICORN="/Users/jeminem/miniconda3/envs/kb-saas/bin/uvicorn"

# 后端
PID_FILE="$ROOT_DIR/logs/dev.pid"
LOG_FILE="$ROOT_DIR/logs/dev.log"
BACKEND_PORT=8000
# 前端（直接 exec vite 二进制：单进程，PID 即 vite，停止/清理无孤儿进程）
WEB_DIR="$ROOT_DIR/src/web"
VITE_BIN="$WEB_DIR/node_modules/.bin/vite"
FE_PID_FILE="$ROOT_DIR/logs/dev-fe.pid"
FE_LOG_FILE="$ROOT_DIR/logs/dev-fe.log"
FE_PORT=5173

cd "$ROOT_DIR"
mkdir -p logs

_running() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }

# 端口是否被"非本脚本管理"的进程占用
_port_foreign() {
  local pids
  pids=$(lsof -ti ":$1" -sTCP:LISTEN 2>/dev/null || true)
  [ -z "$pids" ] && return 1
  for pid in $pids; do
    [ "$pid" = "$(cat "$2" 2>/dev/null)" ] && continue
    return 0
  done
  return 1
}

_wait_http() { # $1=url  $2=超时秒
  local waited=0
  until curl -sf -o /dev/null "$1"; do
    sleep 0.5
    waited=$((waited + 1))
    [ "$waited" -ge $(( $2 * 2 )) ] && return 1
  done
  return 0
}

_graceful_kill() { # $1=pid  $2=名称 —— SIGTERM → 最多 10s → SIGKILL
  local pid="$1"
  kill "$pid" 2>/dev/null || return 0
  for _ in $(seq 1 20); do
    kill -0 "$pid" 2>/dev/null || { echo "    $2 (PID $pid) 已退出"; return 0; }
    sleep 0.5
  done
  echo "    $2 未响应 SIGTERM，强制终止" >&2
  kill -9 "$pid" 2>/dev/null || true
}

_sweep_port() { # $1=端口 $2=名称 —— 强制清掉该端口上所有监听进程（含其子进程）
  local port="$1" name="$2" pid cpid
  local pids
  pids=$(lsof -ti ":$port" -sTCP:LISTEN 2>/dev/null || true)
  for pid in $pids; do
    echo "    发现 $name 端口占用进程 PID $pid: $(ps -p "$pid" -o command= 2>/dev/null | cut -c1-80)"
    if kill -9 "$pid" 2>/dev/null; then
      echo "    PID $pid 已强制终止 (kill -9)"
    else
      echo "    PID $pid 强制终止失败（已退出或权限不足）" >&2
    fi
    # 顺带清掉其直接子进程（如 vite 派生的 esbuild），防止孤儿残留
    for cpid in $(pgrep -P "$pid" 2>/dev/null || true); do
      kill -9 "$cpid" 2>/dev/null && echo "    子进程 PID $cpid 已强制终止"
    done
  done
  if [ -z "$pids" ]; then
    echo "    $name 端口 :$port 无残留进程"
  fi
}

start() {
  if _running "$PID_FILE" || _running "$FE_PID_FILE"; then
    echo "==> 已在运行："
    if _running "$PID_FILE"; then echo "    后端 PID $(cat "$PID_FILE")"; fi
    if _running "$FE_PID_FILE"; then echo "    前端 PID $(cat "$FE_PID_FILE")"; fi
    echo "    查看: ./scripts/dev.sh status ；停止: ./scripts/dev.sh stop"
    exit 0
  fi

  # ---- 前置检查 ----
  if [ ! -f .env ]; then
    echo "错误: 缺少 .env（对照 .env.example 复制一份并填真实值）" >&2
    echo "      cp .env.example .env" >&2
    exit 1
  fi
  if [ ! -x "$VITE_BIN" ]; then
    echo "==> 前端依赖未安装，执行 pnpm install …"
    (cd "$WEB_DIR" && pnpm install) || { echo "错误: pnpm install 失败" >&2; exit 1; }
  fi
  if _port_foreign "$BACKEND_PORT" "$PID_FILE"; then
    echo "错误: 端口 $BACKEND_PORT 已被其他进程占用（lsof -i :$BACKEND_PORT 查看）" >&2
    exit 1
  fi
  if _port_foreign "$FE_PORT" "$FE_PID_FILE"; then
    echo "错误: 端口 $FE_PORT 已被其他进程占用（lsof -i :$FE_PORT 查看）" >&2
    exit 1
  fi

  RELOAD="--reload"
  [ "${1:-}" = "--no-reload" ] && RELOAD=""

  # ---- 启动后端（前端 API 依赖后端，先起后端） ----
  echo "==> [1/2] 启动后端 uvicorn (:8000) …"
  nohup "$UVICORN" app.main:app $RELOAD --app-dir src >> "$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"

  # ---- 启动前端（sh -c 内 exec：最终 PID 即 vite 进程，停止无孤儿） ----
  echo "==> [2/2] 启动前端 vite (:5173) …"
  nohup sh -c "cd '$WEB_DIR' && exec '$VITE_BIN' --host" >> "$FE_LOG_FILE" 2>&1 &
  echo $! > "$FE_PID_FILE"

  FE_OK=1
  if _wait_http "http://localhost:$BACKEND_PORT/health" 20; then
    echo "    后端就绪  http://localhost:$BACKEND_PORT/health"
  else
    echo "    后端启动失败，日志最后 10 行:" >&2
    tail -10 "$LOG_FILE" >&2
    FE_OK=0
  fi
  if _wait_http "http://localhost:$FE_PORT" 20; then
    echo "    前端就绪  http://localhost:$FE_PORT"
  else
    echo "    前端启动失败，日志最后 10 行:" >&2
    tail -10 "$FE_LOG_FILE" >&2
    FE_OK=0
  fi

  # 任一失败 → 全部回收，不留半套服务
  if [ "$FE_OK" -ne 1 ]; then
    if _running "$FE_PID_FILE"; then _graceful_kill "$(cat "$FE_PID_FILE")" "前端"; fi
    if _running "$PID_FILE"; then _graceful_kill "$(cat "$PID_FILE")" "后端"; fi
    rm -f "$PID_FILE" "$FE_PID_FILE"
    exit 1
  fi

  echo "==> 启动成功"
  echo "    前端:   http://localhost:$FE_PORT        （登录页，验收入口）"
  echo "    接口:   http://localhost:$BACKEND_PORT/health"
  echo "    文档:   http://localhost:$BACKEND_PORT/docs"
  echo "    日志:   tail -f logs/dev.log logs/dev-fe.log"
  echo "    停止:   ./scripts/dev.sh stop"
}

stop() {
  STOPPED=0
  if _running "$FE_PID_FILE"; then
    echo "==> 停止前端 (PID $(cat "$FE_PID_FILE")) …"
    _graceful_kill "$(cat "$FE_PID_FILE")" "前端"
    rm -f "$FE_PID_FILE"
    STOPPED=1
  fi
  if _running "$PID_FILE"; then
    echo "==> 停止后端 (PID $(cat "$PID_FILE")) …"
    _graceful_kill "$(cat "$PID_FILE")" "后端"
    rm -f "$PID_FILE"
    STOPPED=1
  fi
  if [ "$STOPPED" -eq 0 ]; then
    echo "==> 未发现本脚本管理的服务，执行外部占用进程清扫 …"
  fi

  # 外部进程清扫：无论由谁启动，凡占用 5173/8000 的监听进程一律 kill -9
  echo "==> 清扫端口占用 (前端 :$FE_PORT / 后端 :$BACKEND_PORT) …"
  _sweep_port "$FE_PORT" "前端"
  _sweep_port "$BACKEND_PORT" "后端"
  rm -f "$PID_FILE" "$FE_PID_FILE"
  echo "==> 已全部停止 (前端 :$FE_PORT / 后端 :$BACKEND_PORT)"
}

restart() {
  stop
  echo ""
  start "$@"
}

status() {
  echo "== 后端 (:8000) =="
  if _running "$PID_FILE"; then
    echo "运行中 (PID $(cat "$PID_FILE"))，最近日志:"
    tail -5 "$LOG_FILE"
  else
    echo "未在运行"
    rm -f "$PID_FILE" 2>/dev/null || true
  fi
  echo ""
  echo "== 前端 (:5173) =="
  if _running "$FE_PID_FILE"; then
    echo "运行中 (PID $(cat "$FE_PID_FILE"))，最近日志:"
    tail -5 "$FE_LOG_FILE"
  else
    echo "未在运行"
    rm -f "$FE_PID_FILE" 2>/dev/null || true
  fi
}

help() {
  cat <<EOF
kb-saas 开发服务管理（conda env: kb-saas，后台运行，前后端一键启停）

用法: ./scripts/dev.sh <命令>

  start          后台启动后端(:8000)+前端(:5173)（默认 --reload，改代码自动重启）
  start --no-reload   后台启动，改代码不自动重启
  stop           停止服务（先优雅退出本脚本管理的服务，再 kill -9 清扫
                 占用 5173/8000 的外部进程及其子进程）
  restart        重启（等价于 stop 后 start）
  status         查看前后端运行状态和最近日志
  help           显示本帮助

常用路径:
  前端:   http://localhost:5173
  接口:   http://localhost:8000/health
  文档:   http://localhost:8000/docs
  日志:   tail -f logs/dev.log logs/dev-fe.log
EOF
}

case "${1:-}" in
  start) shift; start "$@" ;;
  stop) stop ;;
  restart) shift; restart "$@" ;;
  status) status ;;
  help|-h|--help) help ;;
  "") start ;;
  *) echo "未知命令: $1" >&2; help >&2; exit 1 ;;
esac
