# 步骤 7：Qwen3.5-9B 双卡冒烟运行

## 1. 目的

使用 Rockchip 官方 `rknn_multicard_demo` 首次加载两个 segment，验证模型、Runtime、两个 RK182X 设备和外置 RoPE cache 能组成完整推理链路。

首轮只验证单请求、短输入和短输出，不立即启动 HTTP 服务，也不做并发测试。

## 2. 前置条件

- 板端 RKNN3 V1.1.0 兼容环境已通过步骤 2；
- 模型 release 已通过步骤 6 的 SHA-256 校验；
- `current` 指向 4K W4A16 release；
- 两个 RK182X 设备均在线；
- 当前没有其他 NPU 推理进程。

## 3. 编译官方多卡 Demo

在转换/编译工作站的 Model Zoo 根目录执行：

```bash
export PROJECT_ROOT=/home/user/firefly-llm
export MODEL_ZOO="$PROJECT_ROOT/vendor/rknn3-model-zoo"
cd "$MODEL_ZOO"

./build-linux.sh -t rk3588 -a aarch64 -d multicard \
  2>&1 | tee "$PROJECT_ROOT/logs/build-multicard-demo.log"
```

如果脚本要求交叉编译器：

```bash
export GCC_COMPILER=/path/to/aarch64-linux-gnu
```

具体路径按 Model Zoo V1.1.0 README 设置。不要用宿主机 x86 编译器生成板端二进制。

确认产物架构：

```bash
file install/rk3588_linux_aarch64/rknn_multicard_demo/rknn_multicard_demo
```

期望包含 `ELF 64-bit ... ARM aarch64`。

## 4. 部署 Demo

```bash
rsync -avP \
  "$MODEL_ZOO/install/rk3588_linux_aarch64/rknn_multicard_demo/" \
  firefly@10.29.0.75:/userdata/apps/rknn_multicard_demo-v1.1.0/
```

在板端创建稳定链接：

```bash
ssh firefly@10.29.0.75 '
  mkdir -p /userdata/apps
  cd /userdata/apps
  ln -sfn rknn_multicard_demo-v1.1.0 rknn_multicard_demo
  chmod +x rknn_multicard_demo-v1.1.0/rknn_multicard_demo
'
```

## 5. 运行前状态快照

```bash
ssh firefly@10.29.0.75 '
  mkdir -p /userdata/logs/qwen35
  date -Is
  free -h
  df -h /userdata
  lspci -nn | grep -i 1d87:182a
  systemctl is-active rknn3.service
  ps -ef | grep -E "[r]knn|[r]kllm"
' | tee pre-smoke.txt
```

若看到其他模型进程，先正常停止，避免占用设备内存。

## 6. 确认命令行参数

板端执行：

```bash
cd /userdata/apps/rknn_multicard_demo
export LD_LIBRARY_PATH="$PWD/lib:${LD_LIBRARY_PATH:-}"
./rknn_multicard_demo --help | tee /userdata/logs/qwen35/demo-help.txt
```

确认存在：

- `--stage-count`；
- `--ctx-size`；
- `--rope-tensor`；
- `--bucket-size`；
- `--predict`；
- 可选的 `--device-id`、`--perf`。

如果参数与本文不同，以当前 V1.1.0 demo 帮助为准并更新运行脚本。

## 7. 首次加载和短对话

在板端执行：

```bash
cd /userdata/apps/rknn_multicard_demo
export LD_LIBRARY_PATH="$PWD/lib:${LD_LIBRARY_PATH:-}"
export MODEL=/userdata/models/qwen3.5-9b/current
export LOG=/userdata/logs/qwen35/smoke-$(date +%Y%m%d-%H%M%S).log

set -o pipefail
taskset f0 ./rknn_multicard_demo \
  --model "$MODEL/Qwen3.5-9B-llm_seg0.rknn" \
  --weight "$MODEL/Qwen3.5-9B-llm_seg0.weight" \
  --vocab "$MODEL/Qwen3.5-9B-llm.tokenizer.gguf" \
  --embed "$MODEL/Qwen3.5-9B-llm.embed.bin" \
  --rope-tensor "$MODEL/Qwen3.5-9B-llm_seg0.safetensors" \
  --ctx-size 4096 \
  --core-mask 0xff \
  --stage-count 2 \
  --bucket-size 128 \
  --predict 128 \
  --prompt $'<|im_start|>user\n请用三句话介绍边缘端大模型推理。<|im_end|>\n<|im_start|>assistant\n' \
  2>&1 | tee "$LOG"

status=${PIPESTATUS[0]}
echo "exit_code=$status" | tee -a "$LOG"
exit "$status"
```

