# Synaptics Astra SRW1500 (SYN95312QDEV_P215) Linux Build & Flash Guide

Synaptics **SRW1500** (Wi-Fi + BT + Thread + Cortex-M52 MCU, `mcu_sdk-2.1.0-beta`) 개발 보드(`SYN95312QDEV_P215`)의 Linux 빌드 환경 구축, OpenOCD XSPI 플래싱, DIP 스위치 / Strap 설정, 시리얼 콘솔 및 Wi-Fi 기본 테스트 가이드입니다.

---

## 1. Linux 빌드 환경 구축

### 1.1 자동 설치 스크립트 실행
SDK 공식 가이드(`NR-163176-AN-1`) 및 `CMakeLists.txt` 기준으로 작성된 [setup_srw1500_env.sh](./setup_srw1500_env.sh)를 실행합니다.

> [!IMPORTANT]
> SDK 압축 파일 내 `Dockerfile`에는 `GCC_TOOLCHAIN_13_2_1` (13.2.rel1)이 기재되어 있으나, 실제 `mcu_sdk-2.1.0-beta/CMakeLists.txt`에서 SRW1500 타겟(`CONFIG_PROJECT_SRW1500_FW`, `CONFIG_PROJECT_SRW1500_BOOTLOADER`)은 **`GCC_TOOLCHAIN_14_2_1`** (`arm-gnu-toolchain-14.2.rel1`)을 참조합니다. 반드시 **14.2.rel1**을 설치하세요.

```bash
chmod +x setup_srw1500_env.sh
./setup_srw1500_env.sh
source ~/.bashrc
```

설치되는 구성 요소:
- 기본 패키지: `git`, `wget`, `make`, `python3`, `zip`, `unzip`, `python-is-python3`, `xz-utils`, `tar`, `python3-pip`
- **CMake `3.29.6`** (`/usr/local/bin/cmake`)
- **Ninja `1.11.1`** (`/opt/cmsis-toolbox-linux-amd64/bin/ninja`)
- **ARM GNU Toolchain `14.2.rel1`** (`/opt/gcc-arm-none-eabi/bin/arm-none-eabi-gcc`)
- `~/.bashrc` 환경 변수:
  ```bash
  export PATH="$PATH:/opt/gcc-arm-none-eabi/bin:/opt/cmsis-toolbox-linux-amd64/bin"
  export GCC_TOOLCHAIN_14_2_1="/opt/gcc-arm-none-eabi/bin"
  ```

### 1.2 SDK 압축 해제 및 서브모듈 복원
```bash
unzip "NR-163002-SW-1-SRW1500 - MCU SDK _ v2.1.0 Beta Release.zip" -x "__MACOSX/*" -d ./
cd mcu_sdk-2.1.0-beta

# lwip, mbedtls, openthread, hostap 서브모듈 클론 및 패치 적용 (인터넷 필요)
bash clone_submodule.sh
```

### 1.3 설정(defconfig) 및 빌드
```bash
# 사용 가능한 defconfig 목록 확인
make list_defconfigs

# 예: Wi-Fi 테스트 앱 빌드
make wifi_test_app_defconfig
make clean
make build
```

빌드 성공 시 생성되는 주요 산출물 (`out/srw1500_fw/debug/`):
- `srw1500_fw_wifi_test_app_flash.bin` — XSPI Flash 굽기용 통합 이미지
- `srw1500_fw_wifi_test_app.elf` — GDB / TRACE32 디버깅용 ELF

---

## 2. 보드 하드웨어 설정 (`SYN95312QDEV_P215`)

### 2.1 USB 케이블 및 전원 점퍼 (Sheet 9, 11)
- **USB 케이블**: PC와 보드의 **`J46` (USB Debug Type-C 포트)**를 연결합니다.
  - 온보드 **FT4232HQ (`U16`, VID:PID `0403:6011`)**가 JTAG + UART0/1/2를 동시에 제공합니다.
- **전원 점퍼**:
  - `J22`: **`1-2`** (Default — USB Debug 커넥터 `J46`에서 5V 공급)
  - `J23`: **`1-2`** (Default — USB 전원 사용)
  - 전원 정상 인가 시 **`D7` (Power LED, 녹색)** 점등

