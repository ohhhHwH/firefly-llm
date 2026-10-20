# 步骤 1：开发板基线采集与备份

## 1. 目的

在修改固件、runtime 或系统服务前，保存足够的信息和文件，使升级失败后可以恢复当前可启动状态。

本步骤原则上只读；备份文件写入 `/userdata`，不改系统组件。

## 2. 前置条件

- 能通过 SSH 登录开发板；
- `/userdata` 至少有 2 GiB 可用空间；
- 知道 sudo 密码，但不要把密码写入命令、脚本或仓库；
- 当前目录中的 `readme.md` 仅用于连接信息，不应提交包含凭据的内容。

## 3. 创建本次基线目录

登录开发板后执行：

```bash
export BASELINE_ID="$(date +%Y%m%d-%H%M%S)"
export BASELINE_DIR="/userdata/backups/rknn3-$BASELINE_ID"
mkdir -p "$BASELINE_DIR"/{logs,config,packages,firmware}
printf '%s\n' "$BASELINE_DIR"
```

将输出路径记录在本次实施记录中。

## 4. 采集系统与硬件信息

```bash
{
  echo '=== timestamp ==='
  date -Is
  echo '=== board ==='
  tr '\0' '\n' </proc/device-tree/model 2>/dev/null || true
  tr '\0' '\n' </proc/device-tree/compatible 2>/dev/null || true
  echo '=== kernel ==='
  uname -a
  echo '=== os ==='
  cat /etc/os-release
  echo '=== cpu ==='
  lscpu
  echo '=== memory ==='
  free -h
  grep -E 'MemTotal|MemAvailable|CmaTotal|CmaFree|SwapTotal' /proc/meminfo
  echo '=== storage ==='
  df -hT
  lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS
  echo '=== pci ==='
  lspci -nn
  echo '=== network ==='
  ip -brief address
} | tee "$BASELINE_DIR/logs/system.txt"
```

预期能看到两个设备 ID 为 `1d87:182a` 的 Processing accelerator。当前已知地址为：

```text
0000:01:00.0
0004:41:00.0
```

如果只看到一个设备，先停止升级，检查供电、M.2 模块、PCIe 链路和启动日志。

## 5. 采集 RKNN3 软件状态

```bash
{
  echo '=== packages ==='
  dpkg -l | grep -Ei 'rknn|rkllm|firefly-rknpu' || true
  echo '=== package metadata ==='
  apt-cache show firefly-rknpu3 2>/dev/null || true
  echo '=== binaries ==='
  command -v rkllm3-server || true
  command -v rknn3_llm_demo || true
  command -v rknn-smi || true
  echo '=== server version/help ==='
  rkllm3-server --help 2>&1 | head -120 || true
  echo '=== service ==='
  systemctl --no-pager --full status rknn3.service || true
  echo '=== process ==='
  ps -ef | grep -E '[r]knn3|[r]kllm' || true
} | tee "$BASELINE_DIR/logs/rknn3-software.txt"

journalctl -u rknn3.service -b --no-pager \
  >"$BASELINE_DIR/logs/rknn3-service-current-boot.log"
```

当前基线应包含：

```text
firefly-rknpu3 1.0.4-1
rkllm3-server version 1.0.4
rknn3.service active (running)
```

## 6. 备份固件、服务和配置

以下命令需要 sudo：

```bash
sudo cp -a /usr/lib/firmware/rknn3_rk1820.img \
  "$BASELINE_DIR/firmware/" 2>/dev/null || true

sudo cp -a /opt/firefly-rknpu3/firmware \
  "$BASELINE_DIR/firmware/opt-firefly-rknpu3" 2>/dev/null || true

sudo cp -a /lib/systemd/system/rknn3.service \
  "$BASELINE_DIR/config/" 2>/dev/null || true

sudo cp -a /etc/profile.d/rknn3-env.sh \
  "$BASELINE_DIR/config/" 2>/dev/null || true

sudo cp -a /usr/bin/rknn3_startup \
  "$BASELINE_DIR/config/" 2>/dev/null || true
```

不要忽略复制失败。若路径与当前镜像不同，先用包清单找出实际路径：

```bash
dpkg -L firefly-rknpu3 | sort \
  >"$BASELINE_DIR/logs/firefly-rknpu3-file-list.txt"
```

## 7. 保存已安装包信息

