# Synaptics Astra Multi-Product Development Workspace Guide

이 워크스페이스는 **SL2619**, **SL1680** (MPU / Yocto Linux) 및 **SR Series (SR110 / SR257)** (MCU / RTOS)를 하나의 일관된 구조에서 개발·빌드·플래싱할 수 있도록 구성되어 있습니다.

---

## 1. 전체 디렉터리 구조 (공통 영역 vs 타겟별 분리 영역)

```text
/home/leo-kim/astra-workspace/
├── 01_mpu_yocto/                  # [MPU 공통 + 타겟별 빌드 분리] SL2619, SL1680 Yocto BSP
│   ├── sdk/                       # [공통] synaptics-astra/sdk (scarthgap_6.12_v2.6.1)
│   │   ├── auto.conf              # [공통] 모든 MACHINE 빌드가 shared-cache를 공유하도록 자동 링크
│   │   ├── meta-synaptics/        # [공통/커스텀] Synaptics BSP 메타 레이어
│   │   ├── build-sl2619/          # [별도: SL2619] Astra Machina SL2619 RDK 빌드 폴더
│   │   └── build-sl1680/          # [별도: SL1680] (추후) Astra Machina SL1680 RDK 빌드 폴더
│   ├── shared-cache/              # [공통] SL2619 & SL1680 공유 캐시 (디스크/빌드 시간 절약)
│   │   ├── downloads/             # 공통 DL_DIR (소스 타르볼 및 Git 미러 캐시)
│   │   └── sstate-cache/          # 공통 SSTATE_DIR (네이티브 툴 및 공통 패키지 빌드 캐시)
│   ├── toolchains/                # [별도] 호스트 앱 크로스 컴파일용 Standalone SDK 설치 경로
│   │   ├── sl2619-cortexa55/      # SL261x / SL1640 / SL1620 공통 Cortex-A55 툴체인
│   │   └── sl1680-cortexa73/      # SL1680 전용 Cortex-A73 툴체인
│   ├── scripts/                   # [공통] CROPS 컨테이너 실행 및 빌드 초기화 스크립트
│   │   ├── start-crops.sh         # CROPS Docker 컨테이너(Ubuntu 22.04 기반) 실행
│   │   └── init-build.sh          # 컨테이너 내부에서 타겟별(sl2619, sl1680 등) 빌드 환경 로드
│   └── doc/                       # [공통] synaptics-astra/doc 공식 문서
│
├── 02_mcu_rtos/                   # [SR Series 전용] MCU / Zephyr / FreeRTOS 환경
│   ├── zephyr-sr200-ws/           # [별도: SR257/SR200] Zephyr RTOS 워크스페이스
│   ├── srsdk/                     # [별도: SR110/SR100] SRSDK 워크스페이스
│   ├── sr-model-compiler/         # [공통: SR Series] MCU용 NPU 모델 컴파일러
│   └── .venv/                     # [공통: SR Series] West / CMake / Host Tool Python 가상환경
│
├── 03_npu_torq/                   # [SL2619 & Torq NPU 전용] IREE/MLIR 기반 Torq AI 환경
│   ├── torq-tools/                # synaptics-torq/torq-tools (모델 변환/양자화/클린업)
│   ├── torq-examples/             # synaptics-torq/torq-examples (VMFB 추론/벤치마크 데모)
│   ├── setup_torq_env.sh          # Python 3.12 기반 Torq 가상환경(.venv-py312) 자동 구축 스크립트
│   └── (추후 SL1680 추가 시 ../03_npu_synap/ 으로 SyNAP 환경 분리)
│
└── 04_tools/                      # [전 제품 공통 툴]
    └── usb-tool/                  # synaptics-astra/usb-tool (astra-update: SL2619 & SL1680 플래싱)
```

---

## 2. SL2619 Yocto 전체 이미지 빌드 방법

### Step 1: 호스트 Docker 설치 확인 (최초 1회)
Yocto Scarthgap 공식 빌드는 Ubuntu 22.04 기반의 `ghcr.io/synaptics-astra/crops:1.1.0` 컨테이너에서 수행합니다.
```bash
sudo apt update && sudo apt install -y docker.io
sudo usermod -aG docker $USER
newgrp docker
```

