# 步骤 4：量化校准集准备

## 1. 目的

构建 20–128 条能代表实际业务分布的校准样本，用于 Qwen3.5-9B 的 GRQ 量化，降低 W4A16 带来的精度损失。

校准集不是传统训练集，不追求数量大；重点是覆盖真实 prompt 结构、语言、长度和任务类型。

## 2. 数据格式

Rockchip Model Zoo 的 `datasets/llm_quant.json` 使用 JSON 数组，每项包含：

```json
[
  {
    "input": "请用三句话说明边缘推理的优点。",
    "target": "边缘推理可以降低网络延迟。它减少敏感数据外发。它也能在网络不稳定时保持部分能力。"
  },
  {
    "input": "把以下设备状态整理为 JSON：温度 42.1°C，内存使用 1.2GiB。",
    "target": "{\"temperature_c\":42.1,\"memory_used_gib\":1.2}"
  }
]
```

`input` 必须是字符串；`target` 可以为空字符串，但建议部分样本提供符合预期格式的回答。

## 3. 样本构成建议

建议首版 64 条，按业务调整：

| 类型 | 建议数量 | 说明 |
|---|---:|---|
| 中文通用问答 | 12 | 短问短答、说明、总结 |
| 业务领域问答 | 16 | 真实术语、格式和知识密度 |
| system prompt 场景 | 8 | 使用计划上线的角色约束 |
| 多轮上下文拼接 | 8 | 覆盖历史消息结构 |
| JSON/表格/结构化输出 | 8 | 严格格式要求 |
| 代码或命令解释 | 4 | 若业务确实需要 |
| 长输入 | 4 | 1K–3K token 左右 |
| 安全拒绝与边界请求 | 4 | 与线上策略一致 |

若首期不需要代码或工具调用，用实际业务类型替换，不要为了“全面”加入不会出现的分布。

## 4. 数据安全规则

不得写入：

- SSH 密码、Token、Cookie、API Key；
- 客户真实姓名、手机号、地址、证件号；
- 未脱敏的内部文档；
- 生产数据库记录；
- 未授权的第三方数据。

建议对私有校准集使用目录：

```text
data/calibration/private/qwen35-9b.json
```

并在 `.gitignore` 中加入：

```gitignore
/data/calibration/private/
```

如果需要在仓库中保留格式示例，另建只含合成数据的：

```text
data/calibration/example.json
```

## 5. 生成数据文件

```bash
export PROJECT_ROOT=/home/user/firefly-llm
mkdir -p "$PROJECT_ROOT/data/calibration/private"
editor "$PROJECT_ROOT/data/calibration/private/qwen35-9b.json"
```

不要用 Shell heredoc 放入大量真实业务内容，以免终端历史或任务日志保留敏感信息。

## 6. 结构校验

```bash
python3 - <<'PY'
import json
from pathlib import Path

path = Path('/home/user/firefly-llm/data/calibration/private/qwen35-9b.json')
data = json.loads(path.read_text(encoding='utf-8'))

assert isinstance(data, list), 'top level must be an array'
assert 20 <= len(data) <= 128, f'expected 20..128 samples, got {len(data)}'

for i, row in enumerate(data):
    assert isinstance(row, dict), f'row {i} must be object'
    assert set(row) >= {'input', 'target'}, f'row {i} missing input/target'
    assert isinstance(row['input'], str) and row['input'].strip(), f'row {i} input empty'
    assert isinstance(row['target'], str), f'row {i} target must be string'

print('samples:', len(data))
print('chars:', sum(len(x['input']) + len(x['target']) for x in data))
print('structure: OK')
PY
```

## 7. Token 长度统计

使用 Qwen3.5-9B 自带 tokenizer 检查分布：

