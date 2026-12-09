# SR257 (SR200) Zephyr SDK 2.1.2 — WS 7" LCD · OV5647 Full ISP 720p · Video Call Patchset & Porting Guide

공식 **Synaptics Astra SR257 Zephyr SDK 2.1.2 (`NR-163068-SW-1-SR257_Zephyr_2.1.2.zip`)** 베이스 위에 아래 3가지 하드웨어/데모 커스터마이징을 **최소 diff**로 이식하고 실물 보드(SR257 Rev C ↔ SL1680)에서 양방향 H.264 영상통화까지 검증한 패치셋 및 2.1.3 업그레이드 참조 문서입니다.

## 검증 환경
- **SR200**: SR257 RDK Rev C (non-ROMK, strap `000` USB RAM boot)
  - LCD/터치: Waveshare 7-inch DSI LCD (B) 800×480 (TC358762 + 패널 MCU `0x45` + FT5336 터치 `0x38`, `lp_i2c2`)
  - 카메라: OV5647 MIPI-CSI1 (2-lane RAW10 BGGR, `0x36` on `lp_i2c1`, 외부 25 MHz XCLK)
  - Wi-Fi: 4381 SDIO (`rtp_video_call`, TCP 제어 `6000`, UDP discovery `6001`, RTP RX `5000` / TX `5001`)
- **SL1680**: Astra Machina Linux (Weston Wayland `wayland-1`), Waveshare 7-inch 800×480 MIPI-DSI LCD, Logitech Brio 100 USB 카메라 (`/dev/video2` Video Capture)

---

## 패치셋 구성

```text
sr200-2.1.2-ws7-ov5647-patchset/
├── README.md
├── apply_patches.sh
├── flash_emmc_usb.sh
├── hostboot_usb.sh
├── emmc_image/
│   ├── SHA256SUMS
│   ├── eMMC/
│   │   ├── preboot.subimg.bin
│   │   ├── hpcore.subimg.bin
│   │   └── ulpcore.subimg.bin
│   └── hosttool/
│       ├── keys.bin, spk.bin, bootloader.bin, flash.json
│       └── syna_mcu_host_tool.py
├── patches/
│   ├── synaptics/
│   │   ├── 0001-ws7-lcd-idle-main-and-ft5336-touch.patch
│   │   ├── 0002-ov5647-csi1-driver-and-720p-full-isp.patch
│   │   ├── 0003-video-call-hd-venc-idr15-qp26-and-rtp-350us-pacing.patch
│   │   └── 0004-video-call-low-latency-rx-lvgl-16ms-jitter-20ms.patch
│   └── srsdk/
│       ├── 0001-ws7-cpcb-ovl1-offset-and-idle-main-native-size.patch
│       └── 0002-ov5647-full-isp-adapter-and-pq-tuning.patch
└── sl1680/
    ├── 0001-sl1680-rtp-video-call-ws7-800x480-and-h264-tx-fix.patch
    ├── rtp_video_call_ws7.py
    ├── rtp-video-call.service
    └── videocall.png
```

---

## 1. Waveshare 7-inch 800×480 LCD & FT5336 터치 수정사항

### 패치 파일
- `patches/synaptics/0001-ws7-lcd-idle-main-and-ft5336-touch.patch`
- `patches/srsdk/0001-ws7-cpcb-ovl1-offset-and-idle-main-native-size.patch`

### 증상 및 원인 / 수정 내용
1. **LCD 바둑판/픽셀 깨짐 및 깜박임 (`LV_COLOR_DEPTH=16` 유지)**
   - **원인 1 (CPCB OVL1 레지스터 오프셋 버그)**: `astra_sr/sr22x/drivers/display/cpcb/gfxss_cpcb.c`에서 `RA_OVL_CTRL` 및 `RA_OVL_ALP_UD`를 `RA_CPCB0_OVL1` 오프셋 없이 기록하여 GRAPHICS 오버레이 합성이 깨짐.
     - **수정**: `(reg_addr + RA_CPCB0_OVL1)` 기준으로 수정.
   - **원인 2 (MAIN 0 유휴 배경 부재)**: GRAPHICS 1(LVGL)만 단독 구동 시 MAIN 0 plane이 비어 CPCB 합성이 불안정해짐.
     - **수정**: `synaptics/drivers/display/display_syna_sr2xx.c`의 `display_syna_sr2xx_resume_display()`에서 48×48 검정 RGB888 `ws7_idle_main_frame`을 `DISPLAY_PLANE_VIDEO` (`MAIN 0`)에 1회 큐잉하고, `astra_sr/sr22x/drivers/display/client/gfxss_client.c`에서 해당 프레임은 네이티브 48×48 크기를 유지하도록 처리(`display_syna_sr2xx_is_idle_main_frame` weak 심볼).
