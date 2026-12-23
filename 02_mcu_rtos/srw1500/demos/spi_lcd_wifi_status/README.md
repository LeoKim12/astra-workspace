# SRW1500 Demo: 1.8" SPI TFT LCD (128x160 ST7735S) + Wi-Fi Auto-Connect Status Display

Synaptics **SRW1500 EVB (`SYN95312QDEV_P215`)**의 `J10` 헤더에 **1.8" 128x160 SPI TFT LCD (ST7735S)**를 연결하고, **Wi-Fi 연결 상태 / SSID / IP / Gateway**를 실시간으로 표시하며 **전용 XSPI Flash 섹터(`0x700000`) 저장 및 부팅 시 자동 연결**까지 구현한 데모입니다.

---

## 1. 하드웨어 옵션 저항 수정 (`SYN95312QDEV_P215`, Sheet 6)

기본 보드에서는 `J10` (LCD 헤더)으로 가는 신호선 0Ω 저항이 모두 `DEPOP`(미실장) 상태이므로, 아래 저항만 **0Ω 실장(쇼트)**해야 합니다.

| 저항 | 신호 | 칩 핀 | `J10` 핀 | 조치 |
| :--- | :--- | :--- | :---: | :--- |
| **`R61`** | `MOSI` | `MCU_GPIO22` | `J10 pin 6` | **쇼트 (필수)** |
| **`R65`** | `SCK` | `MCU_GPIO23` | `J10 pin 8` | **쇼트 (필수)** |
| **`R241`** | `TCS` (`CS`) | `MCU_GPIO24` | `J10 pin 5` | **쇼트 (필수)** — *`R64` 아님 주의!* |
| **`R277`** | `RST` | `MCU_GPIO18` | `J10 pin 4` | **쇼트 (필수)** |
| **`R7`** | `D/C` | `MCU_GPIO19` | `J10 pin 3` | **쇼트 (필수)** |
| **`R540`** | `Lite` (`BL`) | `GPADC_IN2` | `J10 pin 1` | **쇼트 (필수)** |
| **`R239`** | `MISO` | `MCU_GPIO25` | `J10 pin 7` | **반드시 OPEN 유지!** *(아래 주의 참고)* |

> [!CAUTION]
> **`R239` (`MISO`)는 절대 쇼트하지 마세요!**
> 레벨시프터 `U35`의 채널 4(`MISO`)는 보드 → 칩 방향(`B4→A4`) 출력으로 고정되어 있습니다. `R239`를 쇼트하면 `U35`가 `MCU_GPIO25` (**JTAG `TDO` 핀**)를 계속 HIGH로 드라이브해 OpenOCD 플래싱 시 `JTAG scan chain interrogation failed: all ones` 오류가 발생합니다. ST7735 LCD는 쓰기 전용이므로 `R239`가 없어도 완벽히 동작합니다.

---

## 2. Pin Map (`J10` 11→1번 ↔ 1.8" 128x160 ST7735S)

`J10` 커넥터는 **11번(상단) → 1번(하단)** 순서입니다. (`TCS` = LCD CS, `CCS` = SD카드 CS)

| LCD 핀 | LCD 신호 | `J10` 핀 번호 | `J10` 라벨 | SRW1500 칩 핀 |
| :---: | :--- | :---: | :--- | :--- |
| 1 | `RST` | **`J10 pin 4`** | `RST` | `MCU_GPIO18` |
| 2 | `CS` | **`J10 pin 5`** | `TCS` | `MCU_GPIO24` |
| 3 | `D/C` (`A0`) | **`J10 pin 3`** | `D/C` | `MCU_GPIO19` |
| 4 | `DIN` (`SDA`/`MOSI`) | **`J10 pin 6`** | `MOSI` | `MCU_GPIO22` |
| 5 | `CLK` (`SCK`) | **`J10 pin 8`** | `SCK` | `MCU_GPIO23` |
| 6 | `VCC` | **`J10 pin 11`** | `VIN/3-5V` | `SYS_VDD33` (3.3V) |
| 7 | `BL` (`LED`) | **`J10 pin 1`** | `Lite` | `GPADC_IN2` |
| 8 | `GND` | **`J10 pin 9`** | `GND` | `GND` |

---

## 3. 모드별 DIP 스위치 & Strap 설정 (핵심!)

`MCU_GPIO22~25`는 JTAG와 SPI/LCD가 핀을 공유하므로 **플래싱할 때**와 **LCD 실행할 때** 아래 설정을 전환해야 합니다 (**변경 후 반드시 Power-cycle 필요**):

| 항목 | OpenOCD 플래싱 모드 | **LCD + Wi-Fi 실행 모드** |
| :--- | :---: | :---: |
| **`SW16 ~ SW19`** | **`1000`** (1번 ON) | **`0000`** (모두 OFF) |
| **`J28` (`STRAP1`, `STRAP2`)** | `STRAP1=PU`, `STRAP2=PD` | `STRAP1=PU`, `STRAP2=PD` |
| **`J29` (`STRAP5`)** | **PU (1-2)** | **Open** |
| **`J29` (`STRAP8`, `STRAP9`)** | **PU (10-11, 13-14)** | **Open (필수!)** |
| **`SW6, SW7` (UART0)** | `01` (2번 ON) | `01` (2번 ON) |

---

## 4. SW 구성 및 적용 방법

