# Qwen3.5-9B 在 Firefly 双 RK182X 开发板上的部署方案（草案）

## 1. 目标

在当前 Firefly AIBOX-PRO 开发板上部署 `Qwen/Qwen3.5-9B` 文本模型，优先实现：

- 双 RK182X 协处理器分段推理；
- 中文对话与基础推理；
- 4K token 上下文；
- 可重复部署、可测试、可回滚；
- 后续可封装为局域网 HTTP 服务。

首期仅覆盖文本模型，不包含图像、视频等多模态输入。

## 2. 已确认的设备现状

| 项目 | 当前状态 |
|---|---|
| 主机 SoC | Rockchip RK3588，8 核 ARM64 |
| 主机内存 | 16 GiB，当前可用约 14 GiB |
| 存储 | 约 233 GiB eMMC，`/userdata` 可用约 210 GiB |
| AI 协处理器 | 2 个 PCIe RK182X 设备 |
| 协处理器固件 | 当前加载 `rknn3_rk1820_m2.img`，按 2×RK1820 评估 |
| 当前 RKNN3 软件 | `firefly-rknpu3 1.0.4-1`、`rkllm3-server 1.0.4` |
| 操作系统 | Debian 12，Linux 6.1.118，aarch64 |
| 网络 | `eth0`：`10.29.0.75/16` |

Rockchip 官方方案要求 Qwen3.5-9B 使用 2 张 RK182X 卡，当前硬件拓扑满足要求。主要缺口是板端 RKNN3 版本和模型转换产物。

## 3. 推荐技术路线

```text
Qwen3.5-9B 原始模型
        │
        │ 在带 NVIDIA CUDA GPU 的 x86 工作站转换
        ▼
W4A16/group32 量化 + 2 段 ONNX
        │
        ▼
2 段 RKNN3 模型 + 权重 + tokenizer + embedding + RoPE cache
        │
        │ 复制到 /userdata
        ▼
RK3588 主机调度 2×RK182X Pipeline 推理
        │
        ├── 第一阶段：官方 rknn_multicard_demo 验证
        └── 第二阶段：封装 HTTP/OpenAI 兼容接口
```

### 3.1 量化策略

采用官方 Qwen3.5 多卡示例的默认配置：

- Transformer 权重：`W4A16 / group32`；
- `lm_head`：按 `W6A16 / group32` 估算和切分；
- `norm`：FP16；
- KV Cache：`Int4_to_F16`；
- 分段数：2；
- 每个 segment 部署到一个 RK182X 设备。

9B 模型的 BF16 权重约 18 GB，未包含 KV Cache、embedding 和运行时开销，无法在本设备上按未量化方式部署，因此量化是必要条件。

### 3.2 上下文策略

首期固定为 **4096 tokens**：

```python
kvcache_buffer_len = 4 * 1024
max_position_embeddings = 4 * 1024
kvcache_dtype = "Int4_to_F16"
```

注意：4096 是总上下文窗口，历史消息、当前输入和模型输出共同占用。暂不承诺 8K；完成 4K 稳定性验证后，再根据每段的 `model_report.html` 和实际内存余量尝试 6K/8K rebuild。

## 4. 实施阶段

## 阶段 A：准备与版本升级

### A.1 在板端记录当前状态

升级前保存以下信息：

```bash
dpkg -l | grep -E 'rknn|rkllm|firefly-rknpu'
rkllm3-server --help | head
lspci -nn
systemctl status rknn3.service
journalctl -u rknn3.service -b --no-pager
```

同时备份现有 RKNN3 软件包、固件和服务配置，确保升级失败时可恢复 1.0.4。

### A.2 升级 RKNN3

目标版本：与 Rockchip RKNN3 Toolkit、Runtime 和 Model Zoo **V1.1.0** 对齐。

升级原则：

1. 优先使用 Firefly 针对本板型发布的软件包与固件；
2. Toolkit、模型转换脚本、板端 Runtime、固件尽量使用同一版本；
3. 不直接混用 1.0.4 Runtime 和 1.1.0 转换模型；
4. 每次只升级一组组件，并保留旧包以便回滚。

升级后验证：

```bash
systemctl restart rknn3.service
systemctl --no-pager --full status rknn3.service
lspci -nn | grep 182a
journalctl -u rknn3.service -b --no-pager | tail -100
rkllm3-server --help | head
```

验收条件：服务正常启动、两个 RK182X 设备均被识别、日志无固件下载失败或设备初始化失败。

## 阶段 B：准备模型转换工作站

模型转换不建议直接在开发板上执行。准备一台 x86_64 Linux + NVIDIA CUDA 工作站。

建议资源（工程余量估算，非官方最低值）：

