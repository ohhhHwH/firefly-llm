# 13 · LLM（视觉版）双卡重转 + 板端部署尝试

> 承接 [12-vision-tower-conversion.md](./12-vision-tower-conversion.md)：视觉塔已转好（`vision.rknn` 7.2MB + `vision.weight` 300MB）。
> 本文记录 LLM 部分的 VL 重转（加 MRoPE）、下载到板端、以及部署运行尝试。

## 1. 关键结论（先说结论）

- Qwen3.5-9B 的 **LLM 权重文本/视觉完全共享**（视觉塔是独立模块）。LLM 走 VL 只需要在 RKNN 转换阶段多配 **MRoPE**，**ONNX 分段无需重新导出**，可直接复用纯文本那套 `work/seg0|seg1/*.onnx`。
- 复用文本 ONNX 的依据：
  - multicard 分段导出 `causal_qwen_3_5_llm_to_onnx_multi_segment()` 已经用
    `Qwen3_5SegmentWrapper` 把 `position_ids` 升维成 `[3, bs, seq]` 走 MRoPE（`export_llm_helper.py` 第 315-318 行）；
  - 输入名已是 **`input_embeds`**（不是 `input_ids`），与板端 VL demo 的
    `rknn3_llm_multimodal_tensor.name = "input_embeds"` 天然一致——图像 embedding 直接在 embedding 层拼接注入，正是 VL 需要的架构。
- 所以 LLM VL 重转 = 在 `export_rknn_segment.py` 的 `_build_llm_config()` 里加 3 行 MRoPE 配置，再跑一遍 rknn build，产物输出到**新目录** `work-vl/llm/`（**不覆盖** `work/` 文本权重）。

## 2. LLM VL 重转步骤

### 2.1 生成 VL 版转换脚本

在服务器 `examples/multicard/python/qwen3_5/` 下复制 `export_rknn_segment.py` 为
`export_rknn_segment_vl.py`，在 `_build_llm_config()` 里加：

```python
llm_config['attention_config'][0]['mrope_type'] = 'Qwen3.5'
llm_config['attention_config'][0]['mrope_section'] = [11, 11, 10]
llm_config['attention_config'][0]['mrope_new_id_name'] = 'mrope_id_input'
```

`mrope_section` 取自 `Qwen3.5-9B/config.json` 的 `rope_parameters.mrope_section`（与
`examples/Qwen3_5_VL/python/llm/export_rknn.py` 一致）。

### 2.2 运行（输出到 work-vl/llm/，不碰 work/）

```bash
cd /home/hyl/qwen3.5-9b/work-vl/llm
source /home/hyl/qwen3.5-9b/venv/bin/activate
python /home/hyl/qwen3.5-9b/examples/multicard/python/qwen3_5/export_rknn_segment_vl.py \
  --onnx_path /home/hyl/qwen3.5-9b/work/Qwen3.5-9B-llm.onnx \
  --config    /home/hyl/qwen3.5-9b/work/Qwen3.5-9B-llm.config.pkl \
  --rknn_path /home/hyl/qwen3.5-9b/work-vl/llm/Qwen3.5-9B-llm.rknn \
  --platform rk1820 --multi_segment --num_segments 2
```

复用文本 ONNX 分段 `work/seg0|seg1/Qwen3.5-9B-llm_seg0|seg1.onnx`，以及文本量化校准集
`work/Qwen3.5-9B-llm.config.pkl`。产物为 `work-vl/llm/Qwen3.5-9B-llm_seg0|seg1.rknn` +
`.weight` + `.safetensors`。

## 3. 遇到的问题与解决

| # | 问题 | 现象 | 解决 |
|---|---|---|---|
| 5 | `position_embeddings_host_storage` 与 MRoPE 冲突 | `rknn.config()` 报 `ValueError: 'position_embeddings_host_storage' cannot be used together with 'mrope_type, mrope_section, mrope_new_id_name' in attention_config` | 纯文本版为了 140K 上下文把 RoPE 缓存放到 host（`position_embeddings_host_storage=True`）；VL/MRoPE 不支持该模式，**删掉这行**，RoPE 回到片上 |
| 6 | 服务器磁盘满 | seg1 导出时报 `OSError: Not enough free space to write 25165824 bytes`（`df` 显示 `/` 已 100%） | 清理构建缓存腾空间：删 `work-vl/llm/tmp_seg0`、`work-vl/llm/tmp`、`work-vl/vision/*.onnx`（中间产物）及服务器根目录文本转换旧缓存 `tmp_seg0/tmp_seg1`，释放约 71GB 后重跑 seg1 |

