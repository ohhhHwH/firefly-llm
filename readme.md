# firefly-llm

Qwen3.5-9B（多模态，image-text-to-text）在 Firefly AIBOX-PRO 双 RK182X 开发板上的部署工程。

> 当前线上服务仅启用了文本（语言模型）部分；模型原生支持图文输入，视觉编码器尚未转 RKNN 部署。
> 详见 `doc/qwen3.5-9b-deployment/`。

## 分支结构

| 分支 | 内容 |
|---|---|
| `main` | 项目说明 + 完整部署文档 `doc/`（本分支为导航入口） |
| `deploy-rk3588` | RK3588 开发板部署代码：`work/`（常驻对话服务 `chat_server.py`、`--chat` 改动源码 `multicard_main.cc`、启停/测试脚本） |
| `conversion-5090` | 5090 服务器模型转换代码：`conversion/`（上游 rknn3-model-zoo 参考示例）+ `conversion-server/`（实际跑通版本，含 140K 上下文定制、量化校准集与日志） |

## 安全说明

- 本仓库**不含**任何模型权重（.safetensors/.rknn/.weight/.onnx 等）与密钥，均已通过 `.gitignore` 排除。
- 板端 SSH 凭据、GitHub / 魔搭 Token、业务密钥一律不写入本仓库。

## 模型与产物位置（未入库）

- 原始模型：`models/Qwen3.5-9B/`（约 19 GiB，魔搭下载）
- 转换产物：`Qwen3.5-9B-llm_seg0/seg1.rknn` + `.weight` + `tokenizer.gguf` + `embed.bin` + RoPE `safetensors`
- 板端模型目录：`/userdata/models/qwen3.5-9b/`