2. **FT5336 터치 무반응 및 좌표 반전**
   - **원인 1 (패널 MCU 터치 리셋 미해제)**: `synaptics/drivers/display/panel_waveshare.c`에서 Waveshare 7인치 패널 MCU(`0x45`)의 `PORTC (0x83)` bit 1 (`TOUCH_RESET_N`)을 해제하지 않음.
     - **수정**: 패널 초기화 시 `0x83` 레지스터 bit 1 해제 추가.
   - **원인 2 (I2C 63바이트 버스트 읽기 실패)**: FT5336 컨트롤러가 63바이트 연속 읽기에 NACK 반환.
     - **수정**: `synaptics/patches/input/input_ft5336_single_transfer.patch`에서 `regs[63U]` → `regs[9U]` (`0x00..0x08` 9바이트 버스트 읽기)로 축소 (`west syna-patch apply`로 `zephyr/drivers/input/input_ft5336.c`에 반영).
   - **원인 3 (터치 축 반전)**: `synaptics/boards/syna/astra_sr/sr257_rdk/sr257_rdk_sr257_cm85_ws_7inch_800x480.overlay`에서 `swapped-x-y` 제거, `invert-x; invert-y;` 적용.

---

## 2. OV5647 CSI1 카메라 & Full ISP 720p 화질 튜닝

### 패치 파일
- `patches/synaptics/0002-ov5647-csi1-driver-and-720p-full-isp.patch`
- `patches/srsdk/0002-ov5647-full-isp-adapter-and-pq-tuning.patch`

### 추가/수정 내용
1. **Zephyr OV5647 센서 드라이버 및 CSI1 오버레이**
   - 추가: `synaptics/dts/bindings/video/ovti,ov5647.yaml`, `synaptics/drivers/video/ov5647.c`, `synaptics/drivers/video/ov5647_regs.h`
   - 추가: `synaptics/samples/media_demo_app/rtp_video_call/boards/sr257_rdk_sr257_cm85_ov5647_csi1.overlay` (`csi1` 활성화, `ov5647_csi1@36`, `enable-gpios = <&ulp_gpio0 10>`, `reset-gpios = <&ulp_gpio0 27>`, `xclk-frequency = <25000000>`, 2-lane)
   - 수정: `synaptics/drivers/video/Kconfig.syna_sr2xx` (`CONFIG_VIDEO_OV5647`), `synaptics/drivers/video/CMakeLists.txt`
   - `ov5647.c`: HD/FHD 수동 노출 최대 `1350 lines` (~31 ms @ 30fps) 적용.
2. **Full ISP 1080p→720p 파이프라인 설정**
   - `synaptics/subsys/media/pipelines/include/isp_full_soc_config.h`: `#if defined(CONFIG_VIDEO_OV5647)` 분기 추가
     - 입력: `1920×1080@30fps` (1:1 non-binned, `VIDEO_PIX_FMT_SBGGR10P`, 2-lane, `DPHY_FREQ 200000`)
     - 출력: Full ISP 하드웨어 다운스케일 `1280×720` NV12 (`rtp_video_call_pipeline.cpp`의 `setFpsCtrlRatio(2U)`로 **15 fps** 출력)
     - 참고: 640×480 VGA 모드는 4×4 비닝/서브샘플링으로 화질 열화가 크므로 1080p→720p가 최적.
