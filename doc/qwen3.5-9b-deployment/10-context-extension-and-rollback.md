# 步骤 10：上下文扩展实验与完整回滚

## 1. 目的

在 4K 版本稳定后，以独立 release 方式评估 6K/8K 上下文，并定义模型、Runtime 和固件三层回滚流程。

本步骤不是首期上线前置条件。若 4K 已满足业务，可不执行扩展实验。

## 2. 原则

- 4K release 永远保留；
- 每个 context 长度单独转换、单独报告、单独发布；
- 不直接覆盖当前 release；
- 上下文增加后必须重新检查单卡内存；
- Qwen3.5 原生 262K 不等于 RK182X 可部署 262K；
- 8K 未经实测前不得写入 SLA。

## 3. 实验顺序

建议：

```text
4096（基线）
→ 6144（实验）
→ 8192（仅 6144 有足够余量时）
```

不要从 4096 直接跳到更大值，也不要同时改变量化、segment 切分和 context。

## 4. 修改配置

在独立工作副本中修改：

```python
llm_config['attention_config'][0]['kvcache_buffer_len'] = 6 * 1024
llm_config['attention_config'][0]['max_position_embeddings'] = 6 * 1024
llm_config['attention_config'][0]['kvcache_dtype'] = 'Int4_to_F16'
```

8K 时改为 `8 * 1024`。两项长度通常保持一致。

## 5. 使用 rebuild 的条件

只有在以下条件全部满足时使用 `--rebuild`：

- 原始 4K 完整构建成功；
- `tmp_seg0/`、`tmp_seg1/` 均保留；
- ONNX、量化权重、segment 切分方式均未改变；
- 只修改 KV Cache/context 相关配置。

命令示例：

```bash
cd examples/multicard/python/qwen3_5
python export_rknn_segment.py \
  --multi_segment \
  --num_segments 2 \
  --platform rk1820 \
  --rebuild \
  2>&1 | tee export-rknn-ctx6144.log
```

若 `tmp_segN` 缺失或修改了 ONNX/切分，必须完整重建。

## 6. 内存评审

对每个 segment 的新 `model_report.html` 比较：

```text
weights
kvcache
internal
total_size
```

形成对比表：

| Context | seg0 total | seg1 total | 初始化结果 | 备注 |
|---:|---:|---:|---|---|
| 4096 | 待填 | 待填 | PASS | 基线 |
| 6144 | 待填 | 待填 | 待测 |  |
| 8192 | 待填 | 待填 | 待测 |  |

建议留出至少 10%–15% 设备内存余量，以容纳 Runtime、临时 buffer 和版本差异。若 report 已接近上限，不要靠反复重试碰运气。

## 7. 新 release 命名

```text
qwen35-9b-w4a16-ctx6144-v1
qwen35-9b-w4a16-ctx8192-v1
```

每个 release 自带：

- `SHA256SUMS`；
- `MANIFEST.txt`；
- 对应 model report；
- 转换日志；
- 验收报告；
- 失败时的错误日志。

## 8. 板端实验

部署到新 release，但先不要切 `current`：

```bash
/userdata/models/qwen3.5-9b/releases/qwen35-9b-w4a16-ctx6144-v1
```

使用绝对路径直接运行 demo，完成：

1. 短 prompt；
2. 4K 左右 prompt；
3. 接近 6K prompt；
4. 128 和 512 输出；
5. 连续 30 分钟稳定性；
6. 重复加载 10 次。

只有全部通过，才允许切换 `current`。

## 9. 扩展通过标准

- 两个 segment 初始化无 OOM；
- 接近目标长度的输入可完成；
- TTFT 和 Prefill 性能下降在业务可接受范围；
- Decode 无明显异常；
- 30 分钟无掉卡或重启；
- 质量不低于 4K 基线的业务门槛；
- 温度和主机内存可控；
- 回切 4K 验证成功。

任一项失败，保留报告但不切换生产 `current`。

## 10. 模型 release 回滚

```bash
sudo systemctl stop qwen35.service 2>/dev/null || true

cd /userdata/models/qwen3.5-9b
ln -sfn releases/qwen35-9b-w4a16-ctx4096-v1 current.new
mv -Tf current.new current
readlink -f current

sudo systemctl start qwen35.service 2>/dev/null || true
```

回滚后执行健康检查和一条短 prompt。

## 11. Runtime 回滚

适用于新 Runtime 导致设备或模型不稳定：

1. 停止 qwen35 服务；
2. 停止 `rknn3.service`；
3. 安装步骤 1 保存的旧版 Debian 包；
4. 恢复旧固件、服务文件和环境配置；
5. 按旧版本 release notes 重启服务或开发板；
6. 验证两个 PCIe 设备；
7. 运行旧版小模型冒烟测试；
8. 不要用旧 Runtime 加载新版本转换的模型。

示意命令，包路径按实际备份替换：

```bash
sudo systemctl stop qwen35.service 2>/dev/null || true
sudo systemctl stop rknn3.service
sudo apt install /userdata/backups/<BASELINE>/packages/firefly-rknpu3_1.0.4-1_arm64.deb
# 按备份清单恢复固件和配置
sudo systemctl daemon-reload
sudo reboot
```

不要使用 `--force-downgrade`，除非官方回滚说明明确要求且已验证依赖关系。

## 12. 固件回滚

固件回滚风险高于模型回滚，必须：

- 使用步骤 1 保存且校验过的当前板型固件；
- 按 Firefly 官方升级/恢复流程；
- 保证供电稳定；
- 不在远程无人值守条件下尝试未知刷写流程；
- 准备串口或本地恢复手段。

本文不提供通用“强刷”命令，因为不同 RK182X 模块和 Firefly 镜像的升级方式可能不同。

## 13. 回滚后验证

每次回滚至少执行：

```bash
lspci -nn | grep -i 1d87:182a
systemctl --no-pager --full status rknn3.service
journalctl -u rknn3.service -b --no-pager | tail -100
```

然后运行对应版本的小模型和 Qwen 冒烟请求。

## 14. 清理策略

保留：

- 当前 release；
- 上一个稳定 release；
- 4K 黄金基线 release；
- 对应的 SHA256、MANIFEST、报告和日志摘要。

删除前确认没有软链接、systemd 配置或回滚脚本引用。模型目录删除属于不可逆操作，应单独确认后执行。

## 15. 本步骤验收

- [ ] 4K 基线始终保留；
- [ ] 6K/8K 使用独立 release；
- [ ] 每个 context 均有 model report；
- [ ] 板端边界、性能和稳定性重新测试；
- [ ] 未通过版本未切换 `current`；
- [ ] 模型回滚已实测；
- [ ] Runtime 回滚包和流程可用；
- [ ] 固件恢复方式已由 Firefly 官方确认；
- [ ] 清理旧版本前有单独确认。