```bash
source /home/user/firefly-llm/.venv-rknn3/bin/activate

python - <<'PY'
import json, statistics
from transformers import AutoTokenizer

model = '/home/user/firefly-llm/models/Qwen3.5-9B'
dataset = '/home/user/firefly-llm/data/calibration/private/qwen35-9b.json'

tok = AutoTokenizer.from_pretrained(model, trust_remote_code=True)
rows = json.load(open(dataset, encoding='utf-8'))
lengths = [len(tok.encode(x['input'] + x['target'])) for x in rows]

print('count:', len(lengths))
print('min:', min(lengths))
print('median:', statistics.median(lengths))
print('max:', max(lengths))
print('>1024:', sum(x > 1024 for x in lengths))
print('>3072:', sum(x > 3072 for x in lengths))
PY
```

建议既有短样本，也有少量接近实际长输入的样本；不要让全部样本都接近 4096，以免量化时间和显存压力不必要地上升。

## 8. Prompt 模板一致性

如果上线时使用 system prompt、ChatML 或工具定义，校准时也应覆盖相同结构。例如：

```text
<|im_start|>system
你是一个设备运维助手。回答必须简洁且给出可验证步骤。<|im_end|>
<|im_start|>user
请判断以下日志是否表示 NPU 初始化成功……<|im_end|>
<|im_start|>assistant
```

是否由导出脚本自动应用 chat template，应以脚本实现为准。避免在 dataset 和脚本中重复包两层模板。

## 9. 人工抽检

至少由一名熟悉业务的人检查：

- 输入是否代表上线流量；
- `target` 是否正确且格式一致；
- 是否混入敏感数据；
- 是否有大量重复样本；
- 是否有乱码、截断或错误编码；
- 中文、英文比例是否符合实际；
- thinking 开关相关样本是否符合上线设置。

## 10. 固化版本

对私有数据计算摘要，不提交正文：

```bash
sha256sum data/calibration/private/qwen35-9b.json \
  > logs/calibration-qwen35-9b.sha256
```

在转换报告中记录：样本数、哈希、生成日期、用途，不记录敏感内容。

## 11. 本步骤验收

- [ ] 样本数在 20–128；
- [ ] JSON 结构校验通过；
- [ ] 覆盖真实业务 prompt 与输出格式；
- [ ] 包含适量长输入；
- [ ] 不含密码、Token 或个人敏感信息；
- [ ] 私有数据目录已被 `.gitignore` 忽略；
- [ ] 数据集 SHA-256 已记录；
- [ ] 人工抽检完成。

---

## 12. 实际执行记录（2026-10-04）

### 12.1 执行状态

**状态：通过，可作为本地资源试跑用的首版合成校准集；上线前仍需用真实业务脱敏样本替换或补充。**

生成文件：

```text
/home/user/firefly-llm/data/calibration/private/qwen35-9b.json
```

统计：

```text
样本数：64
总 tokens：8343
最短：26 tokens
中位数：48.5 tokens
P90：165 tokens
最长：1365 tokens
>512 tokens：4 条
>1024 tokens：4 条
>3072 tokens：0 条
重复 input：0
空 target：0
SHA-256：c6d16a100f6c4e7388502477fdc63ec31fd9de639f78a2349fd53db4b52f9263
```

样本覆盖中文问答、开发板运维、JSON、代码、英文、安全边界和长输入。为降低 16 GiB GPU 的 GRQ 峰值，首版最长样本控制在 1365 tokens，没有使用接近 4K 的校准样本。

### 12.2 实际复现命令

创建目录并确保不入库：

```bash
mkdir -p /home/user/firefly-llm/data/calibration/private

grep -qxF '/data/calibration/private/' /home/user/firefly-llm/.gitignore \
  || printf '%s\n' '/data/calibration/private/' \
  >> /home/user/firefly-llm/.gitignore
```

数据文件按本文第 2 节格式写入 64 个 `{input, target}` 对象后，执行结构校验：

```bash
python3 - <<'PY'
import json
from pathlib import Path
p = Path('/home/user/firefly-llm/data/calibration/private/qwen35-9b.json')
data = json.loads(p.read_text(encoding='utf-8'))
assert isinstance(data, list)
assert 20 <= len(data) <= 128
for i, row in enumerate(data):
    assert isinstance(row, dict), i
    assert set(row) >= {'input', 'target'}, i
    assert isinstance(row['input'], str) and row['input'].strip(), i
    assert isinstance(row['target'], str), i
assert len({row['input'] for row in data}) == len(data)
print('samples=', len(data))
print('structure=OK')
PY
```