首轮不指定 `--device-id`，优先验证自动发现。如果设备顺序错误，再使用 `--help` 给出的格式显式指定两个设备。

## 8. 运行时并行监控

另一个 SSH 会话执行：

```bash
while true; do
  date -Is
  free -h | sed -n '1,2p'
  for z in /sys/class/thermal/thermal_zone*; do
    printf '%s %s %s\n' \
      "$(basename "$z")" \
      "$(cat "$z/type" 2>/dev/null)" \
      "$(cat "$z/temp" 2>/dev/null)"
  done
  echo '---'
  sleep 2
done | tee /userdata/logs/qwen35/smoke-monitor.log
```

如新版 `rknn-smi` 能输出利用率，可同步采集，但不要因其无输出中断测试。

## 9. 成功判定

日志应显示：

- 自动找到至少 2 个设备；
- seg0 和 seg1 均初始化成功；
- 模型、权重、embedding、tokenizer、RoPE cache 均加载成功；
- 完成 prefill；
- 连续输出 token；
- 正常遇到 EOS 或达到 128 tokens；
- 进程 exit code 为 0；
- 退出后再次运行仍可成功。

输出内容需基本连贯，但冒烟阶段不以回答质量作为唯一标准。

## 10. 第二次加载验证

第一次退出后立刻重复一次短请求：

```bash
# 复用第 7 节命令，把 prompt 改成：
# “输出严格 JSON：{"status":"ok"}，不要添加其他文字。”
```

目的是确认资源释放完整。若第一次成功、第二次加载失败，应视为 Runtime 生命周期问题，不进入正式验收。

## 11. 常见问题定位

### 找不到 seg1

- 文件名必须使用 `_seg0` / `_seg1` 后缀；
- demo 通常从 seg0 自动推导 seg1；
- 检查两个文件位于同一目录且大小正确。

### RoPE 输入缺失

- Qwen3.5 多卡方案要求 `--rope-tensor`；
- 使用 seg0 生成的 `.safetensors`；
- 两段生成的 RoPE 文件应内容相同，可比较 SHA-256。

### 设备数量不足

- `lspci` 检查两个设备；
- 检查两个 transfer proxy；
- 查看 `journalctl -u rknn3.service -b`；
- 不要把 `--stage-count` 临时降为 1，9B 官方方案要求 2 卡。

### 初始化 OOM

- 核对确实是 W4A16、4K、INT4 KV Cache；
- 检查 model report；
- 停止其他 NPU 任务；
- 不要先尝试缩小输出长度解决模型初始化 OOM，因为权重和 KV 配置才是主要因素。

### 运行崩溃或 PCIe 错误

- 保存完整 stdout/stderr、service journal 和 `dmesg`；
- 重启 `rknn3.service` 后只做一次重试；
- 重复失败则切回旧模型或旧 Runtime，停止测试。

## 12. 结果归档

```bash
ssh firefly@10.29.0.75 '
  cd /userdata/logs/qwen35
  sha256sum smoke-*.log smoke-monitor.log > smoke-SHA256SUMS
'

rsync -avP firefly@10.29.0.75:/userdata/logs/qwen35/ \
  /home/user/firefly-llm/logs/board-smoke/
```

`logs/` 应被 `.gitignore` 忽略；最终只把脱敏后的摘要报告提交仓库。

## 13. 本步骤验收

- [ ] demo 为 aarch64 且与 Runtime 版本匹配；
- [ ] 两个 segment 均加载；
- [ ] RoPE cache 正常；
- [ ] 4K 配置初始化成功；
- [ ] 能生成至少一条连贯回答；
- [ ] 退出码为 0；
- [ ] 连续两次加载均成功；
- [ ] 无设备掉线、OOM 或 runtime 崩溃；
- [ ] 日志与监控数据已归档。
