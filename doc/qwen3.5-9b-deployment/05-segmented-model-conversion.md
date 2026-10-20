# 步骤 5：Qwen3.5-9B W4A16 双段模型转换

## 1. 目的

把原始 `Qwen/Qwen3.5-9B` 转换为 2 个 RKNN3 segment，使用 W4A16/group32 权重量化和 INT4 KV Cache，目标上下文 4096 tokens。

## 2. 前置条件

- 步骤 3 的 CUDA 转换环境通过验收；
- 步骤 4 的校准集通过验收；
- 原始模型完整；
- RKNN3 Toolkit 与 Model Zoo 均为 V1.1.0 对齐版本；
- 至少 100 GiB 可用磁盘；
- 当前没有其他 GPU 任务占用大量显存。

## 3. 设置变量

```bash
export PROJECT_ROOT=/home/user/firefly-llm
export ORIGINAL_MODEL="$PROJECT_ROOT/models/Qwen3.5-9B"
export MODEL_ZOO="$PROJECT_ROOT/vendor/rknn3-model-zoo"
export CALIBRATION_JSON="$PROJECT_ROOT/data/calibration/private/qwen35-9b.json"
export RUN_ID="qwen35-9b-$(date +%Y%m%d-%H%M%S)"
export RUN_DIR="$PROJECT_ROOT/work/$RUN_ID"
export LOG_DIR="$PROJECT_ROOT/logs/$RUN_ID"
mkdir -p "$RUN_DIR" "$LOG_DIR"
source "$PROJECT_ROOT/.venv-rknn3/bin/activate"
```

如果转换在另一台工作站，按实际路径修改。

## 4. 转换前强制检查

```bash
python - <<'PY'
import os, torch
model = os.environ['ORIGINAL_MODEL']
cal = os.environ['CALIBRATION_JSON']
assert os.path.isfile(os.path.join(model, 'config.json'))
assert os.path.isfile(os.path.join(model, 'model.safetensors.index.json'))
assert os.path.isfile(cal)
assert torch.cuda.is_available(), 'CUDA unavailable; GRQ would be skipped'
p = torch.cuda.get_device_properties(0)
print('GPU:', p.name)
print('VRAM GiB:', p.total_memory / 1024**3)
assert p.total_memory >= 23 * 1024**3, 'Recommended VRAM is at least 24 GiB'
PY

df -h "$PROJECT_ROOT"
nvidia-smi
```

显存断言失败时不要删除断言继续跑；换用资源更高的主机。

## 5. 固化输入版本

```bash
{
  echo "run_id=$RUN_ID"
  echo "started_at=$(date -Is)"
  echo "original_model=$ORIGINAL_MODEL"
  echo "model_zoo_commit=$(git -C "$MODEL_ZOO" rev-parse HEAD)"
  echo "toolkit_commit=$(git -C "$PROJECT_ROOT/vendor/rknn3-toolkit" rev-parse HEAD)"
  echo "calibration_sha256=$(sha256sum "$CALIBRATION_JSON" | awk '{print $1}')"
  python -m pip freeze
} >"$LOG_DIR/environment.txt"
```

## 6. 检查并固定导出配置

目标文件：

```text
examples/multicard/python/qwen3_5/export_rknn_segment.py
```

确认 `_build_llm_config()` 为：

```python
llm_config['attention_config'][0]['kvcache_buffer_len'] = 4 * 1024
llm_config['attention_config'][0]['max_position_embeddings'] = 4 * 1024
llm_config['attention_config'][0]['kvcache_dtype'] = 'Int4_to_F16'
llm_config['attention_config'][0]['position_embeddings_host_storage'] = True
```

并确认 `rknn.config()` 使用：

```python
quantized_dtype='w4a16'
quantized_algorithm='normal'
quantized_method='group32'
```

不要在首轮同时启用混合位宽、8K context 或自定义切分，先复现官方基线。

保存配置差异：

```bash
git -C "$MODEL_ZOO" diff \
  >"$LOG_DIR/model-zoo-config.diff"
```

## 7. 导出量化双段 ONNX

```bash
cd "$MODEL_ZOO/examples/multicard/python/qwen3_5"

python export_llm_segment.py \
  --model_path "$ORIGINAL_MODEL" \
  --export_llm_path "$RUN_DIR/Qwen3.5-9B-llm.onnx" \
  --quant \
  --cali_dataset "$CALIBRATION_JSON" \
  --multi_segment \
  --num_segments 2 \
  2>&1 | tee "$LOG_DIR/export-onnx.log"
```

另开终端监控：

```bash
watch -n 2 nvidia-smi
```

预期生成：

```text
$RUN_DIR/seg0/Qwen3.5-9B-llm_seg0.onnx
$RUN_DIR/seg1/Qwen3.5-9B-llm_seg1.onnx
$RUN_DIR/Qwen3.5-9B-llm.config.pkl
$RUN_DIR/Qwen3.5-9B-llm.tokenizer.gguf
$RUN_DIR/Qwen3.5-9B-llm.embed.bin
```

