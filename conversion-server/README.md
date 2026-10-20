# conversion-server —— 5090 转换服务器实际使用的转换代码

本目录是 **RTX 5090 转换服务器**上实际跑通的 Qwen3.5-9B 双卡文本模型转换代码的完整快照（2026-10，主机 `lenovo-ThinkStation-PX`，显卡 RTX 5090 / 32607 MiB，rknn3-toolkit 1.1.0）。

与 `../conversion/`（rknn3-model-zoo 上游示例）的区别：本目录是**落地时真实改过的版本**，只做了**一处关键定制**。

## 唯一定制点（对比上游）

`examples/multicard/python/qwen3_5/export_rknn_segment.py` 里的 `_build_llm_config()`：

```python
llm_config['attention_config'][0]['kvcache_buffer_len']   = 140 * 1024   # 上游为 4 * 1024
llm_config['attention_config'][0]['max_position_embeddings'] = 140 * 1024  # 上游为 4 * 1024
```

把 KV Cache 长度与最大位置编码从上游默认的 **4K** 改成 **140K**，以支撑长上下文。原始 4K 版本备份在同目录 `export_rknn_segment.py.ctx4096.bak`（`diff` 结果仅此两行）。

其余脚本（`export_llm_segment.py`、`modeling_qwen3_5_export.py`）与上游 rknn3-model-zoo 完全一致，未改动。

## 目录结构

| 路径 | 说明 |
|---|---|
| `examples/multicard/python/qwen3_5/export_llm_segment.py` | 步骤一：LLM 导出多段 ONNX + config/embed |
| `examples/multicard/python/qwen3_5/export_rknn_segment.py` | 步骤二：ONNX → RKNN（含 140K 上下文定制） |
| `examples/multicard/python/qwen3_5/export_rknn_segment.py.ctx4096.bak` | 上游 4K 默认值备份 |
| `examples/multicard/python/qwen3_5/modeling_qwen3_5_export.py` | 导出用 Qwen3_5 建模代码 |
| `examples/multicard/python/qwen3_5/requirements.txt` | 环境依赖（torch 2.7.0 / transformers 5.3.0 / onnx 1.18.0 …） |
| `py_utils/` | 导出辅助库（`export_llm_helper.py`、`export_vision_helper.py`、`tools.py`、`cali_data.py`、`hfd.sh`） |
| `qwen35-9b.json` | 量化校准集（64 条**自造的通用问答**，不含任何真实/敏感数据） |
| `config.json` / `preprocessor_config.json` / `video_preprocessor_config.json` / `chat_template.jinja` | 模型配置（模型为多模态，但本次只转文本/语言模型部分） |
| `export_llm.log` | 步骤一日志 |
| `export_rknn.log` | 步骤二日志（已去除 tqdm 进度条，仅保留结构化输出） |

## 模型

- 型号：`Qwen/Qwen3.5-9B`，架构 `Qwen3_5ForConditionalGeneration`（`image-text-to-text`，原生支持图文输入，含完整 `vision_config`）。
- **本次转换仅针对文本（语言模型）部分**，产出双段 `Qwen3.5-9B-llm_seg0/seg1.rknn`，供板端两张 RK182X 卡各跑一段；视觉编码器未转、未部署。

## 转换命令（按脚本/日志重建）

```bash
# 步骤一：量化 + 导出双段 ONNX（W4A16 / group32，校准集 qwen35-9b.json）
python examples/multicard/python/qwen3_5/export_llm_segment.py \
  --model_path Qwen/Qwen3.5-9B --quant --multi_segment --num_segments 2 \
  --cali_dataset qwen35-9b.json \
  --export_llm_path /path/to/work/Qwen3.5-9B-llm.onnx

# 步骤二：双段 ONNX → RKNN（含外部 safetensors 权重分片）
python examples/multicard/python/qwen3_5/export_rknn_segment.py
```

> 日志中 `Tokenizer exported failed`（`convert_hf_to_gguf.py` 路径不存在）为非致命告警：tokenizer.gguf 由后续单独流程产出，embed 权重正常导出（`Qwen3.5-9B-llm.embed.bin`）。

## 安全

本目录不含模型权重、不含 SSH / GitHub / 魔搭 Token 或任何密钥；校准集为自造通用问答。