3. **OV5647 Full ISP 어댑터 & PQ 화질/색감 튜닝**
   - 추가: `astra_sr/sr22x/drivers/isp/mpp/component/sensor/omnivision_ov5647/ov5647_isp.c`, `astra_sr/sr22x/drivers/isp/CMakeLists.txt` (`elseif(sensor STREQUAL "ov5647")`)
   - `sensor_init()`: 2.1.2 `isp_full0`이 `sns_dev=0`으로 호출하므로 `sns_dev > 1U`로 허용 (기존 `sns_dev != 1`은 Full ISP 시작 시 멈춤 유발).
   - `set_isp_default()` (`p.devId == 0` Full ISP 전용, 스택 절약용 `static` 구조체 사용):
     - **`BLS=OFF` (`blackLevel=0`)**: OV5647은 센서 내부 BLC(`0x4000=0x09`)가 이미 동작하므로, Full ISP `BLS=64`를 켜면 어두운 픽셀이 unsigned 언더플로우되어 **흰색 점 노이즈**로 튀는 현상 제거.
     - **`WDR=OFF`**, **`EE=OFF`** (`curveEnable=caEnable=dciEnable=0`, 링잉 노이즈 제거)
     - **`DMSC v20`**: `sharpenFactorBlack/White=80`, `clip=100`, `denoise=1`
     - **`CCM v11`**: OV5647 실내 4000K~5000K 색보정 행렬 `{218, -70, -20, -45, 199, -26, -13, -77, 218}`
     - **`CPROC`**: `contrast=136 (1.06x)`, `saturation=136 (1.06x)`
   - `synaptics/subsys/media/plugins/src/CameraSourceFull.cpp` (`#if defined(CONFIG_VIDEO_OV5647)`):
     - 스트림 시작 직후 `VIDEO_CID_ANALOGUE_GAIN=32 (2.0x)`, `k_msleep(300)`
     - 2.1.2 `VIDEO_CID_SYNA_ISP_PQ_WB` (`struct syna_isp_wb_attr`: `r=1200, gr=1024, gb=1024, b=1500`)
     - `VIDEO_CID_SYNA_ISP_PQ_GAMMA_OUT` (`preset=1`), `VIDEO_CID_SYNA_ISP_PQ_2DNR` (`en=1, strength=16, sigma=80`)

---

## 3. Video Call Demo (SR200 + SL1680) 수정사항

### 패치 파일
- `patches/synaptics/0003-video-call-hd-venc-idr15-qp26-and-rtp-350us-pacing.patch`
- `patches/synaptics/0004-video-call-low-latency-rx-lvgl-16ms-jitter-20ms.patch`
- `sl1680/0001-sl1680-rtp-video-call-ws7-800x480-and-h264-tx-fix.patch` (`sl1680/rtp_video_call_ws7.py`, `sl1680/rtp-video-call.service`, `sl1680/videocall.png`)

### SR200 측 수정
1. **H.264 VENC 720p 화질 및 빠른 복구**:
   - `synaptics/drivers/video/video_syna_sr2xx_venc.c`: `VENC_IDR_PERIOD_MIN` `30U` → `15U`
   - `synaptics/subsys/media/plugins/src/VideoEncoder.cpp`: HD(`>=1280`) 시 `IDR=15` (15 fps 기준 1.0초 복구), `bitrate=2 Mbps`, `INIT_QP=26 [20..34]` (FHD `28 [22..38]`)
2. **RTP 송신 패킷 페이싱**:
   - `synaptics/subsys/media/plugins/src/RtpUdp.cpp`: `RtpSink`의 `zsock_send()` 성공 직후 `k_usleep(350)` 추가 — 720p IDR 멀티패킷(~46 패킷) Wi-Fi 버스트 유실(움직임 모자이크) 방지.
3. **수신(RX) 저지연 최적화 (`0004`)**:
   - `synaptics/samples/media_demo_app/rtp_video_call/include/lv_conf.h`: `LV_DEF_REFR_PERIOD` `66` → **`16`** (15 Hz → 60 Hz, LVGL 표시 및 버퍼 반환 지연 축소)
   - `synaptics/samples/media_demo_app/rtp_video_call/prj.conf`: `CONFIG_MEDIA_RTP_JITTER_LATENCY_MS=20` (`80 ms` → `20 ms`), `CONFIG_RTP_VIDEO_RX_BUFFER_COUNT=3` (`6` → `3`), 기본 `CONFIG_LOG_DEFAULT_LEVEL=2` 유지 (프레임당 동기 UART 블로킹 방지).

