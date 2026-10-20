# 步骤 2：RKNN3 升级与双卡验证

## 1. 目的

把板端 RKNN3 固件、Runtime 和工具升级到支持 Qwen3.5 与 RK182X 多卡级联的兼容版本，并确认两个加速器均可正常初始化。

## 2. 强制前提

- 步骤 1 的基线和离板备份已完成；
- 已取得 Firefly 针对当前 AIBOX-PRO、RK3588 主机和 RK1820 M.2 模块提供的正式升级包；
- 包的版本与计划使用的 RKNN3 Toolkit/Model Zoo V1.1.0 兼容；
- 已阅读该包的 release notes；
- 已确认升级是否要求重启、是否包含固件、是否改变设备 ID 或 API ABI。

**没有板型匹配的官方包时停止。不要把通用 RK182X 固件直接刷入当前设备。**

## 3. 将升级包放入暂存目录

```bash
export UPGRADE_DIR=/userdata/upgrade/rknn3-v1.1.0
mkdir -p "$UPGRADE_DIR"
```

从工作站复制：

```bash
rsync -avP /path/to/firefly-rknpu3-v1.1.0/ \
  firefly@10.29.0.75:/userdata/upgrade/rknn3-v1.1.0/
```

## 4. 校验升级包

在开发板执行：

```bash
cd "$UPGRADE_DIR"
sha256sum -c SHA256SUMS
find . -maxdepth 2 -type f -printf '%p\t%s bytes\n' | sort
```

若供应方没有提供 `SHA256SUMS`，在可信工作站生成校验值并通过独立渠道记录，至少防止传输损坏。

检查 Debian 包而不安装：

```bash
for pkg in ./*.deb; do
  echo "=== $pkg ==="
  dpkg-deb --info "$pkg"
  dpkg-deb --contents "$pkg" | head -80
done
```

重点确认：

- `Architecture: arm64`；
- 包名和版本正确；
- 文件路径与当前包一致或有明确迁移说明；
- 未夹带不相关系统组件；
- 不会覆盖网络和 SSH 配置。

## 5. 记录升级前即时状态

```bash
date -Is | tee "$UPGRADE_DIR/upgrade-started-at.txt"
systemctl --no-pager --full status rknn3.service \
  >"$UPGRADE_DIR/pre-upgrade-service.txt" 2>&1 || true
lspci -nn >"$UPGRADE_DIR/pre-upgrade-lspci.txt"
dpkg -l | grep -Ei 'rknn|rkllm|firefly-rknpu' \
  >"$UPGRADE_DIR/pre-upgrade-packages.txt" || true
```

## 6. 停止使用 NPU 的业务进程

```bash
ps -ef | grep -E '[r]knn|[r]kllm'
```

先停止后续新增的模型服务，再停止 Runtime 服务：

```bash
sudo systemctl stop qwen35.service 2>/dev/null || true
sudo systemctl stop rknn3.service
systemctl is-active rknn3.service || true
```

确认没有业务进程仍持有设备节点。不要在模型推理过程中覆盖 runtime 或固件。

## 7. 安装升级包

实际包名以 Firefly 发布包为准。典型 Debian 包安装形式：

```bash
cd "$UPGRADE_DIR"
sudo apt install ./firefly-rknpu3_*_arm64.deb
```

如果发布包包含多个相互依赖的 `.deb`，一次性传给 apt：

```bash
sudo apt install ./*.deb
```

不要使用 `dpkg --force-*` 绕过依赖或文件冲突。若 apt 报错，保存完整输出并停止：

```bash
sudo apt install ./*.deb 2>&1 | tee "$UPGRADE_DIR/install.log"
```

## 8. 重新加载服务或重启

优先严格遵循发布说明。若仅要求重启服务：

```bash
sudo systemctl daemon-reload
sudo systemctl start rknn3.service
```

若升级涉及 PCIe 端固件、内核模块或发布说明要求重启：

```bash
sudo reboot
```

重启属于中断性操作，执行前确认 SSH 以外没有重要任务。

## 9. 升级后版本验证

重新登录后执行：