```bash
dpkg-query -W -f='${Package}\t${Version}\t${Architecture}\n' \
  | sort >"$BASELINE_DIR/packages/dpkg-list.tsv"

apt-mark showmanual | sort \
  >"$BASELINE_DIR/packages/apt-manual.txt"

apt-cache policy firefly-rknpu3 \
  >"$BASELINE_DIR/packages/firefly-rknpu3-policy.txt" 2>&1 || true
```

如果软件源仍提供当前版本，下载旧包供离线回滚：

```bash
cd "$BASELINE_DIR/packages"
apt download firefly-rknpu3=1.0.4-1
```

若 `apt download` 找不到该版本，必须从 Firefly 获取与当前板型匹配的旧包后再进入步骤 2。

## 8. 生成校验清单

```bash
cd "$BASELINE_DIR"
find . -type f \
  ! -name SHA256SUMS \
  ! -path './logs/sha256-verify.txt' \
  -print0 | sort -z \
  | xargs -0 sha256sum > SHA256SUMS
sha256sum -c SHA256SUMS | tee logs/sha256-verify.txt
```

建议再复制一份到当前工作目录或另一台机器：

```bash
# 在本地工作站执行
rsync -a --info=progress2 \
  firefly@10.29.0.75:"$BASELINE_DIR/" \
  ./backups/"$(basename "$BASELINE_DIR")"/
```

注意：本地 `backups/` 如包含固件或敏感配置，应加入 `.gitignore`，不要上传仓库。

## 9. 基线验收

- [ ] 两个 RK182X PCIe 设备都存在；
- [ ] `rknn3.service` 当前为 active；
- [ ] 当前版本和包清单已保存；
- [ ] 固件、systemd 单元和环境配置已复制；
- [ ] 当前启动日志已保存；
- [ ] 旧版安装包或明确的恢复来源已准备；
- [ ] `SHA256SUMS` 校验通过；
- [ ] 基线副本已离开开发板保存。

任一项不满足，不进入步骤 2。

---

## 10. 实际执行记录（2026-10-04）

### 10.1 执行状态

**状态：部分通过；基线采集完成，但旧版 `.deb` 包无法从当前 apt 源下载，因此不满足进入破坏性升级的全部前提。**

实际产物：

```text
板端：/userdata/backups/rknn3-20261003-173230
本地：/home/user/firefly-llm/backups/rknn3-20261003-173230
文件校验数：20
本地备份大小：约 43.6 MB
```

实际验证结果：

```text
RK182X PCIe 设备数：2
rknn3.service：active
firefly-rknpu3：1.0.4-1
固件与配置：已备份
/opt/firefly-rknpu3/common.tgz：已备份，26,715,532 bytes
SHA-256：20/20 通过
旧版 Debian 包：未取得
```

本地 `.gitignore` 已增加：

```gitignore
/backups/
```

### 10.2 实际复现命令

创建并执行采集脚本：

```bash
# 本地生成 /tmp/step1-board-baseline.sh，脚本内容即本文第 3–8 节命令；
# 因 /userdata 根目录仅 root 可写，实际创建目录使用：
sudo mkdir -p "$BASELINE_DIR"/{logs,config,packages,firmware}
sudo chown -R "$(id -u):$(id -g)" "$BASELINE_DIR"

scp /tmp/step1-board-baseline.sh \
  firefly@10.29.0.75:/tmp/step1-board-baseline.sh

ssh firefly@10.29.0.75 \
  'chmod +x /tmp/step1-board-baseline.sh && sudo -v && /tmp/step1-board-baseline.sh'
```

补充备份整个安装载荷：

```bash
ssh firefly@10.29.0.75 '
  sudo cp -a /opt/firefly-rknpu3 \
    /userdata/backups/rknn3-20261003-173230/firmware/opt-firefly-rknpu3-full
  sudo chown -R "$(id -u):$(id -g)" \
    /userdata/backups/rknn3-20261003-173230
'
```

修复校验清单后重新生成：

```bash
ssh firefly@10.29.0.75 '
  cd /userdata/backups/rknn3-20261003-173230
  rm -f logs/sha256-verify.txt
  find . -type f \
    ! -name SHA256SUMS \
    ! -path "./logs/sha256-verify.txt" \
    -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
  sha256sum -c SHA256SUMS | tee logs/sha256-verify.txt
'
```

板端没有 `rsync`，因此离板复制实际使用：

```bash
mkdir -p /home/user/firefly-llm/backups/rknn3-20261003-173230
scp -r \
  firefly@10.29.0.75:/userdata/backups/rknn3-20261003-173230/. \
  /home/user/firefly-llm/backups/rknn3-20261003-173230/

cd /home/user/firefly-llm/backups/rknn3-20261003-173230
sha256sum -c SHA256SUMS
```