이 폴더에 포함된 파일:
- [src/wifi_lcd.h](./src/wifi_lcd.h), [src/wifi_lcd.c](./src/wifi_lcd.c): 128x160 ST7735S(가로 `160x128`) GPIO Bit-Bang SPI 드라이버, 5x7 ASCII 폰트 렌더러, `STATUS / SSID / IP / GW` 화면 UI, `wifi lcd` 실시간 디버그 명령어
- [patches/wifi_test_app_lcd_autoconnect.patch](./patches/wifi_test_app_lcd_autoconnect.patch): `examples/connectivity/wifi_test_app/{main.c,CMakeLists.txt}` 패치 (LCD 이벤트 연동 + XSPI Flash `0x700000` 섹터 저장 `wifi save` / 부팅 시 자동 연결 / `wifi forget` 명령어)

### 적용 및 빌드
```bash
cd mcu_sdk-2.1.0-beta

# 1. LCD 드라이버 파일 복사
cp ../demos/spi_lcd_wifi_status/src/wifi_lcd.* examples/connectivity/wifi_test_app/

# 2. wifi_test_app 패치 적용
patch -p1 < ../demos/spi_lcd_wifi_status/patches/wifi_test_app_lcd_autoconnect.patch

# 3. defconfig 적용 후 SPI + LCD 옵션 활성화
make wifi_test_app_defconfig
sed -i 's/# CONFIG_MODULE_SPI_ENABLED is not set/CONFIG_MODULE_SPI_ENABLED=y\nCONFIG_MODULE_SPI_M_ENABLED=y\nCONFIG_LCD_DISPLAY_ENABLED=y\nCONFIG_LCD_LANDSCAPE_ORIENTATION=y/' .config

# 4. 빌드
make build
```

### 사용 방법
1. 최초 1회 콘솔(`/dev/ttyUSB0`, `230400 bps`)에서 연결 후 저장:
   ```text
   wifi connect <SSID> 1 <비밀번호>
   # LCD에 CONNECTED + IP 표시 확인 후:
   wifi save
   ```
   `[WIFI] Saved credentials for '<SSID>' to XSPI flash (0x700000)`가 출력되며 전용 4KB XSPI Flash 섹터에 영구 저장됩니다.
2. 이후 보드를 재부팅(전원 재인가 포함)하면 별도 콘솔 입력 없이 **부팅 직후 자동 연결 → IP 획득 → LCD 표시**까지 자동으로 진행됩니다.
3. 추가 콘솔 명령어:
   - `wifi save [<SSID> <보안모드> [비밀번호]]`: 현재/지정 AP 정보를 XSPI Flash(`0x700000`)에 저장
   - `wifi forget`: Flash에 저장된 Wi-Fi 정보 삭제
   - `wifi lcd <color HEX | madctl HEX | inv 0|1 | colmod HEX | size W H | redraw | reinit>`: LCD 실시간 테스트

---

## 5. 트러블슈팅 요약 (실제 Bring-up 시 겪은 핵심 이슈)

| 증상 | 실제 원인 | 해결 방법 |
| :--- | :--- | :--- |
| 백라이트만 켜지고 화면 무반응 | `J10` 신호선 저항(`R61, R65, R241, R277, R7, R540`)이 기본 `DEPOP` | 위 6개 0Ω 저항 쇼트 (`CS`는 `R64`가 아니라 **`R241`**!) |
| 저항 쇼트 후 JTAG 플래싱 실패 (`all ones`) | **`R239` (`MISO`)** 쇼트 시 `U35` 출력(`B4→A4`)이 JTAG `TDO`(`MCU_GPIO25`)를 HIGH로 고정 | **`R239`를 Open 유지** |
| 모든 배선/저항 정상인데 화면 무반응 | **`STRAP8`, `STRAP9`가 `PU(11)`**이면 `DAPSEL=11`(MCU JTAG)로 고정되어 `MCU_GPIO22~25` 출력 차단 | 실행 시 `J29`에서 **`STRAP5, 8, 9` 모두 제거(Open)** + Power-cycle |
| 하드웨어 SPI 사용 시 흰 화면 유지 | SDK의 `spi_master_transmit_blocking()`이 TX FIFO 비움만 확인하고 `SPIM_SR BUSY` 완료 전에 리턴해 `D/C` 타이밍이 어긋남 | `SPIM_SR` `BUSY` 대기 또는 연속 `CS` 기반 GPIO Bit-Bang SPI 사용 |
| 부팅 시 화면이 절반만 그려지고 이후 콘솔 `wifi lcd` 명령 무반응 | **WLAN 펌웨어 부팅 시 `GCI` 핀먹스(`SOC_GPIO_2~4`, `SOC_SDIO_DATA_2~3`)를 덮어씀** | `wifi_lcd_init()`를 **`WIFI_EVENT_READY` 이후**로 이동 + 매 전송 직전 `lcd_ensure_pins()`로 GCI 핀먹스 복구 |
| DAX(`fopen`)로 Wi-Fi 정보 저장 후 재부팅 시 부팅 먹통 | `clib_file_dax.c`의 `dax_filesystem_init()`가 마운트 타임아웃 시 `while(1)` 무한 루프 진입 | DAX 파티션을 건드리지 않고 미사용 4KB XSPI 섹터(**`0x700000`**)에 직접 저장 |
| `p_xspi_flash->cmsis.EraseSector()` 호출 시 보드 멈춤 | SDK `xspi_flash.c`에서 `cmsis.EraseSector` 포인터가 **`NULL`** (미지원) | **`p_xspi_flash->aux.erase_sector_blocking()`** 사용 |
