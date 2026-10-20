#!/bin/bash
set -e
M=/userdata/models/qwen3.5-9b
D=/userdata/rknn3-model-zoo/install/rk3588_linux_aarch64/rknn_multicard_demo
cd "$D"
export LD_LIBRARY_PATH=./lib
echo "=== starting dual-card smoke test ==="
taskset f0 ./rknn_multicard_demo \
  --model "$M/Qwen3.5-9B-llm_seg0.rknn" \
  --weight "$M/Qwen3.5-9B-llm_seg0.weight" \
  --vocab "$M/Qwen3.5-9B-llm.tokenizer.gguf" \
  --embed "$M/Qwen3.5-9B-llm.embed.bin" \
  -c 4096 \
  --core-mask 0xff \
  --stage-count 2 \
  --bucket-size 128 \
  --rope-tensor "$M/Qwen3.5-9B-llm_seg0.safetensors" \
  --prompt "$M/prompt.txt" \
  --predict 64
echo "=== smoke test exit=$? ==="
