# 模型转换侧（RKNN 导出脚本）

本目录脚本取自 Rockchip `rknn3-model-zoo`（Apache-2.0），仅保留本工程用到的三个示例，
作为 Qwen3.5-9B 转换过程的代码留档：

- `multicard/` —— 双卡（双段）文本 LLM 导出，`python/qwen3_5/export_llm_segment.py` +
  `export_rknn_segment.py` 是 9B 双段 `seg0/seg1` 实际使用的脚本。
- `qwen3_5/` —— 单卡文本 LLM 导出（`export_llm.py` / `export_rknn.py`）。
- `qwen3_5_vl/` —— Qwen3.5-VL 多模态导出（Vision `export_vision.py` + LLM `export_llm.py`，
  含 MRoPE 配置），供后续启用图文输入使用。

上游完整仓库见 <https://github.com/airockchip/rknn3-model-zoo>。

> 环境依赖（导出需固定版本）：torch 2.7.0 / transformers 5.3.0 / onnx 1.18.0 /
> onnxruntime 1.22.1。转换产物（.onnx / .rknn / .weight）与模型权重均不入库。
