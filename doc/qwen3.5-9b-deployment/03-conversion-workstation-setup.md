# 步骤 3：模型转换工作站准备

## 1. 目的

准备一个版本固定、可复现、资源充足的 x86_64 + NVIDIA CUDA 环境，用于 Qwen3.5-9B 的 GRQ 量化、双段 ONNX 导出和 RKNN3 构建。

## 2. 当前本地主机评估

已实测当前目录所在主机：

```text
CPU 架构：x86_64
主机内存：约 30 GiB
GPU：NVIDIA GeForce RTX 5060 Ti
GPU 显存：16311 MiB
磁盘可用：约 740 GiB
原始模型：已下载，约 19 GiB
```

结论：磁盘足够，**16 GiB 显存和 30 GiB 主机内存低于保守推荐配置**。不过 RKNN3 V1.1.0 的 GRQ 是逐 Transformer block、逐样本执行，官方说明峰值显存主要由单个 block 和单条样本 token 长度决定，而不是要求整个模型常驻 GPU。因此本机可以先用较短校准样本进行受控试跑。主要风险转移到 ONNX 导出阶段：官方脚本还会在 CPU 上加载 float32 模型和 fake-quant state，30 GiB RAM + 8 GiB swap 很可能不足。

首选稳妥方案仍是显存至少 24 GiB、主机内存至少 64 GiB 的工作站。若坚持本机执行，采用 V1.1.0、控制校准 token 长度、优先启用 FlashAttention2，并准备扩展主机 swap；每个阶段都监控峰值后再继续。

## 3. 推荐资源

| 资源 | 推荐值 | 说明 |
|---|---:|---|
| GPU | NVIDIA，CUDA 可用 | 官方 GRQ 路径要求 CUDA |
| GPU 显存 | ≥24 GiB | 9B BF16 加载及量化工作区 |
| 主机内存 | ≥64 GiB | ONNX、权重和图优化峰值 |
| 本地磁盘 | ≥100 GiB 可用 | 原始模型、ONNX、RKNN、临时目录 |
| 操作系统 | Ubuntu 22.04/24.04 x86_64 | 以 Toolkit 支持矩阵为准 |

如 24 GiB 仍 OOM，升级到 48 GiB GPU 或使用官方容器/分步导出方案。不要通过关闭校验或改用 swap 强行完成量化。

## 3.1 当前电脑的实验性本地路线

V1.1.0 官方 API 说明提供以下依据：

- GRQ 逐 block、逐样本量化，不把整个模型同时放入 GPU；
- 峰值显存主要由单条校准样本的 token 长度决定；
- `load_model` 的 `device` 支持 `cuda`、`mps`、`cpu`、`auto`；
- CPU 可以运行 GRQ，但官方明确提示会非常慢；
- 显存不足时推荐 FlashAttention2。

本机建议按以下优先级尝试：

1. CUDA + V1.1.0 + 64 条短/中等长度样本；
2. 若 FlashAttention2 能在 RTX 5060 Ti/PyTorch 2.7 环境安装则启用；不能安装时先保持样本不超过约 1K tokens；
3. 量化阶段记录 `nvidia-smi` 峰值；
4. ONNX 导出前把 swap 扩展到至少 32–64 GiB，或把导出阶段移到 64 GiB RAM 主机；
5. CUDA 路径失败时可将 `RKQuantizer.load_model(..., device='cpu')` 作为技术兜底，但预计耗时很长，且仍需要足够主机内存。

不建议把原始模型先用 bitsandbytes/GGUF 4-bit 加载后直接交给 RKNN3，因为这不是官方 W4A16/GRQ 输入路径，可能无法正确导出 RKNN。

## 4. 建立隔离工作目录

```bash
export PROJECT_ROOT=/home/user/firefly-llm
mkdir -p "$PROJECT_ROOT"/{vendor,work,artifacts,logs,data/calibration}
```

以下目录建议加入 `.gitignore`：

```gitignore
/models/
/work/
/artifacts/
/logs/
/backups/
/data/calibration/private/
/vendor/
```

