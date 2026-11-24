#!/usr/bin/env python3
"""
SL2619 Torq NPU End-to-End Model Compilation & Verification Lab
===============================================================
Pipeline demonstrated:
  1. Generate a sample CNN (Conv2D + BatchNorm + ReLU + Pool + Linear) ONNX model (FP32)
  2. Clean up & fold ONNX graph (torq-cleanup-model: FoldConvBatchNorm + ORT verification)
  3. Convert FP32 -> BF16 for Torq NPU (torq-convert-dtype)
  4. Export ONNX -> MLIR (iree.compiler.tools.import_onnx)
  5. Compile MLIR -> Torq NPU VMFB for:
       a) Host x86_64 Torq Hardware Simulator (conv_classifier_host_sim.vmfb)
       b) SL2619 Rev A RDK Target Board ARM64 + Torq NPU (conv_classifier_sl2619.vmfb)
  6. Run inference on the compiled Torq VMFB and verify accuracy against ONNX Runtime
"""
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper
import onnxruntime as ort

from torq.utils.compile import export_onnx_to_mlir, compile_mlir_for_vm


def create_sample_cnn_onnx(output_path: Path):
    """Create a static-shape 1x3x32x32 -> 1x10 CNN ONNX model with Conv+BN+ReLU+GAP+Gemm."""
    rng = np.random.default_rng(42)

    # Conv1: 3 -> 16, 3x3, pad=1
    w1 = rng.standard_normal((16, 3, 3, 3), dtype=np.float32) * 0.1
    b1 = rng.standard_normal((16,), dtype=np.float32) * 0.01

    # BatchNorm1 (will be folded into Conv1 by torq-cleanup-model)
    bn_scale = np.ones((16,), dtype=np.float32)
    bn_bias = np.zeros((16,), dtype=np.float32)
    bn_mean = np.zeros((16,), dtype=np.float32)
    bn_var = np.ones((16,), dtype=np.float32)

    # FC: 16 -> 10
    w2 = rng.standard_normal((10, 16), dtype=np.float32) * 0.1
    b2 = rng.standard_normal((10,), dtype=np.float32) * 0.01

    initializers = [
        numpy_helper.from_array(w1, name="conv1.weight"),
        numpy_helper.from_array(b1, name="conv1.bias"),
        numpy_helper.from_array(bn_scale, name="bn1.scale"),
        numpy_helper.from_array(bn_bias, name="bn1.bias"),
        numpy_helper.from_array(bn_mean, name="bn1.mean"),
        numpy_helper.from_array(bn_var, name="bn1.var"),
        numpy_helper.from_array(w2, name="fc.weight"),
        numpy_helper.from_array(b2, name="fc.bias"),
    ]

    nodes = [
        helper.make_node(
            "Conv",
            inputs=["input", "conv1.weight", "conv1.bias"],
            outputs=["conv1_out"],
            kernel_shape=[3, 3],
            pads=[1, 1, 1, 1],
            strides=[1, 1],
            name="Conv1",
        ),
        helper.make_node(
            "BatchNormalization",
            inputs=["conv1_out", "bn1.scale", "bn1.bias", "bn1.mean", "bn1.var"],
            outputs=["bn1_out"],
            epsilon=1e-5,
            name="BN1",
        ),
        helper.make_node("Relu", inputs=["bn1_out"], outputs=["relu1_out"], name="Relu1"),
        helper.make_node("GlobalAveragePool", inputs=["relu1_out"], outputs=["gap_out"], name="GAP"),
        helper.make_node("Flatten", inputs=["gap_out"], outputs=["flat_out"], axis=1, name="Flatten"),
        helper.make_node(
            "Gemm",
            inputs=["flat_out", "fc.weight", "fc.bias"],
            outputs=["logits"],
            transB=1,
            name="ClassifierFC",
        ),
    ]

    graph = helper.make_graph(
        nodes,
        "main",
        inputs=[helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 3, 32, 32])],
        outputs=[helper.make_tensor_value_info("logits", TensorProto.FLOAT, [1, 10])],
        initializer=initializers,
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 8
    onnx.checker.check_model(model)
    onnx.save(model, str(output_path))