### SL1680 호스트 앱 (`rtp_video_call.py`) 수정
1. **Waveshare 7인치 800×480 디스플레이 대응 & 16:9 와이드 송신**:
   - `window.showFullScreen()`, 컴팩트 헤더/버튼/키패드 배치로 하단 메뉴 잘림 해소.
   - 기본 송신 해상도를 **`640×360@15fps` (16:9)**로 설정해 SR200 800×480 화면의 영상 영역을 와이드로 채우고 픽셀 수·지연 절감.
   - 송신 큐 `max-size-buffers=1 leaky=downstream`으로 불필요한 프레임 버퍼링 제거.
2. **USB 카메라(Logitech Brio 100) 포맷 협상 및 자동 탐지**:
   - `v4l2src` caps에서 강제 `format=NV12` 제거 (`YUYV` 카메라가 `videoconvert ! ... ! format=I420`로 협상되도록 수정).
   - `--camera` 생략 시 `discover_camera()`가 재부팅마다 바뀌는 Brio 100 노드(`/dev/video2`, `/dev/video8` 등)를 자동 탐지.
3. **SR200 VDEC 첫 프레임 정지 해결 (핵심)**:
   - `v4l2h264enc extra-controls`에 **`h264_profile=0`**, **`generate_access_unit_delimiters=0`**, **`video_gop_size={fps}`** 추가 (AUD `nal=9` 제거 및 Baseline 프로파일 고정).
   - `h264parse`에서 중복 `config-interval=-1` 제거 (`rtph264pay config-interval=-1`만 유지하여 SPS/PPS 중복 삽입 방지).
   - 기본 `--bitrate`를 `2000000` → `500000` (500 kbps)으로 낮춰 SR200 단일 Wi-Fi 4381 양방향 부하 안정화.
4. **부팅 자동 실행 및 Weston 하단 패널 전화기 아이콘**:
   - `sl1680/rtp-video-call.service`: `weston.service` + `wlan0` IPv4 할당 대기 후 자동 실행 (`Restart=on-failure`이므로 **Exit**로 바탕화면 복귀 가능).
   - `sl1680/videocall.png` (`50×50` 초록색 전화기 아이콘)을 `/usr/share/syna-weston-desktop/videocall.png`에 배치하고 `/etc/xdg/weston/weston.ini` 런처 등록.

---

## 적용 및 빌드·실행 방법

### 1. 공식 2.1.2 워크스페이스에 패치 적용
```bash
./apply_patches.sh --check /path/to/zephyr-sr200-2.1.2
./apply_patches.sh /path/to/zephyr-sr200-2.1.2

cd /path/to/zephyr-sr200-2.1.2
west syna-patch apply
```

### 2. SR200 빌드 (WS7 800×480 + OV5647 Full ISP 720p + LVGL)
```bash
cd /path/to/zephyr-sr200-2.1.2
ZEPHYR_TOOLCHAIN_VARIANT=zephyr \
ZEPHYR_SDK_INSTALL_DIR=/home/leo-kim/zephyr-sdk-1.0.0 \
CMAKE_BUILD_PARALLEL_LEVEL=4 \
west build --sysbuild -b sr257_rdk@C/sr257/cm85 \
  synaptics/samples/media_demo_app/rtp_video_call \
  -d build/rtp_video_call_lvgl_ws7_ov5647 -- \
  -DCONFIG_RTP_VIDEO_CALL_LVGL=y \
  "-Drtp_video_call_EXTRA_DTC_OVERLAY_FILE=$PWD/synaptics/boards/syna/astra_sr/sr257_rdk/sr257_rdk_sr257_cm85_ws_7inch_800x480.overlay;$PWD/synaptics/samples/media_demo_app/rtp_video_call/boards/sr257_rdk_sr257_cm85_ov5647_csi1.overlay" \
  -DSB_CONFIG_APP_HIFI5=n -DSB_CONFIG_APP_HIFI1=n \
  -Dm52_app_BOARD=sr257_rdk@C/sr257/cm52 \
  -Dapbl_BOARD=sr257_rdk@C/sr257/cm85 \
  -Dmcuboot_BOARD=sr257_rdk@C/sr257/cm85
```