- NVIDIA GPU 显存：至少 24 GB；
- 主机内存：至少 64 GB；
- 可用磁盘：至少 100 GB；
- Python 独立虚拟环境或官方 Docker 环境。

Qwen3.5 官方示例依赖版本：

```text
torch            2.7.0
transformers     5.3.0
onnx             1.18.0
onnxruntime      1.22.1
```

准备同版本的以下仓库：

- `airockchip/rknn3-toolkit` V1.1.0；
- `airockchip/rknn3-model-zoo` V1.1.0；
- `Qwen/Qwen3.5-9B` 原始模型。

## 阶段 C：校准与双段模型转换

### C.1 准备校准集

准备 20–128 条贴近实际业务的输入，包含：

- 中文问答；
- 计划使用的 system prompt；
- 长短不同的上下文；
- 若需要 function calling，则加入对应工具定义和调用样本；
- 专业领域常见术语与格式。

校准集不得包含密码、密钥或真实敏感数据。

### C.2 导出双段 ONNX

在 Model Zoo 的 Qwen3.5 多卡目录中执行，路径按实际环境调整：

```bash
cd examples/multicard/python/qwen3_5

python export_llm_segment.py \
  --model_path /models/Qwen3.5-9B \
  --export_llm_path ../../model/llm_qwen/Qwen3.5-9B-llm.onnx \
  --quant \
  --cali_dataset /data/qwen35_calibration.json \
  --multi_segment \
  --num_segments 2
```

### C.3 导出 RKNN3 模型

先检查 `export_rknn_segment.py` 中配置为：

```python
kvcache_buffer_len = 4 * 1024
max_position_embeddings = 4 * 1024
kvcache_dtype = "Int4_to_F16"
quantized_dtype = "w4a16"
quantized_method = "group32"
```

执行：

```bash
python export_rknn_segment.py \
  --multi_segment \
  --num_segments 2 \
  --platform rk1820
```

预期产物：

```text
Qwen3.5-9B-llm_seg0.rknn
Qwen3.5-9B-llm_seg0.weight
Qwen3.5-9B-llm_seg1.rknn
Qwen3.5-9B-llm_seg1.weight
Qwen3.5-9B-llm.tokenizer.gguf
Qwen3.5-9B-llm.embed.bin
Qwen3.5-9B-llm_seg0.safetensors
```

保存每个 segment 生成的 `model_report.html`，重点检查 `weights`、`kvcache`、`internal` 和 `total_size`，确保单卡内存有安全余量。

## 阶段 D：部署到开发板

建议目录：

```text
/userdata/models/qwen3.5-9b/
├── Qwen3.5-9B-llm_seg0.rknn
├── Qwen3.5-9B-llm_seg0.weight
├── Qwen3.5-9B-llm_seg1.rknn
├── Qwen3.5-9B-llm_seg1.weight
├── Qwen3.5-9B-llm.tokenizer.gguf
├── Qwen3.5-9B-llm.embed.bin
└── Qwen3.5-9B-llm_seg0.safetensors
```

传输完成后生成校验文件：

```bash
cd /userdata/models/qwen3.5-9b
sha256sum * > SHA256SUMS
sha256sum -c SHA256SUMS
```

首期使用官方 `rknn_multicard_demo`，不要先假定单模型参数形式的 `rkllm3-server` 已支持双段模型。

参考启动方式：

```bash
taskset f0 ./rknn_multicard_demo \
  --model /userdata/models/qwen3.5-9b/Qwen3.5-9B-llm_seg0.rknn \
  --weight /userdata/models/qwen3.5-9b/Qwen3.5-9B-llm_seg0.weight \
  --vocab /userdata/models/qwen3.5-9b/Qwen3.5-9B-llm.tokenizer.gguf \
  --embed /userdata/models/qwen3.5-9b/Qwen3.5-9B-llm.embed.bin \
  --rope-tensor /userdata/models/qwen3.5-9b/Qwen3.5-9B-llm_seg0.safetensors \
  --ctx-size 4096 \
  --core-mask 0xff \
  --stage-count 2 \
  --bucket-size 128 \
  --predict 128 \
  --prompt '<|im_start|>user\n你好，请简要介绍你自己。<|im_end|>\n<|im_start|>assistant\n'
```

## 阶段 E：验证与基准测试

### E.1 功能验证

至少覆盖：

1. 32、128、512、2048、接近 4096 token 的输入；
2. 中文问答、英文问答、代码、结构化 JSON；
3. thinking 开启和关闭；
4. 多轮对话；
5. EOS 正常停止；
6. 连续运行和重复初始化；
7. 超长输入的明确报错或截断行为。

### E.2 性能指标

记录但不预设未经验证的 tokens/s 承诺：