是否忽略整个 `vendor/` 取决于团队策略；至少不要提交第三方仓库和大型构建产物。

## 5. 安装基础软件

Ubuntu/Debian 示例：

```bash
sudo apt update
sudo apt install -y \
  git git-lfs build-essential cmake ninja-build \
  python3 python3-venv python3-dev pkg-config \
  rsync jq curl

git lfs install
```

确认 NVIDIA 驱动：

```bash
nvidia-smi
```

若 `nvidia-smi` 失败，先解决驱动，不进入 Python 环境安装。

## 6. 获取同版本源码

```bash
cd "$PROJECT_ROOT/vendor"

git clone --branch V1.1.0 --depth 1 \
  https://github.com/airockchip/rknn3-toolkit.git

git clone --branch V1.1.0 --depth 1 \
  https://github.com/airockchip/rknn3-model-zoo.git
```

记录精确 commit：

```bash
git -C rknn3-toolkit rev-parse HEAD
git -C rknn3-model-zoo rev-parse HEAD
```

将 commit 写入转换报告。若仓库实际 tag 名不同，使用 release 页面给出的精确 tag，不要直接依赖移动的 `main`。

## 7. 创建 Python 环境

```bash
python3 -m venv "$PROJECT_ROOT/.venv-rknn3"
source "$PROJECT_ROOT/.venv-rknn3/bin/activate"
python -m pip install --upgrade pip setuptools wheel
```

安装 Qwen3.5 示例要求的固定版本：

```bash
python -m pip install \
  torch==2.7.0 \
  transformers==5.3.0 \
  onnx==1.18.0 \
  onnxruntime==1.22.1 \
  safetensors numpy
```

PyTorch 必须安装与工作站 CUDA 驱动兼容的构建版本；上面的命令只是版本约束，具体 wheel 索引以 PyTorch 官方说明为准。

从 RKNN3 V1.1.0 发布包安装对应 Toolkit wheel，文件名按实际发布包替换：

```bash
python -m pip install \
  /path/to/rknn3_toolkit-1.1.0-*-linux_x86_64.whl
```

不要从不明镜像安装同名包。

## 8. 验证 Python 和 CUDA

```bash
python - <<'PY'
import torch
import transformers
import onnx
import onnxruntime

print('torch:', torch.__version__)
print('transformers:', transformers.__version__)
print('onnx:', onnx.__version__)
print('onnxruntime:', onnxruntime.__version__)
print('cuda available:', torch.cuda.is_available())
if torch.cuda.is_available():
    print('gpu:', torch.cuda.get_device_name(0))
    print('vram GiB:', torch.cuda.get_device_properties(0).total_memory / 1024**3)
PY
```

硬性条件：`cuda available: True`。Qwen3.5 导出脚本对 `--quant` 使用 `torch.cuda.is_available()` 做条件判断；CUDA 不可用时可能跳过 GRQ 逻辑，因此必须显式检查。

验证 RKNN3 Toolkit 可导入，实际模块名以发布包为准：

```bash
python - <<'PY'
from rknn.api import RKNN
print('RKNN import OK:', RKNN)
PY
```

## 9. 准备原始模型

当前项目已有完整模型：

```text
/home/user/firefly-llm/models/Qwen3.5-9B
```

若转换工作站是另一台机器：

```bash
rsync -avP --partial \
  /home/user/firefly-llm/models/Qwen3.5-9B/ \
  user@conversion-host:/data/models/Qwen3.5-9B/
```

在目标机器检查四个权重分片和索引：

```bash
ls -lh /data/models/Qwen3.5-9B/model.safetensors-*.safetensors
python - <<'PY'
import json
p='/data/models/Qwen3.5-9B/model.safetensors.index.json'
d=json.load(open(p))
print('tensor mappings:', len(d['weight_map']))
print('shards:', sorted(set(d['weight_map'].values())))
PY
```

## 10. 资源预检

```bash
free -h
df -h "$PROJECT_ROOT"
nvidia-smi --query-gpu=name,memory.total,memory.free,driver_version \
  --format=csv
```

