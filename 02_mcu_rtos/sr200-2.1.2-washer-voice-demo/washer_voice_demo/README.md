# SR257 (SR200) Washer Voice Demo — Phase 1: HiFi5 Audio DSP Pipeline & Full-Touch LCD UI

Synaptics Astra **SR257 (SR200) Zephyr SDK 2.1.2** + Waveshare 7" 800×480 LCD/FT5336 패치셋 베이스 위에서, 향후 세탁기 Full-Touch LCD 메뉴 제어 및 음성 인식(KWS / STT / NLU / TTS) 데모를 위한 **1단계 오디오 파이프라인(HiFi5 DSP + CM85 LVGL UI)** 구축 및 실물 보드(SR257 RDK Rev C) 검증 문서입니다.

---

## 1. 시스템 아키텍처

### 코어별 역할 및 데이터 흐름
```text
┌────────────────────────────────────────────────────────────────────────────┐
│                           SR257 RDK Rev C                                  │
│                                                                            │
│  [온보드 DMIC (PDM, 16 kHz 32-bit Stereo)]                                  │
│         │ (ADMA1)                                                          │
│         ▼                                                                  │
│  ┌──────────────────────────────────────────────────────────────────────┐  │
│  │ HiFi5 DSP (Indus_HiFi5_rev3p0_swup, lp_uart3)                        │  │
│  │  • DMIC / I2S0 / ULP_I2C1 / TAS2572 단독 제어                        │  │
│  │  • DSP 체인: Mic Gain → AEC 훅 (NLMS) → NR 훅 (Hangover Gate) → Meter │  │
│  │  • APSRAM 비캐시 영역: DMA 슬랩 + 5초 녹음 버퍼 (640 KB)              │  │
│  └──────────────────────────┬───────────────────────────┬───────────────┘  │
│                             │ (ADMA2 / I2S0)            │ ipc0 (ipc-icbmsg │
│                             ▼                           │  / lp_mbox)      │
│                  [TI TAS2572 Speaker Amp]               ▼                  │
│                                           ┌─────────────────────────────┐  │
│                                           │ CM85 (lp_uart0, /dev/ttyUSB3)│  │
│                                           │  • LP PLL2 (98.304→12.288M) │  │
│                                           │  • WS 7" 800×480 LVGL 9 UI  │  │
│                                           │    - 세탁기 메뉴 UI (기본)   │  │
│                                           │    - Audio Test UI (전환)    │  │
│                                           │  • UART Shell (`audio ...`) │  │
│                                           └─────────────────────────────┘  │
└────────────────────────────────────────────────────────────────────────────┘
```

### 구현된 주요 기능
1. **HiFi5 Audio DSP 서버 (`hifi5/`)**
   - `hifi5/src/main.c`:
     - `dmic` (16 kHz / 32-bit Stereo, `lp_pdm_ser_div`, 3.072 MHz) 및 `i2s0` (`syna,ser-clk-div = 0xB`, 12.288 MHz 기준 16 kHz Stereo 32-bit) + `tas2572_l` (`ulp_i2c1 @ 0x48`) 단독 제어.
     - 5가지 오디오 검증 모드:
       - `1kHz Tone`: 정수 16포인트 1 kHz 사인파 테이블 → I2S0 → TAS2572
       - `Mic Monitor`: DMIC 캡처 → HiFi5 DSP 체인 → 실시간 L/R dBFS 및 레벨 미터 송신
       - `Record (5s)`: DMIC → HiFi5 DSP 체인 → APSRAM 5초 버퍼(640 KB) 저장
       - `Play Rec`: 녹음 버퍼 피크 스캔 후 -3 dBFS 자동 정규화(최대 64x) → I2S0 → TAS2572 재생
       - `Passthrough`: 실시간 `DMIC → Gain/AEC/NR → 출력 리미터(-15 dBFS) → I2S0 → TAS2572` (스피커 출력 프레임을 AEC 레퍼런스로 피드백)
     - `ipc0` (`ipc-icbmsg`) 서버: CM85 명령 수신 및 ~80 ms 주기 상태 이벤트(`dBFS`, 레벨%, 녹음/재생 시간, RX/TX 블록, DSP 처리 프레임 수) 전송.
   - `hifi5/src/dsp_proc.c` / `dsp_proc.h`:
     - **Stage 1**: 디지털 마이크 게인(`1x ~ 64x`, 32-bit 포화 클램핑)
     - **Stage 2 (`dsp_aec_process`)**: 32-tap Q15 NLMS 기반 AEC 레퍼런스 훅 (향후 상용/NatureDSP AEC 교체 가능)
     - **Stage 3 (`dsp_nr_process`)**: 256 ms Hangover + 발화 중 노이즈 플로어 동결 + Fast Attack / Slow Release 적용 NR 훅 (향후 NN-NS / NatureDSP NR 교체 가능)
     - **Stage 4**: 정수 기반 고속 dBFS / Peak 미터
