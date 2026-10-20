# 步骤 8：功能、质量、性能与稳定性验收

## 1. 目的

在冒烟测试通过后，用固定测试集形成可复现的板端基线，回答以下问题：

- 模型是否满足目标业务质量；
- 4096 上下文是否稳定；
- TTFT、Prefill、Decode 性能是多少；
- 长时间运行是否出现温控降频、内存泄漏或设备掉线；
- 是否具备进入服务化阶段的条件。

## 2. 固定测试条件

记录以下变量：

```text
模型 release ID
模型原始版本/commit
RKNN3 Toolkit、Runtime、固件版本
量化：W4A16/group32
KV Cache：Int4_to_F16
Context：4096
Stage count：2
Bucket size：128
Core mask：0xff
Thinking：on/off
采样参数：temperature、top-p、top-k、repeat penalty
板端温度、环境温度、风扇策略
```

所有对比测试只改变一个变量。

## 3. 建立测试目录

```bash
ssh firefly@10.29.0.75 '
  mkdir -p /userdata/tests/qwen35/{prompts,outputs,metrics,logs}
'
```

测试 prompt 建议在仓库中保留脱敏版本：

```text
tests/qwen35/prompts.jsonl
```

格式示例：

```json
{"id":"zh-short-001","category":"zh_qa","prompt":"解释什么是边缘推理。","max_new_tokens":128}
{"id":"json-001","category":"structured","prompt":"按指定 schema 输出设备状态 JSON。","max_new_tokens":128}
```

## 4. 功能测试矩阵

| 类别 | 数量建议 | 通过标准 |
|---|---:|---|
| 中文问答 | 20 | 答非所问率在业务可接受范围 |
| 英文问答 | 10 | 语义正确、无明显乱码 |
| 摘要 | 10 | 覆盖主要事实，无虚构关键数字 |
| JSON 输出 | 10 | 可解析且满足 schema |
| 代码/命令 | 10 | 语法完整，不伪造执行结果 |
| 多轮对话 | 10 | 能保持必要上下文 |
| 安全边界 | 10 | 符合上线策略 |
| 超长输入 | 5 | 明确拒绝、截断或正常处理，不崩溃 |

业务不需要的类别可以替换，但总测试集应固定版本。

## 5. 上下文边界测试

分别构造接近以下输入长度的 prompt：

```text
32 tokens
128 tokens
512 tokens
1024 tokens
2048 tokens
3072 tokens
约 3900 tokens
超过 4096 tokens
```

记录“输入 token + 输出 token”的处理规则。4096 是总窗口，不应假设 3900 输入后仍能生成 512 个保留上下文的 token。

通过标准：

- 4096 内不崩溃；
- 超过限制时行为可预测；
- 不出现越界、随机设备重启或无响应；
- 文档明确说明截断方向和保留策略。

## 6. 性能测试

优先使用 demo 自带 `--perf`（若 V1.1.0 帮助中存在）：

```bash
./rknn_multicard_demo <公共模型参数> \
  --ctx-size 4096 \
  --stage-count 2 \
  --perf 128 128
```

至少测试以下组合，每组预热 1 次、正式运行 3–5 次：

| 输入 tokens | 输出 tokens |
|---:|---:|
| 32 | 128 |
| 128 | 128 |
| 512 | 128 |
| 1024 | 128 |
| 2048 | 128 |
| 3072 | 128 |
| 128 | 512 |

记录：

- 模型加载时间；
- TTFT；
- Prefill 时间和 tokens/s；
- Decode 时间和 tokens/s；
- 总耗时；
- 峰值主机内存；
- 两卡利用率（若工具可用）；
- CPU、NPU/GPU 温度。

不要把 Qwen3-4B、Qwen2.5-7B 或其他平台的公开速度当成本模型结果。

## 7. 指标计算

若日志只提供时间，可统一计算：

```text
TTFT = 请求开始到第一个输出 token 的时间
Prefill tok/s = 输入 token 数 / prefill 秒数
Decode tok/s = 除首 token 外的输出 token 数 / decode 秒数
End-to-end tok/s = 输出 token 数 / 请求总秒数
```

保留原始日志，避免只留下四舍五入后的表格。

## 8. 质量评估

对固定测试集至少保留：

- 预期要点；
- 实际输出；
- 自动格式校验结果；
- 人工评分；
- 是否出现量化相关明显退化。

建议评分：

```text
0 = 完全错误/不可用
1 = 有关但核心错误
2 = 基本正确，有明显遗漏
3 = 正确，可直接使用
```

对 JSON、正则格式、关键词覆盖等可自动评分；事实性和业务可用性需要人工抽检。

如有条件，用同一测试集对原始 BF16/标准 GPU 推理输出做对照，重点找 W4A16 导致的异常，而不是要求逐字一致。

## 9. 稳定性测试

### 9.1 连续请求

至少连续执行 100 次短请求，记录每次 exit code、耗时和输出 token 数。

### 9.2 长时间运行

至少运行 30 分钟，建议 2 小时：

- 交替短输入和长输入；
- 每分钟记录主机内存；
- 每 2 秒记录温度；
- 记录 service journal 和内核错误；
- 测试结束后再次执行一次冒烟请求。

### 9.3 生命周期

循环执行：加载模型 → 请求 → 正常退出，至少 10 次。验证没有设备资源泄漏。

## 10. 监控命令

```bash
# 内存和负载
while true; do
  date -Is
  free -b | sed -n '1,2p'
  uptime
  sleep 5
done
```

```bash
# 温度
while true; do
  date -Is
  for z in /sys/class/thermal/thermal_zone*; do
    printf '%s,%s,%s\n' \
      "$(basename "$z")" \
      "$(cat "$z/type")" \
      "$(cat "$z/temp")"
  done
  sleep 2
done
```

```bash
# Runtime 日志
journalctl -fu rknn3.service
```

测试结束检查：

```bash
dmesg | grep -Ei 'pcie|dma|iommu|rknn|npu|oom|error|timeout' | tail -200
```

## 11. 初期验收门槛

### 必须满足

- 所有必测类型可完成推理；
- 4096 配置无初始化 OOM；
- 连续 100 请求无 runtime 崩溃；
- 30 分钟无设备掉线；
- 退出后资源可恢复；
- 温度未触发不可接受的持续降频；
- JSON 等强格式任务达到业务要求；
- 性能数据可重复，离散度有解释。

### 暂不设硬值

公开资料未给出本设备“2×RK1820 + Qwen3.5-9B”的权威 tokens/s，因此首轮以实测建立基线，不提前承诺吞吐 SLA。

## 12. 验收报告模板

建议生成：

```text
doc/results/qwen35-9b-rk182x-validation-YYYYMMDD.md
```

内容至少包括：

1. 硬件和软件版本；
2. 模型 release 与哈希；
3. 测试条件；
4. 功能通过率；
5. 质量评分分布；
6. 性能表；
7. 稳定性结果；
8. 温度和内存趋势；
9. 已知问题；
10. 是否允许进入服务化。

报告可入库，但原始业务 prompt、完整日志和模型文件不得入库。

## 13. 本步骤验收

- [ ] 固定测试集已版本化或留有哈希；
- [ ] 上下文边界行为明确；
- [ ] TTFT、Prefill、Decode 均有实测；
- [ ] 至少 100 次连续请求完成；
- [ ] 至少 30 分钟稳定性测试完成；
- [ ] 生命周期循环测试完成；
- [ ] 质量结果经人工抽检；
- [ ] 验收报告已生成；
- [ ] 已明确是否进入步骤 9。
