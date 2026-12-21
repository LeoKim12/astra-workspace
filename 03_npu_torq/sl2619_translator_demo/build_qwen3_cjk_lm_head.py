#!/usr/bin/env python3
"""
Build a CJK+EN trimmed LM head VMFB for Synaptics Qwen3-0.6B-GPTQ-int4-torq on SL2610.

Reuses Synaptics' official precompiled `transformer.vmfb` and `token_embeddings.npy`,
rebuilding only the vocabulary look-up table (`token_id_lut_cjk.npy`) and the INT4
weight-quantized `lm_head_cjk.vmfb` so KO / EN / JA / ZH tokens can all be generated.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unicodedata
from pathlib import Path

import ml_dtypes
import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper
from onnx.external_data_helper import (
    convert_model_to_external_data,
    load_external_data_for_model,
)
from tokenizers import Tokenizer

# Import shared Unicode rules & quantization helpers from torq-tools
from torq.lab.model_tools.dtype_conversion.onnx import FP32Converter
from torq.lab.quantization.onnx.weights import QuantizationConfig, WeightQuantizer
from torq.models.qwen._trim_vocab import (
    BYTE_TOKEN_RE,
    _collect_required_token_ids,
    _is_common_punctuation,
    _is_latin_char,
    _is_latin_digit_text,
    _is_punctuation_only_text,
    load_json,
)

VOCAB_PAD_MULTIPLE = 64
QWEN_DIR = Path("/home/leo-kim/astra-workspace/03_npu_torq/sl2619_translator_demo/models/qwen3")
BUILD_DIR = QWEN_DIR / "_build_lm_head_cjk"
COMPILE_FLAGS_PATH = Path(
    "/home/leo-kim/astra-workspace/03_npu_torq/torq-tools/src/torq/models/qwen/compile_flags.json"
)


class _DQLOnlyQuantizer(WeightQuantizer):
    def _convert_non_weight_to_bf16(self, model) -> None:
        pass


def _is_cjk_char(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x1100 <= cp <= 0x11FF  # Hangul Jamo
        or 0x3130 <= cp <= 0x318F  # Hangul Compatibility Jamo
        or 0xAC00 <= cp <= 0xD7AF  # Hangul Syllables
        or 0x3040 <= cp <= 0x30FF  # Hiragana & Katakana
        or 0x31F0 <= cp <= 0x31FF  # Katakana Phonetic Extensions
        or 0xFF65 <= cp <= 0xFF9F  # Halfwidth Katakana
        or 0x3000 <= cp <= 0x303F  # CJK Symbols & Punctuation
        or 0x3400 <= cp <= 0x4DBF  # CJK Unified Ideographs Ext A
        or 0x4E00 <= cp <= 0x9FFF  # CJK Unified Ideographs
        or 0xFF00 <= cp <= 0xFFEF  # Fullwidth Forms
    )


def _is_whitespace_only(text: str) -> bool:
    return bool(text) and all(ch in " \n\r\t" for ch in text)


def build_cjk_kept_ids(
    tokenizer: Tokenizer,
    tokenizer_json: dict,
    config_json: dict,
    vocab_size: int,
) -> np.ndarray:
    model_vocab_size = len(tokenizer_json["model"]["vocab"])
    kept: set[int] = set()
    cjk_count = 0

    for token_id in range(model_vocab_size):
        raw_token = tokenizer.id_to_token(token_id) or ""
        decoded = tokenizer.decode([token_id], skip_special_tokens=False)

        if BYTE_TOKEN_RE.match(raw_token):
            kept.add(token_id)
            continue
        if _is_whitespace_only(decoded):
            kept.add(token_id)
            continue
        if any(_is_cjk_char(ch) for ch in decoded):
            kept.add(token_id)
            cjk_count += 1
            continue
        if any(_is_latin_char(ch) for ch in decoded):
            kept.add(token_id)
            continue
        if _is_latin_digit_text(decoded) or _is_punctuation_only_text(decoded):
            kept.add(token_id)
            continue

    # Include added & required special tokens
    added_token_ids = {
        int(entry["id"])
        for entry in tokenizer_json.get("added_tokens", [])
        if isinstance(entry.get("id"), int) and not isinstance(entry.get("id"), bool)
    }
    required_ids = added_token_ids | _collect_required_token_ids(config_json, tokenizer_json)
    kept.update(tid for tid in required_ids if 0 <= tid < vocab_size)

    # Also ensure ChatML / EOS / <think> tokens exist
    for tok_str in ("<|im_start|>", "<|im_end|>", "<|endoftext|>", "<think>", "</think>"):
        tid = tokenizer.token_to_id(tok_str)
        if tid is not None and 0 <= tid < vocab_size:
            kept.add(tid)

    kept_sorted = sorted(kept)
    eos_id = config_json.get("eos_token_id", 151645)
    if isinstance(eos_id, list):
        eos_id = eos_id[0]

    # Pad to multiple of 64 using eos_id (or unused valid IDs)
    rem = len(kept_sorted) % VOCAB_PAD_MULTIPLE
    if rem != 0:
        pad_n = VOCAB_PAD_MULTIPLE - rem
        kept_sorted.extend([int(eos_id)] * pad_n)

    print(f"Model vocab_size={vocab_size} (base={model_vocab_size})")
    print(f"CJK tokens kept: {cjk_count}")
    print(f"Total trimmed vocab_size (padded x64): {len(kept_sorted)} ({100.0 * len(kept_sorted) / vocab_size:.1f}%)")

    # Sanity-check sample tokens in all 4 languages
    kept_set = set(kept_sorted)
    for lang, sample in [
        ("EN", "Hello, how are you?"),
        ("KO", "안녕하세요, 반갑습니다."),
        ("JA", "こんにちは、お元気ですか？"),
        ("ZH", "你好，请问今天天气怎么样？"),
    ]:
        ids = tokenizer.encode(sample).ids
        missing = [i for i in ids if i not in kept_set]
        print(f"  [{lang}] tokens={len(ids)} missing={len(missing)} sample_ids={ids[:6]}")
        if missing:
            raise RuntimeError(f"Missing {lang} tokens in kept LUT: {missing}")

    return np.asarray(kept_sorted, dtype=np.int32)


def main() -> int:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    tokenizer_path = QWEN_DIR / "tokenizer.json"
    config_path = QWEN_DIR / "config.json"
    emb_path = QWEN_DIR / "token_embeddings.npy"

    print("[1/5] Loading tokenizer, config, and embeddings...")
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    tokenizer_json = load_json(tokenizer_path)
    config_json = load_json(config_path)
    embs = np.load(str(emb_path), mmap_mode="r")
    vocab_size, hidden_size = embs.shape
    print(f"  embeddings: {embs.shape} {embs.dtype}")

    print("[2/5] Building CJK+EN token_id_lut_cjk.npy...")
    lut = build_cjk_kept_ids(tokenizer, tokenizer_json, config_json, vocab_size)
    lut_out = QWEN_DIR / "token_id_lut_cjk.npy"
    np.save(str(lut_out), lut)
    v_trim = len(lut)
    print(f"  Saved {lut_out} ({lut.shape}, {lut.dtype})")

    print("[3/5] Building 1-node FP32 ONNX lm_head_cjk_fp32.onnx...")
    # token_embeddings.npy is stored as raw |V2 (bfloat16)
    weight_bf16 = np.asarray(embs[lut]).view(ml_dtypes.bfloat16)
    weight_fp32 = weight_bf16.astype(np.float32).T.copy()
    print(f"  weight_fp32: {weight_fp32.shape} ({weight_fp32.nbytes / 1024 / 1024:.1f} MB)")

    w_init = numpy_helper.from_array(weight_fp32, name="lm_head_weight")
    inp = helper.make_tensor_value_info("hidden_states", TensorProto.FLOAT, [1, 1, hidden_size])
    out = helper.make_tensor_value_info("logits", TensorProto.FLOAT, [1, 1, v_trim])
    node = helper.make_node("MatMul", ["hidden_states", "lm_head_weight"], ["logits"], name="lm_head_matmul")
    graph = helper.make_graph([node], "lm_head_cjk", [inp], [out], initializer=[w_init])
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 21)])
    model.ir_version = 10

    fp32_onnx_path = BUILD_DIR / "lm_head_cjk_fp32.onnx"
    convert_model_to_external_data(
        model,
        all_tensors_to_one_file=True,
        location="lm_head_cjk_fp32.onnx.data",
        size_threshold=1024,
        convert_attribute=False,
    )
    onnx.save_model(model, str(fp32_onnx_path))

    print("[4/5] Quantizing weights to INT4 (block_size=32) + BF16 IO conversion...")
    # Reload metadata + external data for quantizer
    q_model = onnx.load(str(fp32_onnx_path), load_external_data=False)
    load_external_data_for_model(q_model, str(BUILD_DIR))

    bf16_onnx_path = BUILD_DIR / "lm_head_cjk_int4_bf16.onnx"
    quantizer = _DQLOnlyQuantizer(
        model_path=fp32_onnx_path,
        output_path=bf16_onnx_path,
        skip_layers=[],
    )
    quantizer._model = q_model
    quant_cfg = QuantizationConfig.uniform(bits=4, block_size=32)
    matmul_info = quantizer._find_matmul_weights(q_model)
    print(f"  Found {len(matmul_info)} MatMul weight layer(s)")
    quantizer._quantize_to_dql(q_model, matmul_info, quant_cfg)

    converter = FP32Converter("bf16", convert_io=True)
    bf16_model = converter.convert_model(q_model)
    convert_model_to_external_data(
        bf16_model,
        all_tensors_to_one_file=True,
        location="lm_head_cjk_int4_bf16.onnx.data",
        size_threshold=1024,
        convert_attribute=False,
    )
    onnx.save_model(bf16_model, str(bf16_onnx_path))
    print(f"  Saved {bf16_onnx_path}")

    print("[5/5] Importing to MLIR and compiling lm_head_cjk.vmfb for SL2610...")
    mlir_path = BUILD_DIR / "lm_head_cjk.mlir"
    vmfb_path = QWEN_DIR / "lm_head_cjk.vmfb"

    subprocess.run(
        [
            sys.executable, "-m", "iree.compiler.tools.import_onnx",
            str(bf16_onnx_path), "-o", str(mlir_path), "--data-prop",
        ],
        check=True,
    )

    flags_doc = json.loads(COMPILE_FLAGS_PATH.read_text())
    entry = flags_doc["2.3.1"]
    compile_cmd = [
        str(Path(sys.executable).parent / "torq-compile"),
        str(mlir_path),
        "--iree-hal-target-backends=torq",
        "--torq-hw=SL2610",
        *entry["common"],
        *entry["lm_head"],
        "-o", str(vmfb_path),
    ]
    print("  Running:", " ".join(compile_cmd))
    subprocess.run(compile_cmd, check=True)
    print(f"DONE! {vmfb_path} ({vmfb_path.stat().st_size / 1024 / 1024:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