### 3. SR200 USB RAM 부팅 또는 eMMC 플래싱 (SR257 Rev C)

#### A. USB RAM 부팅 (strap `000`: SW3 모두 OFF)
```bash
./hostboot_usb.sh rtp_video_call_lvgl_ws7_ov5647
```

#### B. eMMC 플래싱 및 단독 부팅 (빌드 없이 포함된 `emmc_image/` 바로 사용 가능)
1. SR257 Rev C 부트스트랩을 **USB 부팅(`000`)**으로 설정하고 Reset (호스트 PC에서 `/dev/ttyACM0` 인식 확인).
2. 플래싱 스크립트 실행 (`pyserial` 필요):
   ```bash
   ./flash_emmc_usb.sh
   # 또는 새로 빌드한 out 디렉토리 지정:
   # ./flash_emmc_usb.sh /path/to/zephyr-sr200-2.1.2/build/rtp_video_call_lvgl_ws7_ov5647/out
   ```
   - Boot Partition 1 (`0x0`): `preboot.subimg.bin`
   - User Partition 0 (`0x85000` / sector `0x428`): `hpcore.subimg.bin`
   - User Partition 0 (`0x885000` / sector `0x4428`): `ulpcore.subimg.bin`
3. 플래싱 완료 후 부트스트랩을 **eMMC 부팅(`100`: SW3 2-3 ON, SW3 1-4 OFF, JP1 open)**으로 전환하고 Reset / 전원 재인가.

### 4. SL1680 배포 및 자동 실행 설정
```bash
adb shell mkdir -p /home/root/rtp_video_call
adb push sl1680/rtp_video_call_ws7.py /home/root/rtp_video_call/rtp_video_call.py
adb push /path/to/zephyr-sr200-2.1.2/synaptics/samples/media_demo_app/rtp_video_call/tools/synaptics_logo.png /home/root/rtp_video_call/
adb push sl1680/videocall.png /usr/share/syna-weston-desktop/videocall.png
adb push sl1680/rtp-video-call.service /etc/systemd/system/rtp-video-call.service
adb shell "systemctl daemon-reload && systemctl enable --now rtp-video-call.service"

# 수동 실행 시 (--camera 생략 시 Brio 100 자동 탐지):
export XDG_RUNTIME_DIR=/var/run/user/0
export WAYLAND_DISPLAY=wayland-1
cd /home/root/rtp_video_call
python3 rtp_video_call.py --sl --width 640 --height 360 --fps 15 --log-level info
```

---

## SDK 2.1.3 업그레이드 시 체크리스트
1. **LCD/터치**:
   - `gfxss_cpcb.c`에 `RA_CPCB0_OVL1` 오프셋 수정이 업스트림 반영되었는지 먼저 확인.
   - `panel_waveshare.c`의 `0x83` bit 1 터치 리셋 해제와 `input_ft5336.c` 9바이트 버스트 읽기 반영 여부 확인.
   - `IDLE_MAIN` 48×48 워크어라운드가 여전히 필요한지(WS7에서 바둑판 노이즈 유무) 실물 LCD로 확인.
2. **OV5647 Full ISP 720p**:
   - `ov5647.c` / `ov5647_isp.c` / `ov5647_csi1.overlay`가 2.1.3에 포함되었는지 확인; 미포함 시 `0002` 패치 2개 재적용.
   - `CameraSourceFull.cpp`의 `VIDEO_CID_SYNA_ISP_PQ_WB` / `GAMMA_OUT` / `2DNR` API 변경 여부 확인.
3. **Video Call Demo**:
   - `VENC_IDR_PERIOD_MIN` (`15U`) 및 `RtpUdp.cpp` `350 us` 페이싱 유지 여부 확인.
   - `tools/rtp_video_call.py`에 `generate_access_unit_delimiters=0`, `h264_profile=0`, USB `YUYV` 호환, 800×480 레이아웃 반영 여부 확인.