### 10.3 实际遇到的问题

#### 问题 1：普通用户不能在 `/userdata` 根目录建目录

复现：

```bash
ssh firefly@10.29.0.75 \
  'mkdir -p /userdata/backups/test'
```

错误：

```text
mkdir: cannot create directory '/userdata/backups': Permission denied
```

处理：使用 `sudo mkdir` 后将本次基线目录所有权交给 `firefly`，不修改整个 `/userdata` 权限。

#### 问题 2：板端未安装 rsync

复现：

```bash
rsync -a \
  firefly@10.29.0.75:/userdata/backups/rknn3-20261003-173230/ \
  /home/user/firefly-llm/backups/rknn3-20261003-173230/
```

错误：

```text
bash: line 1: rsync: command not found
rsync error: error in rsync protocol data stream (code 12)
```

处理：改用 `scp -r`，复制后执行完整 SHA-256 校验。

#### 问题 3：原校验命令把校验输出文件纳入清单

原脚本先把 `logs/sha256-verify.txt` 纳入 `SHA256SUMS`，随后又覆盖该文件，造成 1 个哈希不匹配。

复现：

```bash
find . -type f ! -name SHA256SUMS -print0 \
  | sort -z | xargs -0 sha256sum > SHA256SUMS
sha256sum -c SHA256SUMS > logs/sha256-verify.txt
```

处理：生成 manifest 时排除 `logs/sha256-verify.txt`。修复后 20/20 通过。本文第 8 节的命令后续应同样排除该文件。

#### 问题 4：当前 apt 源没有旧包下载来源

复现：

```bash
apt download firefly-rknpu3=1.0.4-1
```

错误：

```text
E: Can't find a source to download version '1.0.4-1' of 'firefly-rknpu3:arm64'
```

`apt-cache policy` 仅显示 `/var/lib/dpkg/status` 中的已安装版本，没有远程源。已补充备份 `/opt/firefly-rknpu3/common.tgz`、固件、启动脚本和 systemd 配置，但这不等价于可验证的旧版 `.deb` 回滚包。

### 10.4 验收结论

- [x] 两个 RK182X PCIe 设备存在；
- [x] `rknn3.service` active；
- [x] 版本、包清单、日志已保存；
- [x] 固件、服务、环境脚本和完整安装载荷已保存；
- [x] 校验 20/20 通过；
- [x] 基线已离板保存；
- [ ] 旧版 `.deb` 或 Firefly 官方恢复包尚未取得。

因此步骤 1 的只读备份工作完成，但 **在取得正式恢复包前，不执行步骤 2 的实际升级**。

### 10.5 回滚包补充（同日）

为降低原始 `.deb` 无法下载的风险，使用当前已安装的精确 payload、固件和 dpkg maintainer scripts 重建了一个本地回滚包：

```text
backups/rknn3-20261003-173230/packages/
  firefly-rknpu3_1.0.4-1_repacked_arm64.deb
大小：27,370,736 bytes
SHA-256：b71f95c44605119601c6454dac93f6e52ef7cc1aee4cdc5b40f22ffd6728a131
```

复现命令核心部分：

```bash
BUILD=/userdata/backups/rknn3-20261003-173230/packages/repack-firefly-rknpu3
OUT=/userdata/backups/rknn3-20261003-173230/packages/firefly-rknpu3_1.0.4-1_repacked_arm64.deb
mkdir -p "$BUILD/DEBIAN" "$BUILD/opt"
cp -a /opt/firefly-rknpu3 "$BUILD/opt/"
cp -a /var/lib/dpkg/info/firefly-rknpu3.postinst "$BUILD/DEBIAN/postinst"
cp -a /var/lib/dpkg/info/firefly-rknpu3.prerm "$BUILD/DEBIAN/prerm"
# DEBIAN/control 使用 dpkg-query -s 中的包名、版本、架构和描述重建
dpkg-deb --root-owner-group --build "$BUILD" "$OUT"
dpkg-deb --info "$OUT"
dpkg-deb --contents "$OUT"
sha256sum "$OUT"
```

重建包包含原始 `common.tgz`、M.2/SODIMM 固件、`postinst` 和 `prerm`。它不是供应方原始签名包，因此只作为应急恢复材料；实际升级前仍优先向 Firefly 获取官方旧版 installer/整机恢复镜像。

补充同步后，离板备份 SHA-256 最终为 **22/22 通过**。重建包尚未在另一台同型设备上做安装回滚演练，不能把“可解包”视为已完成恢复验证。