2. **CM85 UI 및 IPC 클라이언트 (`src/`, `include/`)**
   - `include/audio_ipc_proto.h`: CM85 ↔ HiFi5 공유 IPC 패킷 정의 (`audio_ipc_cmd`, `audio_ipc_status_evt`).
   - `src/audio_pipeline.c`: `ipc0` 엔드포인트(`"audio_ipc"`) 클라이언트.
   - `src/ui_washer.c`: 세탁기 Full-Touch LCD 기본 화면 (가로 스크롤 코스 카드 4종 `Normal` / `AI Wash+Dry` / `Quick` / `Bedding`, `Start` → 원형 Arc 진행 표시 및 1초=1분 카운트다운, `Pause/Resume`, `Cancel` 확인 팝업, 하단 `Audio Test` 전환 버튼).
   - `src/ui_audio_test.c`: 오디오 파이프라인 검증 화면 (`HiFi5:OK/WAIT`, `DMIC/I2S0/TAS` 상태, L/R dBFS 바, 6개 모드 버튼, 볼륨 슬라이더, `1x/4x/16x/32x` 마이크 게인 및 **`NR` / `AEC` 토글 버튼**).
   - `src/audio_shell.c`: UART 셸 명령 (`audio tone|monitor|rec|play|pass|stop|vol|gain|nr|aec|status`).

---

## 2. Xtensa RJ-2024.4 툴체인 설치 및 환경 설정

1. **툴체인 및 코어 설치 경로**: `/home/leo-kim/astra-workspace/02_mcu_rtos/xtensa/RI-2022.10-linux/`
   - `XtDevTools` 분할 압축(`xtdevaa`~`xtdevad`) 해제 (`--strip-components=4`)
   - `Indus_HiFi5_rev3p0_swup` (기본 코어 등록: `config/default-params -> Indus_HiFi5_rev3p0_swup-params`)
   - `Indus_HiFi1_rev4p0_swup` (`--no-default` 등록)
2. **환경 스크립트**: `env_hifi.sh`
   - `XTENSA_TOOLCHAIN_PATH`, `XTENSA_CORE_HIFI5`, `XTENSA_CORE_HIFI1`, `HIFI5_XTENSA_SYSTEM`, `PATH`, `LM_LICENSE_FILE=5283@sjc1uvp-edalic15.synaptics.com` 설정.

---

## 3. 빌드 및 USB RAM 부팅 방법

### 1) CM85 + CM52 + HiFi5 Sysbuild 빌드
```bash
cd /home/leo-kim/astra-workspace/02_mcu_rtos/zephyr-sr200-2.1.2
source .venv/bin/activate
source env_hifi.sh

ZEPHYR_TOOLCHAIN_VARIANT=zephyr \
ZEPHYR_SDK_INSTALL_DIR=/home/leo-kim/zephyr-sdk-1.0.0 \
CMAKE_BUILD_PARALLEL_LEVEL=4 \
west build --sysbuild -p always -b sr257_rdk@C/sr257/cm85 \
  synaptics/samples/washer_voice_demo \
  -d build/washer_voice_demo -- \
  -DSB_CONFIG_APP_HIFI5=y -DSB_CONFIG_APP_HIFI1=n \
  -DSB_CONFIG_APP_HIFI5_SOURCE_DIR="\"$PWD/synaptics/samples/washer_voice_demo/hifi5\"" \
  -DSB_CONFIG_APP_HIFI5_XTENSA_CORE="\"Indus_HiFi5_rev3p0_swup\"" \
  -Dhifi5_XTENSA_SYSTEM="$HIFI5_XTENSA_SYSTEM" \
  -Dm52_app_BOARD=sr257_rdk@C/sr257/cm52 \
  -Dapbl_BOARD=sr257_rdk@C/sr257/cm85 \
  -Dmcuboot_BOARD=sr257_rdk@C/sr257/cm85
```

### 2) USB RAM 부팅 (SR257 Rev C, strap `000`, Audio Mute SW OFF)
```bash
cd /home/leo-kim/astra-workspace/02_mcu_rtos/zephyr-sr200-2.1.2
./hostboot_usb.sh washer_voice_demo
```
- `hostboot_usb.sh` 부팅 순서: `apbl` → `bootm52` → **`loadimg hifi5.subimg.bin`** → `bootm85` (CM85 `soc_late_init_hook()`이 LP 클럭 초기화 후 HiFi5 리셋을 단 1회 해제).

---

## 4. 발생했던 문제 및 해결 내역 (Troubleshooting Log)

