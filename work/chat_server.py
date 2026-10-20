#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Qwen3.5-9B 双卡 RK182X 对话服务（仅标准库）。

把 rknn_multicard_demo 以 --chat 模式常驻运行，通过 HTTP 暴露对话接口：
  GET  /         -> 网页聊天界面（含板卡性能与模型运行状态面板）
  POST /chat     -> JSON: {"message": "...", "session": "..."}  返回 {"reply": "..."}
  GET  /health   -> {"status": "ok"}
  GET  /status   -> 板卡 / 模型运行状态（JSON）

对话历史按 session 维度保存在内存中；每轮把完整历史拼接成 Qwen chat 模板后
一次性下发，模型返回后清空 kvcache（无状态逐轮推理），从而在常驻进程里实现
多轮记忆，同时避免上下文无限增长触发 OOM。
"""
import os
import re
import struct
import subprocess
import threading
import time
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

MODEL_DIR = "/userdata/models/qwen3.5-9b"
DEMO_DIR = "/userdata/rknn3-model-zoo/install/rk3588_linux_aarch64/rknn_multicard_demo"
DEMO_BIN = os.path.join(DEMO_DIR, "rknn_multicard_demo")

CTX_TOKENS = 131072          # 与当前 128K .rknn 匹配
MAX_NEW_TOKENS = 2048        # 单轮最大生成 token
MAX_HISTORY_CHARS = 100000   # 每轮下发 prompt 的最大字符数（保守，避免逼近 128K 触发 OOM）
MAX_MESSAGE_CHARS = 20000    # 单条用户消息上限
STATUS_REFRESH_SEC = 10      # 状态面板刷新周期

BOT_MARK = b"<<<BOT>>>"
EOT_MARK = b"<<<EOT>>>"
READY_MARK = b"<<<READY>>>"

IM_START = "<|im_start|>"
IM_END = "<|im_end|>"


def build_prompt(history):
    """把 [(user, assistant), ...] 历史拼成 Qwen chat 模板 prompt。"""
    parts = []
    for user_msg, asst_msg in history:
        parts.append(f"{IM_START}user\n{user_msg}{IM_END}\n")
        if asst_msg is not None:
            parts.append(f"{IM_START}assistant\n{asst_msg}{IM_END}\n")
    parts.append(f"{IM_START}assistant\n")
    return "".join(parts)


def trim_history(history, budget):
    """从旧到新丢弃整轮，直到拼接结果不超过 budget 字符。"""
    while history and len(build_prompt(history)) > budget:
        history.pop(0)
    return history


class DemoProcess:
    """封装常驻的 --chat 演示进程 + 逐轮推理。"""

    def __init__(self):
        cmd = [
            "taskset", "f0", DEMO_BIN,
            "--model", os.path.join(MODEL_DIR, "Qwen3.5-9B-llm_seg0.rknn"),
            "--weight", os.path.join(MODEL_DIR, "Qwen3.5-9B-llm_seg0.weight"),
            "--vocab", os.path.join(MODEL_DIR, "Qwen3.5-9B-llm.tokenizer.gguf"),
            "--embed", os.path.join(MODEL_DIR, "Qwen3.5-9B-llm.embed.bin"),
            "-c", str(CTX_TOKENS),
            "--core-mask", "0xff",
            "--stage-count", "2",
            "--bucket-size", "128",
            "--rope-tensor", os.path.join(MODEL_DIR, "Qwen3.5-9B-llm_seg0.safetensors"),
            "--chat",
            "--predict", str(MAX_NEW_TOKENS),
        ]
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = os.path.join(DEMO_DIR, "lib")
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=DEMO_DIR,
            env=env,
        )
        self.lock = threading.Lock()
        self.started_at = time.time()
        self._read_until(READY_MARK)

    def _read_until(self, marker):
        buf = b""
        while marker not in buf:
            ch = self.proc.stdout.read(1)
            if not ch:
                raise RuntimeError("demo 进程退出（可能设备 OOM 崩溃）")
            buf += ch
        return buf

    def alive(self):
        return self.proc.poll() is None

    def pid(self):
        return self.proc.pid

    def uptime_seconds(self):
        return time.time() - self.started_at

    def rss_mb(self):
        try:
            with open(f"/proc/{self.proc.pid}/statm") as f:
                parts = f.read().split()
                # statm[1] = resident pages（page = 4096B）
                return int(parts[1]) * 4 // 1024
        except Exception:
            return None

    def generate(self, prompt_text):
        """下发 prompt，返回模型本轮输出文本。串行化调用。"""
        with self.lock:
            payload = prompt_text.encode("utf-8")
            self.proc.stdin.write(struct.pack("<I", len(payload)) + payload)
            self.proc.stdin.flush()
            data = self._read_until(EOT_MARK)
            text = data.split(BOT_MARK, 1)[1].split(EOT_MARK, 1)[0]
            return text.decode("utf-8", errors="replace").strip()


def strip_trailing_im_end(text):
    """去掉模型可能自己输出的结尾 <|im_end|>。"""
    text = text.rstrip()
    if text.endswith(IM_END):
        text = text[: -len(IM_END)].rstrip()
    return text


def strip_think(text):
    """去掉 <think>...</think> 思考块（可能出现在回复开头）。"""
    while True:
        s = text.find("<think>")
        if s == -1:
            break
        e = text.find("</think>", s)
        if e == -1:
            text = text[:s]
            break
        text = text[:s] + text[e + len("</think>"):]
    return text.strip()


# 全局单例与统计
_demo = None
_demo_lock = threading.Lock()
HISTORY = {}          # session -> [(user, assistant), ...]
HISTORY_LOCK = threading.Lock()
STATS = {"requests": 0, "failures": 0, "last_reply_ts": None}
STATS_LOCK = threading.Lock()
_status_cache = {}
_status_lock = threading.Lock()


def ensure_demo():
    global _demo
    with _demo_lock:
        if _demo is None or not _demo.alive():
            if _demo is not None:
                try:
                    _demo.proc.kill()
                except Exception:
                    pass
            _demo = DemoProcess()
        return _demo


def handle_chat(message, session, thinking=True):
    message = (message or "").strip()
    if not message:
        return {"error": "empty message"}
    if len(message) > MAX_MESSAGE_CHARS:
        return {"error": "message too long"}

    # 关闭思考模式：在用户消息前加 /no_think 指令，让模型跳过思考直接回答
    if not thinking:
        message = "/no_think\n" + message

    with HISTORY_LOCK:
        hist = HISTORY.setdefault(session, [])
        hist.append([message, None])
        trim_history(hist, MAX_HISTORY_CHARS)
        prompt = build_prompt(hist)

    try:
        demo = ensure_demo()
        reply = demo.generate(prompt)
    except Exception as e:
        with STATS_LOCK:
            STATS["failures"] += 1
        return {"error": f"推理失败: {e}"}

    with STATS_LOCK:
        STATS["requests"] += 1
        STATS["last_reply_ts"] = time.time()

    if not thinking:
        reply = strip_think(reply)
    reply = strip_trailing_im_end(reply)
    with HISTORY_LOCK:
        hist = HISTORY.setdefault(session, [])
        if hist and hist[-1][1] is None and hist[-1][0] == message:
            hist[-1][1] = reply
    return {"reply": reply}


def clear_session(session):
    """清空指定会话的历史，释放上下文。"""
    with HISTORY_LOCK:
        HISTORY.pop(session, None)


# ---------------- 状态采集 ----------------

def _run_smi(*args):
    try:
        out = subprocess.run(
            ["sudo", "rknn-smi"] + list(args),
            capture_output=True, text=True, timeout=5,
        ).stdout
        return out
    except Exception:
        return ""


def _parse_smi(text):
    """把 rknn-smi 输出按 Device ID 分块，解析成 dict 列表。"""
    devices = []
    cur = None
    for line in text.splitlines():
        m = re.match(r"\s*Device ID\s*:\s*(\d+)", line)
        if m:
            cur = {"device_id": int(m.group(1))}
            devices.append(cur)
            continue
        if cur is not None:
            kv = re.match(r"\s*([A-Za-z0-9_ ()./-]+?)\s*:\s*(.*?)\s*$", line)
            if kv:
                cur[kv.group(1).strip()] = kv.group(2).strip()
    return devices


def _read_proc_file(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except Exception:
        return ""


def _collect_devices():
    devices = {}

    # 拓扑（Product / Chip / 设备数）
    topo = _parse_smi(_run_smi("info", "-l"))
    for d in topo:
        devices[d["device_id"]] = {
            "device_id": d["device_id"],
            "product": d.get("Product Name", ""),
            "chip": d.get("Chip Name", ""),
        }

    # 健康 / 温度 / 显存 / NPU 频率
    for d in _parse_smi(_run_smi("info", "-t", "health")):
        devices.setdefault(d["device_id"], {})["health"] = d.get("Chip Health", "")
    for d in _parse_smi(_run_smi("info", "-t", "temp")):
        devices.setdefault(d["device_id"], {})["temp_c"] = d.get("Chip Temperature (C)", "")
    for d in _parse_smi(_run_smi("info", "-t", "memory")):
        base = devices.setdefault(d["device_id"], {})
        base["ddr_total_mb"] = d.get("Total DDR Capacity(MB)", "")
        base["ddr_free_mb"] = d.get("Free DDR Capacity(MB)", "")
    for d in _parse_smi(_run_smi("info", "-t", "npu_freq")):
        devices.setdefault(d["device_id"], {})["npu_freq_mhz"] = d.get("Current NPU Freq(MHz)", "")
    # 固件 / PCIe（board）
    for d in _parse_smi(_run_smi("info", "-t", "board")):
        base = devices.setdefault(d["device_id"], {})
        base["firmware"] = d.get("Firmware Version", "")
        base["pcie"] = d.get("PCIe Bus Info", "")

    return [devices[k] for k in sorted(devices)]


def _collect_host():
    load = _read_proc_file("/proc/loadavg").split()
    mem = {}
    for line in _read_proc_file("/proc/meminfo").splitlines():
        m = re.match(r"(\w+):\s+(\d+)", line)
        if m:
            mem[m.group(1)] = int(m.group(2))
    uptime_seconds = 0.0
    try:
        uptime_seconds = float(_read_proc_file("/proc/uptime").split()[0])
    except Exception:
        pass
    return {
        "hostname": os.uname().nodename,
        "uptime_seconds": int(uptime_seconds),
        "load": {"1m": load[0] if len(load) > 0 else "",
                 "5m": load[1] if len(load) > 1 else "",
                 "15m": load[2] if len(load) > 2 else ""},
        "cpu_count": os.cpu_count() or 0,
        "mem_total_mb": mem.get("MemTotal", 0) // 1024,
        "mem_available_mb": mem.get("MemAvailable", 0) // 1024,
    }


def _collect_model():
    demo = _demo
    running = bool(demo and demo.alive())
    with STATS_LOCK:
        requests = STATS["requests"]
        failures = STATS["failures"]
        last_reply_ts = STATS["last_reply_ts"]
    with HISTORY_LOCK:
        sessions = len(HISTORY)
    return {
        "name": "Qwen3.5-9B (W4A16, 2-stage)",
        "context_tokens": CTX_TOKENS,
        "max_new_tokens": MAX_NEW_TOKENS,
        "running": running,
        "uptime_seconds": int(demo.uptime_seconds()) if running else None,
        "rss_mb": demo.rss_mb() if running else None,
        "sessions": sessions,
        "requests": requests,
        "failures": failures,
        "last_reply_ts": last_reply_ts,
    }


def refresh_status():
    global _status_cache
    data = {
        "host": _collect_host(),
        "devices": _collect_devices(),
        "model": _collect_model(),
        "time": time.time(),
    }
    with _status_lock:
        _status_cache = data


def status_loop():
    while True:
        try:
            refresh_status()
        except Exception:
            pass
        time.sleep(STATUS_REFRESH_SEC)


def get_status():
    with _status_lock:
        data = dict(_status_cache)
    # model 与 session 是内存态，实时补一次
    data["model"] = _collect_model()
    data["time"] = time.time()
    return data


# ---------------- HTTP ----------------

class Handler(BaseHTTPRequestHandler):
    server_version = "Qwen3.5-9B-RK182X/1.0"

    def _send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            try:
                ok = ensure_demo().alive()
                return self._send_json({"status": "ok" if ok else "error"})
            except Exception as e:
                return self._send_json({"status": "error", "detail": str(e)}, 500)
        if path == "/status":
            try:
                return self._send_json(get_status())
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path in ("/", "/index.html"):
            return self._serve_html()
        self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/chat", "/clear"):
            return self._send_json({"error": "not found"}, 404)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8", errors="replace")
            req = json.loads(body or "{}")
        except Exception:
            return self._send_json({"error": "invalid JSON"}, 400)
        session = req.get("session") or "default"
        if path == "/clear":
            clear_session(session)
            return self._send_json({"status": "ok", "session": session})
        thinking = req.get("thinking", True)
        if not isinstance(thinking, bool):
            thinking = str(thinking).lower() not in ("false", "0", "no", "off", "")
        result = handle_chat(req.get("message"), session, thinking)
        if "error" in result:
            return self._send_json(result, 500)
        return self._send_json(result)

    def _serve_html(self):
        html = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Qwen3.5-9B 对话</title>
<style>
  body { font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
         max-width: 900px; margin: 0 auto; padding: 16px; background: #0f1115; color: #e6e6e6; }
  h1 { font-size: 18px; font-weight: 600; margin: 4px 0 12px; }
  #status { background: #171a21; border-radius: 12px; padding: 14px 16px; margin-bottom: 12px;
            font-size: 13px; line-height: 1.7; }
  #status .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
                  gap: 10px; }
  #status .card { background: #1d212b; border-radius: 10px; padding: 10px 12px; }
  #status .card h3 { margin: 0 0 6px; font-size: 12px; color: #9aa3b2; font-weight: 600; }
  #status table { border-collapse: collapse; width: 100%; }
  #status td { padding: 1px 0; }
  #status td.k { color: #9aa3b2; }
  #status td.v { text-align: right; }
  .ok { color: #4ade80; } .bad { color: #f87171; } .warn { color: #fbbf24; }
  #log { height: 55vh; overflow-y: auto; background: #171a21; border-radius: 12px;
         padding: 16px; margin-bottom: 12px; }
  .msg { margin: 10px 0; white-space: pre-wrap; word-break: break-word; }
  .user { text-align: right; }
  .user span { display: inline-block; background: #2563eb; color: #fff;
               border-radius: 12px; padding: 8px 14px; max-width: 80%; text-align: left; }
  .asst span { display: inline-block; background: #23272f; border-radius: 12px;
               padding: 8px 14px; max-width: 90%; }
  #row { display: flex; gap: 8px; }
  #msg { flex: 1; padding: 12px; border-radius: 12px; border: 1px solid #2a2f3a;
         background: #171a21; color: #e6e6e6; font-size: 15px; resize: vertical; }
  #send { padding: 12px 20px; border: none; border-radius: 12px; background: #2563eb;
          color: #fff; font-size: 15px; cursor: pointer; }
  #send:disabled { background: #3b4252; cursor: not-allowed; }
  #toolbar { display: flex; gap: 8px; margin-bottom: 12px; align-items: center; }
  #toolbar button { padding: 8px 14px; border: 1px solid #2a2f3a; border-radius: 10px;
                    background: #1d212b; color: #cbd5e1; font-size: 13px; cursor: pointer; }
  #toolbar button:hover { background: #23272f; }
  #thinkWrap { display: inline-flex; align-items: center; gap: 6px; margin-left: auto;
               color: #9aa3b2; font-size: 13px; cursor: pointer; }
  #thinkWrap input { accent-color: #2563eb; cursor: pointer; }
</style>
</head>
<body>
<h1>Qwen3.5-9B · 双 RK182X 推理</h1>
<div id="status">状态加载中…</div>
<div id="toolbar">
  <button id="clearCtx">清空上下文</button>
  <button id="newSession">新开会话</button>
  <label id="thinkWrap"><input type="checkbox" id="think"> 思考模式</label>
</div>
<div id="log"></div>
<div id="row">
  <textarea id="msg" rows="2" placeholder="输入消息，Ctrl+Enter 发送"></textarea>
  <button id="send">发送</button>
</div>
<script>
const log = document.getElementById('log');
const input = document.getElementById('msg');
const send = document.getElementById('send');
let session = 'web-' + Math.random().toString(36).slice(2);

function fmtSec(s) {
  if (s == null) return '-';
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600),
        m = Math.floor(s % 3600 / 60), ss = Math.floor(s % 60);
  return (d ? d + 'd ' : '') + (h ? h + 'h ' : '') + m + 'm ' + ss + 's';
}

function renderStatus(j) {
  const el = document.getElementById('status');
  const devs = (j.devices || []).map(d => {
    const hc = d.health === 'OK' ? '<span class="ok">OK</span>'
             : d.health ? '<span class="bad">' + d.health + '</span>' : '-';
    const free = parseFloat(d.ddr_free_mb || 0);
    const freeCls = free < 200 ? 'bad' : (free < 500 ? 'warn' : 'ok');
    return `<div class="card"><h3>RK182X 卡 ${d.device_id} · ${d.product || ''}</h3>
      <table>
      <tr><td class="k">芯片</td><td class="v">${d.chip || '-'} · FW ${d.firmware || '-'}</td></tr>
      <tr><td class="k">健康</td><td class="v">${hc}</td></tr>
      <tr><td class="k">芯片温度</td><td class="v">${d.temp_c ? d.temp_c + ' ℃' : '-'}</td></tr>
      <tr><td class="k">NPU 频率</td><td class="v">${d.npu_freq_mhz ? d.npu_freq_mhz + ' MHz' : '-'}</td></tr>
      <tr><td class="k">DDR 剩余</td><td class="v"><span class="${freeCls}">${d.ddr_free_mb || '-'} MB</span> / ${d.ddr_total_mb || '-'} MB</td></tr>
      </table></div>`;
  }).join('');

  const m = j.model || {};
  const run = m.running ? '<span class="ok">运行中</span>' : '<span class="bad">已停止</span>';
  const host = j.host || {};
  el.innerHTML = `<div class="grid">${devs}
    <div class="card"><h3>模型运行情况</h3>
      <table>
      <tr><td class="k">模型</td><td class="v">${m.name || '-'}</td></tr>
      <tr><td class="k">状态</td><td class="v">${run}</td></tr>
      <tr><td class="k">上下文</td><td class="v">${m.context_tokens || '-'} token</td></tr>
      <tr><td class="k">进程运行时长</td><td class="v">${fmtSec(m.uptime_seconds)}</td></tr>
      <tr><td class="k">进程 RSS</td><td class="v">${m.rss_mb != null ? m.rss_mb + ' MB' : '-'}</td></tr>
      <tr><td class="k">活跃会话 / 请求数</td><td class="v">${m.sessions || 0} / ${m.requests || 0}</td></tr>
      <tr><td class="k">解码速度</td><td class="v">约 32 tok/s</td></tr>
      </table></div>
    <div class="card"><h3>主机（RK3588）</h3>
      <table>
      <tr><td class="k">负载</td><td class="v">${host.load ? host.load['1m'] + ' / ' + host.load['5m'] + ' / ' + host.load['15m'] : '-'}</td></tr>
      <tr><td class="k">CPU 核心</td><td class="v">${host.cpu_count || '-'}</td></tr>
      <tr><td class="k">内存可用</td><td class="v">${host.mem_available_mb || '-'} MB / ${host.mem_total_mb || '-'} MB</td></tr>
      <tr><td class="k">运行时长</td><td class="v">${fmtSec(host.uptime_seconds)}</td></tr>
      </table></div>
  </div>`;
}

async function refreshStatus() {
  try {
    const r = await fetch('/status');
    renderStatus(await r.json());
  } catch (e) {
    document.getElementById('status').textContent = '状态获取失败: ' + e;
  }
}

function add(role, text) {
  const d = document.createElement('div');
  d.className = 'msg ' + role;
  const s = document.createElement('span');
  s.textContent = text;
  d.appendChild(s);
  log.appendChild(d);
  log.scrollTop = log.scrollHeight;
}
async function ask() {
  const text = input.value.trim();
  if (!text) return;
  add('user', text);
  input.value = '';
  send.disabled = true;
  const asst = document.createElement('div');
  asst.className = 'msg asst';
  const span = document.createElement('span');
  span.textContent = '…';
  asst.appendChild(span);
  log.appendChild(asst);
  try {
    const r = await fetch('/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: text, session, thinking: document.getElementById('think').checked})
    });
    const j = await r.json();
    span.textContent = j.error ? ('错误: ' + j.error) : j.reply;
  } catch (e) {
    span.textContent = '请求失败: ' + e;
  }
  send.disabled = false;
  log.scrollTop = log.scrollHeight;
  refreshStatus();
}
send.onclick = ask;
input.addEventListener('keydown', e => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); ask(); }
});
async function clearServer(s) {
  try {
    await fetch('/clear', {method: 'POST', headers: {'Content-Type': 'application/json'},
                           body: JSON.stringify({session: s})});
  } catch (e) {}
}
function clearContext() {
  clearServer(session);
  log.innerHTML = '';
}
async function newSession() {
  await clearServer(session);
  session = 'web-' + Math.random().toString(36).slice(2);
  log.innerHTML = '';
}
document.getElementById('clearCtx').onclick = clearContext;
document.getElementById('newSession').onclick = newSession;
refreshStatus();
setInterval(refreshStatus, 5000);
</script>
</body>
</html>"""
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


def main():
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "0.0.0.0")
    try:
        ensure_demo()
    except Exception as e:
        print(f"[chat_server] 启动 demo 失败: {e}", flush=True)
        raise SystemExit(1)
    # 首次采集 + 后台周期刷新
    try:
        refresh_status()
    except Exception:
        pass
    threading.Thread(target=status_loop, daemon=True).start()
    print(f"[chat_server] demo 就绪，监听 http://{host}:{port}", flush=True)
    server = ThreadingHTTPServer((host, port), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