```bash
{
  date -Is
  dpkg -l | grep -Ei 'rknn|rkllm|firefly-rknpu' || true
  rkllm3-server --help 2>&1 | head -20 || true
  systemctl --no-pager --full status rknn3.service || true
} | tee "$UPGRADE_DIR/post-upgrade-version.txt"
```

版本应与供应方声明一致，并且对应 RKNN3 V1.1.0 能力。不要仅依据文件日期判断版本。

## 10. 双卡验证

```bash
lspci -nn | grep -i '1d87:182a'
ps -ef | grep '[r]knn3_transfer_proxy'
journalctl -u rknn3.service -b --no-pager \
  | tee "$UPGRADE_DIR/post-upgrade-rknn3.log"
```

期望：

- `lspci` 返回两个设备；
- 每个设备都有对应的 transfer proxy；
- 两个设备的 bootloader、DDR、firmware 下载均成功；
- 日志中无反复重启、超时、PCIe link down 或 firmware mismatch。

若新版工具可输出信息，再执行：

```bash
rknn-smi info -l || true
rknn-smi info -w || true
```

当前 1.0.4 上该命令无输出，因此验收不能只依赖 `rknn-smi`。

## 11. Runtime 冒烟测试

先使用升级包自带的小模型或官方样例测试，不要直接上 9B：

```bash
# 示例，具体参数以升级包附带文档为准
rknn3_model_test --help
rknn3_session_test --help
rknn3_llm_demo --help
```

至少完成一次：模型加载、单次推理、资源释放、再次加载。保存输出和 exit code。

## 12. 失败处理

出现下列任一情况，停止后续步骤：

- 只识别到一个 RK182X；
- 服务无法启动；
- 固件下载失败；
- 小模型无法初始化；
- 进程退出后设备不可再次使用；
- 内核日志出现持续 PCIe 或 DMA 错误。

按步骤 1 备份恢复旧包、固件和服务配置。不要在故障状态下继续加载 Qwen3.5-9B。

## 13. 本步骤验收

- [ ] 板端组件版本与 V1.1.0 工具链兼容；
- [ ] 两个 `1d87:182a` 设备稳定存在；
- [ ] 两个 transfer proxy 均正常；
- [ ] 服务日志无严重错误；
- [ ] 官方小模型冒烟测试通过；
- [ ] 升级日志、包哈希和验证结果已归档；
- [ ] 回滚包仍可用。

---

## 14. 实际执行记录（2026-10-04）

### 14.1 执行状态

**状态：阻塞，未执行升级。**

原因不是硬件或 SSH 故障，而是尚未取得与当前 AIBOX-PRO + RK1820 M.2 板型匹配的 Firefly RKNN3 V1.1.0 installer/恢复包。按照本文强制前提，没有使用 GitHub 中的通用 Runtime 文件覆盖板端，也没有刷写固件。

当前板端保持不变：

```text
firefly-rknpu3：1.0.4-1
rkllm3-server：1.0.4
rknn3.service：active
RK182X PCIe 设备：2
```

### 14.2 实际复现命令

检查软件源和包状态：

```bash
ssh firefly@10.29.0.75 '
  grep -RhsE "^[[:space:]]*deb " \
    /etc/apt/sources.list /etc/apt/sources.list.d 2>/dev/null || true
  apt-cache policy firefly-rknpu3
  apt-cache madison firefly-rknpu3 || true
'
```

刷新板端软件源后再次检查：

```bash
ssh firefly@10.29.0.75 '
  sudo apt-get update
  apt-cache policy firefly-rknpu3
  apt-cache madison firefly-rknpu3 || true
'
```

检查当前安装载荷和恢复文件：

```bash
ssh firefly@10.29.0.75 '
  tar -tzf /opt/firefly-rknpu3/common.tgz | head -80
  cat /opt/firefly-rknpu3/extracted/.install_manifest | head -120
'
```

验证升级后所需的官方源码 tag 存在：

```bash
git ls-remote --tags https://github.com/airockchip/rknn3-toolkit.git \
  | grep V1.1.0
git ls-remote --tags https://github.com/airockchip/rknn3-model-zoo.git \
  | grep V1.1.0
```

结果：