### Step 2: CROPS 빌드 컨테이너 시작
[start-crops.sh](file:///home/leo-kim/astra-workspace/01_mpu_yocto/scripts/start-crops.sh)는 `01_mpu_yocto` 전체를 마운트하여 컨테이너 안에서도 `sdk/`와 `shared-cache/`에 모두 접근할 수 있게 해줍니다.
```bash
cd ~/astra-workspace/01_mpu_yocto
./scripts/start-crops.sh
```

### Step 3: 컨테이너 내부에서 SL2619 환경 로드 및 이미지 빌드
```bash
# 컨테이너 내부 (workdir: /home/leo-kim/astra-workspace/01_mpu_yocto/sdk)
source ../scripts/init-build.sh sl2619

# 기본 멀티미디어 이미지 빌드 (Wayland + Weston + GStreamer + Torq Runtime)
bitbake astra-media

# OOBE 전체 데모 이미지 빌드 (init-build.sh 에 OOBE=enabled 기본 적용됨)
bitbake astra-media-oobe

# (선택) SD 카드 부팅용 wic.zip 이미지가 필요한 경우 local.conf에 IMAGE_FSTYPES += " wic.zip" 추가
# (선택) 호스트 크로스 컴파일용 Standalone SDK 인스톨러 생성:
bitbake astra-media -c do_populate_sdk
```
- **빌드 산출물 위치**: `01_mpu_yocto/sdk/build-sl2619/tmp/deploy/images/sl2619/SYNAIMG/`
- **추후 SL1680 빌드 시**: 컨테이너 내부에서 `source ../scripts/init-build.sh sl1680` 만 실행하면 `build-sl1680` 폴더가 생성되며, `shared-cache/downloads`와 `shared-cache/sstate-cache`를 그대로 재사용하여 빠르게 빌드됩니다.

---

## 2-1. SL2619 Rev A RDK 보드 OOBE 이미지 플래싱 방법

현재 `04_tools/usb-tool/eMMCimg/` 경로에 무결성 검증(CRC32 + GZIP 검증)이 완료된 공식 SL2619 OOBE 이미지(`astra-media-oobe-sl2619`, Scarthgap Kernel 6.12 v2.6.0)가 준비되어 있습니다.

> [!IMPORTANT]
> **SL2619 Rev A RDK 보드 전용 하드웨어 주의사항 (40-Pin UART 핀맵)**
> - Yocto 머신 설정(`MACHINE=sl2619`) 및 USB 부트 이미지(`astra-usbboot-images/sl2619`)는 Rev A / Rev B 공통(보드 내부 `SOFTWARE_STRAP[0]` 핀스트랩으로 자동 판별)입니다.
> - 단, **40핀 GPIO 헤더에 USB-TTL 시리얼 콘솔을 연결할 때 SL2619 Rev A 코어 모듈은 보드 RX 핀이 `Pin 10`이 아니라 `Pin 28`입니다!**
>   - `GND` (Black): **Pin 6**
>   - `Board TX` ← USB-TTL `RXD` (White): **Pin 8**
>   - `Board RX` ← USB-TTL `TXD` (Green): **Pin 28** *(※ Rev A 전용! Rev B는 Pin 10)*

### 플래싱 실행 절차
1. **점퍼 및 케이블 확인**:
   - I/O 보드의 `SD_BOOT` 점퍼가 **분리(OFF)** 되어 있는지 확인합니다.
   - 호스트 PC와 보드의 **USB Type-C 2.0 데이터 포트**(이더넷 포트 바로 옆 USB-C 포트)를 연결합니다.
   - 보드의 `PWR-IN` USB-C 포트에 15V PD 전원 어댑터를 연결합니다.
2. **호스트 PC에서 플래싱 대기 시작**:
   ```bash
   cd ~/astra-workspace/04_tools/usb-tool
   ./update_emmc.sh
   ```
3. **보드 USB Boot 모드 진입**:
   - I/O 보드의 **`USB_BOOT` 버튼을 누른 상태**를 유지하면서 **`RESET` 버튼을 짧게 눌렀다 뗍니다** (약 1~2초 후 `USB_BOOT` 버튼에서 손을 뗍니다).
   - 호스트 터미널에서 자동으로 SL2619 보드를 인식하고 USB U-Boot 부팅 후 `eMMCimg/`의 16개 파티션 이미지를 플래싱합니다.
   - 플래싱 완료 후 **보드가 스스로 재부팅될 때까지 기다립니다** (수동 리셋 시 파티션 손상 주의).

---

## 3. SL2619 Standalone SDK 크로스 컴파일 툴체인 사용 방법

Yocto 전체 이미지를 매번 다시 빌드하지 않고도 호스트에서 SL2619 타겟용 C/C++ 애플리케이션, 커널, Torq Runtime 연동 앱(`pkg-config --cflags --libs torq-runtime`), GStreamer/Qt6 앱을 즉시 크로스 컴파일할 수 있도록 `01_mpu_yocto/toolchains/sl2619-cortexa55`에 설치되어 있습니다.

```bash
# 1. 크로스 컴파일 환경 변수(CC, CXX, LD, PKG_CONFIG_PATH, SDKTARGETSYSROOT 등) 로드
source ~/astra-workspace/01_mpu_yocto/toolchains/sl2619-cortexa55/environment-setup-cortexa55-poky-linux

# 2. 크로스 컴파일러 버전 및 빌드 확인
$CC --version
# aarch64-poky-linux-gcc (GCC) 13.3.0 (-mcpu=cortex-a55+crypto --sysroot=...)

# 3. Torq Runtime C/C++ 앱 빌드 시 pkg-config 활용 가능
pkg-config --cflags --libs torq-runtime
```

---

## 4. SL2619 Torq NPU 개발 환경 (Host Python 3.12)

`torq-compiler` 및 `torq-runtime` 공식 wheel 패키지는 **Python 3.12 (`cp312`)** 전용으로 배포됩니다. 호스트 OS(Ubuntu 26.04, 기본 Python 3.14)에서 충돌 없이 Python 3.12 가상환경을 만들려면 `uv`를 사용한 뒤 [setup_torq_env.sh](file:///home/leo-kim/astra-workspace/03_npu_torq/setup_torq_env.sh)를 실행하세요.

```bash
# 1. uv 설치 (최초 1회)
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Python 3.12 가상환경(.venv-py312) 생성 및 torq-compiler / torq-tools / torq-runtime 설치
cd ~/astra-workspace/03_npu_torq
./setup_torq_env.sh

# 3. 가상환경 활성화
source ~/astra-workspace/03_npu_torq/.venv-py312/bin/activate
```