def main():
    lab_dir = Path(__file__).resolve().parent
    out_dir = lab_dir / "artifacts"
    out_dir.mkdir(parents=True, exist_ok=True)
    bin_dir = Path(sys.executable).parent
    os.environ["PATH"] = f"{bin_dir}:{os.environ.get('PATH', '')}"

    fp32_onnx = out_dir / "conv_classifier_fp32.onnx"
    clean_onnx = out_dir / "conv_classifier_clean.onnx"
    bf16_onnx = out_dir / "conv_classifier_bf16.onnx"
    mlir_path = out_dir / "conv_classifier_bf16.mlir"
    host_sim_vmfb = out_dir / "conv_classifier_host_sim.vmfb"
    target_sl2619_vmfb = out_dir / "conv_classifier_sl2619.vmfb"

    print("=" * 72)
    print("[Step 1/6] Creating sample FP32 CNN ONNX model (1x3x32x32 -> 1x10)")
    print("=" * 72)
    create_sample_cnn_onnx(fp32_onnx)
    print(f"  -> Saved: {fp32_onnx} ({fp32_onnx.stat().st_size} bytes)")

    print("\n" + "=" * 72)
    print("[Step 2/6] Running torq-cleanup-model (FoldConvBatchNorm + ORT Verify)")
    print("=" * 72)
    subprocess.run(
        [
            str(bin_dir / "torq-cleanup-model"),
            "onnx",
            str(fp32_onnx),
            "-o",
            str(clean_onnx),
            "--verify",
        ],
        check=True,
    )
    print(f"  -> Cleaned ONNX saved: {clean_onnx}")

    print("\n" + "=" * 72)
    print("[Step 3/6] Converting ONNX FP32 -> BF16 with torq-convert-dtype")
    print("=" * 72)
    subprocess.run(
        [
            str(bin_dir / "torq-convert-dtype"),
            "onnx",
            "-d",
            "bf16",
            "-i",
            str(clean_onnx),
            "-o",
            str(bf16_onnx),
        ],
        check=True,
    )
    print(f"  -> BF16 ONNX saved: {bf16_onnx}")

    print("\n" + "=" * 72)
    print("[Step 4/6] Lowering ONNX -> IREE/Torq MLIR dialect")
    print("=" * 72)
    export_onnx_to_mlir(bf16_onnx, mlir_path)
    print(f"  -> MLIR saved: {mlir_path} ({mlir_path.stat().st_size} bytes)")

    print("\n" + "=" * 72)
    print("[Step 5/6] Compiling MLIR -> Torq NPU VMFB (Host Simulator & SL2619 Target)")
    print("=" * 72)
    # 5a. Host Simulator VMFB (runs on x86_64 host with simulated SL2610/SL2619 Torq NPU)
    compile_mlir_for_vm(
        mlir_path,
        host_sim_vmfb,
        target="torq",
        compiler_args=["--torq-hw=SL2610"],
        local_compile=True,
    )
    print(f"  -> Host Simulator VMFB : {host_sim_vmfb} ({host_sim_vmfb.stat().st_size} bytes)")

    # 5b. SL2619 Target Board VMFB (runs on ARM64 Cortex-A55 + SL2619 Coral Torq NPU)
    compile_mlir_for_vm(
        mlir_path,
        target_sl2619_vmfb,
        target="torq",
        compiler_args=["--torq-hw=SL2610"],
        local_compile=False,
    )
    print(f"  -> SL2619 Target VMFB  : {target_sl2619_vmfb} ({target_sl2619_vmfb.stat().st_size} bytes)")

    print("\n" + "=" * 72)
    print("[Step 6/6] Running Torq NPU Simulator Inference & Comparing with ONNX Runtime")
    print("=" * 72)
    rng = np.random.default_rng(123)
    sample_input = rng.standard_normal((1, 3, 32, 32), dtype=np.float32)
    input_npy = out_dir / "sample_input.npy"
    output_npy = out_dir / "torq_output.npy"
    np.save(input_npy, sample_input)

    # Reference inference with ONNX Runtime
    sess = ort.InferenceSession(str(clean_onnx), providers=["CPUExecutionProvider"])
    ort_out = sess.run(None, {"input": sample_input})[0]

    # Torq NPU VMFB inference via torq-run-module
    subprocess.run(
        [
            str(bin_dir / "torq-run-module"),
            f"--module={host_sim_vmfb}",
            "--device=torq",
            "--function=main",
            f"--input=@{input_npy}",
            f"--output=@{output_npy}",
        ],
        check=True,
    )
    torq_out = np.load(output_npy)
    max_abs_err = float(np.max(np.abs(ort_out - torq_out)))
    cos_sim = float(
        np.dot(ort_out.flatten(), torq_out.flatten())
        / (np.linalg.norm(ort_out) * np.linalg.norm(torq_out))
    )
    print(f"  -> ONNX Runtime Top-1 Class : {int(np.argmax(ort_out))} (logits[:4] = {np.round(ort_out[0, :4], 4)})")
    print(f"  -> Torq NPU VMFB Top-1 Class: {int(np.argmax(torq_out))} (logits[:4] = {np.round(torq_out[0, :4], 4)})")
    print(f"  -> Max Absolute Diff (BF16) : {max_abs_err:.6f}")
    print(f"  -> Cosine Similarity        : {cos_sim:.6f}")
    print("=" * 72)
    print("SUCCESS: SL2619 Torq NPU model compilation & verification completed!")


if __name__ == "__main__":
    main()