```text
rknn3-toolkit V1.1.0：af2989a19d1c62468b7194b60c23f6bbea67cead
rknn3-model-zoo V1.1.0：174e44c77230735b1458946debb62b3982c1ee58
```

### 14.3 实际遇到的问题

#### 问题 1：Firefly apt 源未提供 `firefly-rknpu3` 可下载版本

刷新 apt 后复现：

```bash
apt-cache policy firefly-rknpu3
apt-cache madison firefly-rknpu3
```

实际结果：

```text
Installed: 1.0.4-1
Candidate: 1.0.4-1
Version table:
 *** 1.0.4-1 100
        100 /var/lib/dpkg/status
```

`madison` 无输出，说明当前版本仅来自 dpkg 已安装状态；Firefly repo 索引中没有可下载的 1.0.4 或 1.1.0 包。

#### 问题 2：V1.1.0 板端 installer 不在公开页面直接下载

Firefly 官方 AIBOX-PRO Linux 开发文档确认 V1.1.0，并说明生成的 M.2 安装包名为：

```text
rknn3_rk182x_m2_installer_arm64.tgz
```

但 SDK/installer 链接需要通过 Firefly 发布云盘或支持渠道获取，公开页面未提供可直接验证和下载的板型匹配文件。

相关来源：

- https://community.t-firefly.com/en/docs/products/computers/AIBOX-PRO/linux-dev
- https://community.t-firefly.com/en/docs/products/computers/AIBOX-PRO/ai-rk182x
- https://github.com/airockchip/rknn3-toolkit/tree/V1.1.0

#### 问题 3：步骤 1 尚无旧版 `.deb` 回滚包

虽然已备份完整 `common.tgz`、安装 manifest、固件和服务配置，但没有供应方原始 `.deb`。在实际升级前仍应取得至少一种经 Firefly 确认的恢复介质：旧版 installer、整机固件或官方回滚流程。

### 14.4 未执行的操作

以下操作因前提不满足而明确跳过：

```text
停止 rknn3.service
安装/覆盖 Runtime
刷写 RK1820 固件
重启开发板
加载 V1.1.0 模型
```

因此当前业务和设备状态未被破坏。

### 14.5 验收结论

- [x] 当前版本、软件源和双卡状态已重新验证；
- [x] 官方 V1.1.0 Toolkit/Model Zoo tag 已确认；
- [x] Firefly 官方 installer 文件名和获取渠道已确认；
- [ ] 板型匹配的 `rknn3_rk182x_m2_installer_arm64.tgz` 尚未取得；
- [ ] 对应 SHA-256/release notes 尚未取得；
- [ ] 旧版官方恢复包尚未取得；
- [ ] 实际升级未执行；
- [ ] V1.1.0 双卡 Runtime 冒烟验证未执行。

**解除阻塞条件：** 从 Firefly 支持渠道取得 V1.1.0 M.2 installer、校验值、release notes 和恢复包后，从本文第 3 节继续。

### 14.6 Firefly 官网资料复核（2026-10-04）

根据用户提供的 Firefly 官网、Wiki、下载中心和 AIBOX-PRO 文档再次核对，确认 **Firefly 已提供 RKNN3 V1.1.0 对 AIBOX-PRO + RK1820/RK1828 的正式文档支持**。

官网 `AIBOX-PRO / Linux Development` 页面给出的确定信息：

```text
目标版本：V1.1.0
rknn-smi version：1.3.0
PCIe driver version：3.3.1
RC chips connect version：3.3.2
EP chips connect version：0.0.2
PCIe Device firmware version：1.1.0
rknn3 API version：1.1.0
```

官方 M.2 installer 的生成路径和安装方式：

```bash
# 在 x86_64 Ubuntu 20.04/22.04 上编译 RK182X SDK
./build.sh config       # 选择 4) RK182X M2
./build.sh

# 输出
output/firmware/rknn3_rk182x_m2_installer_arm64.tgz

# 复制到 RK3588/RK3576 主控后安装
tar xzf rknn3_rk182x_m2_installer_arm64.tgz
./install.sh
```

SDK 基础包需要联系 `sales@t-firefly.com` 获取。官网同时说明 **1.1.0a 之后的更新通过 bundle 发布**：