> 说明 1：删除 `position_embeddings_host_storage` 后 RoPE 缓存改为片上，LLM 的 `.rknn` 从文本版的
> 23.9MB 增到 **60.5MB**（MRoPE + 片上 RoPE 计算图变大），且**不再产出 `.safetensors`**（RoPE 不再外置）。
> 部署 demo 时需据此判断是否还要加载 RoPE 缓存（`rope_cache_host_storage=false` 时不需要）。
>
> 说明 2：删除的 `tmp_seg0/tmp_seg1` 是服务器上文本转换的 build 缓存，仅用于 `--rebuild`；
> 文本 `.rknn/.weight` 都在 `work/` 内，**板端已部署的文本模型不受影响**。

## 4. 下载到板端（独立目录，不覆盖文本权重）

板端文本模型在 `/userdata/models/qwen3.5-9b/`，VL 产物放**新目录** `/userdata/models/qwen3.5-9b-vl/`：

| 文件 | 来源 | 用途 |
|---|---|---|
| `Qwen3.5-9B-vision.rknn` / `.weight` | `work-vl/vision/` | 视觉塔 |
| `Qwen3.5-9B-llm_seg0.rknn` / `.weight` / `.safetensors` | `work-vl/llm/` | LLM 段 0（VL/MRoPE） |
| `Qwen3.5-9B-llm_seg1.rknn` / `.weight` / `.safetensors` | `work-vl/llm/` | LLM 段 1（VL/MRoPE） |
| `Qwen3.5-9B-llm.tokenizer.gguf` / `.embed.bin` | `work/`（复用文本版，与 VL 相同） | 分词器 / 词表 embedding |

磁盘不是瓶颈（`/userdata` 196GB 空闲），约 5GB 增量。

## 5. 部署运行：真正的门槛是「双卡 VL C++ demo」

- 板端 `rknn3-model-zoo` 里有 `examples/Qwen3_5_VL/`（**单卡** VL demo，示例用 0.8B）和
  `examples/multicard/`（**双卡纯文本** demo）。**没有现成的「双卡 + VL」demo**。
- 两条 demo 的输入路径不同：
  - 单卡 VL：`RKNN3_LLM_INPUT_MULTIMODAL` + `rknn3_llm_multimodal_tensor`（运行时负责 image embedding 拼接 + MRoPE 位置）。
  - 双卡文本：`RKNN3_LLM_INPUT_EMBED/TOKEN`（CPU 侧 embed.bin 算 embedding，流水线跨 2 卡）。
- 9B 权重约 6.6GB，单卡（5120MiB）放不下，**必须双卡**；要把 VL 的视觉塔（300MB，可与 seg0 同卡）+ 多模态输入机制合进双卡流水线，是数百行 C++ 的量级，需在板端用 RKNN SDK 编译 + 反复调试。
- 状态：**视觉塔 + LLM VL 权重转换/量化已完成**（`work-vl/vision/` + `work-vl/llm/`）；双卡 VL demo 待实现。

LLM VL 产物（`work-vl/llm/`，均含 MRoPE、片上 RoPE）：

| 文件 | 大小 | 说明 |
|---|---|---|
| `Qwen3.5-9B-llm_seg0.rknn` | 60.5 MB | 段 0 计算图（MRoPE，比文本版 23.9MB 大） |
| `Qwen3.5-9B-llm_seg0.weight` | 2.42 GB | 段 0 w4a16 权重 |
| `Qwen3.5-9B-llm_seg1.rknn` | 54.0 MB | 段 1 计算图（含 lm_head） |
| `Qwen3.5-9B-llm_seg1.weight` | 2.51 GB | 段 1 w4a16 权重 |

> 无 `.safetensors`（RoPE 已在片上，见问题 5 说明）。视觉塔产物见
> [12-vision-tower-conversion.md](./12-vision-tower-conversion.md)。

## 6. 下一步

1. ~~等 LLM VL rknn 转换完成，核对产物大小、段内权重分布~~ ✅ 已完成（见第 5 节产物表）。
2. 下载到板端 `/userdata/models/qwen3.5-9b-vl/`。
3. 评估/实现双卡 VL demo（把 `Qwen3_5_VL` 的 vision+multimodal 输入合入 `multicard` 流水线）。