### 2.2 DIP 스위치 설정 (Sheet 9)

#### JTAG 라우팅 (`SW16`, `SW17`, `SW18`, `SW19` — 4핀 DIP)
| 용도 | `SW16 ~ SW19` 설정 | 설명 |
| :--- | :---: | :--- |
| **OpenOCD 플래싱 / JTAG 디버깅** | **`1000`** (1번만 ON) | 온보드 FT4232H JTAG 연결 |
| **일반 실행 (SPI Master / LCD 사용 시)** | **`0000`** (모두 OFF) | FT4232H JTAG 간섭 차단 |
| 외장 Lauterbach TRACE32 (`J20`) | `0100` (2번만 ON) | 외장 20핀 JTAG-A 헤더 연결 |

#### UART0 콘솔 (`SW7` TX, `SW6` RX, `SW9` RTS, `SW15` CTS — 2핀 DIP)
- `wifi_test_app_defconfig`는 기본적으로 **`CONFIG_UART0_FTDI_GPADC_PINS=y`**가 활성화되어 있어 UART0가 `GPADC_IN4/6`으로 출력됩니다.
- 따라서 **`SW7`, `SW6` (및 `SW9`, `SW15`)를 `01` (1번 OFF, 2번 ON)**으로 설정해야 `/dev/ttyUSB0`에서 콘솔이 출력됩니다.
- *(참고: `CONFIG_UART0_FTDI_GPADC_PINS=n`인 앱에서는 `10` — 1번 ON, 2번 OFF 사용)*

### 2.3 Strap 점퍼 설정 (`J28`, `J29` — Sheet 12)
각 3핀 행에서 **`SYS_1V8` 쪽(1-2 / 4-5 / 7-8 / 10-11 / 13-14) = PU (1)**, **`GND` 쪽(2-3 / 5-6 / 8-9 / 11-12 / 14-15) = PD (0)**, 미장착(Open) 시 칩 내부 기본값을 사용합니다.

| 헤더 / 핀 | Strap | XSPI **플래싱 모드** | XSPI **정상 부팅 (JTAG 디버깅)** | XSPI **정상 부팅 (SPI/LCD 사용)** |
| :--- | :--- | :---: | :---: | :---: |
| **`J28` (4-5-6)** | `STRAP1` (`BOOT[0]`) | **PU (4-5)** | **PU (4-5)** | **PU (4-5)** |
| **`J28` (7-8-9)** | `STRAP2` (`BOOT[1]`) | **PD (8-9)** | **PD (8-9)** | **PD (8-9)** |
| **`J29` (1-2-3)** | `STRAP5` (`JTAGSEL`) | **PU (1-2)** | Open (PD) | Open (PD) |
| **`J29` (10-11-12)** | `STRAP8` (`DAPSEL[0]`) | **PU (10-11)** | **PU (10-11)** | **Open (PD)** |
| **`J29` (13-14-15)** | `STRAP9` (`DAPSEL[1]`) | **PU (13-14)** | **PU (13-14)** | **Open (PD)** |
| 나머지 (`STRAP0,3,4,6,7`) | — | Open | Open | Open |

> [!WARNING]
> - `{STRAP2, STRAP1}`은 내부 PU/PD가 없으므로 반드시 점퍼로 지정해야 합니다 (`01` = XSPI Boot).
> - `{STRAP9, STRAP8} = 11` (`PU`)이면 `MCU_GPIO22~25`가 **MCU JTAG DAP**으로 강제 고정됩니다. SPI Master나 일반 GPIO로 `MCU_GPIO22~25`를 쓰려면 반드시 **`STRAP8, 9`를 Open(`00`)**으로 빼야 합니다.
> - **Strap 변경 후에는 반드시 전원 재인가(`Power-cycle`, USB 케이블 재연결)**를 해야 반영됩니다.

---

## 3. OpenOCD XSPI Flash 플래싱

### 3.1 USB 권한(udev) 및 사전 준비
- FTDI `0403:6011`에 일반 유저 접근 권한이 필요합니다 (`/etc/udev/rules.d/99-openocd.rules`):
  ```text
  SUBSYSTEM=="usb", ATTR{idVendor}=="0403", MODE="0666"
  ```
