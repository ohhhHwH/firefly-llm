# 步骤 11：双卡模型对话服务（已实现）

> 本文件记录**实际交付**的常驻对话服务。步骤 9（`09-http-service.md`）是早期规划，
> 本文件是落地后的精简版：复用官方 `rknn_multicard_demo` 核心代码，新增 `--chat` 交互
> 模式，再由一个纯标准库的 Python 进程在 HTTP 与 stdin/stdout 之间做桥接。

## 1. 当前运行状态（2026-10-20）

| 项 | 值 |
|---|---|
| 开发板 | `10.29.0.75`（Firefly AIBOX-PRO，双 RK182X） |
| 服务地址 | `http://10.29.0.75:8080` |
| 模型 | Qwen3.5-9B，W4A16 双段（seg0 + seg1），上下文 128K |
| 进程 | `python3 chat_server.py`（常驻）+ `rknn_multicard_demo --chat`（常驻） |
| 端口监听 | `0.0.0.0:8080`（内网；未做鉴权，勿暴露公网） |

验证结果（已在板上实测）：

- `/health` 返回 `{"status": "ok"}`；
- 单轮对话返回正常，模型正确自我介绍；
- 多轮记忆正常（追问“我刚才问了你什么”得到正确回答）；
- 从本机 `curl http://10.29.0.75:8080/health` 可访问（端口对外可达）。

## 2. 访问方式

### 浏览器（推荐）

打开 `http://10.29.0.75:8080/`，内置一个简易聊天页，支持多轮对话。

### HTTP API

```bash
# 健康检查
curl http://10.29.0.75:8080/health

# 发送消息（session 用于区分不同对话，可省略，默认 "default"）
curl -X POST http://10.29.0.75:8080/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"你好","session":"demo"}'
```

返回：

```json
{"reply":"<think>\n\n</think>\n\n我是 Qwen3.5……"}
```

接口约定：

| 方法/路径 | 说明 |
|---|---|
| `GET /` | 网页聊天界面（顶部含板卡性能 + 模型运行状态面板，5s 自动刷新；提供「清空上下文」「新开会话」按钮与「思考模式」开关） |
| `GET /health` | 健康检查，返回 `{"status":"ok"}` 或错误 |
| `GET /status` | 板卡 / 模型 / 主机状态 JSON（实时采集） |
| `POST /chat` | JSON `{"message":"...","session":"...","thinking":true}` → `{"reply":"..."}` |
| `POST /clear` | JSON `{"session":"..."}` → 清空该会话的上下文历史，返回 `{"status":"ok"}` |

`thinking` 字段（可选，默认 `true`）：

- `true`：模型正常思考，回复可能包含 `<think>…</think>` 思考块（原样返回）；
- `false`：关闭思考模式——服务端在用户消息前加 `/no_think` 指令让模型跳过
  思考直接回答，并裁掉回复中残留的 `<think>…</think>` 块，返回干净答案。
  对简单问候等 prompt 可避免模型在思考阶段反复循环（此前“你好”在 greedy
  采样下曾循环到 2048 token 上限）。

状态面板展示内容（由 `/status` 提供，后台线程每 10s 采集一次）：

- 每张 RK182X 卡：产品型号 / 芯片 / 固件 / 健康（OK）/ 芯片温度 / NPU 频率 / DDR 剩余容量；
- 模型：名称、上下文（128K）、进程是否运行、运行时长、进程 RSS、活跃会话数、请求数、解码速度（约 32 tok/s，来自此前基准）；
- 主机（RK3588）：负载、CPU 核数、内存可用量、运行时长。

采集依赖 `sudo rknn-smi info -t <type>`（firefly 用户为 NOPASSWD sudo）。

> 说明：模型为推理型模型，回复可能包含 `<think>…</think>` 思考块，属正常现象。
> 网页右上角「思考模式」开关默认**关闭**（关闭思考、直接回答、干净输出）；勾选后恢复
> 思考（回复会包含 `<think>` 块）。

## 3. 服务实现方式

### 3.1 `--chat` 交互模式（改动点在 `rknn_multicard_demo`）

在官方多卡 demo 的 `main.cc` 中新增 `--chat` 模式：

- 进程启动后仍一次性完成两个 stage 的初始化（模型常驻，不随请求重载）；
- 进入循环：从 stdin 读取一条 prompt（**4 字节小端长度 + UTF-8 内容** 的二进制分帧，
  避免消息内换行破坏协议），执行 prefill + decode，输出本轮文本；
- 输出用固定标记分帧：`<<<READY>>>`（就绪）、`<<<BOT>>>` / `<<<EOT>>>`（回复起止）；
- 每轮结束调用 `rknn3_session_clear_kvcache(..., RKNN3_KVCACHE_CLEAR_ALL)` 清空
  kvcache，使下一轮从全新上下文开始。

关键改动（相对官方 `main.cc`）：

1. 新增全局 `g_chat_mode`、`CommandLineOptions::chat_mode`、`--chat` 参数解析与帮助；
2. 把原来一次性执行的 prefill/decode 抽成 `run_one_turn()` lambda，非 chat 模式行为不变；
3. chat 模式进入循环：读 stdin 分帧 → 打印 `<<<BOT>>>` → `run_one_turn()` → 打印
   `<<<EOT>>>` → 清 kvcache；读到 EOF 退出。

修改后源码见本地 `work/multicard_main.cc`，板端已覆盖并重新编译：

```bash
# 板端编译（已在 2026-10-20 执行成功）
ssh firefly@10.29.0.75 \
  'cd /userdata/rknn3-model-zoo/build/build_rknn_multicard_demo_rk3588_linux_aarch64_Release && make && make install'
```

