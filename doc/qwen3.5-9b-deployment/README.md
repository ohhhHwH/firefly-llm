# Qwen3.5-9B 双 RK182X 部署实施手册

本目录把上层方案拆成可逐项执行和验收的步骤。总体方案见：

- [`../qwen3.5-9b-rk182x-deployment-plan.md`](../qwen3.5-9b-rk182x-deployment-plan.md)

## 当前已知状态

- 开发板：RK3588、16 GiB 主机内存、2 个 PCIe RK182X 设备；
- 协处理器固件：当前使用 `rknn3_rk1820_m2.img`，按 2×RK1820 方案实施；
- 板端软件：`firefly-rknpu3 1.0.4-1`、`rkllm3-server 1.0.4`；
- 目标软件：RKNN3 Toolkit、Runtime、固件、Model Zoo 统一到 V1.1.0 兼容版本；
- 原始模型：已从魔搭下载到 `models/Qwen3.5-9B/`，约 19 GiB；
- Git：根目录 `.gitignore` 已忽略 `/models/`，权重不得入库；
- 当前本地主机：RTX 5060 Ti 16 GiB、主机内存约 30 GiB，不满足本文建议的 24 GiB 显存和 64 GiB 内存转换配置。

## 步骤导航

| 顺序 | 文档 | 产出 | 是否会改开发板 |
|---:|---|---|---|
| 1 | [开发板基线与备份](01-board-baseline-and-backup.md) | 基线包、日志、可回滚资料 | 否（仅采集和备份） |
| 2 | [RKNN3 升级与双卡验证](02-rknn3-upgrade-and-dual-card-check.md) | V1.1.0 对齐的软件栈 | 是 |
| 3 | [模型转换工作站准备](03-conversion-workstation-setup.md) | 可用的 CUDA + RKNN3 转换环境 | 否 |
| 4 | [量化校准集准备](04-calibration-dataset.md) | 20–128 条业务代表样本 | 否 |
| 5 | [W4A16 双段模型转换](05-segmented-model-conversion.md) | 两段 RKNN3 模型及配套文件 | 否 |
| 6 | [模型产物部署到开发板](06-board-artifact-deployment.md) | `/userdata/models/qwen3.5-9b/<release>` | 是 |
| 7 | [双卡冒烟运行](07-multicard-smoke-test.md) | 官方 demo 跑通及首份性能日志 | 是 |
| 8 | [功能、质量与性能验收](08-validation-and-benchmark.md) | 验收报告和基线指标 | 是 |
| 9 | [HTTP 服务化](09-http-service.md) | 内网推理服务与 systemd 单元 | 是 |
| 10 | [上下文扩展与回滚](10-context-extension-and-rollback.md) | 6K/8K 实验结论、完整回滚流程 | 视操作而定 |

## 依赖关系

```text
步骤 1 ──> 步骤 2 ───────────────────────────┐
                                             ├──> 步骤 6 ──> 7 ──> 8 ──> 9
步骤 3 ──> 步骤 4 ──> 步骤 5 ───────────────┘                    │
                                                                  └──> 10
```

步骤 1 和步骤 3 可以并行；步骤 5 必须等步骤 3、4 完成；步骤 6 必须等板端升级和模型转换均通过。

## 公共变量约定

文档示例统一使用以下变量。执行前按实际路径修改：

```bash
export PROJECT_ROOT=/home/user/firefly-llm
export ORIGINAL_MODEL="$PROJECT_ROOT/models/Qwen3.5-9B"
export RKNN3_VERSION=V1.1.0
export MODEL_ZOO="$PROJECT_ROOT/vendor/rknn3-model-zoo"
export TOOLKIT_ROOT="$PROJECT_ROOT/vendor/rknn3-toolkit"
export CALIBRATION_JSON="$PROJECT_ROOT/data/calibration/qwen35-9b.json"
export BOARD_HOST=10.29.0.75
export BOARD_USER=firefly
export BOARD_MODEL_ROOT=/userdata/models/qwen3.5-9b
export RELEASE_ID=qwen35-9b-w4a16-ctx4096-v1
```

不要把 SSH 密码、GitHub Token、魔搭 Token、业务密钥写进脚本或文档。交互认证使用系统凭据管理或临时环境变量。

## 总体完成标准

只有同时满足以下条件，才认为首期完成：

- [ ] 板端 RKNN3 各组件版本兼容且双卡稳定识别；
- [ ] 2 个 segment 均成功加载；
- [ ] W4A16/group32 + INT4 KV Cache 模型在 4096 上下文配置运行；
- [ ] 中英文、代码、JSON、多轮对话测试通过；
- [ ] 连续运行 30 分钟无 OOM、设备掉线或 runtime 崩溃；
- [ ] TTFT、Prefill、Decode 和温度数据已记录；
- [ ] 模型和软件均有可执行的回滚路径；
- [ ] 若提供 HTTP 服务，默认单并发且未无鉴权暴露到公网。

## 参考版本

本文按 2026-10-04 可获得的公开资料编写。升级包、固件和工具发布后可能变化，实施时应以 Firefly 针对当前板型的发布说明和 Rockchip 同版本文档为准。

---

## 实际执行进度（2026-10-04）

| 步骤 | 状态 | 验证摘要 |
|---:|---|---|
| 1 | 已完成（有说明） | 双卡存在；服务 active；离板备份 22/22 哈希通过；已重建应急回滚 `.deb`，但不是供应方签名原包 |
| 2 | 阻塞，未升级 | Firefly apt 源无 1.1.0；公开文档不直接提供板型 installer；板端保持 1.0.4，未刷写、未中断服务 |
| 3 | 软件环境完成 | Toolkit/Model Zoo V1.1.0；PyTorch 2.7.0+cu128；sm_120 BF16 CUDA 通过；完整 9B 转换资源峰值待步骤 5 |
| 4 | 首版完成 | 64 条合成校准样本；26–1365 tokens；4 条 >1024；结构、重复、敏感模式和 SHA-256 检查通过 |

步骤 1–4 的实际命令、错误输出、处理方式和验收结果已追加到各自文档的“实际执行记录”章节。

当前阻塞项：取得 Firefly AIBOX-PRO/RK1820 M.2 对应的 `rknn3_rk182x_m2_installer_arm64.tgz` V1.1.0、官方哈希、release notes 和恢复介质。

---

## 后续实际进度（2026-10-13 ~ 2026-10-20）

上述 2026-10-04 的“阻塞项”已解决：板端已升级到 `rknn3-rk182x-m2 1.1.0a` +
`temp-control 1.8.3`（详见 [`../rk182x-v1.1.0-upgrade-guide.md`](../rk182x-v1.1.0-upgrade-guide.md)）。

- 步骤 5/6：Qwen3.5-9B 已完成 W4A16 双段转换并部署到 `/userdata/models/qwen3.5-9b`；
- 步骤 7/8：双卡加载 + 64 token 推理冒烟通过（decode ~32 tok/s）；
- 步骤 10（上下文）：实测最大上下文 **128K（131072 token）**，140K/144K OOM；
- 步骤 9（服务化）：**已实现常驻对话服务**，监听 `http://10.29.0.75:8080`，
  实现与使用见 [`11-chat-service-implemented.md`](11-chat-service-implemented.md)。