- 模型加载时间；
- 首 token 延迟（TTFT）；
- Prefill tokens/s；
- Decode tokens/s；
- 128/512/2048/4096 token 输入下的耗时；
- 两张卡的利用率和内存；
- RK3588 主机内存、CPU、温度；
- 连续生成 20–30 分钟时的稳定性和温控降频情况。

### E.3 首期验收标准

- 两个 segment 分别成功加载到两个 RK182X；
- 4K 配置下无 OOM、无设备重启、无 runtime 崩溃；
- 中文输出可读，核心测试集质量可接受；
- 连续运行 30 分钟无错误；
- 模型进程退出后资源可正常释放；
- 重启 `rknn3.service` 后可再次正常加载模型；
- 完整记录实际 TTFT、Prefill 和 Decode 性能。

## 阶段 F：服务化

功能与性能验证通过后，再进行服务化：

1. 将多卡 C++ demo 封装为常驻进程；
2. 提供 `/health`、`/metrics`、`/v1/chat/completions`；
3. 默认限制单并发，避免多个 session 同时挤占两张卡；
4. 配置请求超时、最大输入长度、最大输出长度；
5. 使用 systemd 管理进程并设置失败重启；
6. 初期仅监听内网地址，按需要增加鉴权和反向代理。

建议首期限制：

```text
max_context_tokens = 4096
max_output_tokens  = 512
concurrency         = 1
request_timeout     = 600s
```

## 5. 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 1.0.4 与 1.1.0 组件混用 | 模型加载失败、运行时崩溃 | Toolkit、Runtime、固件、Model Zoo 版本对齐 |
| Firefly 板端升级包不可用 | 无法启用 Qwen3.5 多卡 | 先向 Firefly 获取匹配板型的软件包，不盲刷通用固件 |
| 量化后精度下降 | 回答质量下降 | 使用业务校准集；必要时对敏感层采用混合位宽 |
| 4K 下单卡内存不足 | OOM 或初始化失败 | 检查 `model_report.html`；降低上下文或调整分段 |
| 两段负载不均衡 | 一张卡成为瓶颈 | 按官方权重估算切分，基于报告重新平衡 layer |
| 多卡 demo 无现成 API | 无法直接接入业务 | 先完成功能验证，再封装服务，不在首期同时改推理链路 |
| 长时间高温降频 | 性能波动 | 记录温度与频率，检查风扇策略和机箱散热 |
| 无官方 9B 双卡性能数据 | 无法提前承诺吞吐 | 用目标 prompt 做板端实测后再定 SLA |

## 6. 回滚方案

升级前保存：

- `firefly-rknpu3 1.0.4-1` 安装包或软件源版本；
- `/usr/lib/firmware/rknn3_rk1820.img`；
- `/opt/firefly-rknpu3/firmware/`；
- `rknn3.service` 单元和相关脚本；
- 当前包清单与启动日志。

若升级后设备无法初始化：

1. 停止 Qwen 服务与 `rknn3.service`；
2. 恢复旧 runtime、固件和服务文件；
3. 重新加载固件或重启开发板；
4. 验证两个 PCIe 设备和原有 RKNN 示例；
5. 保留失败日志供后续定位。

## 7. 推荐执行顺序

1. 获取适配当前 Firefly 板型的 RKNN3 V1.1.0 板端包；
2. 完成升级和双卡识别验证；
3. 在 CUDA 工作站完成 4K、W4A16、双 segment 转换；
4. 部署到 `/userdata/models/qwen3.5-9b`；
5. 跑通官方多卡 demo；
6. 完成功能、质量、性能和稳定性测试；
7. 根据实测数据决定是否尝试 8K；
8. 最后再封装 HTTP 服务。

## 8. 参考资料

- [RKNN3 Model Zoo：Qwen3.5-9B 双卡部署](https://github.com/airockchip/rknn3-model-zoo/blob/main/README_CN.md)
- [Qwen3.5 RKNN3 转换说明](https://github.com/airockchip/rknn3-model-zoo/blob/main/examples/Qwen3_5/README.md)
- [RKNN3 多卡 Demo 说明](https://github.com/airockchip/rknn3-model-zoo/blob/main/examples/multicard/README.md)
- [RKNN3 Toolkit Changelog](https://github.com/airockchip/rknn3-toolkit/blob/main/CHANGELOG.md)
- [Qwen3.5-9B 官方模型](https://huggingface.co/Qwen/Qwen3.5-9B)

## 9. 详细实施文档

本方案已拆分为逐步执行手册，入口见：

- [Qwen3.5-9B 双 RK182X 部署实施手册](qwen3.5-9b-deployment/README.md)

手册包含板端备份、RKNN3 升级、转换环境、校准集、双段转换、板端部署、冒烟测试、验收、HTTP 服务化以及上下文扩展与回滚共 10 个步骤。