```bash
tar xzf bundle_xx_to_xx.tgz
./bundle_xx_to_xx/bundle_update.sh
```

AIBOX-PRO 产品页指向专用下载中心：

```text
https://community.t-firefly.com/en/doc/download/414
```

该页面公开了与当前板型匹配的固件目录 `AIBOX-PRO-M2-3588JD4`。截至本次检查，能看到：

```text
Debian 12:
- AIBOX-PRO-3588JD4_Debian12-Xfce-r1275_debug_260702.img
- AIBOX-PRO-3588JD4_Debian12-Xfce-r1275_debug_260814.img
- AIBOX-PRO-3588JD4_Debian12-Xfce-r1277_debug_260910_rknn.img

Ubuntu 22.04:
- r31172_debug_260714
- r31173_debug_260817
- r31176_debug_260911
```

最新 Debian 文件名显式包含 `_rknn`，发布时间为 2026-09-10；但下载中心记录未附该镜像内部 `firefly-rknpu3` 的包版本或 release notes，因此**不能仅凭文件名断言它一定包含 V1.1.0**。在刷写前应下载并离线检查镜像，或向 Firefly 确认。

官方资料结论：

1. 硬件和 Firefly 软件栈正式支持 RKNN3 V1.1.0；
2. 最可靠的非整机刷写路线是获取 RK182X SDK并生成 M.2 installer；
3. 下载中心有更新的整机 Debian/Ubuntu 固件，但整机刷写中断性更强；
4. 当前阻塞从“是否有新版支持”缩小为“取得并验证具体安装产物”；
5. 在取得 installer 或确认最新整机镜像版本前，继续保持板端 1.0.4 不变。

官方链接：

- https://community.t-firefly.com/en/docs/products/computers/AIBOX-PRO/linux-dev
- https://community.t-firefly.com/en/docs/products/computers/AIBOX-PRO/ai-rk182x
- https://community.t-firefly.com/en/docs/products/computers/AIBOX-PRO/started
- https://community.t-firefly.com/en/doc/download/414
- https://community.t-firefly.com/en/doc/download/358

### 14.7 拷贝目录资料核实与阻塞解除（2026-10-10）

用户提供了本地「拷贝」目录，包含 RK182X SDK 源码、硬件资料、整机镜像与刷机工具。逐项解包核实后，**V1.1.0a 安装产物已在手，步骤 2 的阻塞解除**：

1. 整机镜像 `AIBOX-PRO-M2-3588JD4/Ubuntu/.../r31176_debug_260911.7z` 解压后，其内部 `/oem` 分区包含目标安装包：
   - `rknn3-rk182x-m2_1.1.0a_arm64.deb`（目标 V1.1.0a，取代旧包 `firefly-rknpu3`）
   - `rknn-temp-control_1.8.3_arm64.deb`（AIBOX-PRO 温控）
   - `RK182x-installer.sh`（首次开机自动安装脚本，逻辑已核实）
2. `RK182X_SDK.7z.001-005` 与 `Source/RK182X_SDK/rk182x_linux_release_20260908_v1.1.0a.tgz` 为 v1.1.0a 完整源码 SDK（可离线 checkout 并编译出独立 installer）。
3. 旧镜像 `r31172/r31173` 实测内含 `firefly-rknpu3_1.0.4_arm64.deb`（旧），可作为整机回滚介质。
4. `RK1820&RK1828算力卡_SDK_V1.0.0` 里的 `rknn3_rk182x_m2_installer_arm64.tgz` 为**旧版**（固件 1.0.0），不得当作 V1.1.0 升级包。

板端实测（2026-10-10）：`firefly-rknpu3 1.0.4-1`、`rknn-temp-control 1.5.0`、2×`1d87:182a`、`rknn3.service` active，与步骤 1 基线一致。

**结论：可以升级。** 具体三条路径（整机刷写 / 源码编译独立 installer / 提取 deb 单独安装）、升级后校验与回滚，见：

- [RK182X 板端升级到 V1.1.0a 操作指南](../rk182x-v1.1.0-upgrade-guide.md)