产物路径：`/userdata/rknn3-model-zoo/install/rk3588_linux_aarch64/rknn_multicard_demo/rknn_multicard_demo`

### 3.2 `chat_server.py`（HTTP 桥接，纯标准库）

`chat_server.py` 只依赖 Python 标准库（`http.server`、`subprocess`、`struct`、`threading`）：

- 启动 `rknn_multicard_demo --chat --predict 2048 -c 131072` 并等待 `<<<READY>>>`；
- 维护按 `session` 区分的对话历史（内存态）；
- 每轮把完整历史拼成 Qwen chat 模板，一次性下发（无状态逐轮推理 → 多轮记忆）；
- 历史超预算（`MAX_HISTORY_CHARS=100000`）时从最旧整轮丢弃，避免逼近 128K 触发 OOM；
- 用一把锁串行化所有推理请求（单并发），保证 Runtime 安全。

Qwen chat 模板（与板上 `prompt.txt` 一致）：

```text
<|im_start|>user\n{消息}<|im_end|>\n<|im_start|>assistant\n{回复}<|im_end|>\n …
```

## 4. 关键参数

| 参数 | 值 | 说明 |
|---|---|---|
| `-c` / 上下文 | `131072` | 必须与当前 128K 版 `.rknn` 内烘焙的 kvcache 匹配 |
| `--predict` | `2048` | 单轮最大生成 token |
| `--stage-count` | `2` | 双段流水线 |
| `--bucket-size` | `128` | 与转换时一致 |
| `--core-mask` | `0xff` | 协处理器核心掩码 |
| `--rope-tensor` | `…_seg0.safetensors` | 外部 RoPE 缓存 |

## 5. 启动 / 停止 / 重启

板上脚本：`/userdata/models/qwen3.5-9b/start_chat_server.sh`（幂等，先停旧再启新）。

```bash
ssh firefly@10.29.0.75
cd /userdata/models/qwen3.5-9b
./start_chat_server.sh 8080        # 启动/重启，日志 chat_server.log
tail -f chat_server.log            # 观察日志
pgrep -af chat_server.py           # 确认进程
```

手动停止：

```bash
ssh firefly@10.29.0.75 'pkill -f chat_server.py; pkill -f "rknn_multicard_demo.*--chat"'
```

> 注意：当前服务由 `nohup` + `setsid` 以独立进程运行，**未配置 systemd / 开机自启**。
> 需要开机自启时，可参照 `09-http-service.md` 第 9 节编写 systemd 单元，或把
> `start_chat_server.sh` 加入 `rc.local`。

## 6. 落盘清单（代码与文档均已持久化）

板端（`10.29.0.75`）：

| 文件 | 说明 |
|---|---|
| `/userdata/models/qwen3.5-9b/chat_server.py` | HTTP 桥接服务 |
| `/userdata/models/qwen3.5-9b/start_chat_server.sh` | 启停脚本 |
| `/userdata/models/qwen3.5-9b/run-smoke.sh` | 单次冒烟测试脚本 |
| `/userdata/models/qwen3.5-9b/run-ctx-test.sh` | 上下文容量测试脚本 |
| `/userdata/models/qwen3.5-9b/prompt.txt` | chat 模板样例 |
| `/userdata/rknn3-model-zoo/examples/multicard/cpp/main.cc` | 已改 `--chat` 的源码 |
| `/userdata/rknn3-model-zoo/install/.../rknn_multicard_demo` | 已编译二进制 |

本地（本机 `PROJECT_ROOT=/home/user/firefly-llm`）：

| 文件 | 说明 |
|---|---|
| `work/multicard_main.cc` | `--chat` 修改后的 demo 源码副本 |
| `work/chat_server.py` | 服务源码副本 |
| `work/start_chat_server.sh` | 启停脚本副本 |
| `work/run-smoke.sh` / `work/run-ctx-test.sh` / `work/prompt.txt` | 板端脚本与模板副本 |
| `doc/qwen3.5-9b-deployment/11-chat-service-implemented.md` | 本文件 |

## 7. 上下文容量结论（实测，2026-10-17）

- 实测最大上下文 **128K（131072 token）**；140K/144K 在 session init 即 OOM。
- kvcache 随 token 线性增长约 18 KB/token；128K 时较紧的卡（seg1）剩余约 328 MB。
- **OOM 会击穿 RK182X 设备**（`rknn-smi` 显示 `Chip Count 0` / `Health NA`），
  恢复方法见下。

设备异常恢复（OOM 导致卡掉线时）：

```bash
sudo rknn-smi reset -t hw -d <0|1>      # 硬件复位（可能把设备从 PCIe 总线摘除）
echo 1 | sudo tee /sys/bus/pci/rescan    # 重新扫描 PCIe
# 若仍未恢复，整板重启最干净（可同时恢复两张卡）
sudo reboot
```

## 8. 安全约束（必须遵守）

- 不把 SSH 密码、GitHub Token、魔搭 Token、业务密钥写进任何脚本或文档。
- 校准集不得包含密码、密钥或真实敏感数据。
- 当前服务监听 `0.0.0.0:8080` 且**无鉴权**，仅限内网使用，不得暴露公网；
  如需跨网段访问，加反向代理 + TLS + Token，并保持服务只监听 `127.0.0.1`。

## 9. 遗留与后续

- 未实现流式输出（当前整轮返回）；如需流式，可让 demo 的 `result_callback` 逐 token
  走额外管道或套接字，再桥接到 SSE。
- 未做 OpenAI 兼容层、未做 systemd 自启、未做多并发与队列（当前单并发串行）。
- `<think>` 思考块已支持通过 `thinking=false` / 网页开关关闭（加 `/no_think` 并裁剪）。
