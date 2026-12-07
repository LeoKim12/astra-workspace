# SR200 + SL1680 Bidirectional Video Call Patch Set (for r36 / r38)

이 패치셋은 `sr200-ws7-video-call` 워크스페이스(r36 / r38 기반) 위에 아래의 검증된 수정사항들을 깔끔하게 적용하기 위한 통합 패치입니다.

## 포함된 패치 목록

### SR200 (`series` 순서대로 적용)
1. `0001-videodec-h264-fix-rx-25s-freeze-missing-break.patch`
   - `astra_sr/sr22x/.../g2hal_fsm_h264.c`: `DEC_STRM_PROCESSED` / `DEC_NONREF_PIC_SKIPPED` 누락된 `break;` 추가 (수신 25초 멈춤 해결)
2. `0002-isp-lite-power-up-sram-and-connect-core-irq.patch`
   - `synaptics/drivers/video/video_syna_sr2xx_isp.c`: `srampwr_csirx2i0 (0x541370A0)` 및 `srampwr_isplite (0x541370A4)` SRAM 전원 활성화 + ISP Lite Core IRQ (`IRQ 156`) 연결 (TX 검은 화면 해결)
3. `0003-camera-ov5647-fix-raw10-pitch-20fps-and-early-capture.patch`
   - `synaptics/subsys/media/plugins/src/CameraSourceLiteOV5647.cpp`: RAW10 `in_pitch = 800` 계산, 하드웨어 Nth-frame `ratio = 3` (20 FPS), `captureStarted_ = true` 조기 설정 및 `markReady()` 호출
4. `0004-venc-vdec-tune-h264-2mbps-and-remove-per-frame-logs.patch`
   - `VideoEncoder.cpp`: `VENC_ENABLE_APSRAM_DUMP=0`, H.264 `2 Mbps / QP 26 [18..36]`, 프레임당 `LOG_INF` → `LOG_DBG`
   - `VideoDecoder.cpp`: 프레임당 UART 블로킹 `LOG_INF` 제거
5. `0005-udpsink-fix-end-call-delayable-work-usage-fault.patch`
   - `UdpSink.cpp`: `Sink::stop()`을 `k_work_cancel_delayable_sync()`보다 먼저 호출하고 `isRunning()` 가드 추가 (End Call 시 `USAGE FAULT` 해결)
6. `0006-rtp-packetizer-use-static-pool-to-fix-redial-oom.patch`
   - `RtpPacketizerComponent.cpp`: 정적 64바이트 정렬 `16 × 1408B` 풀(`shareBuffer`) 사용 (재통화 Call #2+ OOM 멈춤 해결)
7. `0007-call-ui-display-local-wifi-ip-in-ready-status.patch`
   - `call_ui.h`, `call_ui.c`, `main.c`: Wi-Fi DHCP 연결 후 홈 화면 상태에 `Ready: xxx.xxx.xxx.xxx` 표시 (통화 종료 후 복귀 시에도 유지)
8. `0008-isp-full-enable-ov5647-1080p-to-720p-pipeline-and-overlay.patch`
   - `full_only.overlay`: `isp_lite0` 비활성화, `isp_full0` 활성화 및 CSI1 → Full ISP 연결
   - `video_syna_sr2xx_isp.c`: `HAL open()` 이전에 `srampwr_csirx2i0 (0x541370A0)` + `srampwr_ispfull (0x541370AC)` 전원 활성화
   - `ov5647_video_call_config.h`, `CameraSourceLiteOV5647.cpp`: Full ISP 경로에서 OV5647 `1920×1080@30fps` (1:1 non-binned) → 하드웨어 다운스케일 `1280×720@15fps` NV12, WB `1200/1024/1024/1500`, Gain `2.0x (32)`, Gamma `1`, `2DNR=(1,16,80)` 적용
9. `0009-ov5647-full-isp-pq-bls-off-wdr-off-ccm-wb-and-exposure.patch`
   - `astra_sr/sr22x/.../ov5647_isp.c`: `pfnSetIspDefault` 등록 (`BLS=OFF`로 어두운 픽셀 흰색 언더플로우 제거, `WDR=OFF`, `EE=OFF`, `DMSC Sharpen=80/80`, OV5647 실내 4000K~5000K `CCM v11`, `CPROC 1.06x`)
   - `ov5647.c`: HD/FHD 수동 노출 최대 `1350 lines` (~31 ms)
10. `0010-venc-udpsink-hd-qp26-idr15-and-450us-udp-pacing.patch`
    - `video_syna_sr2xx_venc.c`, `VideoEncoder.cpp`: `VENC_IDR_PERIOD_MIN=15`, HD `idr_period=15` (1.0초 복구), `INIT_QP=26 [20..34]` (FHD `28 [22..38]`)
    - `UdpSink.cpp`: 패킷당 `450 us` 페이싱으로 멀티패킷 Wi-Fi UDP 버스트 손실(움직임 모자이크) 방지

### SL1680 (`sl1680/`)
- `sl1680/0001-sl1680-send-accept-on-sr200-outbound-call.patch`
  - `/home/root/video_call_sr200_rtp.py`: SR200 → SL1680 발신 시 `self.start()` 성공 후 `ACCEPT\n` 응답 전송

### 부팅 / eMMC 플래싱 스크립트
- `hostboot_usb.sh`: USB RAM 부트 (`live-rx-restart` = ISP Lite VGA, `full-isp` = Full ISP 720p)
- `flash_emmc_usb.sh`: SR257 Rev C non-ROMK APBL/preboot + `hpcore`/`ulpcore` eMMC 섹터 오프셋(`0x0`, `0x428`, `0x4428`) 플래싱 (`live-rx-restart` 또는 `full-isp`)

---

## 적용 방법

### 1. SR200 워크스페이스 적용
```bash
# 드라이런 검증
./apply_patches.sh --check /path/to/your/sr200-r36-workspace

# 실제 적용
./apply_patches.sh /path/to/your/sr200-r36-workspace
```

> 참고: `astra_sr/sr22x`가 상위 `github-main`으로 심볼릭 링크된 워크스페이스라면, `0001` 패치가 `astra_sr/sr22x/.../g2hal_fsm_h264.c` 원본에 직접 반영됩니다.

### 2. SL1680 적용
```bash
# SL1680 보드에서 (/home/root/video_call_sr200_rtp.py)
patch -p1 < 0001-sl1680-send-accept-on-sr200-outbound-call.patch
```

### 3. 빌드 및 eMMC 플래싱
```bash
# ISP Lite (640x480 @ 20 FPS) — USB 부트(000) 상태에서:
./flash_emmc_usb.sh live-rx-restart

# Full ISP (1920x1080 -> 1280x720 @ 15 FPS, full_only.overlay 빌드) — USB 부트(000) 상태에서:
./flash_emmc_usb.sh full-isp

# 완료 후 eMMC 부트(100: SW3 2-3 ON, 1-4 OFF, JP1 open)로 전환 후 Reset
```