实际目录结构以 V1.1.0 脚本输出为准。若输出到脚本默认目录，应在下一步使用真实路径，不要手工复制漏掉外部权重。

## 8. 验证 ONNX 阶段

```bash
find "$RUN_DIR" -type f -printf '%p\t%s bytes\n' | sort \
  | tee "$LOG_DIR/onnx-files.txt"

grep -Ei 'error|failed|traceback|out of memory|nan' \
  "$LOG_DIR/export-onnx.log" || true
```

成功标准：

- 退出码为 0；
- 两个 segment 均存在；
- tokenizer、embedding、config 均存在；
- 日志没有 CUDA OOM、NaN 或被跳过的量化步骤；
- GRQ 确实加载了校准数据。

## 9. 导出 RKNN3 双段模型

```bash
cd "$MODEL_ZOO/examples/multicard/python/qwen3_5"

python export_rknn_segment.py \
  --onnx_path "$RUN_DIR/Qwen3.5-9B-llm.onnx" \
  --config "$RUN_DIR/Qwen3.5-9B-llm.config.pkl" \
  --rknn_path "$RUN_DIR/Qwen3.5-9B-llm.rknn" \
  --platform rk1820 \
  --multi_segment \
  --num_segments 2 \
  2>&1 | tee "$LOG_DIR/export-rknn.log"
```

确认脚本对两个 segment 均执行 `rknn.build(do_quantization=True)` 和 `export_rknn()`。

## 10. 收集转换产物

```bash
export ARTIFACT_DIR="$PROJECT_ROOT/artifacts/$RUN_ID"
mkdir -p "$ARTIFACT_DIR"

find "$RUN_DIR" -type f \( \
  -name '*.rknn' -o \
  -name '*.weight' -o \
  -name '*.gguf' -o \
  -name '*.bin' -o \
  -name '*.safetensors' \
\) -exec cp -a {} "$ARTIFACT_DIR/" \;
```

期望至少包括：

```text
Qwen3.5-9B-llm_seg0.rknn
Qwen3.5-9B-llm_seg0.weight
Qwen3.5-9B-llm_seg1.rknn
Qwen3.5-9B-llm_seg1.weight
Qwen3.5-9B-llm.tokenizer.gguf
Qwen3.5-9B-llm.embed.bin
Qwen3.5-9B-llm_seg0.safetensors
```

Qwen3.5 的外置 RoPE cache 必须存在。两个 segment 若各自产生相同 `.safetensors`，部署时保留一个并验证哈希一致。

## 11. 收集 model report

转换脚本通常在 `tmp_seg0/`、`tmp_seg1/` 生成 `model_report.html`：

```bash
find "$MODEL_ZOO/examples/multicard/python/qwen3_5" \
  -path '*tmp_seg*/model_report.html' \
  -exec cp --parents {} "$LOG_DIR/" \;
```

检查每段：

- `weights`；
- `kvcache`；
- `internal`；
- `total_size`；
- 是否超出单卡内存；
- 两段是否严重失衡。

没有 report 或 report 显示接近硬上限时，不部署到板端。

## 12. 生成发布清单

```bash
cd "$ARTIFACT_DIR"
sha256sum * > SHA256SUMS
sha256sum -c SHA256SUMS

cat > MANIFEST.txt <<EOF2
run_id=$RUN_ID
model=Qwen/Qwen3.5-9B
quantization=W4A16/group32
kv_cache=Int4_to_F16
context=4096
segments=2
target=rk1820
created_at=$(date -Is)
EOF2
```

将 `$LOG_DIR` 与 `$ARTIFACT_DIR` 一起归档，但 `artifacts/` 不进入 Git。

## 13. 常见失败

### CUDA OOM

- 换用更大显存 GPU；
- 关闭其他 GPU 进程；
- 不建议通过减少样本到失去代表性来勉强通过；
- 不要在 CUDA 不可用时继续，因为脚本可能跳过 GRQ。

### 主机内存不足

- 使用 64 GiB 或更多内存；
- 保证足够 swap 仅用于缓冲，不应依赖 swap 完成主要转换；
- 检查 ONNX 外部数据是否放在高速本地盘。

### RKNN build 失败

- 确认 Toolkit、Model Zoo、Runtime 版本匹配；
- 从干净的 `tmp` 目录重跑；
- 保留完整日志，不只保留最后几十行；
- 不使用 `--rebuild` 修复首次构建失败，首次必须完整成功。

### 两段内存不均衡

- 使用官方 layer 权重估算和默认切分；
- 检查最后一段的 W6 lm_head 占用；
- 必要时重新切分，但每次变更都要完整重建和重新验收。

## 14. 本步骤验收

- [ ] GRQ 校准实际执行；
- [ ] W4A16/group32 配置确认；
- [ ] INT4 KV Cache 和 4096 context 确认；
- [ ] 两个 segment 均成功生成；
- [ ] tokenizer、embedding、RoPE cache 齐全；
- [ ] 两份 model report 已审核；
- [ ] 各产物 SHA-256 校验通过；
- [ ] 环境、commit、校准集哈希和日志均已归档。
