#!/bin/bash
# 启动/重启 Qwen3.5-9B 双卡对话服务（幂等：已在运行则先停止再启动）
# 用法: ./start_chat_server.sh [端口，默认 8080]
set -e

PORT="${1:-8080}"
BASE=/userdata/models/qwen3.5-9b
LOG="$BASE/chat_server.log"
PIDFILE="$BASE/chat_server.pid"

stop() {
  if [ -f "$PIDFILE" ]; then
    local pid
    pid=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      echo "[start] 停止旧进程 $pid ..."
      kill "$pid" 2>/dev/null || true
      sleep 3
      # 杀不掉的再强杀
      kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PIDFILE"
  fi
  # 兜底：清理同名进程（含常驻的 rknn_multicard_demo）
  pkill -f "chat_server.py" 2>/dev/null || true
  pkill -f "rknn_multicard_demo.*--chat" 2>/dev/null || true
  sleep 1
}

stop

# 完全脱离终端启动，stdin 指向 /dev/null，输出写日志
cd "$BASE"
PORT="$PORT" setsid nohup python3 chat_server.py > "$LOG" 2>&1 < /dev/null &
echo $! > "$PIDFILE"
echo "[start] 已启动，pid=$(cat "$PIDFILE")，日志: $LOG"
sleep 2
echo "[start] 日志尾部:"
tail -n 5 "$LOG" || true
