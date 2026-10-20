# 12 · 视觉（图像）能力转换：Vision Tower + VL 路径

> 目标：在**不覆盖**现有纯文本双卡模型的前提下，为 Qwen3.5-9B 增加"看图"能力。
> 本文记录 5090 服务器上的转换/量化步骤，以及过程中遇到并解决的问题。

## 1. 背景与关键结论

- 模型本体 `Qwen/Qwen3.5-9B` **本身就是多模态**（`Qwen3_5ForConditionalGeneration`，
  `pipeline_tag: image-text-to-text`），含完整 `vision_config`（ViT 27 层 / hidden 1152 /
  patch 16 / spatial_merge 2）、`image_token_id=248056`、`video_token_id=248057`、
  `vision_start/end_token_id`，以及 MRoPE（`mrope_interleaded=true`、`mrope_section=[11,11,10]`）。
- 当前板端服务是**纯文本**：只部署了 `Qwen3.5-9B-llm_seg0/seg1.rknn`（语言模型 32 层 +
  lm_head + mtp），跑 `rknn_multicard_demo`；**视觉编码器没转、没部署**。
- 看图必须走 **VL 双模型**路径（见 `vendor/rknn3-model-zoo/examples/Qwen3_5_VL/`）：
  - **Vision Encoder**（视觉塔）→ `vision.rknn`，把图片编码成 image embeddings；
  - **LLM Decoder** → 接收 image embeddings + 文本，且位置编码需配 **MRoPE**；
  - C++ demo `rknn_qwen3_5_vl_demo` 串联两个模型，共享 NPU 内部内存。

## 2. 前置环境

| 项 | 值 |
|---|---|
| 转换服务器 | RTX 5090（32607 MiB），主机 lenovo-ThinkStation-PX，251 GB 内存 |
| 模型源（含视觉权重） | `/home/hyl/qwen3.5-9b/Qwen3.5-9B/`（4 个 safetensors 分片，约 19 GiB，`model.safetensors.index.json` 共 775 权重、其中 `model.visual.*` 333 个） |
| venv | torch 2.7.0+cu128 / transformers 5.3.0 / onnx 1.18.0 / onnxruntime 1.22.1 |
| VL 示例 | `examples/Qwen3_5_VL/`（含 `python/vision/`、`python/llm/`、`cpp/`） |
| 校准图 | `datasets/MMBench/vision/images/`（20 张公开基准图，非敏感） |

## 3. 视觉塔转换步骤

### 3.1 生成视觉塔量化校准数据

```bash
cd examples/Qwen3_5_VL/python/vision
python make_calidata.py \
  --model_path /home/hyl/qwen3.5-9b/Qwen3.5-9B \
  --datapath ../../../../datasets/MMBench/llm/dataset-vl6.json \
  --export_datapath ./quant_data/model_inputs.json
```

产出 `quant_data/model_inputs.json` + `quant_data/model_inputs/sample_0..5`（pickle，
捕捉到的视觉模块输入 `pixel_values` / `grid_thw`）。此步会加载**完整 9B 模型**（float32，
约 36 GB 内存），`capture_module_input` 在首个视觉 forward 时即截获输入、提前返回，
因此 6 个样本很快完成。

### 3.2 视觉塔 GRQ 量化 + 导出 ONNX

```bash
python export_vision.py --quant \
  --model_path /home/hyl/qwen3.5-9b/Qwen3.5-9B \
  --export_vision_path /home/hyl/qwen3.5-9b/work-vl/vision/Qwen3.5-9B-vision.onnx \
  --img_h 384 --img_w 384
```

- `--quant` 用 RKQuantizer 对 `model.model.visual` 做 w4a16/group32/grq 量化；
- 同时写 `vision_config.json`（`img_h=384, img_w=384, patch_size=16, grid_thw=[1,24,24]`）；
- 产出 fp32 ONNX（约 1.8 GiB，含 fake-quant 权重），真正的 w4a16 落在下一步 rknn build。

### 3.3 视觉塔 ONNX → RKNN（w4a16）

```bash
python export_rknn.py \
  --onnx_path /home/hyl/qwen3.5-9b/work-vl/vision/Qwen3.5-9B-vision.onnx \
  --rknn_path /home/hyl/qwen3.5-9b/work-vl/vision/Qwen3.5-9B-vision.rknn \
  --platform rk1820
```

默认 **Prune 模式**：裁剪 Vision 模型、把像素预处理放到 CPU，输入为
`['/Reshape_1_output_0']`、shape `[grid_thw[1]*grid_thw[2], 1536]`（即 `[576, 1536]`），
用于减小部署内存。部署 demo 时 `model_width/model_height` 需与 `--img_h/--img_w` 一致（384）。

## 4. 遇到的问题与解决

| # | 问题 | 现象 | 解决 |
|---|---|---|---|
| 1 | 服务器无 VL 示例 | `/home/hyl/qwen3.5-9b/examples/` 只有 `multicard`（纯文本），无 `Qwen3_5_VL` | 从本地 `vendor/rknn3-model-zoo/examples/Qwen3_5_VL` 打包上传到服务器 `examples/`；校准图 `datasets/MMBench` 一并上传 |
| 2 | `make_calidata.py` 缺 torchvision | `ImportError: Qwen3VLVideoProcessor requires the Torchvision library but it was not found` | `pip install torchvision==0.22.0`（匹配 torch 2.7.0；本流程仅 CPU 侧图像处理，安装为 `+cu126` 与 torch `+cu128` 的 CUDA 后缀不一致不影响 CPU 用法） |
| 3 | GRQ 量化告警 | `W decorate_context: GRQ layer_types is missing or mismatched with model blocks (got None, expected 27). Fall back to default captured kwargs/cache group.` | 非致命：视觉塔无 `layer_types` 元信息，回退到默认缓存分组，量化正常完成 |
| 4 | 校准集 | MMBench 20 张基准图，无真实敏感数据 | 截取前 6 条生成 `dataset-vl6.json` 即可满足 GRQ 校准（无密码/密钥） |

## 5. 产物与下一步

视觉塔转换已完成，产物（`work-vl/vision/`）：

| 文件 | 大小 | 说明 |
|---|---|---|
| `Qwen3.5-9B-vision.onnx` | 1.8 GiB | fp32 中间 ONNX（含 fake-quant），转换完可删 |
| `Qwen3.5-9B-vision.rknn` | **7.2 MB** | 视觉塔计算图（Prune 模式） |
| `Qwen3.5-9B-vision.weight` | **300 MB** | w4a16 量化权重 |

> 视觉塔量化后仅约 **300 MB 权重 + 7 MB 图**，远小于预估——**不是内存瓶颈**；
> 双卡 10 GiB DDR 里给它留 0.5 GiB 即可。真正的门槛仍在 LLM 部分（6.6 GB + KV Cache）。

- 下一步（LLM VL 重转）**仍有关键难点**：模型 Zoo 只有**单卡** `Qwen3_5_VL`（示例用 0.8B），
  而 9B 需双卡；`multicard` 示例只有纯文本、无 MRoPE/视觉 token 注入。二者无现成合体路径，
  需要把 multicard 分段导出与 VL 的 MRoPE 配置（`mrope_type='Qwen3.5'` / `mrope_section=[11,11,10]` /
  `mrope_new_id_name='mrope_id_input'`）合并，且 C++ 侧也需 multicard 版 VL demo。详见后续进展。
