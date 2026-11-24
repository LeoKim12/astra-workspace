# Synaptics Astra 통합 개발 워크스페이스 가이드 (SL2619 Rev A RDK & Torq NPU)

이 저장소(`LeoKim12/astra-workspace`)는 **Synaptics Astra SL2619 (Rev A RDK)**, **SL1680** (MPU / Yocto Linux) 및 **SR257 (Rev C RDK)** (MCU / RTOS) 개발을 위한 통합 워크스페이스 구성, 디렉터리 경로, Yocto OOBE 이미지 빌드/플래싱 절차, Standalone SDK 크로스 컴파일, 그리고 **Torq NPU 모델 컴파일 및 보드 추론 실습** 전체 과정을 문서화하고 자동화 스크립트를 관리합니다.

---

## 목차
1. [전체 워크스페이스 디렉터리 구조 및 주요 경로](#1-전체-워크스페이스-디렉터리-구조-및-주요-경로)
2. [GitHub 저장소(LeoKim12) 연동 구성](#2-github-저장소leokim12-연동-구성)
3. [타겟 하드웨어 설정 및 주의사항 (SL2619 Rev A RDK)](#3-타겟-하드웨어-설정-및-주의사항-sl2619-rev-a-rdk)
4. [Yocto BSP 및 OOBE 이미지 빌드 방법 (CROPS Docker)](#4-yocto-bsp-및-oobe-이미지-빌드-방법-crops-docker)
5. [SL2619 Standalone SDK 크로스 컴파일 툴체인 사용법](#5-sl2619-standalone-sdk-크로스-컴파일-툴체인-사용법)
6. [Pre-built / Custom OOBE 이미지 경로 및 보드 플래싱 방법](#6-pre-built--custom-oobe-이미지-경로-및-보드-플래싱-방법)
7. [Torq NPU 개발환경 및 모델 컴파일·추론 실습](#7-torq-npu-개발환경-및-모델-컴파일추론-실습)
8. [트러블슈팅 및 호스트 메모리 무결성 도구](#8-트러블슈팅-및-호스트-메모리-무결성-도구)

---

## 1. 전체 워크스페이스 디렉터리 구조 및 주요 경로

로컬 루트 경로: `/home/leo-kim/astra-workspace` ([astra-dev.code-workspace](./astra-dev.code-workspace))

```text
/home/leo-kim/astra-workspace/
├── README.md                          # 통합 개발환경·빌드·플래싱·Torq NPU 종합 가이드 (본 문서)
├── GEMINI.md                          # 타겟 보드 하드웨어 규칙 (SL2619 Rev A & SR257 Rev C)
├── astra-dev.code-workspace           # VS Code / Antigravity 멀티 루트 워크스페이스 설정
│
├── 01_mpu_yocto/                      # [MPU 공통 + 타겟별 빌드 분리] SL2619, SL1680 Yocto BSP
│   ├── README.md                      # MPU Yocto & 툴체인 상세 가이드
│   ├── sdk/                           # [공통] synaptics-astra/sdk (scarthgap_6.12_v2.6.1)
│   │   ├── auto.conf                  # 모든 MACHINE 빌드가 shared-cache 공유 + 병렬 스레드 안전 제한
│   │   ├── meta-synaptics/            # Synaptics BSP 메타 레이어
│   │   └── build-sl2619/              # SL2619 전용 빌드 디렉터리 (OOBE=enabled 설정 완료)
│   │       ├── conf/local.conf        # MACHINE="sl2619", Wayland, Qt6, aws-misdk(OOBE) 설정
│   │       └── tmp/deploy/images/sl2619/SYNAIMG/  # (Yocto 직접 빌드 시) 커스텀 eMMC 이미지 산출물 경로
│   ├── shared-cache/                  # [공통] SL2619 & SL1680 공유 캐시 (디스크/빌드 시간 절약)
│   │   ├── downloads/                 # 공통 DL_DIR (소스 타르볼 및 Git 미러 캐시)
│   │   └── sstate-cache/              # 공통 SSTATE_DIR (sstate 빌드 캐시)
│   ├── toolchains/                    # [별도] 호스트 앱 크로스 컴파일용 Standalone SDK 설치 경로
│   │   └── sl2619-cortexa55/          # SL2619 Cortex-A55 GCC 13.3.0 + Sysroot (torq-runtime 포함)
│   ├── scripts/                       # [공통] CROPS 컨테이너 실행 및 빌드 초기화 스크립트
│   │   ├── start-crops.sh             # CROPS Docker 컨테이너(Ubuntu 22.04 기반) 실행
│   │   ├── init-build.sh              # 컨테이너 내부에서 타겟별(sl2619, sl1680 등) OOBE 빌드 환경 로드
│   │   └── stream_verified_xz.py      # RAM 페이지 격리(Quarantine) 및 CRC64 검증 기반 SDK 추출기
│   └── doc/                           # synaptics-astra/doc 공식 문서 로컬 클론
│
├── 02_mcu_rtos/                       # [SR Series 전용] SR257(SR200) / SR110 MCU & RTOS 환경
│   ├── zephyr-sr200-ws/               # SR257 Rev C Zephyr RTOS 워크스페이스
│   ├── srsdk/                         # SR110 SRSDK 워크스페이스
│   └── sr-model-compiler/             # MCU Vela NPU 모델 컴파일러
│
├── 03_npu_torq/                       # [SL2619 Torq NPU 전용] IREE/MLIR 기반 Torq AI 개발 환경
│   ├── setup_torq_env.sh              # uv 기반 Python 3.12 가상환경(.venv-py312) 자동 구축 스크립트
│   ├── .venv-py312/                   # Python 3.12 가상환경 (torq-compiler 2.3.0, torq-runtime 2.3.0)
│   ├── torq-tools/                    # synaptics-torq/torq-tools (모델 변환/양자화/클린업)
│   ├── torq-examples/                 # synaptics-torq/torq-examples (Gemma3, Qwen, YOLOv8, Moonshine 등)
│   └── lab_sl2619/                    # SL2619 Torq NPU 6단계 모델 컴파일 & 보드 검증 실습 프로젝트
│       ├── README.md                  # 실습 상세 가이드
│       ├── run_torq_lab.py            # ONNX -> Cleanup -> BF16 -> MLIR -> VMFB -> 추론 검증 스크립트
│       └── artifacts/                 # 컴파일된 ONNX, MLIR, VMFB 및 보드 NPU 실행 결과 텐서
│
└── 04_tools/                          # [전 제품 공통 툴] 플래싱, ADB, GitHub 연동
    ├── setup_github_forks.sh          # LeoKim12 GitHub Fork 및 Dual-Remote(origin/upstream) 설정 스크립트
    ├── platform-tools/                # Google 공식 Android Platform Tools (adb, fastboot)
    │   └── (-> ~/.local/bin/adb 심볼릭 링크 연결 완료)
    └── usb-tool/                      # synaptics-astra/usb-tool (Astra Update 플래싱 툴)
        ├── update_emmc.sh             # Linux용 eMMC 이미지 플래싱 실행 스크립트
        ├── update_spi.sh              # Linux용 SPI 부트로더 플래싱 실행 스크립트
        ├── extract_verified_zip.py    # 분할 ZIP 아카이브 CRC32 검증 & RAM 격리 압축 해제 스크립트
        ├── astra-usbboot-images/
        │   └── sl2619/                # SL2619 USB Boot 모드 진입 시 램 부팅용 로더 이미지
        └── eMMCimg/                   # [Pre-built 이미지 저장 경로] SL2619 OOBE(v2.6.0) eMMC 플래싱 이미지
```

---

## 2. GitHub 저장소(`LeoKim12`) 연동 구성

공식 Synaptics 저장소 업데이트를 그대로 받아오면서(`upstream`), 커스텀 변경사항은 개인 GitHub 계정(`origin` -> `https://github.com/LeoKim12/...`)에서 관리할 수 있도록 Dual Remote 구조로 설정되어 있습니다.

| 로컬 경로 | `origin` (개인 작업용 Fork) | `upstream` (Synaptics 공식) |
| :--- | :--- | :--- |
| `/home/leo-kim/astra-workspace` | `https://github.com/LeoKim12/astra-workspace.git` | *(통합 워크스페이스 메타 저장소)* |
| `01_mpu_yocto/sdk` | `https://github.com/LeoKim12/sdk.git` | `https://github.com/synaptics-astra/sdk.git` |
| `01_mpu_yocto/sdk/meta-synaptics` | `https://github.com/LeoKim12/meta-synaptics.git` | `https://github.com/synaptics-astra/meta-synaptics.git` |
| `03_npu_torq/torq-examples` | `https://github.com/LeoKim12/torq-examples.git` | `https://github.com/synaptics-torq/torq-examples.git` |
| `03_npu_torq/torq-tools` | `https://github.com/LeoKim12/torq-tools.git` | `https://github.com/synaptics-torq/torq-tools.git` |

재설정이 필요할 때는 언제든 아래 스크립트를 실행하면 됩니다:
```bash
~/astra-workspace/04_tools/setup_github_forks.sh
```

---

## 3. 타겟 하드웨어 설정 및 주의사항 (SL2619 Rev A RDK)

현재 사용 중인 MPU 타겟 보드는 **Astra Machina SL2619 RDK Rev A**입니다.

### ① Yocto 머신 및 부트로더 호환성
* **Yocto `MACHINE` 이름**: `sl2619` (Rev A와 Rev B 모두 동일)
* **커널 DTB / U-Boot DTB**: `synaptics/sl2619-rdk.dtb` / `klamath-rdk.dtb`
* **보드 리비전 자동 감지**: 코어 모듈의 `SOFTWARE_STRAP[0]` (Pin B13, `-R34` = `1`: Rev A, `+R34` = `0`: Rev B) 하드웨어 스트랩을 통해 소프트웨어 수정 없이 자동 판별됩니다.

### ② [필수 주의] 40-Pin GPIO 시리얼 콘솔(UART) 연결 핀맵 (Rev A 전용)
> [!IMPORTANT]
> **SL2610/SL2619 Rev A 코어 모듈은 40핀 헤더의 UART RX 핀 번호가 `Pin 10`이 아니라 `Pin 28`입니다!**
> (`Pin 10`에 연결하면 부팅 로그는 출력되지만 호스트 PC에서 키보드 입력이 불가능합니다.)

| USB-TTL 케이블 신호 (선 색상) | SL2619 **Rev A** RDK 40핀 헤더 | SL2619 Rev B / SL16x0 40핀 헤더 | 기능 |
| :--- | :---: | :---: | :--- |
| **GND** (Black) | **Pin 6** | Pin 6 | Ground |
| **RXD - In** (White) | **Pin 8** | Pin 8 | `UART0_TX` (보드 출력 → PC 입력) |
| **TXD - Out** (Green) | **Pin 28** *(Rev A 전용)* | Pin 10 | `UART0_RX` (PC 출력 → 보드 입력) |
| **5V** (Red) | **NC (연결 금지)** | NC (연결 금지) | 3.3V 로직이므로 5V 연결 금지 |

---

## 4. Yocto BSP 및 OOBE 이미지 빌드 방법 (CROPS Docker)

Yocto Scarthgap (Linux Kernel `6.12.62`) 공식 빌드는 Ubuntu 22.04 기반의 `ghcr.io/synaptics-astra/crops:1.1.0` 컨테이너 내부에서 실행합니다.

### ① CROPS 빌드 컨테이너 실행
```bash
cd ~/astra-workspace/01_mpu_yocto
./scripts/start-crops.sh
```
* `01_mpu_yocto` 전체를 컨테이너에 마운트하므로 컨테이너 내부에서도 `sdk/`와 `shared-cache/`(`downloads`, `sstate-cache`)에 모두 접근합니다.

### ② 컨테이너 내부에서 SL2619 빌드 환경 초기화 및 이미지 빌드
```bash
# 컨테이너 내부 (현재 경로: /home/leo-kim/astra-workspace/01_mpu_yocto/sdk)
source ../scripts/init-build.sh sl2619
```
* [init-build.sh](./01_mpu_yocto/scripts/init-build.sh)에 `MACHINE=sl2619`, `ACCEPT_SYNA_EULA=1`, `OOBE=enabled`가 기본 적용되어 있습니다.
* [sdk/auto.conf](./01_mpu_yocto/sdk/auto.conf)를 통해 `DL_DIR`과 `SSTATE_DIR`이 `shared-cache/`로 자동 연결되며, 호스트 메모리(14GB RAM / 8코어)에서 OOM을 방지하기 위해 `BB_NUMBER_THREADS ?= "6"`, `PARALLEL_MAKE ?= "-j 6"`가 설정되어 있습니다.

```bash
# 옵션 1: OOBE 전체 데모 이미지 빌드 (Wayland + Weston + Qt6 + GStreamer + Torq Runtime + OOBE AI 데모)
bitbake astra-media-oobe

# 옵션 2: 기본 멀티미디어 이미지 빌드
bitbake astra-media

# 옵션 3: 호스트 크로스 컴파일용 Standalone SDK 인스톨러(.sh) 생성
bitbake astra-media -c do_populate_sdk
```

* **Yocto 커스텀 빌드 산출물 저장 경로**:
  `/home/leo-kim/astra-workspace/01_mpu_yocto/sdk/build-sl2619/tmp/deploy/images/sl2619/SYNAIMG/`

---

## 5. SL2619 Standalone SDK 크로스 컴파일 툴체인 사용법

Yocto 전체 이미지를 빌드하지 않고도 호스트 PC에서 즉시 SL2619(`cortex-a55`) 타겟용 C/C++ 애플리케이션과 Torq NPU 런타임 연동 앱을 크로스 컴파일할 수 있도록 Standalone SDK가 설치되어 있습니다.

* **툴체인 설치 경로**: `/home/leo-kim/astra-workspace/01_mpu_yocto/toolchains/sl2619-cortexa55`
* **타겟 Sysroot 경로**: `/home/leo-kim/astra-workspace/01_mpu_yocto/toolchains/sl2619-cortexa55/sysroots/cortexa55-poky-linux`
* **컴파일러 버전**: `aarch64-poky-linux-gcc (GCC) 13.3.0` (`-mcpu=cortex-a55+crypto`)

### 사용 방법
```bash
# 1. 새 터미널에서 SL2619 크로스 컴파일 환경 변수(CC, CXX, SDKTARGETSYSROOT, PKG_CONFIG_PATH 등) 로드
source ~/astra-workspace/01_mpu_yocto/toolchains/sl2619-cortexa55/environment-setup-cortexa55-poky-linux

# 2. 크로스 컴파일러 확인
$CC --version

# 3. 일반 C/C++ 앱 빌드
$CC my_app.c -o my_app

# 4. Torq NPU Runtime C/C++ 라이브러리 연동 앱 빌드
$CXX my_torq_app.cpp $(pkg-config --cflags --libs torq-runtime) -o my_torq_app
```

---

## 6. Pre-built / Custom OOBE 이미지 경로 및 보드 플래싱 방법

### ① 주요 이미지 및 툴 저장 경로
| 항목 | 절대 경로 |
| :--- | :--- |
| **플래싱 툴 루트 (`usb-tool`)** | `/home/leo-kim/astra-workspace/04_tools/usb-tool` |
| **Pre-built SL2619 OOBE eMMC 이미지** | `/home/leo-kim/astra-workspace/04_tools/usb-tool/eMMCimg` |
| **SL2619 USB Boot 로더 이미지** | `/home/leo-kim/astra-workspace/04_tools/usb-tool/astra-usbboot-images/sl2619` |
| **Linux용 `astra-update` 바이너리** | `/home/leo-kim/astra-workspace/04_tools/usb-tool/bin/linux/x86_64/astra-update` |
| **ADB / Fastboot 바이너리** | `/home/leo-kim/astra-workspace/04_tools/platform-tools/adb` (`~/.local/bin/adb` 링크) |

### ② SL2619 Rev A RDK 보드 eMMC 플래싱 절차
1. **하드웨어 확인**:
   * I/O 보드의 `SD_BOOT` 점퍼가 **제거(OFF)** 되어 있는지 확인합니다.
   * 보드 뒷면 이더넷 포트 옆의 **USB Type-C 2.0 포트**를 호스트 PC에 연결합니다.
   * `PWR-IN` USB-C 포트에 15V @ 1.8A PD 전원 어댑터를 연결합니다.
2. **호스트 PC에서 플래싱 스크립트 실행**:
   ```bash
   cd ~/astra-workspace/04_tools/usb-tool
   ./update_emmc.sh
   ```
   *(커스텀 Yocto 빌드 이미지를 플래싱할 때는 `./bin/linux/x86_64/astra-update -f ~/astra-workspace/01_mpu_yocto/sdk/build-sl2619/tmp/deploy/images/sl2619/SYNAIMG` 로 실행 가능)*
3. **USB Boot 모드 진입**:
   * I/O 보드의 **`USB_BOOT` 버튼을 누른 채로 `RESET` 버튼을 눌렀다 떼고**, 1~2초 후 `USB_BOOT` 버튼에서 손을 뗍니다.
   * 플래싱이 완료되면 **보드가 자동으로 재부팅될 때까지 대기**합니다.
4. **부팅 완료 후 ADB 연결 확인**:
   ```bash
   adb devices -l
   # 출력 예시:
   # sl2619                 device usb:1-4 transport_id:1
   ```

---

## 7. Torq NPU 개발환경 및 모델 컴파일·추론 실습

SL2619에 내장된 Coral Torq NPU용 컴파일러(`torq-compiler 2.3.0`)와 런타임(`torq-runtime 2.3.0`)은 Python 3.12 전용 wheel로 제공됩니다. 호스트 OS(Ubuntu 26.04)와 충돌하지 않도록 `uv` 기반 독립 Python 3.12 가상환경으로 구축되어 있습니다.

* **가상환경 경로**: `/home/leo-kim/astra-workspace/03_npu_torq/.venv-py312` (심볼릭 링크: `.venv`)
* **환경 재구축 스크립트**: [03_npu_torq/setup_torq_env.sh](./03_npu_torq/setup_torq_env.sh)
* **실습 프로젝트 경로**: [03_npu_torq/lab_sl2619](./03_npu_torq/lab_sl2619)

### ① 가상환경 활성화 및 6단계 자동 컴파일 실습 실행
```bash
source ~/astra-workspace/03_npu_torq/.venv-py312/bin/activate
python ~/astra-workspace/03_npu_torq/lab_sl2619/run_torq_lab.py
```

### ② Torq NPU 모델 컴파일 6단계 핵심 명령어 요약
```bash
# 1. ONNX 그래프 클린업 (Conv+BatchNorm 폴딩, 상수 폴딩) 및 ONNX Runtime 정합성 검증
torq-cleanup-model onnx conv_classifier_fp32.onnx -o conv_classifier_clean.onnx --verify

# 2. FP32 -> BF16 데이터 타입 변환 (또는 torq-quantize-model 로 INT8 양자화)
torq-convert-dtype onnx -d bf16 -i conv_classifier_clean.onnx -o conv_classifier_bf16.onnx

# 3. ONNX -> IREE/Torq MLIR Dialect 변환
python -m iree.compiler.tools.import_onnx conv_classifier_bf16.onnx -o conv_classifier_bf16.mlir --data-prop

# 4-A. 호스트 PC(x86_64) 내장 Torq 하드웨어 시뮬레이터용 VMFB 컴파일
torq-compile conv_classifier_bf16.mlir \
  --iree-hal-target-backends=torq \
  --torq-hw=SL2610 \
  --torq-target-host-triple=native \
  -o conv_classifier_host_sim.vmfb

# 4-B. SL2619 Rev A RDK 타겟 보드(ARM64 Cortex-A55 + Torq NPU) 배포용 VMFB 컴파일
torq-compile conv_classifier_bf16.mlir \
  --iree-hal-target-backends=torq \
  --torq-hw=SL2610 \
  -o conv_classifier_sl2619.vmfb

# 5. 호스트 시뮬레이터에서 추론 실행
torq-run-module \
  --module=conv_classifier_host_sim.vmfb \
  --device=torq \
  --function=main \
  --input=@sample_input.npy \
  --output=@torq_output.npy
```

### ③ 실제 SL2619 Rev A RDK 보드 Torq NPU에서 추론 및 벤치마크 실행
```bash
# 1. 컴파일된 타겟용 VMFB와 입력 데이터를 ADB로 SL2619 보드에 전송
adb push ~/astra-workspace/03_npu_torq/lab_sl2619/artifacts/conv_classifier_sl2619.vmfb /home/root/
adb push ~/astra-workspace/03_npu_torq/lab_sl2619/artifacts/sample_input.npy /home/root/

# 2. 보드 내 실제 Torq NPU 하드웨어(--device=torq)에서 추론 실행
adb shell "torq-run-module --module=/home/root/conv_classifier_sl2619.vmfb --device=torq --function=main --input=@/home/root/sample_input.npy --output=@/home/root/board_torq_output.npy"

# 3. 보드 내 Torq NPU 하드웨어 추론 성능 벤치마크
adb shell "iree-benchmark-module --module=/home/root/conv_classifier_sl2619.vmfb --device=torq --function=main --input=@/home/root/sample_input.npy --benchmark_repetitions=5"
```
* **검증 결과**: 호스트 Torq 시뮬레이터 출력(`torq_output.npy`)과 실제 SL2619 Rev A RDK 보드 Torq NPU 출력(`board_torq_output.npy`)이 **Bit-exact 100% 일치(`Max diff: 0.0`)**하며, FP32 ONNX Runtime 대비 Cosine Similarity `0.999990`을 달성했습니다.

---

## 8. 트러블슈팅 및 호스트 메모리 무결성 도구

2GB 이상의 대용량 아카이브(Standalone SDK `.sh`, OOBE eMMC 이미지 `.zip.000`/`.001`) 압축 해제 시 호스트 PC DRAM의 간헐적 단일 비트 플립(1-bit flip)으로 인한 `corrupt input data` / `Bad CRC-32` 오류를 원천 차단하기 위해 아래 두 스크립트가 포함되어 있습니다:
* **XZ 블록 단위 CRC64 검증 및 불량 RAM 페이지 격리(Quarantine) 스트리머**:
  [01_mpu_yocto/scripts/stream_verified_xz.py](./01_mpu_yocto/scripts/stream_verified_xz.py)
* **분할 ZIP 아카이브 가상 병합 및 엔트리별 CRC32 검증·RAM 격리 추출기**:
  [04_tools/usb-tool/extract_verified_zip.py](./04_tools/usb-tool/extract_verified_zip.py)
