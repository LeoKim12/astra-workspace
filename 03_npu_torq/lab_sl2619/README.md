# SL2619 Torq NPU 모델 컴파일 & 타겟 보드 추론 실습 가이드

이 디렉터리(`03_npu_torq/lab_sl2619`)는 **ONNX 모델 생성 → 그래프 최적화(`torq-cleanup-model`) → BF16/INT8 변환(`torq-convert-dtype`) → MLIR 변환 → SL2619 Torq NPU VMFB 바이너리 컴파일(`--torq-hw=SL2610`) → 시뮬레이터 및 타겟 보드 실행**까지의 End-to-End 파이프라인을 실습할 수 있도록 구성되어 있습니다.

---

## 1. 호스트 PC에서 원클릭 컴파일 & 시뮬레이터 검증 실행

```bash
cd ~/astra-workspace/03_npu_torq
source .venv-py312/bin/activate

# 6단계 파이프라인 자동 실행
python lab_sl2619/run_torq_lab.py
```

### 생성되는 산출물 (`lab_sl2619/artifacts/`)
| 파일명 | 설명 |
| :--- | :--- |
| `conv_classifier_fp32.onnx` | 원본 FP32 CNN ONNX 모델 (`1x3x32x32` 입력 → `1x10` 출력) |
| `conv_classifier_clean.onnx` | `torq-cleanup-model`로 Conv+BatchNorm 폴딩 및 상수 폴딩이 완료된 ONNX |
| `conv_classifier_bf16.onnx` | `torq-convert-dtype`으로 Torq NPU 연산용 BF16으로 변환된 ONNX |
| `conv_classifier_bf16.mlir` | IREE/Torq MLIR 중간 표현 파일 |
| `conv_classifier_host_sim.vmfb` | 호스트 PC(x86_64) 내장 Torq 하드웨어 시뮬레이터 실행용 VMFB |
| `conv_classifier_sl2619.vmfb` | **SL2619 Rev A RDK 보드(ARM64 Cortex-A55 + Torq NPU) 배포용 VMFB** |
| `sample_input.npy` / `torq_output.npy` | 테스트 입력 텐서 및 Torq NPU 시뮬레이터 추론 결과 |

---

## 2. 개별 CLI 명령어로 직접 컴파일해 보기

```bash
source ~/astra-workspace/03_npu_torq/.venv-py312/bin/activate
cd ~/astra-workspace/03_npu_torq/lab_sl2619/artifacts

# Step 1: ONNX 그래프 클린업 및 ONNX Runtime 정합성 검증
torq-cleanup-model onnx conv_classifier_fp32.onnx -o conv_classifier_clean.onnx --verify

# Step 2: FP32 -> BF16 데이터 타입 변환
torq-convert-dtype onnx -d bf16 -i conv_classifier_clean.onnx -o conv_classifier_bf16.onnx

# Step 3: ONNX -> MLIR 변환
python -m iree.compiler.tools.import_onnx conv_classifier_bf16.onnx -o conv_classifier_bf16.mlir --data-prop

# Step 4-A: 호스트 시뮬레이터용 VMFB 컴파일 (--torq-target-host-triple=native)
torq-compile conv_classifier_bf16.mlir \
  --iree-hal-target-backends=torq \
  --torq-hw=SL2610 \
  --torq-target-host-triple=native \
  -o conv_classifier_host_sim.vmfb

# Step 4-B: SL2619 타겟 보드용 VMFB 컴파일 (기본 ARM64 Cortex-A55 + SL2610/SL2619 Torq NPU)
torq-compile conv_classifier_bf16.mlir \
  --iree-hal-target-backends=torq \
  --torq-hw=SL2610 \
  -o conv_classifier_sl2619.vmfb

# Step 5: 호스트 시뮬레이터에서 실행
torq-run-module \
  --module=conv_classifier_host_sim.vmfb \
  --device=torq \
  --function=main \
  --input=@sample_input.npy
```

---

## 3. 플래싱된 SL2619 Rev A RDK 보드에서 VMFB 실행하기

OOBE 이미지(`astra-media-oobe`)에는 `torq-kernel-module`, `torq-runtime`(`torq-run-module`), `torq-runtime-python`이 기본 탑재되어 있습니다.

### 방법 A: ADB를 통한 파일 전송 및 실행 (USB-C 포트 연결 시)
```bash
# 호스트 PC에서 보드로 타겟용 VMFB와 입력 데이터 전송
adb push ~/astra-workspace/03_npu_torq/lab_sl2619/artifacts/conv_classifier_sl2619.vmfb /home/root/
adb push ~/astra-workspace/03_npu_torq/lab_sl2619/artifacts/sample_input.npy /home/root/

# 보드 내 실제 Torq NPU 하드웨어에서 추론 및 벤치마크 실행
adb shell "torq-run-module --module=/home/root/conv_classifier_sl2619.vmfb --device=torq --function=main --input=@/home/root/sample_input.npy"
```

### 방법 B: SSH(이더넷)를 통한 파일 전송 및 실행
```bash
# 보드 IP 확인 후 (예: 192.168.x.x, 계정: root / 비밀번호 없음)
scp ~/astra-workspace/03_npu_torq/lab_sl2619/artifacts/conv_classifier_sl2619.vmfb root@<BOARD_IP>:/home/root/
scp ~/astra-workspace/03_npu_torq/lab_sl2619/artifacts/sample_input.npy root@<BOARD_IP>:/home/root/

ssh root@<BOARD_IP> "torq-run-module --module=/home/root/conv_classifier_sl2619.vmfb --device=torq --function=main --input=@/home/root/sample_input.npy"
```