建议在转换开始前关闭占用 GPU 的桌面推理、训练和图形任务。

## 11. 环境快照

```bash
mkdir -p "$PROJECT_ROOT/logs/environment"
python -m pip freeze >"$PROJECT_ROOT/logs/environment/pip-freeze.txt"
nvidia-smi -q >"$PROJECT_ROOT/logs/environment/nvidia-smi.txt"
uname -a >"$PROJECT_ROOT/logs/environment/uname.txt"
git -C "$PROJECT_ROOT/vendor/rknn3-toolkit" rev-parse HEAD \
  >"$PROJECT_ROOT/logs/environment/toolkit-commit.txt"
git -C "$PROJECT_ROOT/vendor/rknn3-model-zoo" rev-parse HEAD \
  >"$PROJECT_ROOT/logs/environment/model-zoo-commit.txt"
```

## 12. 本步骤验收

- [ ] 使用资源达标的转换主机；
- [ ] `nvidia-smi` 正常且空闲显存满足要求；
- [ ] Python 依赖版本固定；
- [ ] `torch.cuda.is_available()` 为 True；
- [ ] RKNN3 Toolkit V1.1.0 可导入；
- [ ] Model Zoo 和 Toolkit commit 已记录；
- [ ] 四个 Qwen3.5-9B 权重分片完整；
- [ ] 至少 100 GiB 可用磁盘；
- [ ] 环境快照已保存。

---

## 13. 实际执行记录（2026-10-04）

### 13.1 执行状态

**状态：转换软件环境通过；本机完整 9B 量化/ONNX 导出的资源可行性尚需在步骤 5 实测。**

已完成：

```text
rknn3-toolkit：V1.1.0 / af2989a19d1c62468b7194b60c23f6bbea67cead
rknn3-model-zoo：V1.1.0 / 174e44c77230735b1458946debb62b3982c1ee58
Python：3.12.3
PyTorch：2.7.0+cu128
Transformers：5.3.0
ONNX：1.18.0
ONNX Runtime：1.22.1
RKNN3 Toolkit wheel：1.1.0
CUDA：可用
GPU：RTX 5060 Ti，compute capability 12.0，15.45 GiB
GPU 架构：包含 sm_120 / compute_120
BF16 CUDA matmul：通过
RKNN / RKQuantizer import：通过
Qwen3.5 双段导出脚本 --help：通过
依赖检查：最终通过
环境大小：约 7.5 GiB
剩余磁盘：约 727 GiB
```

虚拟环境和第三方源码均已被 `.gitignore` 忽略：

```gitignore
/.venv-rknn3/
/vendor/
/work/
/artifacts/
/logs/
/data/calibration/private/
```

### 13.2 实际复现命令

克隆 Model Zoo：

```bash
git clone --branch V1.1.0 --depth 1 \
  https://github.com/airockchip/rknn3-model-zoo.git \
  /home/user/firefly-llm/vendor/rknn3-model-zoo
```

Toolkit 完整浅克隆遇到网络中断后，改为 sparse clone，只取文档和 Python 3.12 x86_64 wheel：

```bash
git -c http.version=HTTP/1.1 clone \
  --filter=blob:none --no-checkout --depth 1 --branch V1.1.0 \
  https://github.com/airockchip/rknn3-toolkit.git \
  /home/user/firefly-llm/vendor/rknn3-toolkit

cd /home/user/firefly-llm/vendor/rknn3-toolkit
git sparse-checkout init --no-cone
cat > .git/info/sparse-checkout <<'PATTERNS'
/README.md
/README_CN.md
/CHANGELOG.md
/rknn3-toolkit/packages/md5sum.txt
/rknn3-toolkit/packages/requirements_cp312-1.1.0.txt
/rknn3-toolkit/packages/rknn3_toolkit-1.1.0-cp312-cp312-manylinux2014_x86_64.whl
PATTERNS
git checkout V1.1.0
cd rknn3-toolkit/packages
md5sum -c md5sum.txt --ignore-missing
```

