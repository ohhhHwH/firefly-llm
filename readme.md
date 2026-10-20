# firefly-llm

Qwen3.5-9B（多模态，image-text-to-text）在 Firefly AIBOX-PRO 双 RK182X 开发板上的部署工程。

> 当前线上服务仅启用了文本（语言模型）部分；模型原生支持图文输入，视觉编码器尚未转 RKNN 部署。
> 详见 `doc/qwen3.5-9b-deployment/`。

## 目录结构（对应三端代码）

| 目录 | 对应端 | 内容 |
|---|---|---|
| `work/` | 部署端（开发板） | 常驻对话服务 `chat_server.py`、启停脚本、`rknn_multicard_demo` 的 `--chat` 改动源码 `multicard_main.cc`、冒烟/上下文测试脚本 |
| `conversion/` | 模型转换侧 | Qwen3.5 文本 / Qwen3.5-VL 的 RKNN 导出脚本（源自 Rockchip rknn3-model-zoo 的 `multicard`、`Qwen3_5`、`Qwen3_5_VL` 示例） |
| `doc/` | 当前仓库 | 完整部署实施手册与方案文档 |

## 安全说明

- 本仓库**不含**任何模型权重（.safetensors/.rknn/.weight/.onnx 等）与密钥，均已通过 `.gitignore` 排除。
- 板端 SSH 凭据、GitHub / 魔搭 Token、业务密钥一律不写入本仓库。

## 模型与产物位置（未入库）

- 原始模型：`models/Qwen3.5-9B/`（约 19 GiB，魔搭下载）
- 转换产物：`Qwen3.5-9B-llm_seg0/seg1.rknn` + `.weight` + `tokenizer.gguf` + `embed.bin` + RoPE `safetensors`
- 板端模型目录：`/userdata/models/qwen3.5-9b/`
