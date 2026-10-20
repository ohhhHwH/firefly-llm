# 步骤 9：双卡模型 HTTP 服务化

## 1. 目的

在官方多卡 demo 通过验收后，把推理链路封装成常驻内网服务，提供健康检查、指标和近似 OpenAI Chat Completions 的接口。

## 2. 关键约束

- 当前 `rkllm3-server 1.0.4` 的命令行只显示单模型路径，不能据此假定它支持双 segment；
- 首期应复用已经验证的 `rknn_multicard_demo` 核心代码，而不是绕过多卡链路；
- 模型实例启动后应常驻，不能每个 HTTP 请求重新加载 9B 模型；
- 首期并发设为 1；
- 未启用认证和 TLS 时只监听 `127.0.0.1`。

## 3. 服务架构

```text
Client
  │
  ▼
Reverse Proxy（可选：TLS、鉴权、限流）
  │ 127.0.0.1:8080
  ▼
Qwen35 Service
  ├── 请求校验与 token 限制
  ├── 单请求队列
  ├── 双 RK182X pipeline session
  ├── 流式 token 输出
  ├── 健康与指标
  └── 优雅退出
```

## 4. 推荐 API

### 健康检查

```http
GET /health
```

模型未加载时返回非 200；不要只检查进程存在。

### 就绪检查

```http
GET /ready
```

至少验证：模型已加载、两个 stage 已初始化、当前 Runtime 无故障。

### Chat Completions

```http
POST /v1/chat/completions
Content-Type: application/json
```

首期支持字段：

```json
{
  "model": "qwen3.5-9b-rk182x",
  "messages": [
    {"role": "system", "content": "你是一个简洁的助手。"},
    {"role": "user", "content": "解释边缘推理。"}
  ],
  "max_tokens": 256,
  "temperature": 0.7,
  "top_p": 0.9,
  "stream": true
}
```

暂不支持的字段应明确返回 400，不要静默忽略。

## 5. 默认限制

```text
max_context_tokens = 4096
max_output_tokens  = 512
max_request_bytes  = 1 MiB
concurrency         = 1
queue_length        = 8
request_timeout     = 600 s
thinking            = off（如业务未明确需要）
```

服务必须在 tokenization 后再次检查上下文，而不是只按字符数判断。

## 6. 实现顺序

1. 从官方多卡 demo 抽离 `ModelRuntime`；
2. 保持两个 stage 在进程生命周期内常驻；
3. 增加线程安全的单请求队列；
4. 实现 prompt/chat template 组装；
5. 实现 token 流式回调；
6. 增加取消和超时；
7. 增加健康检查；
8. 最后增加 OpenAI 兼容 JSON 层。

不要在第一版同时引入多 session 并行、动态模型切换和 LoRA。

## 7. 进程生命周期

启动：

```text
读取配置
→ 校验模型 SHA-256
→ 发现两个设备
→ 初始化 seg0
→ 初始化 seg1
→ 注册 RoPE/input/output callback
→ 执行内部短 prompt 自检
→ ready=true
→ 开始监听端口
```

退出：

```text
停止接收新请求
→ 等待或取消当前请求
→ 清空队列
→ 释放 session
→ 释放 seg1
→ 释放 seg0
→ 退出
```

释放顺序应与官方 demo 保持一致，避免 callback 生命周期早于 native runtime 结束。

## 8. 配置文件

建议：

```text
/etc/qwen35-rk182x/config.toml
```

示例：

```toml
model_root = "/userdata/models/qwen3.5-9b/current"
listen = "127.0.0.1:8080"
context_size = 4096
max_output_tokens = 512
stage_count = 2
bucket_size = 128
core_mask = "0xff"
concurrency = 1
queue_length = 8
request_timeout_seconds = 600
log_level = "info"
```

配置文件不要包含明文访问 Token。鉴权密钥使用 systemd credentials、root-only 环境文件或外部反向代理。

## 9. systemd 单元示例

```ini
[Unit]
Description=Qwen3.5-9B dual RK182X inference service
After=network-online.target rknn3.service
Requires=rknn3.service

[Service]
Type=simple
User=firefly
Group=firefly
WorkingDirectory=/userdata/apps/qwen35-service
Environment=LD_LIBRARY_PATH=/userdata/apps/qwen35-service/lib
ExecStartPre=/usr/bin/test -r /userdata/models/qwen3.5-9b/current/SHA256SUMS
ExecStart=/userdata/apps/qwen35-service/qwen35-server --config /etc/qwen35-rk182x/config.toml
Restart=on-failure
RestartSec=10
TimeoutStartSec=600
TimeoutStopSec=120
LimitNOFILE=4096
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadOnlyPaths=/userdata/models/qwen3.5-9b
ReadWritePaths=/userdata/logs/qwen35-service

[Install]
WantedBy=multi-user.target
```

沙箱选项应在板端实际测试；若 Runtime 需要访问特定设备或系统路径，按最小范围放行，不要直接关闭所有保护。

安装：

```bash
sudo install -m 0644 qwen35.service /etc/systemd/system/qwen35.service
sudo systemctl daemon-reload
sudo systemctl enable --now qwen35.service
systemctl --no-pager --full status qwen35.service
```

## 10. 反向代理与鉴权

如果需要局域网访问：

- 模型服务继续监听 `127.0.0.1`；
- 由 Nginx/Caddy 监听内网地址；
- 配置 TLS、访问 Token、IP allowlist、请求大小限制和限流；
- 不向公网暴露无鉴权端口；
- 日志中不要记录完整敏感 prompt。

## 11. 可观测性

至少提供：

```text
qwen_requests_total
qwen_requests_failed_total
qwen_queue_depth
qwen_request_seconds
qwen_ttft_seconds
qwen_prefill_tokens_per_second
qwen_decode_tokens_per_second
qwen_input_tokens_total
qwen_output_tokens_total
qwen_model_ready
qwen_runtime_restarts_total
```

日志字段：request_id、时间、输入/输出 token 数、耗时、状态码、错误类型。默认不记录正文。

## 12. 故障恢复

- 单请求错误：返回明确错误，模型保持加载；
- session 异常：尝试释放并重建一次；
- 设备掉线：ready=false，停止接收请求，由 systemd 重启服务；
- 连续启动失败：不要无限快速重启，使用 `RestartSec` 并告警；
- 新 release 失败：切回旧 `current` 后重启服务。

## 13. 服务验收

- [ ] `/health` 和 `/ready` 能区分进程存活与模型就绪；
- [ ] Chat API 非流式与流式至少一种稳定可用；
- [ ] 4096 context 和 512 output 限制生效；
- [ ] 并发超过 1 时进入队列或返回 429，不破坏 Runtime；
- [ ] 超时与客户端取消不会泄漏 session；
- [ ] 服务重启后模型可重新加载；
- [ ] 旧 release 可一键切回；
- [ ] 未无鉴权暴露公网；
- [ ] 日志不记录密码、Token 或默认完整 prompt。
