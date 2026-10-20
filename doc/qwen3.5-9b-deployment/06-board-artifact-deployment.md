# 步骤 6：模型产物部署到开发板

## 1. 目的

把步骤 5 生成的双段模型安全地传输到开发板 `/userdata`，完成校验并以原子方式切换当前版本。

本步骤只部署模型和 demo 文件，不再次升级固件。

## 2. 前置条件

- 步骤 2 的板端 V1.1.0 兼容 Runtime 验收通过；
- 步骤 5 的产物和 `SHA256SUMS` 验收通过；
- 两个 RK182X 设备均在线；
- `/userdata` 有足够空间；
- 当前没有使用同一模型目录的运行中服务。

## 3. 发布目录设计

采用不可变发布目录和 `current` 软链接：

```text
/userdata/models/qwen3.5-9b/
├── releases/
│   └── qwen35-9b-w4a16-ctx4096-v1/
│       ├── *.rknn
│       ├── *.weight
│       ├── *.gguf
│       ├── *.bin
│       ├── *.safetensors
│       ├── SHA256SUMS
│       └── MANIFEST.txt
└── current -> releases/qwen35-9b-w4a16-ctx4096-v1
```

不要把模型放到只读基础分区 `/root-ro`。

## 4. 板端空间预检

```bash
ssh firefly@10.29.0.75 '
  df -h /userdata
  du -sh /userdata/models/qwen3.5-9b 2>/dev/null || true
  systemctl is-active rknn3.service
  lspci -nn | grep -i 1d87:182a
'
```

保留至少“本次产物大小 + 一份旧版本 + 10 GiB”余量，便于回滚和日志写入。

## 5. 创建暂存目录

```bash
export RELEASE_ID=qwen35-9b-w4a16-ctx4096-v1
ssh firefly@10.29.0.75 \
  "mkdir -p /userdata/models/qwen3.5-9b/staging/$RELEASE_ID"
```

## 6. 传输产物

在转换工作站执行：

```bash
export ARTIFACT_DIR=/home/user/firefly-llm/artifacts/<RUN_ID>
export RELEASE_ID=qwen35-9b-w4a16-ctx4096-v1

rsync -avP --partial --append-verify \
  "$ARTIFACT_DIR/" \
  firefly@10.29.0.75:/userdata/models/qwen3.5-9b/staging/"$RELEASE_ID"/
```

`--partial` 允许断点续传，`--append-verify` 会验证续传部分。不要使用 `scp` 覆盖正在使用的 current 目录。

## 7. 板端校验

```bash
ssh firefly@10.29.0.75 \
  "cd /userdata/models/qwen3.5-9b/staging/$RELEASE_ID && sha256sum -c SHA256SUMS"
```

必须全部显示 `OK`。任何失败都应删除对应损坏文件并重传，不要跳过校验。

检查文件完整性：

```bash
ssh firefly@10.29.0.75 "
  cd /userdata/models/qwen3.5-9b/staging/$RELEASE_ID
  find . -maxdepth 1 -type f -printf '%f\t%s bytes\n' | sort
"
```

必须包含两个 `.rknn`、两个 `.weight`、tokenizer、embedding 和 RoPE `.safetensors`。

## 8. 权限设置

```bash
ssh firefly@10.29.0.75 "
  chmod 0755 /userdata/models/qwen3.5-9b
  find /userdata/models/qwen3.5-9b/staging/$RELEASE_ID -type d -exec chmod 0755 {} +
  find /userdata/models/qwen3.5-9b/staging/$RELEASE_ID -type f -exec chmod 0644 {} +
"
```

如果后续服务使用专用账户，把所有者改为该账户；不要为了省事使用 `chmod -R 777`。

## 9. 将暂存目录提升为正式发布

确认校验通过且没有同名 release：

```bash
ssh firefly@10.29.0.75 "
  set -e
  root=/userdata/models/qwen3.5-9b
  test ! -e \"\$root/releases/$RELEASE_ID\"
  mkdir -p \"\$root/releases\"
  mv \"\$root/staging/$RELEASE_ID\" \"\$root/releases/$RELEASE_ID\"
"
```

首次发布创建 `current`：

```bash
ssh firefly@10.29.0.75 "
  cd /userdata/models/qwen3.5-9b
  ln -sfn releases/$RELEASE_ID current.new
  mv -Tf current.new current
  readlink -f current
"
```

`mv -T` 使软链接切换近似原子，避免服务看到半完成目录。

## 10. 保存部署记录

```bash
ssh firefly@10.29.0.75 "
  cd /userdata/models/qwen3.5-9b/current
  {
    echo deployed_at=\$(date -Is)
    echo deployed_by=\$(id -un)
    echo board=\$(tr '\\0' ' ' </proc/device-tree/model)
    echo runtime=\$(rkllm3-server --help 2>&1 | head -1)
  } > DEPLOYMENT.txt
"
```

重新生成校验清单时排除 `DEPLOYMENT.txt`，避免破坏原始 `SHA256SUMS` 的语义。

## 11. 仅做静态检查

本步骤结束前不启动 9B 模型，只确认路径：

```bash
ssh firefly@10.29.0.75 '
  root=/userdata/models/qwen3.5-9b/current
  test -r "$root/Qwen3.5-9B-llm_seg0.rknn"
  test -r "$root/Qwen3.5-9B-llm_seg0.weight"
  test -r "$root/Qwen3.5-9B-llm_seg1.rknn"
  test -r "$root/Qwen3.5-9B-llm_seg1.weight"
  test -r "$root/Qwen3.5-9B-llm.tokenizer.gguf"
  test -r "$root/Qwen3.5-9B-llm.embed.bin"
  ls "$root"/*.safetensors >/dev/null
  echo static-check=OK
'
```

## 12. 部署回滚

切换前记录旧版本：

```bash
ssh firefly@10.29.0.75 \
  'readlink /userdata/models/qwen3.5-9b/current || true'
```

若后续新模型失败，可切回旧 release：

```bash
ssh firefly@10.29.0.75 '
  cd /userdata/models/qwen3.5-9b
  ln -sfn releases/<PREVIOUS_RELEASE_ID> current.new
  mv -Tf current.new current
'
```

不要在回滚完成前删除旧 release。

## 13. 本步骤验收

- [ ] 模型只部署在 `/userdata`；
- [ ] 传输支持断点续传；
- [ ] 板端 `sha256sum -c` 全部通过；
- [ ] 两个 segment 和全部配套文件齐全；
- [ ] 权限最小化且服务账户可读；
- [ ] release 目录不可变；
- [ ] `current` 原子指向新 release；
- [ ] 旧 release 保留，可快速回滚；
- [ ] 静态检查通过。