使用现有用户级 `uv` 创建环境，不依赖系统 `python3-venv`：

```bash
/home/user/.local/bin/uv venv --python 3.12 \
  /home/user/firefly-llm/.venv-rknn3
```

安装 Toolkit 和 Qwen 依赖：

```bash
/home/user/.local/bin/uv pip install \
  --python /home/user/firefly-llm/.venv-rknn3/bin/python \
  /home/user/firefly-llm/vendor/rknn3-toolkit/rknn3-toolkit/packages/rknn3_toolkit-1.1.0-cp312-cp312-manylinux2014_x86_64.whl \
  'torch==2.7.0' \
  'transformers==5.3.0' \
  'onnx==1.18.0' \
  'onnxruntime==1.22.1' \
  'accelerate>=0.26.0' \
  'optimum==1.26.1' \
  'peft==0.15.2' \
  'protobuf>=4.21.6,<=4.25.4' \
  'mistral-common>=1.8.3' \
  modelscope onnxscript
```

为 RTX 5060 Ti 的 `sm_120` 改装 CUDA 12.8 构建：

```bash
/home/user/.local/bin/uv pip install \
  --python /home/user/firefly-llm/.venv-rknn3/bin/python \
  --index-url https://download.pytorch.org/whl/cu128 \
  'torch==2.7.0' --reinstall
```

修复依赖检查：

```bash
/home/user/.local/bin/uv pip install \
  --python /home/user/firefly-llm/.venv-rknn3/bin/python \
  'fsspec[http]==2026.6.0'

/home/user/.local/bin/uv pip check \
  --python /home/user/firefly-llm/.venv-rknn3/bin/python
```

GPU 和 RKNN3 验证：

```bash
/home/user/firefly-llm/.venv-rknn3/bin/python - <<'PY'
import torch
from rknn.api import RKNN
from rknn.quantization.api import RKQuantizer
assert torch.cuda.is_available()
print(torch.__version__)
print(torch.cuda.get_device_name(0))
print(torch.cuda.get_device_capability(0))
print(torch.cuda.get_arch_list())
a = torch.randn((2048, 2048), device='cuda', dtype=torch.bfloat16)
b = torch.randn((2048, 2048), device='cuda', dtype=torch.bfloat16)
c = a @ b
torch.cuda.synchronize()
print(float(c.float().mean()))
print(RKNN, RKQuantizer)
PY
```

导出脚本导入验证：

```bash
cd /home/user/firefly-llm/vendor/rknn3-model-zoo/examples/multicard/python/qwen3_5
/home/user/firefly-llm/.venv-rknn3/bin/python export_llm_segment.py --help
/home/user/firefly-llm/.venv-rknn3/bin/python export_rknn_segment.py --help
```

保存环境：

```bash
mkdir -p /home/user/firefly-llm/logs/environment
/home/user/.local/bin/uv pip freeze \
  --python /home/user/firefly-llm/.venv-rknn3/bin/python \
  > /home/user/firefly-llm/logs/environment/pip-freeze.txt
nvidia-smi -q > /home/user/firefly-llm/logs/environment/nvidia-smi.txt
```

### 13.3 实际遇到的问题

#### 问题 1：系统 venv 缺少 ensurepip

复现：

```bash
python3 -m venv /tmp/test-rknn3-venv
```

错误指出系统未安装 `python3.12-venv`，而当前本机 sudo 不能无交互使用。

处理：使用已存在的用户级 `/home/user/.local/bin/uv` 创建隔离环境，不修改系统 Python。

#### 问题 2：Toolkit 完整 clone 被 HTTP/2 中断

复现：

```bash
git clone --branch V1.1.0 --depth 1 \
  https://github.com/airockchip/rknn3-toolkit.git
```

错误：

```text
RPC failed; curl 92 HTTP/2 stream ... was not closed cleanly
fatal: early EOF
fatal: fetch-pack: invalid index-pack output
```