| # | 증상 | 근본 원인 | 해결 방법 |
|---|---|---|---|
| **1** | RAM 부팅 완료 후 WS 7" LCD가 검은 화면이며 CM85 UART 응답 없음 | 프리빌트 VG-Lite GPU 라이브러리(`libvg_lite`)가 hard-float(`VFP`)로 빌드되어 있으나 `prj.conf`에 FPU 설정이 빠져 GPU 초기화 시 즉시 UsageFault(NOCP) 발생 | `prj.conf`에 **`CONFIG_FPU=y`**, **`CONFIG_FPU_SHARING=y`** 추가 및 클린 재빌드 |
| **2** | `1kHz Tone` 및 `Mic Monitor`는 정상이나 `Record → Play Rec` 시 스피커 소리가 들리지 않음 | ① DMIC 입력 레벨이 `-39 ~ -45 dBFS`로 1 kHz 톤(-12 dBFS) 대비 매우 작음<br>② I2S TX 종료 시 `frame_clk_freq = 0` 리셋 누락으로 DMIC ↔ I2S0 전환 시 클럭/ADMA 재초기화 불완전 가능성 | ① `Play Rec` 시작 시 피크 스캔 후 **-3 dBFS 자동 정규화(최대 64x)** 적용 및 Mic Gain 단계 `1x/4x/16x/32x` 확장 (실측상 `16x~32x` 적정)<br>② `i2s_tx_teardown()`에 `i2s_configure(..., frame_clk_freq = 0)` 리셋 추가 |
| **3** | `Passthrough` 버튼을 누르면 화면이 꺼지고 CM52/CM85 모두 리셋됨 | Mic Gain `32x` + Volume `24` 상태에서 온보드 DMIC와 근접한 TAS2572 스피커 간 즉시 풀스케일(0 dBFS) 하울링 발생 → Class-D 앰프 전류 스파이크로 5V 브라운아웃 리셋 | Passthrough 출력에 **-15 dBFS 소프트 리미터** 및 안전 볼륨(최대 16)/게인 상한 적용, `dmic_trigger` → `i2s_trigger` 순서 정렬 (실측상 `1x` 게인에서 하울링 없이 동작) |
| **4** | Ubuntu(glibc 2.41+)에서 `xt-clang` 실행 시 `libXtensaCodeGen.so: cannot enable executable stack` 크래시 | 구버전 Xtensa 코어 `.so`의 ELF `PT_GNU_STACK`에 `PF_X` 플래그가 설정되어 glibc 2.41+ `dlopen()`이 거부 | `Indus_HiFi5_rev3p0_swup` 및 `Indus_HiFi1_rev4p0_swup`의 `.so` 파일에서 `PT_GNU_STACK` `PF_X` 비트 제거 |
| **5** | HiFi5 통합 후 `HiFi5: WAIT` 지속 (1차) | APBL은 CM85에서 실행되므로 `bootm85` 이후 호출한 `boothifi5`가 무시됨 | `hostboot_usb.sh`에서 HiFi5 로드를 `bootm85` **이전**으로 이동 |
| **6** | `ipc0` 공유 메모리를 `0x325FE000/0x325FF000`으로 이동하자 `hifi5.subimg.bin`이 1.01 MB로 커지고 USB 업로드 50%에서 멈춤 | `Kconfig.rdk`의 `SR257_DSP_RESET_MEM_ADDR`이 `cm85_tx_to_hifi5_region` 주소를 그대로 참조하므로 `.ResetVector.text`가 `0x325FF000`으로 밀려남 (원래 설계상 리셋 벡터 실행 직후 `0x32501000`을 `ipc0`가 재사용) | `ipc0` 주소 오버라이드를 기본값(`0x32500000` / `0x32501000`)으로 원복 → `hifi5.subimg.bin` **162 KB** 정상화 |
| **7** | HiFi5 통합 후 `HiFi5: WAIT` 지속 (2차) | ① `boothifi5`가 `bootm85` 전에 HiFi5를 먼저 실행해 `0x32501000` 리셋 벡터를 `ipc0`가 덮어씀<br>② CM85 `soc_late_init_hook()`이 이미 `release_cpu_reset_hifi5(0x32500800)`를 호출하는데 `audio_pipeline_init()`에서 중복 호출해 이미 덮어씌워진 `0x32501000`으로 재점프 | ① `hostboot_usb.sh`에서 `--op boothifi5` → **`--op loadimg`**(적재만 수행)으로 변경<br>② `audio_pipeline_init()`의 중복 `release_cpu_reset_hifi5()` 제거 및 300 ms 대기 후 `ipc0` 오픈 → **`HiFi5:OK` 연결 성공** |
| **8** | HiFi5 `NR ON` 시 음성이 끊김 | 경량 노이즈 게이트에 Hangover가 없고 발화 중에도 노이즈 플로어가 상승해 음절 사이마다 게이트가 닫힘 | `dsp_nr_process()`에 **256 ms Hangover(16블록)**, 발화 중 노이즈 플로어 동결, `1.6x` 문턱값, Fast Attack(~2 ms) / Slow Release(~120 ms), `-12 dB` 감쇠 적용 |

---

## 5. 향후 작업 계획 (Phase 2+)
- **Half-Duplex 음성 제어 플로우**: TTS/효과음 재생 시 DMIC 게이팅 또는 HiFi5 AEC 강화 적용
- **음성 인식 연동**: 온디바이스 TORQ NPU KWS (`synaptics/samples/drivers/npu/kws`) + STT / NLU / TTS 파이프라인 연결
- **세탁기 메뉴 확장**: 물온도 / 헹굼 / 탈수 / 예약 옵션 및 음성 명령 → LVGL UI 실시간 상태 제어