- SDK에 Linux용 OpenOCD 실행 파일(`tools/scripts/openocd_flash_tool/openocd`)이 포함되어 있습니다. 최초 1회 실행 권한을 부여합니다:
  ```bash
  chmod +x mcu_sdk-2.1.0-beta/tools/scripts/openocd_flash_tool/openocd
  ```

### 3.2 Python 3.13+ 호환성 (`telnetlib` 제거 대응)
SDK의 `openocd_tools.py`는 Python 3.13부터 표준 라이브러리에서 제거된 `telnetlib`를 `import`합니다. Python 3.13/3.14 환경에서는 아래처럼 최소 `telnetlib.py` shim을 만들어 `PYTHONPATH`에 지정하면 됩니다 (주의: `load_image`가 30초 이상 걸리므로 소켓 `timeout=None` 유지 필수):

```bash
mkdir -p /tmp/py_shim
cat > /tmp/py_shim/telnetlib.py << 'EOF'
import socket

class Telnet:
    def __init__(self, host, port=23, timeout=None):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.buf = b""

    def read_until(self, match, timeout=None):
        if timeout is not None:
            self.sock.settimeout(timeout)
        while match not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            self.buf += chunk
        idx = self.buf.find(match)
        if idx == -1:
            out, self.buf = self.buf, b""
            return out
        end = idx + len(match)
        out, self.buf = self.buf[:end], self.buf[end:]
        return out

    def write(self, data):
        self.sock.sendall(data)

    def close(self):
        self.sock.close()
EOF
```

### 3.3 플래싱 실행 (소요 시간 약 2분 45초)
1. 보드를 **플래싱 모드**로 설정: `SW16~SW19 = 1000`, `J28 (STRAP1=PU, STRAP2=PD)`, `J29 (STRAP5, 8, 9 = PU)` + **Power-cycle**
2. 플래싱 스크립트 실행:
   ```bash
   cd mcu_sdk-2.1.0-beta/tools/scripts/openocd_flash_tool
   PYTHONPATH="/tmp/py_shim:." PATH="$PWD:$PATH" GCOV_PREFIX=/tmp/gcov GCOV_PREFIX_STRIP=10 \
     python3 openocd_dltre_xspi_open.py ../../../out/srw1500_fw/debug/srw1500_fw_wifi_test_app_flash.bin
   ```
3. `Flash erase completed successfully.` → `Image flashed successfully.` 출력 확인
4. **`J29`의 `STRAP5` 제거** (SPI/LCD 사용 시 `STRAP8, 9`도 함께 제거 + `SW16~19=0000`) 후 **Power-cycle**

---

## 4. 시리얼 콘솔 및 Wi-Fi 기본 테스트

### 4.1 UART0 콘솔 접속
FT4232HQ의 **Channel A (`ADBUS`)가 UART0 (M52 Shell)**, **Channel B (`BDBUS`, `ftdi_channel 1`)가 JTAG**에 연결되어 있으므로 콘솔 포트는 **`/dev/ttyUSB0`** (`230400 bps, 8N1, No flow control`)입니다.
```bash
# picocom (종료: Ctrl+A 후 Ctrl+X)
picocom -b 230400 /dev/ttyUSB0
```
연결 후 `Enter`를 누르면 `srw1500#` 프롬프트가 출력됩니다.

### 4.2 Wi-Fi 연결 테스트 (`wifi_test_app`)
> [!NOTE]
> `wifi_test_app`의 `README.md`에는 `wifi interface_add wl0`가 안내되어 있으나, `v2.1.0-beta` 실제 코드(`main.c`)에서는 기본 STA 인터페이스가 자동 생성되므로 바로 `wifi scan` / `wifi connect`를 실행하면 됩니다.

```text
# 1. 주변 AP 스캔
wifi scan
wifi scanresults

# 2. AP 연결 (보안 모드: 0=Open, 1=WPA2-PSK, 2=WPA3-SAE, 3=WPA3-OWE)
wifi connect <SSID> 1 <비밀번호>

# 3. 연결 및 IP 확인
wifi connectstatus
wifi ifconfig sta

# 4. Ping 테스트
wifi ping 192.168.1.1 5
```