处理：强制 HTTP/1.1、使用 blob filter 和 sparse checkout，只下载本次需要的 88.5 MB wheel及文档；wheel 的官方 MD5 校验通过。

#### 问题 3：默认 PyTorch 2.7.0+cu126 不支持 RTX 5060 Ti sm_120

复现：

```bash
python - <<'PY'
import torch
print(torch.__version__)
print(torch.cuda.get_device_name(0))
PY
```

警告：

```text
NVIDIA GeForce RTX 5060 Ti with CUDA capability sm_120 is not compatible with the current PyTorch installation.
```

处理：从 PyTorch 官方 cu128 index 重新安装 `torch==2.7.0`，最终版本为 `2.7.0+cu128`；`torch.cuda.get_arch_list()` 包含 `sm_120`，BF16 matmul 通过。

#### 问题 4：`datasets` 与 `fsspec` 版本冲突

首次 `uv pip check`：

```text
datasets requires fsspec[http] <=2026.6.0, but 2026.7.0 is installed
```

处理：固定 `fsspec[http]==2026.6.0`，最终 `uv pip check` 返回全部兼容。

#### 问题 5：Toolkit 与 Model Zoo 的 NumPy 声明冲突

V1.1.0 Toolkit wheel 元数据要求 `numpy>=2.0`，而 Model Zoo 的 Qwen3.5 `requirements.txt` 仍写 `numpy<=1.26.4`，两者无法同时满足。

本次选择 Toolkit wheel 的正式元数据，安装 `numpy==2.3.5`；RKNN、RKQuantizer、Transformers、ONNX 和两个导出脚本均可成功导入。完整转换仍需在步骤 5 验证，若出现 NumPy 兼容错误需向 Rockchip 确认 V1.1.0 推荐锁定版本。

#### 问题 6：FlashAttention2 当前不可用

复现：

```bash
command -v nvcc || echo missing
python -c 'import flash_attn'
```

结果：本机没有 `nvcc`，环境中没有 `flash_attn`。官方脚本会自动回退 eager attention。

处理策略：步骤 4 的首版校准集最长仅 1365 tokens，先用 eager 做本地试跑；若步骤 5 显存不足，再安装与 PyTorch 2.7/cu128/sm_120 兼容的 FlashAttention2，或改用更大显存 GPU。

#### 问题 7：主机内存仍是主要风险

本机只有约 30 GiB RAM + 8 GiB swap。GRQ 本身是逐 block，16 GiB GPU 有机会完成；但官方脚本后续会加载 CPU float32 模型并保留 fake-quant state，完整 ONNX 导出的主机内存峰值尚未验证。

本地完整方案：步骤 5 先测 GRQ 峰值；通过后，在执行 float32 ONNX 阶段前把 swap 扩展到 32–64 GiB，或把 ONNX 导出迁移到 64 GiB RAM 主机。扩展 swap 需要 sudo 和足够 NVMe 空间，属于步骤 5 开始前的单独系统变更。

官方依据：

- https://github.com/airockchip/rknn3-toolkit/blob/V1.1.0/doc/EN/03_RKNN3_Toolkit_Python_API_Reference_V1.1.0.pdf
- https://github.com/airockchip/rknn3-toolkit/blob/V1.1.0/CHANGELOG.md

### 13.4 验收结论

- [x] V1.1.0 Toolkit 与 Model Zoo commit 已固定；
- [x] Python 隔离环境创建成功；
- [x] CUDA 12.8 / sm_120 可执行；
- [x] RKNN 和 RKQuantizer 可导入；
- [x] Qwen3.5 双段导出脚本可导入；
- [x] 原始四个权重分片已存在；
- [x] 剩余磁盘大于 100 GiB；
- [x] 环境快照已保存；
- [ ] FlashAttention2 未安装；
- [ ] 完整 GRQ 峰值未验证（属于步骤 5）；
- [ ] 30 GiB RAM 下完整 ONNX 导出未验证（属于步骤 5）。

因此步骤 3 的软件环境准备完成，本机量化属于“可试跑、有明确降级方案”，不是“已证明完整转换可完成”。
