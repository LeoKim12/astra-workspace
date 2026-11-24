# Astra Workspace Hardware Rules

## 1. Target Board (MPU / Linux): Synaptics Astra Machina SL2619 RDK Rev A
- Current target hardware for SL2619 MPU/Yocto/Torq NPU work is **SL2619 Rev A RDK** (`MACHINE=sl2619`).
- **Yocto Machine & Bootloader**: Uses standard `MACHINE=sl2619` (`klamath-rdk.dtb`, `synaptics/sl2619-rdk.dtb`) and USB boot images in `04_tools/usb-tool/astra-usbboot-images/sl2619`. The board revision is auto-detected in hardware via `SOFTWARE_STRAP[0]` (Pin B13 `-R34` = 1 for Rev A).
- **CRITICAL: 40-Pin GPIO Serial Console (UART) Pinout for SL2619 Rev A**:
  - **SL2610/SL2619 Rev A Core Modules use Pin 28 for Board RX** (connected to USB-TTL `TXD` / Green), whereas Rev B and SL16x0 use Pin 10.
  - `GND` (Black): **Pin 6**
  - `Board TX` ← USB-TTL `RXD` (White): **Pin 8**
  - `Board RX` ← USB-TTL `TXD` (Green): **Pin 28** *(Rev A only! Rev B uses Pin 10)*

---

## 2. Target Board (MCU / RTOS): Synaptics SR257 (SR200) RDK Rev C
- Current target hardware for SR200/SR257 MCU/RTOS work is **SR257 Rev C** (`sr257_rdk@C/sr257/cm85`).
- Do **NOT** use SR200 Rev A strap settings. Always use the **SR200 / SR257 Rev C Strap Setting** table below when guiding boot modes or flashing:

### SR257 (SR200) Rev C Strap Setting (`Boot_Source[2:0]`)

| Strap `Boot_Source[2:0]` | `SW3 2-3` (`BOOT_SRC[2]`) | `SW3 1-4` (`BOOT_SRC[1]`) | `JP1` (`BOOT_SRC[0]`) | Boot Source |
| :---: | :---: | :---: | :---: | :--- |
| `000` | `OFF` | `OFF` | `Jumper` (장착) | **USB** |
| `001` | `OFF` | `OFF` | `NC` (미장착/Open) | **OSPI-NOR** |
| `010` | `OFF` | `ON` | `Jumper` (장착) | **UART** |
| `011` | `OFF` | `ON` | `NC` (미장착/Open) | **OSPI-NAND** |
| `100` | `ON` | `OFF` | `Jumper` (장착) | **eMMC** |
| `101` | `ON` | `OFF` | `NC` (미장착/Open) | **SPI-Slave** (Flashing / APBL) |

### Key Operations on SR257 Rev C
1. **SPI-Slave Boot (`101` - Flashing via FTDI SPI / `syna_mcu_host_tool.py`)**:
   - `SW3 2-3`: `ON`
   - `SW3 1-4`: `OFF`
   - `JP1`: `NC` (미장착 / Open)
2. **OSPI-NOR Flash Boot (`001` - Normal XSPI Boot)**:
   - `SW3 2-3`: `OFF`
   - `SW3 1-4`: `OFF`
   - `JP1`: `NC` (미장착 / Open)
