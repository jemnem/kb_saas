#!/usr/bin/env bash
# kb-saas 开发服务管理（conda env: kb-saas，后台运行）
# 用法:
#   ./scripts/dev.sh              后台启动（默认 --reload，日志见 logs/dev.log）
#   ./scripts/dev.sh --no-reload  后台启动，改代码不自动重启
#   ./scripts/dev.sh stop         停止服务
#   ./scripts/dev.sh status       查看运行状态和最近日志
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UVICORN="/Users/jeminem/miniconda3/envs/kb-saas/bin/uvicorn"
PID_FILE="$ROOT_DIR/logs/dev.pid"
LOG_FILE="$ROOT_DIR/logs/dev.log"

cd "$ROOT_DIR"
mkdir -p logs

_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

start() {
  if _running; then
    echo "==> 已在运行 (PID $(cat "$PID_FILE"))，日志: tail -f logs/dev.log"
    exit 0
  fi
  if [ ! -f .env ]; then
    echo "错误: 缺少 .env（对照 .env.example 复制一份并填真实值）" >&2
    echo "      cp .env.example .env" >&2
    exit 1
  fi

  RELOAD="--reload"
  [ "${1:-}" = "--no-reload" ] && RELOAD=""

  nohup "$UVICORN" app.main:app $RELOAD --app-dir src >> "$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
  sleep 2

  if _running; then
    echo "==> 启动成功 (PID $(cat "$PID_FILE"))"
    echo "    接口:   http://localhost:8000/health"
    echo "    文档:   http://localhost:8000/docs"
    echo "    日志:   tail -f logs/dev.log"
    echo "    停止:   ./scripts/dev.sh stop"
  else
    echo "==> 启动失败，日志最后 10 行:" >&2
    tail -10 "$LOG_FILE" >&2
    rm -f "$PID_FILE"
    exit 1
  fi
}

stop() {
  if ! _running; then
    echo "==> 未在运行"
    rm -f "$PID_FILE"
    exit 0
  fi
  PID=$(cat "$PID_FILE")
  kill "$PID"
  for _ in $(seq 1 20); do
    kill -0 "$PID" 2>/dev/null || break
    sleep 0.5
  done
  rm -f "$PID_FILE"
  echo "==> 已停止 (PID $PID)"
}

status() {
  if _running; then
    echo "==> 运行中 (PID $(cat "$PID_FILE"))"
    tail -10 "$LOG_FILE"
  else
    echo "==> 未在运行"
    rm -f "$PID_FILE"
  fi
}

help() {
  cat <<EOF
kb-saas 开发服务管理（conda env: kb-saas，后台运行）

用法: ./scripts/dev.sh <命令>

  start          后台启动服务（默认 --reload，改代码自动重启）
  start --no-reload   后台启动，改代码不自动重启
  stop           停止服务
  status         查看运行状态和最近日志
  help           显示本帮助

常用路径:
  日志:   tail -f logs/dev.log
  接口:   http://localhost:8000/health
  文档:   http://localhost:8000/docs
EOF
}

case "${1:-}" in
  start) shift; start "$@" ;;
  stop) stop ;;
  status) status ;;
  help|-h|--help) help ;;
  "") start ;;
  *) echo "未知命令: $1" >&2; help >&2; exit 1 ;;
esac