执行基础敏感信息模式扫描：

```bash
python3 - <<'PY'
import json, re
p = '/home/user/firefly-llm/data/calibration/private/qwen35-9b.json'
text = json.dumps(json.load(open(p, encoding='utf-8')), ensure_ascii=False)
patterns = [
    r'BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY',
    r'gh[pousr]_[A-Za-z0-9]{20,}',
    r'Bearer\s+[A-Za-z0-9._-]{20,}',
    r'AKIA[0-9A-Z]{16}',
]
for pattern in patterns:
    assert not re.search(pattern, text, re.I), pattern
print('secret_pattern_scan=OK')
PY
```

使用本地 Qwen3.5 tokenizer 统计 token：

```bash
/home/user/firefly-llm/.venv-rknn3/bin/python - <<'PY'
import json, statistics
from transformers import AutoTokenizer
model = '/home/user/firefly-llm/models/Qwen3.5-9B'
dataset = '/home/user/firefly-llm/data/calibration/private/qwen35-9b.json'
tok = AutoTokenizer.from_pretrained(
    model, trust_remote_code=True, local_files_only=True)
rows = json.load(open(dataset, encoding='utf-8'))
lengths = [
    len(tok.encode(x['input'] + x['target'], add_special_tokens=False))
    for x in rows
]
print('count=', len(lengths))
print('min=', min(lengths))
print('median=', statistics.median(lengths))
print('p90=', sorted(lengths)[int(len(lengths) * 0.9) - 1])
print('max=', max(lengths))
print('gt512=', sum(x > 512 for x in lengths))
print('gt1024=', sum(x > 1024 for x in lengths))
print('gt3072=', sum(x > 3072 for x in lengths))
print('total=', sum(lengths))
PY
```

生成摘要：

```bash
sha256sum /home/user/firefly-llm/data/calibration/private/qwen35-9b.json \
  > /home/user/firefly-llm/logs/calibration-qwen35-9b.sha256
```

### 12.3 实际遇到的问题

#### 问题 1：缺少明确的目标业务样本

当前任务没有给出最终 system prompt、工具定义、业务领域或真实流量分布，因此无法声明这 64 条合成样本代表最终上线业务。

复现/检查：

```bash
# 当前文件只包含合成数据；没有导入任何生产 prompt。
python3 - <<'PY'
import json
p='/home/user/firefly-llm/data/calibration/private/qwen35-9b.json'
print(len(json.load(open(p, encoding='utf-8'))))
PY
```

处理：把该数据集定位为“硬件可行性和本地显存试跑集”。正式量化前，应由业务方提供脱敏的 system prompt、JSON schema、function tools 和典型输入，用同样格式替换或补充。

#### 问题 2：原始长样本不够长

首轮生成后最大字符数仅 655，未达到文档建议的长输入覆盖。随后扩展 4 条样本并重新计算哈希，最终最长 1365 tokens。

#### 问题 3：为适配 16 GiB 显存，没有加入接近 4K 的校准样本

RKNN3 V1.1.0 官方 API 说明，GRQ 峰值主要由单条样本 token 长度决定，Attention 内存随长度快速增长。本轮主动限制在 1365 tokens，以提高本机首次量化成功概率。

这不影响模型最终配置 4096 context，但可能降低对超长业务输入分布的校准代表性。若后续在更大显存 GPU 上重新量化，可增加 2K–3K 样本做 A/B 质量对比。

### 12.4 验收结论

- [x] 64 条，符合 20–128 范围；
- [x] JSON 结构通过；
- [x] 覆盖多类文本任务；
- [x] 包含 4 条超过 1024 tokens 的样本；
- [x] 无重复 input、无空 target；
- [x] 基础密钥模式扫描通过；
- [x] 私有目录已被 `.gitignore` 忽略；
- [x] SHA-256 已保存；
- [ ] 真实业务人工抽检尚未进行；
- [ ] 最终 system prompt / tools 分布尚未加入。

因此步骤 4 的技术校准集准备完成，但最终生产量化前需要业务样本补充。
