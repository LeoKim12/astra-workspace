#!/usr/bin/env python3
"""
Synaptics Syna MCU Host Tool
"""

import sys
import os
import time
import struct
import serial
import logging
import binascii
import uuid
import gzip
import shutil
import argparse
import configparser
import json
import ctypes
import errno
import threading
import importlib
from typing import Optional, List, Iterable, Tuple, Union
from serial.tools import list_ports
if sys.platform.startswith("linux"):
    ftd2xx = None
else:
    try:
        import ftd2xx
    except ImportError:
        ftd2xx = None
try:
    from colorama import Fore, Back, Style, init as colorama_init
    colorama_init(autoreset=True)
    HAS_COLORAMA = True
except ImportError:
    HAS_COLORAMA = False

# Serial Defaults
DEFAULT_BAUD            = 230400
DEFAULT_TIMEOUT         = 0.2
FLASH_OP_TIMEOUT        = 180.0

# Protocol Constants
HOST_SYNC1              = 0x5B
HOST_SYNC2              = 0x5A
OP_HEADER_SIZE          = 32
HOST_HDR_SIZE           = 8

# Service IDs
SERVICE_ID_BOOT         = 0x33

# Opcodes
OPCODE_ROM_VERSION      = 0x00
OPCODE_APBL_VERSION     = 0x0A
OPCODE_RUN_IMG          = 0x0B
OPCODE_EXEC_0C          = 0x0C
OPCODE_XSPI_OP          = 0x0E
OPCODE_EMMC_OP          = 0x0F
OPCODE_NAND_OP          = 0x10
OPCODE_FLASH_INFO       = 0x11
OPCODE_UPLOAD           = 0x12

EMMC_SVC_INIT            = 0
EMMC_SVC_CAPACITY        = 1
EMMC_SVC_SWITCH_PART     = 2
EMMC_SVC_READ            = 3
EMMC_SVC_WRITE           = 4
EMMC_SVC_ERASE           = 5
EMMC_SVC_BOOT_PT         = 6
EMMC_SVC_EXT_CSD         = 7

HOST_EMMC_EXT_CSD_BYTES   = 512

XSPI_SVC_INIT             = 0
XSPI_SVC_ERASE            = 1
XSPI_SVC_WRITE            = 2
XSPI_SVC_READ             = 3
XSPI_SVC_JEDEC_ID         = 4
XSPI_SVC_CHIP_ERASE       = 5

NAND_SVC_INIT             = 0
NAND_SVC_ERASE            = 1
NAND_SVC_WRITE            = 2
NAND_SVC_READ             = 3
NAND_SVC_JEDEC_ID         = 4
NAND_SVC_FORMAT           = 5
NAND_ACCESS_FTL           = 0
NAND_ACCESS_RAW           = 1
NAND_PAGE_MODE_2K         = 0
NAND_PAGE_MODE_4K         = 1
NAND_PAGE_MODE_2K_ON_4K   = 2
NAND_VERIFY_MISMATCH_RC   = -6
# nand_op.flags
NAND_FLAG_VERIFY_WRITE    = (1 << 0)
NAND_FLAG_OFFSET_IS_PAGE  = (1 << 1)

# OPCODE_FLASH_INFO: device reports flash geometry into a device buffer (8 x LE u32)
HOST_FLASH_INFO_FORMAT    = "<8I"
HOST_FLASH_INFO_SIZE      = struct.calcsize(HOST_FLASH_INFO_FORMAT)
HOST_FLASH_CAP_RAW_ACCESS       = (1 << 0)
HOST_FLASH_CAP_FTL_ACCESS       = (1 << 1)
HOST_FLASH_CAP_PAGE_ADDRESSING  = (1 << 2)
HOST_FLASH_CAP_BAD_BLOCK_CHECK  = (1 << 3)

STORAGE_EMMC              = 0
STORAGE_XSPI              = 1
STORAGE_NAND              = 2

HOST_UPLOAD_FLAG_WRITE        = (1 << 0)
HOST_UPLOAD_FLAG_READ         = (1 << 1)
HOST_UPLOAD_FLAG_LAST_CHUNK   = (1 << 2)

# Memory Addresses LP BUS_RAM (max: 2MBytes)
ADDR_AC_LOAD            = 0x12000000

# Image Types
IMG_TYPE_GENERIC        = 0x00000000

# Sizes
BLOCK_SIZE              = 512
KB_SIZE                 = 1024
MB_SIZE                 = 1024 * 1024
STREAM_CHUNK_SIZE       = 2 * 1024 * 1024

# GPT Constants
PART_ENTRIES            = 128
PART_ENTRY_SIZE         = 128
GPT_TABLE_SIZE          = 0x4000
GPT_HEADER_SIZE         = 92
GPT_REVISION            = 0x00010000
DISK_GUID               = uuid.uuid4()
PART_TYPE_GUID          = uuid.UUID("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7")

# CONSTANT FOR SMART ARGS
USE_DEFAULT             = "USE_DEFAULT_FILENAME"

# Chip Info
CHIP_INFO_BASE_ADDR     = 0x32000000
CHIP_INFO_READ_SIZE     = 0x1000
CHIP_PART_NUM_OFFSET    = 0x9C0   # 0x320009C0 - 0x32000000
CHIP_LFRCOSC_OFFSET     = 0x9EC   # 0x320009EC - 0x32000000
CHIP_HFRCOSC_OFFSET     = 0x9F0   # 0x320009F0 - 0x32000000
# Each entry: model_name
CHIP_PART_NUM_MAP = {
    0x00000000: "SR200ROMK04 (ES0)",
    0x87040D00: "SR2873304A0ECF4* (ES0)",
    0x57046D00: "SR2572104A0ECF4* (ES0)",
    0x00050001: "SR200ROMK05 (ES1)",
    0x87050D01: "SR2873305A0ECF4* (ES1)",
    0x57056D01: "SR2572105A0ECF4* (ES1)",
}


def decode_apsram_size_mb(part_num_raw):
    """Decode APSRAM size in MB from the encoded chip part number."""
    if part_num_raw in CHIP_PART_NUM_MAP:
        chip_model = CHIP_PART_NUM_MAP[part_num_raw]
        if "K04" in chip_model or "04" in chip_model:
            return 64
        if "K05" in chip_model or "05" in chip_model:
            return 128

    size_code = (part_num_raw >> 16) & 0xFF
    if size_code == 0x04:
        return 64
    if size_code == 0x05:
        return 128
    return None


HEADER_STRUCT_FORMAT = "<III16s64sIIIIII512s"
MCUBOOT_FORMAT = "<IIHHII B B H I"
HEADER_SIZE = struct.calcsize(HEADER_STRUCT_FORMAT)
MCUBOOT_SIZE = struct.calcsize(MCUBOOT_FORMAT)

MCUBOOT_HEADER_MAGIC = 0x96F3B83D
FTDI_SETTLE_SEC = 1
DEFAULT_FTDI_SPI_CLOCK_HZ = 2_000_000
STAGE1_FTDI_SPI_CLOCK_HZ = 1_000_000
INDUS_ROM_VERSION = 0x45A00C33
DEFAULT_EMMC_BOOT_PARTITION = 1
DEFAULT_EMMC_BOOT_ACK = 0
DEFAULT_EMMC_BOOT_MODE = 1
DEFAULT_EMMC_BOOT_BUS_COND_RESET = 0
DEFAULT_EMMC_BOOT_BUS_WIDTH = 2
PORT_DEFAULT = "0"
CONFIG_FILE_PATH = os.path.join(os.getcwd(), ".cfg")
CONFIG_SECTION = "defaults"
CONFIG_KEY_TRANSPORT = "transport"
CONFIG_KEY_PORT = "port"
CONFIG_KEY_FTDI_SPI_CLOCK = "ftdi_spi_clock_hz"
CONFIG_KEY_STAGE1_FTDI_SPI_CLOCK = "stage1_ftdi_spi_clock_hz"
CONFIG_KEY_USB_CDC_VID = "usb_cdc_vid"
CONFIG_KEY_USB_CDC_PID = "usb_cdc_pid"
CONFIG_KEY_LOG_LEVEL = "log_level"
CONFIG_KEY_EMMC_BOOT_PARTITION = "emmc_boot_partition"
CONFIG_KEY_EMMC_BOOT_ACK = "emmc_boot_ack"
CONFIG_KEY_ROM_VERSION = "rom_version"
OP_CHOICES = [
    "rom_version",
    "ping",
    "apbl",
    "bootm85",
    "bootm52",
    "boothifi1",
    "boothifi5",
    "loadimg",
    "runimg",
    "flash",
    "emmc_update",
    "xspi_update",
    "xspi_dump",
    "jedec_id",
    "flash_info",
    "emmc_download",
    "emmc_ext_csd",
    "emmc_part_cfg",
    "nand_format",
    "dump_gpt",
    "dump_mem",
    "chip_info",
    "probe-ftdi",
]
TRANSPORT_CHOICES = ["usb", "spi", "uart"]
CORE_CHOICES = ["m52", "hifi1", "hifi5", "m85"]

# USB CDC Definitions
indus_usb_cdc_port    = [(0x06CB, 0x01A3)]

def gunzip_if_needed(path):
    if path.endswith(".gz"):
        dst = path[:-3]
        logging.info(f"Auto-Decompressing {os.path.basename(path)} -> {os.path.basename(dst)}")
        try:
            with gzip.open(path, "rb") as f_in, open(dst, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
        except Exception as e:
            logging.error(f"Failed to decompress {path}: {e}")
            return path
        return dst
    return path


def _argv_has_option(argv, option_name):
    return any(arg == option_name or arg.startswith(f"{option_name}=") for arg in argv)


def load_saved_transport(config_path=CONFIG_FILE_PATH):
    config = configparser.ConfigParser()
    if not os.path.exists(config_path):
        return None

    try:
        config.read(config_path)
    except Exception as e:
        logging.warning(f"Failed to read config file {config_path}: {e}")
        return None

    transport = config.get(CONFIG_SECTION, CONFIG_KEY_TRANSPORT, fallback=None)
    if transport in TRANSPORT_CHOICES:
        return transport

    if transport is not None:
        logging.warning(f"Ignoring invalid saved transport '{transport}' in {config_path}")
    return None


def save_transport_preference(transport, config_path=CONFIG_FILE_PATH):
    if transport not in TRANSPORT_CHOICES:
        raise ValueError(f"Unsupported transport preference: {transport}")

    config = configparser.ConfigParser()
    if os.path.exists(config_path):
        try:
            config.read(config_path)
        except Exception as e:
            logging.warning(f"Failed to parse existing config file {config_path}: {e}")

    if not config.has_section(CONFIG_SECTION):
        config.add_section(CONFIG_SECTION)
    config.set(CONFIG_SECTION, CONFIG_KEY_TRANSPORT, transport)

    with open(config_path, "w", encoding="utf-8") as cfg_file:
        config.write(cfg_file)


def resolve_transport_preference(args, argv=None):
    argv = sys.argv[1:] if argv is None else argv
    transport_explicit = _argv_has_option(argv, "--transport")
    config_path = os.path.abspath(getattr(args, "cfg", CONFIG_FILE_PATH))

    if transport_explicit:
        save_transport_preference(args.transport, config_path=config_path)
        return args.transport

    saved_transport = load_saved_transport(config_path=config_path)
    if saved_transport:
        logging.debug(f"Using saved transport from {os.path.basename(config_path)}: {saved_transport}")
        return saved_transport

    return "usb"


def ensure_default_config_file(config_path=CONFIG_FILE_PATH):
    """Create .cfg or backfill missing keys with built-in defaults."""
    config = configparser.ConfigParser()
    file_existed = os.path.exists(config_path)

    if file_existed:
        try:
            config.read(config_path)
        except Exception as e:
            logging.warning(f"Failed to read config file {config_path}: {e}")

    if not config.has_section(CONFIG_SECTION):
        config.add_section(CONFIG_SECTION)

    usb_vid, usb_pid = indus_usb_cdc_port[0]

    default_items = {
        CONFIG_KEY_TRANSPORT: "usb",
        CONFIG_KEY_PORT: PORT_DEFAULT,
        CONFIG_KEY_FTDI_SPI_CLOCK: str(DEFAULT_FTDI_SPI_CLOCK_HZ),
        CONFIG_KEY_STAGE1_FTDI_SPI_CLOCK: str(STAGE1_FTDI_SPI_CLOCK_HZ),
        CONFIG_KEY_ROM_VERSION: f"0x{INDUS_ROM_VERSION:08X}",
        CONFIG_KEY_EMMC_BOOT_PARTITION: str(DEFAULT_EMMC_BOOT_PARTITION),
        CONFIG_KEY_EMMC_BOOT_ACK: str(DEFAULT_EMMC_BOOT_ACK),
        CONFIG_KEY_USB_CDC_VID: f"0x{usb_vid:04X}",
        CONFIG_KEY_USB_CDC_PID: f"0x{usb_pid:04X}",
        CONFIG_KEY_LOG_LEVEL: "info",
    }

    updated = False
    for key, value in default_items.items():
        if config.get(CONFIG_SECTION, key, fallback=None) is None:
            config.set(CONFIG_SECTION, key, value)
            updated = True

    if not updated and file_existed:
        return

    try:
        with open(config_path, "w", encoding="utf-8") as cfg_file:
            config.write(cfg_file)
        if file_existed:
            logging.info(f"Backfilled missing defaults in config file: {config_path}")
        else:
            logging.info(f"Created default config file: {config_path}")
    except Exception as e:
        logging.warning(f"Failed to create default config file {config_path}: {e}")


def load_hardware_config(config_path=CONFIG_FILE_PATH):
    """Load hardware configuration (clock speeds, USB filters, saved port) from .cfg file."""
    global DEFAULT_FTDI_SPI_CLOCK_HZ, STAGE1_FTDI_SPI_CLOCK_HZ, DEFAULT_EMMC_BOOT_PARTITION, DEFAULT_EMMC_BOOT_ACK, PORT_DEFAULT, indus_usb_cdc_port

    config = configparser.ConfigParser()
    ensure_default_config_file(config_path)

    try:
        config.read(config_path)
    except Exception as e:
        logging.warning(f"Failed to read config file {config_path}: {e}")
        return

    if not config.has_section(CONFIG_SECTION):
        return

    # Load FTDI_SPI_CLOCK_HZ
    try:
        val = config.get(CONFIG_SECTION, CONFIG_KEY_FTDI_SPI_CLOCK, fallback=None)
        if val:
            DEFAULT_FTDI_SPI_CLOCK_HZ = int(val)
            logging.debug(f"Loaded DEFAULT_FTDI_SPI_CLOCK_HZ from config: {DEFAULT_FTDI_SPI_CLOCK_HZ}")
    except Exception as e:
        logging.warning(f"Failed to parse {CONFIG_KEY_FTDI_SPI_CLOCK}: {e}")

    # Load STAGE1_FTDI_SPI_CLOCK_HZ
    try:
        val = config.get(CONFIG_SECTION, CONFIG_KEY_STAGE1_FTDI_SPI_CLOCK, fallback=None)
        if val:
            STAGE1_FTDI_SPI_CLOCK_HZ = int(val)
            logging.debug(f"Loaded STAGE1_FTDI_SPI_CLOCK_HZ from config: {STAGE1_FTDI_SPI_CLOCK_HZ}")
    except Exception as e:
        logging.warning(f"Failed to parse {CONFIG_KEY_STAGE1_FTDI_SPI_CLOCK}: {e}")

    # Load default port
    try:
        val = config.get(CONFIG_SECTION, CONFIG_KEY_PORT, fallback=None)
        if val is not None:
            PORT_DEFAULT = str(val).strip()
            logging.debug(f"Loaded PORT_DEFAULT from config: {PORT_DEFAULT}")
    except Exception as e:
        logging.warning(f"Failed to parse {CONFIG_KEY_PORT}: {e}")

    # Load eMMC boot partition defaults used by flash flow.
    try:
        val = config.get(CONFIG_SECTION, CONFIG_KEY_EMMC_BOOT_PARTITION, fallback=None)
        if val is not None:
            parsed_partition = int(str(val).strip(), 0)
            if 0 <= parsed_partition <= 7:
                DEFAULT_EMMC_BOOT_PARTITION = parsed_partition
                logging.debug(f"Loaded DEFAULT_EMMC_BOOT_PARTITION from config: {DEFAULT_EMMC_BOOT_PARTITION}")
            else:
                logging.warning(f"Ignoring invalid {CONFIG_KEY_EMMC_BOOT_PARTITION}: {parsed_partition} (expected 0-7)")
    except Exception as e:
        logging.warning(f"Failed to parse {CONFIG_KEY_EMMC_BOOT_PARTITION}: {e}")

    try:
        val = config.get(CONFIG_SECTION, CONFIG_KEY_EMMC_BOOT_ACK, fallback=None)
        if val is not None:
            parsed_ack = int(str(val).strip(), 0)
            if parsed_ack in (0, 1):
                DEFAULT_EMMC_BOOT_ACK = parsed_ack
                logging.debug(f"Loaded DEFAULT_EMMC_BOOT_ACK from config: {DEFAULT_EMMC_BOOT_ACK}")
            else:
                logging.warning(f"Ignoring invalid {CONFIG_KEY_EMMC_BOOT_ACK}: {parsed_ack} (expected 0 or 1)")
    except Exception as e:
        logging.warning(f"Failed to parse {CONFIG_KEY_EMMC_BOOT_ACK}: {e}")

    # Load USB CDC port (VID:PID)
    try:
        vid_str = config.get(CONFIG_SECTION, CONFIG_KEY_USB_CDC_VID, fallback=None)
        pid_str = config.get(CONFIG_SECTION, CONFIG_KEY_USB_CDC_PID, fallback=None)
        if vid_str and pid_str:
            vid = int(vid_str, 0)
            pid = int(pid_str, 0)
            indus_usb_cdc_port = [(vid, pid)]
            logging.debug(f"Loaded USB CDC port from config: VID=0x{vid:04X}, PID=0x{pid:04X}")
    except Exception as e:
        logging.warning(f"Failed to parse USB CDC port config: {e}")


def get_configured_log_level(config_path=CONFIG_FILE_PATH):
    """Read log level from config; default to INFO."""
    ensure_default_config_file(config_path)

    config = configparser.ConfigParser()
    try:
        config.read(config_path)
    except Exception:
        return logging.INFO

    level_name = config.get(CONFIG_SECTION, CONFIG_KEY_LOG_LEVEL, fallback="info")
    level_name = str(level_name).strip().lower()

    level_map = {
        "debug": logging.DEBUG,
        "dbg": logging.DEBUG,
        "info": logging.INFO,
        "warning": logging.WARNING,
        "warn": logging.WARNING,
        "error": logging.ERROR,
        "critical": logging.CRITICAL,
    }
    return level_map.get(level_name, logging.INFO)


def get_configured_rom_version(config_path=CONFIG_FILE_PATH):
    """Read expected ROM version from config; return None when not configured."""
    ensure_default_config_file(config_path)

    config = configparser.ConfigParser()
    try:
        config.read(config_path)
    except Exception:
        return None

    version_text = config.get(CONFIG_SECTION, CONFIG_KEY_ROM_VERSION, fallback=None)
    if version_text is None:
        return None

    try:
        return int(str(version_text).strip(), 0)
    except Exception as e:
        logging.warning(f"Failed to parse {CONFIG_KEY_ROM_VERSION}: {e}")
        return None


def print_current_cfg(args=None, config_path=CONFIG_FILE_PATH):
    """Print the current .cfg content after ensuring defaults are present."""
    ensure_default_config_file(config_path)

    config = configparser.ConfigParser()
    try:
        config.read(config_path)
    except Exception as e:
        logging.error(f"Failed to read config file {config_path}: {e}")
        return False

    logging.debug(f"Current config file: {config_path}")
    if not config.sections():
        logging.info("(empty config)")
        return True
    logging.info("------ Current Configuration ------")
    for section in config.sections():
        logging.debug(f"[{section}]")
        for key, value in config.items(section):
            logging.info(f"{key} = {value}")
    logging.info("-----------------------------------")

    return True

def resolve_file_path(path):
    if not path: return None
    clean_path = os.path.abspath(path)

    if clean_path.endswith(".gz"):
        if os.path.exists(clean_path):
            return gunzip_if_needed(clean_path)
    else:
        gz_candidate = clean_path + ".gz"
        if os.path.exists(gz_candidate):
            return gunzip_if_needed(gz_candidate)

    if os.path.exists(clean_path):
        return clean_path

    return None

def print_progress_bar(percent, final=False, rate_kbps=None):
    bar_len = 20
    filled = int(bar_len * percent / 100)

    if HAS_COLORAMA:
        bar = f"{Fore.GREEN}{'#' * filled}{Style.RESET_ALL}" + f"{Fore.WHITE}{'-' * (bar_len - filled)}{Style.RESET_ALL}"
    else:
        bar = "#" * filled + "-" * (bar_len - filled)

    rate_str = f"  {rate_kbps:.1f} KB/s" if rate_kbps is not None else ""

    if final:
        if HAS_COLORAMA:
            complete_bar = f"{Fore.GREEN}{'#' * bar_len}{Style.RESET_ALL} {Fore.CYAN}100.0% Complete{Style.RESET_ALL}{rate_str}"
            sys.stdout.write(f"\r{complete_bar}\n")
        else:
            sys.stdout.write(f"\r{'#' * bar_len} 100.0% Complete{rate_str}\n")
    else:
        sys.stdout.write(f"\r{bar} {percent:5.1f}%{rate_str}")
    sys.stdout.flush()

def _resolve_progress_context(transport):
    """Resolve serial-like object and baud rate from transport wrappers."""
    serial_obj = getattr(transport, "ser", None)
    baud = getattr(transport, "baud", None)

    # Unwrap common wrapper pattern: DeviceHandler -> TransportBase -> pyserial.Serial
    if serial_obj is not None and not hasattr(serial_obj, "out_waiting"):
        nested = getattr(serial_obj, "ser", None)
        if nested is not None:
            serial_obj = nested

    if baud is None and serial_obj is not None:
        baud = getattr(serial_obj, "baudrate", None)

    return serial_obj, baud

def write_payload_with_progress(transport, payload, progress_cb=None, tx_chunk_size=4096, monitor_interval=0.05):
    """Write payload with either chunk callbacks or single-write monitored progress."""
    total = len(payload)
    if total <= 0:
        if progress_cb is not None:
            progress_cb(0, 0)
        return

    if total and tx_chunk_size and tx_chunk_size > 0:
        sent = 0
        while sent < total:
            end = min(sent + tx_chunk_size, total)
            transport.write(payload[sent:end])
            sent = end
            if progress_cb is not None:
                progress_cb(sent, total)
        return

    if progress_cb is None:
        transport.write(payload)
        return

    done = threading.Event()
    err_holder = []
    start = time.monotonic()

    def _writer():
        try:
            transport.write(payload)
        except Exception as e:
            err_holder.append(e)
        finally:
            done.set()

    writer = threading.Thread(target=_writer, daemon=True)
    writer.start()

    serial_obj, baud = _resolve_progress_context(transport)
    est_bytes_per_sec = (float(baud) / 10.0) if isinstance(baud, (int, float)) and baud > 0 else None

    # For single-write mode, estimate progress while write is blocked.
    while not done.is_set():
        sent_est = 0
        out_waiting = None
        if serial_obj is not None and hasattr(serial_obj, "out_waiting"):
            try:
                out_waiting = int(serial_obj.out_waiting)
            except Exception:
                out_waiting = None

        if out_waiting is not None and total >= out_waiting:
            sent_est = total - out_waiting
        elif est_bytes_per_sec is not None:
            elapsed = time.monotonic() - start
            sent_est = int(elapsed * est_bytes_per_sec)

        sent_est = max(0, min(sent_est, total - 1))
        progress_cb(sent_est, total)
        time.sleep(monitor_interval)

    writer.join()
    if err_holder:
        raise err_holder[0]

    progress_cb(total, total)

def probe_ftdi_devices():
    """Debug function to list all available FTDI devices."""
    logging.info("=== FTDI Device Discovery Debug ===")

    try:
        try:
            list_devices = importlib.import_module("pyftdi.ftdilibs").list_devices
            logging.info("Using pyftdi.ftdilibs.list_devices()")
            devices = list_devices()
        except ImportError:
            Ftdi = importlib.import_module("pyftdi.ftdi").Ftdi
            logging.info("pyftdi.ftdilibs missing; using pyftdi.ftdi.Ftdi.list_devices('ftdi:///?')")
            devices = Ftdi.list_devices('ftdi:///?')

        if not devices:
            logging.warning("No FTDI devices found")
            logging.info("Possible causes:")
            logging.info("  1. FTDI device not connected")
            logging.info("  2. USB drivers not installed (Windows: download from ftdichip.com)")
            logging.info("  3. Insufficient USB permissions (Linux: add to dialout group)")
            return

        logging.info(f"Found {len(devices)} FTDI device(s):")
        for i, dev_info in enumerate(devices, 1):
            logging.info(f"  [{i}] {dev_info}")

        logging.info("\nIf multiple identical FTDI devices are connected, specify one using:")
        for i, (desc, interface) in enumerate(devices, 1):
            if desc.sn:
                candidate = f"ftdi://{desc.vid:#06x}:{desc.pid:#06x}:{desc.sn}/{interface}"
            elif desc.bus is not None and desc.address is not None:
                candidate = f"ftdi://{desc.vid:#06x}:{desc.pid:#06x}:{desc.bus:x}:{desc.address:x}/{interface}"
            else:
                candidate = f"ftdi://{desc.vid:#06x}:{desc.pid:#06x}:{i}/{interface}"
            logging.info(f"  {candidate}  # device {i}")

        logging.info('\nDevice URL format examples:')
        logging.info('  ftdi://0x0403:0x6011/1    (vendor:product/port)')
        logging.info('  ftdi://ftdi:ft4232h/1')
        logging.info('  ftdi://0/1                (first device, port 1)')
        logging.info('  ftdi://ftdi:4232h:<serial>/1  (use serial to disambiguate if present)')
        logging.info('  ftdi://ftdi:4232h:<index>/1   (use 1-based index for identical devices)')

    except ImportError as e:
        logging.error(f"pyftdi library not available: {e}")
    except Exception as e:
        import traceback
        logging.error(f"Error listing FTDI devices: {e}")
        logging.error(f"Traceback:\n{traceback.format_exc()}")

def crc32(data): return binascii.crc32(data) & 0xFFFFFFFF


def _errno_name(rc: int) -> str:
    """Return symbolic errno name for negative/positive rc values when available."""
    val = abs(int(rc))
    return errno.errorcode.get(val, "UNKNOWN")


def _errno_text(rc: int) -> str:
    """Return strerror text for rc when available."""
    val = abs(int(rc))
    try:
        return os.strerror(val)
    except (ValueError, OSError):
        return "unknown error"

def _normalize_id_list(ids: Optional[Iterable[Union[int, str]]]) -> Optional[List[int]]:
    """Normalize a list of IDs that may be given as ints or hex strings to a list of ints."""
    if ids is None:
        return None
    normalized: List[int] = []
    for v in ids:
        if isinstance(v, int):
            normalized.append(v)
        elif isinstance(v, str):
            s = v.strip().lower()
            if s.startswith("0x"):
                normalized.append(int(s, 16))
            else:
                base = 16 if any(ch in "abcdef" for ch in s) else 10
                normalized.append(int(s, base))
        else:
            raise TypeError(f"Unsupported ID type: {type(v)}")
    return normalized

def find_cdc_port(vid: Optional[int] = None, pid: Optional[int] = None, serial_number: Optional[str] = None, wait_seconds: float = 0, poll_interval: float = 0.5, vids: Optional[Iterable[Union[int, str]]] = None, pids: Optional[Iterable[Union[int, str]]] = None, vid_pid_pairs: Optional[Iterable[Tuple[Union[int, str], Union[int, str]]]] = None) -> Optional[str]:
    """Find a USB CDC serial port with advanced filtering."""
    vids_n = _normalize_id_list(vids)
    pids_n = _normalize_id_list(pids)
    pairs_n: Optional[List[Tuple[int, int]]] = None
    if vid_pid_pairs:
        pairs_n = []
        for v, p in vid_pid_pairs:
            vn = _normalize_id_list([v])[0]
            pn = _normalize_id_list([p])[0]
            pairs_n.append((vn, pn))

    if vid is not None:
        vids_n = (vids_n or []) + [vid]
    if pid is not None:
        pids_n = (pids_n or []) + [pid]

    deadline = time.time() + max(0, wait_seconds)
    while True:
        candidates: List[str] = []
        for port in list_ports.comports():
            p_vid = getattr(port, 'vid', None)
            p_pid = getattr(port, 'pid', None)
            p_sn  = getattr(port, 'serial_number', None)
            p_dev = port.device

            if serial_number is not None and p_sn != serial_number:
                continue
            if pairs_n:
                if (p_vid, p_pid) not in pairs_n:
                    continue
            if vids_n and p_vid not in vids_n:
                continue
            if pids_n and p_pid not in pids_n:
                continue

            # Heuristic fallback
            if not (serial_number or pairs_n or vids_n or pids_n):
                name = (p_dev or "").lower()
                if not (name.startswith('com') or 'ttyacm' in name or 'ttyusb' in name or 'usbmodem' in name):
                    continue
            candidates.append(p_dev)

        if candidates:
            return candidates[0]

        if time.time() >= deadline:
            return None
        time.sleep(poll_interval)

def auto_detect_usb_cdc_port(vid_pid_pairs: Optional[Iterable[Tuple[Union[int, str], Union[int, str]]]]):
    """Wrapper to detect port and print status."""
    pairs_n = []
    if vid_pid_pairs:
        for v, p in vid_pid_pairs:
            vn = _normalize_id_list([v])[0]
            pn = _normalize_id_list([p])[0]
            pairs_n.append((vn, pn))
            formatted = ", ".join(f"VID:0x{vid:04X}, PID:0x{pid:04X}" for vid, pid in pairs_n)
            logging.info(f"Auto-detecting {formatted} serial port...")
    else:
        logging.info("Auto-detecting serial port...")

    detected = find_cdc_port(vid_pid_pairs=vid_pid_pairs, wait_seconds=10)
    logging.info(f"Syna USB CDC port detected: {detected}")
    if detected:
        return detected
    else:
        return None

def parse_header(file_path):
    with open(file_path, "rb") as f:
        first_word = struct.unpack("<I", f.read(4))[0]
        f.seek(0)

        # MCUBOOT HEADER
        if first_word == MCUBOOT_HEADER_MAGIC:
            data = f.read(MCUBOOT_SIZE)
            fields = struct.unpack(MCUBOOT_FORMAT, data)

            header = {
                "type": "MCUBOOT",
                "image_id": None,
                "load_addr": fields[1],
                "image_size": fields[4],
                "flags": fields[5],
                "version": {
                    "major": fields[6],
                    "minor": fields[7],
                    "revision": fields[8],
                    "build": fields[9],
                },
                "entry_point": None,
                "raw": fields
            }
        # LEGACY IMAGER HEADER
        else:
            data = f.read(HEADER_SIZE)
            fields = struct.unpack(HEADER_STRUCT_FORMAT, data)

            header = {
                "type": "IMAGER",
                "image_id": fields[0],
                "format_version": fields[1],
                "image_size": fields[2],
                "load_addr": fields[9],
                "entry_point": fields[10],
                "version": fields[6],
                "flags": fields[7],
                "raw": fields
            }
    return header

class TransportBase:
    def __enter__(self):
        logging.debug("open")
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def open(self):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    def read(self, size):
        raise NotImplementedError

    def write(self, data):
        raise NotImplementedError

    def read_resp(self, expected_service_id=None, expected_opcode=None, timeout=None):
        return self.read(HOST_HDR_SIZE)

    def reset_input_buffer(self):
        pass

    def reset_output_buffer(self):
        pass

    def flush(self):
        pass

    @property
    def timeout(self):
        raise NotImplementedError

    @timeout.setter
    def timeout(self, value):
        raise NotImplementedError

class SerialTransport(TransportBase):
    def __init__(self, port, baud, timeout=DEFAULT_TIMEOUT, transport_type='usb'):
        self.port = port
        self.baud = baud
        self._timeout = timeout
        self.transport_type = transport_type
        self.ser = None

    def open(self):
        try:
            self.ser = serial.Serial(self.port, self.baud, timeout=self._timeout)
        except Exception as e:
            logging.error(f"Failed to open serial port {self.port}: {e}")
            raise

    def close(self):
        if self.ser:
            self.ser.close()

    def write(self, data):
        return self.ser.write(data)

    def read(self, size):
        return self.ser.read(size)

    def read_resp(self, expected_service_id=None, expected_opcode=None, timeout=None):
        probe_timeout = timeout if timeout is not None else self._timeout
        return self._read_response_with_sync_probe(
            timeout=probe_timeout,
            expected_service_id=expected_service_id,
            expected_opcode=expected_opcode,
        )

    def _read_response_with_sync_probe(self, timeout=5.0, expected_service_id=None, expected_opcode=None):
        """Poll serial RX for a valid 8-byte response header within timeout."""
        start_time = time.monotonic()
        accumulated = bytearray()

        while (time.monotonic() - start_time) < max(0.0, float(timeout)):
            chunk = self.read(HOST_HDR_SIZE)
            if not chunk:
                continue

            accumulated.extend(chunk)

            for i in range(len(accumulated) - 1):
                if accumulated[i] != HOST_SYNC1 or accumulated[i + 1] != HOST_SYNC2:
                    continue

                header_start = i
                while (len(accumulated) - header_start) < HOST_HDR_SIZE:
                    remaining_needed = HOST_HDR_SIZE - (len(accumulated) - header_start)
                    extra = self.read(remaining_needed)
                    if not extra:
                        break
                    accumulated.extend(extra)

                if (len(accumulated) - header_start) < HOST_HDR_SIZE:
                    continue

                candidate = bytes(accumulated[header_start:header_start + HOST_HDR_SIZE])
                if expected_service_id is not None and candidate[2] != expected_service_id:
                    logging.debug(f"Ignoring stale header with service 0x{candidate[2]:02X}, expected 0x{expected_service_id:02X}")
                    accumulated = accumulated[header_start + 1:]
                    break
                if expected_opcode is not None and candidate[3] != expected_opcode:
                    logging.debug(f"Ignoring stale header with opcode 0x{candidate[3]:02X}, expected 0x{expected_opcode:02X}")
                    accumulated = accumulated[header_start + 1:]
                    break
                return candidate

        return None

    def flush(self):
        return self.ser.flush()

    def reset_input_buffer(self):
        return self.ser.reset_input_buffer()

    def reset_output_buffer(self):
        return self.ser.reset_output_buffer()

    @property
    def timeout(self):
        return self.ser.timeout if self.ser else self._timeout

    @timeout.setter
    def timeout(self, value):
        self._timeout = value
        if self.ser:
            self.ser.timeout = value

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

class Ftd2xxTransport(TransportBase):
    def __init__(self, device=0, mode='spi', baud=DEFAULT_BAUD, timeout=DEFAULT_TIMEOUT, clock_hz=DEFAULT_FTDI_SPI_CLOCK_HZ, spi_mode=0, cs_pin=3, latency=2, chunk_size=512):
        if str(mode).strip().lower() != 'spi':
            raise ValueError(f"Unsupported FTDI mode: {mode}. Only 'spi' is supported")
        self.device = device
        self._timeout = timeout

        self.clock_hz = clock_hz
        self.spi_mode = spi_mode
        self.cs_pin = cs_pin
        self.latency = latency
        self.chunk_size = chunk_size

        self.handle = None

    def open(self):
        if ftd2xx is None:
            raise RuntimeError("ftd2xx backend selected but 'ftd2xx' module is not installed")
        self.handle = ftd2xx.open(self.device)
        self.handle.setTimeouts(int(self._timeout * 1000), int(self._timeout * 1000))
        self._init_mpsse()

    def close(self):
        if self.handle:
            self.handle.close()
            self.handle = None

    def _init_mpsse(self):
        h = self.handle

        h.setBitMode(0x00, 0x00)
        time.sleep(0.05)

        h.setBitMode(0x00, 0x02)
        time.sleep(0.05)

        # Disable loopback
        h.write(b'\x85')
        h.write(b'\x8A')   # disable divide-by-5 → 60 MHz base

        # Compute divisor from configured clock
        base_clk = 60_000_000
        divisor = int((base_clk / (2 * self.clock_hz)) - 1)

        # Sanity clamp (FTDI expects 0–65535)
        divisor = max(0, min(divisor, 0xFFFF))

        clock_cmd = bytes([0x86,divisor & 0xFF,(divisor >> 8) & 0xFF])
        h.write(clock_cmd)

        h.write(b'\x80\x08\x0B')

        h.setLatencyTimer(self.latency)


    def read(self, size):
        return self._spi_read(size)

    def read_resp(self, expected_service_id=None, expected_opcode=None, timeout=None):
        probe_timeout = timeout if timeout is not None else FLASH_OP_TIMEOUT
        return self._read_response_with_sync_probe(
            timeout=probe_timeout,
            expected_service_id=expected_service_id,
            expected_opcode=expected_opcode,
        )

    def _read_response_with_sync_probe(self, timeout=5.0, probe_interval=0.1, expected_service_id=None, expected_opcode=None):
        """Poll for response header sync bytes and optionally match expected service/opcode."""
        start_time = time.time()
        accumulated = bytearray()

        while time.time() - start_time < timeout:
            chunk = self.read(HOST_HDR_SIZE)  # Read 8 bytes at a time
            if chunk:
                accumulated.extend(chunk)

                # Scan for SYNC1 followed by SYNC2 in accumulated data
                for i in range(len(accumulated) - 1):
                    if accumulated[i] == HOST_SYNC1 and accumulated[i+1] == HOST_SYNC2:
                        # Found sync bytes, ensure we have full 8-byte header from this position
                        header_start = i
                        while len(accumulated) - header_start < HOST_HDR_SIZE:
                            remaining_needed = HOST_HDR_SIZE - (len(accumulated) - header_start)
                            extra = self.read(remaining_needed)
                            if not extra:
                                break
                            accumulated.extend(extra)

                        if len(accumulated) - header_start >= HOST_HDR_SIZE:
                            candidate = bytes(accumulated[header_start:header_start + HOST_HDR_SIZE])
                            if expected_service_id is not None and candidate[2] != expected_service_id:
                                logging.debug(f"Ignoring stale header with service 0x{candidate[2]:02X}, expected 0x{expected_service_id:02X}")
                                accumulated = accumulated[header_start + 1:]
                                break
                            if expected_opcode is not None and candidate[3] != expected_opcode:
                                logging.debug(f"Ignoring stale header with opcode 0x{candidate[3]:02X}, expected 0x{expected_opcode:02X}")
                                accumulated = accumulated[header_start + 1:]
                                break
                            return candidate
            time.sleep(probe_interval)

        return None

    def write(self, data):
        self._spi_write(data)

    def _spi_write(self, data):
        # CS LOW
        self.handle.write(b'\x80\x00\x0B')

        chunk_size = self.chunk_size

        for i in range(0, len(data), chunk_size):
            chunk = data[i:i + chunk_size]
            length = len(chunk) - 1
            cmd = bytearray([0x11, length & 0xFF, (length >> 8) & 0xFF]) + chunk
            self.handle.write(bytes(cmd))

        # CS HIGH
        self.handle.write(b'\x80\x08\x0B')

    def _spi_read(self, size):
        # CS LOW
        self.handle.write(b'\x80\x00\x0B')

        length = size -1
        cmd = bytearray([0x20, length & 0xFF, (length >> 8) & 0xFF])
        self.handle.write(bytes(cmd))
        time.sleep(0.01)
        result = self.handle.read(size)
        # CS HIGH
        self.handle.write(b'\x80\x08\x0B')
        return result

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, value):
        self._timeout = value
        if self.handle is not None:
            self.handle.setTimeouts(int(self._timeout * 1000), int(self._timeout * 1000))

    def reset_input_buffer(self):
        if self.handle is not None and ftd2xx is not None:
            self.handle.purge(ftd2xx.defines.PURGE_RX)

    def reset_output_buffer(self):
        if self.handle is not None and ftd2xx is not None:
            self.handle.purge(ftd2xx.defines.PURGE_TX)

    def flush(self):
        pass

class PyFtdiTransport(TransportBase):
    def __init__(self, device_url='ftdi://::/1', mode='spi', baud=DEFAULT_BAUD, timeout=DEFAULT_TIMEOUT, clock_hz=DEFAULT_FTDI_SPI_CLOCK_HZ, spi_mode=0, cs=0, chunk_size=512):
        if str(mode).strip().lower() != 'spi':
            raise ValueError(f"Unsupported FTDI mode: {mode}. Only 'spi' is supported")
        self.device_url = str(device_url).strip()
        self._timeout = timeout
        self.clock_hz = clock_hz
        self.spi_mode = spi_mode
        self.cs = cs
        self.chunk_size = max(1, int(chunk_size))
        self._ctrl = None
        self._port = None

    def open(self):
        SpiController = importlib.import_module("pyftdi.spi").SpiController
        self._ctrl = SpiController()
        self._ctrl.configure(self.device_url)
        self._port = self._ctrl.get_port(cs=self.cs, freq=self.clock_hz, mode=self.spi_mode)

    def close(self):
        if self._ctrl is not None:
            self._ctrl.terminate()
            self._ctrl = None
            self._port = None

    def write(self, data):
        time.sleep(0.01)  # Small delay to ensure CS is ready
        if self._port is None:
            raise RuntimeError("PyFtdiTransport is not open")
        payload = memoryview(data)
        # pyftdi limits exchange payload size, so split long writes into safe chunks.
        for i in range(0, len(payload), self.chunk_size):
            self._port.write(payload[i:i + self.chunk_size], start=True, stop=True)
        return len(data)

    def read(self, size):
        time.sleep(0.01)
        if self._port is None:
            raise RuntimeError("PyFtdiTransport is not open")
        return self._port.read(size, start=True, stop=True)

    def read_resp(self, expected_service_id=None, expected_opcode=None, timeout=None):
        probe_timeout = timeout if timeout is not None else FLASH_OP_TIMEOUT
        return self._read_response_with_sync_probe(
            timeout=probe_timeout,
            expected_service_id=expected_service_id,
            expected_opcode=expected_opcode,
        )

    def _read_response_with_sync_probe(self, timeout=5.0, probe_interval=0.1, expected_service_id=None, expected_opcode=None):
        start_time = time.time()
        accumulated = bytearray()

        while time.time() - start_time < timeout:
            chunk = self.read(HOST_HDR_SIZE)
            if chunk:
                accumulated.extend(chunk)
                for i in range(len(accumulated) - 1):
                    if accumulated[i] == HOST_SYNC1 and accumulated[i + 1] == HOST_SYNC2:
                        header_start = i
                        while len(accumulated) - header_start < HOST_HDR_SIZE:
                            remaining_needed = HOST_HDR_SIZE - (len(accumulated) - header_start)
                            extra = self.read(remaining_needed)
                            if not extra:
                                break
                            accumulated.extend(extra)

                        if len(accumulated) - header_start >= HOST_HDR_SIZE:
                            candidate = bytes(accumulated[header_start:header_start + HOST_HDR_SIZE])
                            if expected_service_id is not None and candidate[2] != expected_service_id:
                                logging.debug(f"Ignoring stale header with service 0x{candidate[2]:02X}, expected 0x{expected_service_id:02X}")
                                accumulated = accumulated[header_start + 1:]
                                break
                            if expected_opcode is not None and candidate[3] != expected_opcode:
                                logging.debug(f"Ignoring stale header with opcode 0x{candidate[3]:02X}, expected 0x{expected_opcode:02X}")
                                accumulated = accumulated[header_start + 1:]
                                break
                            return candidate
            time.sleep(probe_interval)

        return None

    def reset_input_buffer(self):
        # pyftdi SpiPort does not expose a direct RX purge API.
        pass

    def reset_output_buffer(self):
        # pyftdi SpiPort does not expose a direct TX purge API.
        pass

    def flush(self):
        pass

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, value):
        self._timeout = value

def _list_pyftdi_candidates():
    list_devices = None
    try:
        list_devices = importlib.import_module("pyftdi.ftdilibs").list_devices
    except ImportError:
        pass

    if list_devices is not None:
        devices = list_devices()
    else:
        Ftdi = importlib.import_module("pyftdi.ftdi").Ftdi
        devices = Ftdi.list_devices("ftdi:///?")

    candidates = []
    for dev_index, (desc, iface_count) in enumerate(devices, start=1):
        # Generate one URL per interface
        for port in range(1, iface_count + 1):
            if desc.sn:
                candidate = (f"ftdi://{desc.vid:#06x}:{desc.pid:#06x}:{desc.sn}/{port}")
            elif desc.bus is not None and desc.address is not None:
                candidate = ( f"ftdi://{desc.vid:#06x}:{desc.pid:#06x}:{desc.bus:x}:{desc.address:x}/{port}")
            else:
                candidate = (f"ftdi://{desc.vid:#06x}:{desc.pid:#06x}:{dev_index}/{port}")
            candidates.append(candidate)
            logging.debug(f"pyftdi candidate: {candidate}")
    return candidates

def _resolve_pyftdi_url(port_value):
    raw = "" if port_value is None else str(port_value).strip()
    if raw.lower().startswith("ftdi://"):
        return raw

    if raw == "":
        index = 0
    else:
        try:
            index = int(raw, 0)
        except Exception as e:
            raise ValueError("For pyftdi backend, --port must be FTDI index (0-based) or an ftdi:// URL") from e

    candidates = _list_pyftdi_candidates()
    if not candidates:
        raise RuntimeError("No FTDI device available for pyftdi backend")
    if index < 0 or index >= len(candidates):
        raise ValueError(f"pyftdi device index out of range: {index} (available: 0..{len(candidates)-1})")
    return candidates[index]

def _format_transport_init_info(transport):
    """Return a concise one-line transport init summary for users."""
    fields = []

    if isinstance(transport, SerialTransport):
        fields.extend([
            f"type={transport.transport_type}",
            f"port={transport.port}",
            f"baud={transport.baud}",
        ])
    elif isinstance(transport, Ftd2xxTransport):
        fields.extend([
            "type=spi",
            "backend=ftd2xx",
            f"device_id={transport.device}",
            f"clock_hz={transport.clock_hz}",
        ])
    elif isinstance(transport, PyFtdiTransport):
        fields.extend([
            "type=spi",
            "backend=pyftdi",
            f"url={transport.device_url}",
            f"clock_hz={transport.clock_hz}",
        ])
    else:
        fields.append(f"transport={type(transport).__name__}")

    return ", ".join(fields)

def open_transport(args, spi_clock_hz=None):
    try:
        transport_type = getattr(args, 'transport', 'usb') or 'usb'
        if transport_type == 'usb':
            port = auto_detect_usb_cdc_port(indus_usb_cdc_port)
            transport = SerialTransport(port, args.baud, transport_type='usb') if port else None
        elif transport_type == 'uart':
            port = args.port
            if not port:
                raise ValueError('UART transport requires --port')
            transport = SerialTransport(port, args.baud, transport_type='uart')
        elif transport_type == 'spi':
            resolved_spi_clock_hz = spi_clock_hz if spi_clock_hz is not None else DEFAULT_FTDI_SPI_CLOCK_HZ
            if os.name == "nt":
                device = args.port
                device_text = "" if device is None else str(device).strip()
                if device_text.lower().startswith("ftdi://"):
                    logging.warning("Ignoring ftdi:// URL in --port on Windows; using FTDI device index 0 for ftd2xx")
                    device_id = 0
                else:
                    device_id = int(device_text, 0) if device_text else 0
                transport = Ftd2xxTransport(device_id, 'spi', baud=args.baud, clock_hz=resolved_spi_clock_hz)
            else:
                device_url = _resolve_pyftdi_url(args.port)
                logging.debug(f"Using pyftdi device URL: {device_url} port {args.port}")
                transport = PyFtdiTransport(device_url=device_url, mode='spi', baud=args.baud, clock_hz=resolved_spi_clock_hz)
        else:
            raise ValueError(f'Unsupported transport: {transport_type}')
        logging.debug(f"Using transport: {transport_type}")
    except Exception as e:
        import traceback
        logging.error(f"make transport error: {e}")
        logging.error(f"Full traceback:\n{traceback.format_exc()}")
        return None
    if transport is None:
        return None

    logging.info(f"Transport: {_format_transport_init_info(transport)}")
    return transport

def pack_spk_cmd(transport, op, payload, progress_cb=None, tx_chunk_size=4096, wait_ack=True):
    """Pack and send SPK command over a transport abstraction."""
    header = struct.pack("<BBBBIIIIIII", 0x5B, 0x5A, 0x33, op, len(payload), 0, 0, 0, 0, 0, 0)
    transport.reset_input_buffer()
    transport.reset_output_buffer()
    write_payload_with_progress(transport, header+payload, progress_cb=progress_cb, tx_chunk_size=tx_chunk_size)

    transport.flush()
    if not wait_ack:
        return True

    resp = transport.read_resp()
    if not resp or len(resp) != 8:
        # Keep error text off the progress-bar line.
        sys.stdout.write("\n")
        sys.stdout.flush()
        logging.error("No or incomplete response")
        return False
    _, _, srv, opc, rc0, rc1, rc2, rc3 = resp
    rc = rc0 | (rc1<<8) | (rc2<<16) | (rc3<<24)
    if rc != 0:
        logging.error("Transfer returned error")
        return False
    return True

def upload_stage1_file(transport, op, input_file, tx_chunk_size=0, wait_ack=True):
    """Uploader for SPK/Keys."""
    size = os.path.getsize(input_file)
    with open(input_file, "rb") as f, transport as ser:
        basename = os.path.basename(input_file)
        logging.info(f"Uploading {basename}...")

        start = time.monotonic()
        last_percent = -1
        tx_progress_finalized = False

        def _progress(sent, total):
            nonlocal last_percent, tx_progress_finalized
            if total <= 0:
                return

            percent = int((sent * 100) / total)
            if percent != last_percent and percent < 100:
                elapsed_local = time.monotonic() - start
                rate_kbps = (sent / 1024.0 / elapsed_local) if elapsed_local > 0 else 0.0
                print_progress_bar(percent, rate_kbps=rate_kbps)
                last_percent = percent

            # Mark TX completion as soon as the payload is fully written,
            # even if target ACK later fails.
            if sent >= total and not tx_progress_finalized:
                elapsed_local = time.monotonic() - start
                rate_kbps = (total / 1024.0 / elapsed_local) if elapsed_local > 0 else 0.0
                print_progress_bar(100, final=True, rate_kbps=rate_kbps)
                tx_progress_finalized = True

        payload = f.read()
        ok = pack_spk_cmd(ser, op, payload, progress_cb=_progress, tx_chunk_size=tx_chunk_size, wait_ack=wait_ack)
        if not ok:
            logging.error("Upload stopped due to error")
            return False

        elapsed = time.monotonic() - start
        if not tx_progress_finalized:
            rate_kbps = (size / 1024.0 / elapsed) if elapsed > 0 else 0.0
            print_progress_bar(100, final=True, rate_kbps=rate_kbps)

        speed = (size / 1024 / 1024 / elapsed) if elapsed > 0 else 0.0
        logging.info(f"✔ {basename} UPLOADED ({elapsed:.2f}s @ {speed:.2f}MB/s)")
        if not wait_ack:
            pass
        return True

def uuid_to_gpt_bytes(u):
    b = u.bytes
    return b[0:4][::-1] + b[4:6][::-1] + b[6:8][::-1] + b[8:]

def build_protective_mbr():
    mbr = bytearray(512)
    entry = struct.pack("<B3sB3sII", 0x00, b"\x00\x02\x00", 0xEE, b"\xFF\xFF\xFF", 1, 0xFFFFFFFF)
    mbr[0x1BE:0x1BE+16] = entry
    mbr[510] = 0x55; mbr[511] = 0xAA
    return bytes(mbr)

def build_partition_entry(name, start_lba, end_lba):
    part_guid = uuid.uuid4()
    entry = bytearray(PART_ENTRY_SIZE)
    entry[0:16] = uuid_to_gpt_bytes(PART_TYPE_GUID)
    entry[16:32] = uuid_to_gpt_bytes(part_guid)
    entry[32:40] = struct.pack("<Q", start_lba)
    entry[40:48] = struct.pack("<Q", end_lba)
    entry[48:56] = struct.pack("<Q", 0)
    name_utf16 = name.encode("utf-16le")[:72]
    entry[56:56+len(name_utf16)] = name_utf16
    return bytes(entry)

def parse_emmc_part_list(path):
    parts = []
    if not os.path.exists(path):
        raise FileNotFoundError(f"Partition list not found: {path}")
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"): continue
            fields = [x.strip() for x in line.split(",") if x.strip()]
            if len(fields) < 3:
                ws = line.split()
                if len(ws) >= 3: fields = ws[:3]
                else: continue
            name = fields[0]
            start_mb = int(fields[1], 0)
            size_mb = int(fields[2], 0)
            if size_mb == 0: continue
            parts.append((name, start_mb, size_mb))
    return parts

def build_gpt_primary(part_desc_list):
    part_bytes = bytearray(PART_ENTRIES * PART_ENTRY_SIZE)
    previous_end_lba = 0
    max_used_lba = 0
    LBAS_PER_MB = MB_SIZE // BLOCK_SIZE

    for idx, (name, start_mb, size_mb) in enumerate(part_desc_list):
        if start_mb > 0: start_lba = start_mb * LBAS_PER_MB
        else: start_lba = previous_end_lba + 1
        size_lbas = size_mb * LBAS_PER_MB
        end_lba = start_lba + size_lbas - 1
        previous_end_lba = end_lba
        entry_bin = build_partition_entry(name, start_lba, end_lba)
        part_bytes[idx*PART_ENTRY_SIZE : (idx+1)*PART_ENTRY_SIZE] = entry_bin
        if end_lba > max_used_lba: max_used_lba = end_lba

    part_array_crc = crc32(part_bytes)
    header = bytearray(512)
    struct.pack_into("<8sI I I I", header, 0, b"EFI PART", GPT_REVISION, GPT_HEADER_SIZE, 0, 0)
    struct.pack_into("<Q Q Q Q", header, 24, 1, 0, 34, max_used_lba)
    header[56:72] = uuid_to_gpt_bytes(DISK_GUID)
    struct.pack_into("<Q I I I", header, 72, 2, PART_ENTRIES, PART_ENTRY_SIZE, part_array_crc)
    hdr_crc = crc32(header[:GPT_HEADER_SIZE])
    struct.pack_into("<I", header, 16, hdr_crc)
    part_bytes += b"\x00" * (GPT_TABLE_SIZE - len(part_bytes))
    return build_protective_mbr() + header + part_bytes, GPT_TABLE_SIZE // BLOCK_SIZE


def parse_gpt_bin(gpt_bin_path: str) -> None:
    """Parse and pretty-print the GPT header and partition table from *gpt_bin_path*.

    Expects the standard layout written by :meth:`generate`:

    * Byte 0…511    - Protective MBR
    * Byte 512…1023 - Primary GPT header
    * Byte 1024…    - Partition entries (128 B x 128)
    """
    MBR_SIZE        = 512
    HDR_SIZE        = 512
    ENTRY_SIZE      = 128
    ENTRIES_OFFSET  = MBR_SIZE + HDR_SIZE

    if not os.path.isfile(gpt_bin_path):
        logging.error(f"GPT binary not found: {gpt_bin_path}")
        return

    with open(gpt_bin_path, "rb") as f:
        data = f.read()

    if len(data) < ENTRIES_OFFSET + ENTRY_SIZE:
        logging.error(f"File too small to be a GPT binary: {len(data)} bytes")
        return

    # ---- Header -------------------------------------------------------
    hdr = data[MBR_SIZE: MBR_SIZE + HDR_SIZE]
    sig = hdr[0:8]
    if sig != b"EFI PART":
        logging.error(f"Bad GPT signature: {sig!r} (expected b'EFI PART')")
        return

    revision      = struct.unpack_from("<I", hdr,  8)[0]
    hdr_size      = struct.unpack_from("<I", hdr, 12)[0]
    my_lba        = struct.unpack_from("<Q", hdr, 24)[0]
    alt_lba       = struct.unpack_from("<Q", hdr, 32)[0]
    first_usable  = struct.unpack_from("<Q", hdr, 40)[0]
    last_usable   = struct.unpack_from("<Q", hdr, 48)[0]
    disk_guid_raw = hdr[56:72]
    part_start    = struct.unpack_from("<Q", hdr, 72)[0]
    num_entries   = struct.unpack_from("<I", hdr, 80)[0]
    entry_size    = struct.unpack_from("<I", hdr, 84)[0]

    def _guid_str(b: bytes) -> str:
        """Convert 16 raw bytes (mixed-endian GPT GUID) to standard string."""
        return (
            f"{b[3]:02X}{b[2]:02X}{b[1]:02X}{b[0]:02X}-"
            f"{b[5]:02X}{b[4]:02X}-"
            f"{b[7]:02X}{b[6]:02X}-"
            f"{b[8]:02X}{b[9]:02X}-"
            f"{b[10]:02X}{b[11]:02X}{b[12]:02X}{b[13]:02X}{b[14]:02X}{b[15]:02X}"
        )

    disk_guid = _guid_str(disk_guid_raw)
    logging.info("=" * 72)
    logging.info("GPT Header")
    logging.info("=" * 72)
    logging.info(f"  Signature      : {sig.decode()}")
    logging.info(f"  Revision       : {revision >> 16}.{revision & 0xFFFF}")
    logging.info(f"  Header size    : {hdr_size} bytes")
    logging.info(f"  My LBA         : {my_lba}")
    logging.info(f"  Alternate LBA  : {alt_lba}")
    logging.info(f"  First usable   : {first_usable}  ({first_usable * BLOCK_SIZE // MB_SIZE} MiB offset)")
    logging.info(f"  Last usable    : {last_usable}")
    logging.info(f"  Disk GUID      : {{{disk_guid}}}")
    logging.info(f"  Part entry LBA : {part_start}")
    logging.info(f"  Num entries    : {num_entries}")
    logging.info(f"  Entry size     : {entry_size} bytes")

    # ---- Partition entries --------------------------------------------
    entries_blob = data[ENTRIES_OFFSET: ENTRIES_OFFSET + num_entries * entry_size]
    active = []
    for i in range(num_entries):
        e = entries_blob[i * entry_size: (i + 1) * entry_size]
        if e[:16] == b"\x00" * 16:   # empty / unused slot
            continue
        type_guid  = _guid_str(e[0:16])
        part_guid  = _guid_str(e[16:32])
        start_lba  = struct.unpack_from("<Q", e, 32)[0]
        end_lba    = struct.unpack_from("<Q", e, 40)[0]
        attr       = struct.unpack_from("<Q", e, 48)[0]
        try:
            part_name = e[56:128].decode("utf-16le").rstrip("\x00")
        except Exception:
            part_name = repr(e[56:128].rstrip(b"\x00"))
        size_bytes = (end_lba - start_lba + 1) * BLOCK_SIZE
        size_str   = (
            f"{size_bytes // MB_SIZE} MiB" if size_bytes % MB_SIZE == 0
            else f"{size_bytes // KB_SIZE} KiB" if size_bytes % KB_SIZE == 0
            else f"{size_bytes} B"
        )
        offset_str = (
            f"{start_lba * BLOCK_SIZE // MB_SIZE} MiB" if (start_lba * BLOCK_SIZE) % MB_SIZE == 0
            else f"{start_lba * BLOCK_SIZE // KB_SIZE} KiB"
        )
        active.append((i, part_name, start_lba, end_lba, size_str, offset_str, part_guid))

    logging.info("")
    logging.info("=" * 72)
    logging.info(f"Partition Table  ({len(active)} active entries)")
    logging.info("=" * 72)
    logging.info(f"  {'#':<4} {'Name':<20} {'Start LBA':<14} {'End LBA':<14} {'Size':<12} {'Offset':<12} GUID")
    logging.info(f"  {'-'*4} {'-'*20} {'-'*13} {'-'*13} {'-'*11} {'-'*11} {'-'*36}")
    for idx, name, slba, elba, sz, off, guid in active:
        logging.info(f"  {idx:<4} {name:<20} {slba:#010x}     {elba:#010x}     {sz:<12} {off:<12} {{{guid}}}")
    logging.info("=" * 72)


def parse_xspi_bin(xspi_bin_path: str) -> None:
    """Parse and print xSPI boot table entries from a dumped xSPI image.

    Expects bootinfo partition table entries at offset 0x4000 with entry format:
      [pt_entry_offset:4][pt_id:4][pt_size_kb:4][flash_offset:4]
    """
    BOOTINFO_PT_OFFSET = 0x4000
    BOOT_ENTRY_SIZE = 16

    if not os.path.isfile(xspi_bin_path):
        logging.error(f"xSPI image not found: {xspi_bin_path}")
        return

    xspi_size = os.path.getsize(xspi_bin_path)
    if xspi_size < 4:
        logging.error(f"xSPI image is too small: {xspi_size} bytes")
        return

    with open(xspi_bin_path, "rb") as f:
        magic_raw = f.read(4)
        flash_magic = struct.unpack("<I", magic_raw)[0]

        logging.info("=" * 72)
        logging.info("xSPI Image Summary")
        logging.info("=" * 72)
        logging.info(f"  Image size  : 0x{xspi_size:X} ({xspi_size} bytes)")
        logging.info(f"  FLASH_MAGIC : 0x{flash_magic:08X}")

        if xspi_size < (BOOTINFO_PT_OFFSET + BOOT_ENTRY_SIZE):
            logging.warning("xSPI image too small for boot partition table at 0x4000")
            return

        f.seek(BOOTINFO_PT_OFFSET)
        rows = []
        row_idx = 0
        while True:
            raw = f.read(BOOT_ENTRY_SIZE)
            if len(raw) < BOOT_ENTRY_SIZE:
                break
            if raw == (b"\x00" * BOOT_ENTRY_SIZE) or raw == (b"\xFF" * BOOT_ENTRY_SIZE):
                break

            pt_entry_off, pt_id, pt_size_kb, flash_off = struct.unpack("<IIII", raw)
            rows.append((row_idx, pt_entry_off, pt_id, pt_size_kb, flash_off))
            row_idx += 1

    if not rows:
        logging.warning("No valid xSPI boot table entries found at offset 0x4000")
        return

    logging.info("")
    logging.info("=" * 72)
    logging.info(f"xSPI Boot Table ({len(rows)} entries)")
    logging.info("=" * 72)
    logging.info(f"  {'#':<4} {'PT_OFF':<12} {'PT_ID':<12} {'FLASH_OFF':<12} {'SIZE_KB':<10} {'SIZE_BYTES'}")
    logging.info(f"  {'-'*4} {'-'*12} {'-'*12} {'-'*12} {'-'*10} {'-'*10}")

    regions = {}
    for idx, pt_entry_off, pt_id, pt_size_kb, flash_off in rows:
        size_bytes = pt_size_kb * KB_SIZE
        logging.info(f"  {idx:<4} 0x{pt_entry_off:08X}   0x{pt_id:08X}   0x{flash_off:08X}   {pt_size_kb:<10} {size_bytes}")
        if flash_off not in (0, 0xFFFFFFFF) and size_bytes > 0:
            end = flash_off + size_bytes
            if flash_off not in regions:
                regions[flash_off] = end
            else:
                regions[flash_off] = max(regions[flash_off], end)

    if regions:
        logging.info("")
        logging.info("=" * 72)
        logging.info(f"xSPI Region Summary ({len(regions)} unique regions)")
        logging.info("=" * 72)
        logging.info(f"  {'#':<4} {'START':<12} {'END':<12} {'SIZE_BYTES'}")
        logging.info(f"  {'-'*4} {'-'*12} {'-'*12} {'-'*10}")
        for idx, start in enumerate(sorted(regions.keys())):
            end = regions[start]
            logging.info(f"  {idx:<4} 0x{start:08X}   0x{end:08X}   {end - start}")

    logging.info("=" * 72)

class DeviceHandler:
    def __init__(self, tp_port, baud=DEFAULT_BAUD, raw_mode=False):
        self.tp_port = tp_port
        self.baud = baud
        self.ser = None
        self.raw_mode = raw_mode

    def __enter__(self):
        if isinstance(self.tp_port, TransportBase):
            self.ser = self.tp_port
            self.ser.open()
        elif isinstance(self.tp_port, str):
            self.ser = serial.Serial(self.tp_port, self.baud, timeout=DEFAULT_TIMEOUT)
        else:
            self.ser = self.tp_port
            if hasattr(self.ser, 'open'):
                self.ser.open()
        return self

    def _is_ftdi_transport(self):
        """Check if using FTDI transport (needs sync byte polling)."""
        return isinstance(self.ser, (Ftd2xxTransport, PyFtdiTransport))

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.ser is not None and hasattr(self.ser, 'close'):
            self.ser.close()

    def read(self, size):
        return self.ser.read(size)

    def write(self, data):
        self.ser.write(data)

    def reset_input_buffer(self):
        if hasattr(self.ser, 'reset_input_buffer'):
            self.ser.reset_input_buffer()

    def reset_output_buffer(self):
        if hasattr(self.ser, 'reset_output_buffer'):
            self.ser.reset_output_buffer()

    def flush(self):
        if hasattr(self.ser, 'flush'):
            self.ser.flush()

    def read_resp(self, expected_service_id=None, expected_opcode=None, timeout=None):
        if hasattr(self.ser, 'read_resp'):
            return self.ser.read_resp(
                expected_service_id=expected_service_id,
                expected_opcode=expected_opcode,
                timeout=timeout,
            )
        return self.read(HOST_HDR_SIZE)

    @property
    def timeout(self):
        return self.ser.timeout if self.ser is not None else DEFAULT_TIMEOUT

    @timeout.setter
    def timeout(self, value):
        if self.ser is not None and hasattr(self.ser, 'timeout'):
            self.ser.timeout = value

    def _build_op_header(self, service_id, opcode, w1=0, num_words=0, addr=0, img_type=0, flags=0, reserved=0):
        return struct.pack("<BBBB I I I I I I I",
            HOST_SYNC1, HOST_SYNC2, service_id, opcode, 0, w1, num_words, addr, img_type, flags, reserved)

    def send_packet(self, service_id, opcode, payload=b"", w1=0, w2=0, img_type=IMG_TYPE_GENERIC,
                    is_last=False, timeout=None, num_words=None, flags=0, progress_cb=None,
                    wait_ack=True):
        pad = (4 - (len(payload) % 4)) % 4
        payload_padded = payload + (b'\xFF' * pad)

        if num_words is None:
            final_num_words = len(payload_padded) // 4
        else:
            final_num_words = num_words

        if is_last:
            flags |= HOST_UPLOAD_FLAG_LAST_CHUNK

        inner_hdr = self._build_op_header(service_id, opcode, w1, final_num_words, w2, img_type, flags)
        final_packet = inner_hdr + payload_padded

        old_timeout = None
        if timeout:
            old_timeout = self.timeout
            self.timeout = timeout

        self.reset_input_buffer()
        self.reset_output_buffer()

        logging.debug(f"send packet {final_packet.hex()} len {len(final_packet)}")
        self.write(final_packet)
        self.flush()

        if not wait_ack:
            return 0, None

        resp_hdr = self.read_resp(expected_service_id=service_id, expected_opcode=opcode)

        if old_timeout is not None:
            self.timeout = old_timeout
        try:
            if not resp_hdr or len(resp_hdr) != 8:
                return -1, None

            if resp_hdr[0] != HOST_SYNC1 or resp_hdr[1] != HOST_SYNC2:
                return -1, None

            rc = -1
            if not flags & HOST_UPLOAD_FLAG_READ:
                rc_u32 = struct.unpack("<I", resp_hdr[4:8])[0]
                rc = ctypes.c_int32(rc_u32).value
            else:
                data_len = struct.unpack("<I", resp_hdr[4:8])[0]
                logging.debug(f"reading len {data_len}")
                time.sleep(0.1)
                if data_len > 0:
                    recv = self._read_exact(data_len, progress_cb=progress_cb)
                    if recv is None or len(recv) != data_len:
                        got = len(recv) if recv is not None else 0
                        logging.error(f"payload truncated: expected {data_len}, got {got}")
                        return -1, None
                    return 0, recv
                else:
                    rc = 0
            return rc, None
        finally:
            pass

    def _read_exact(self, total_bytes, progress_cb=None):
        data = bytearray()
        while len(data) < total_bytes:
            chunk = self.read(total_bytes - len(data))
            if not chunk:
                break
            data.extend(chunk)
            if progress_cb is not None:
                progress_cb(len(data), total_bytes)
        return bytes(data) if data else None

class StorageService:
    """Storage command helper for eMMC and xSPI service operations."""

    def __new__(cls, dev, storage):
        if storage not in (STORAGE_EMMC, STORAGE_XSPI, STORAGE_NAND):
            raise ValueError(f"Unsupported storage type: {storage}")
        storage_kind = int(storage)
        cache = getattr(dev, "_storage_service_cache", None)
        if cache is None:
            cache = {}
            setattr(dev, "_storage_service_cache", cache)
        cache_key = storage_kind
        if cache_key in cache:
            return cache[cache_key]
        obj = super().__new__(cls)
        cache[cache_key] = obj
        return obj

    def __init__(self, dev, storage):
        if getattr(self, "_svc_ready", False):
            return
        self.dev = dev
        if storage not in (STORAGE_EMMC, STORAGE_XSPI, STORAGE_NAND):
            raise ValueError(f"Unsupported storage type: {storage}")
        self.storage = int(storage)
        self._emmc_initialized = False
        self._xspi_initialized = False
        self._nand_initialized = False
        self._flash_info = None
        self._svc_ready = True

    def _send_cmd_manual(self, opcode, subcmd, param1, param2, param3=0, param4=0, param5=0,
                         timeout=DEFAULT_TIMEOUT, delay_sec=0.1, placeholder=0):
        self.dev.reset_input_buffer()
        self.dev.reset_output_buffer()

        packet = struct.pack("<BBBB I I I I I I I", HOST_SYNC1, HOST_SYNC2, SERVICE_ID_BOOT, opcode,
                     placeholder, subcmd, param1, param2, param3, param4, param5)

        old_timeout = None
        if timeout:
            old_timeout = self.dev.timeout
            self.dev.timeout = timeout

        try:
            logging.debug(f"sending {packet.hex()}.")
            time.sleep(0.1)
            self.dev.write(packet)
            self.dev.flush()

            logging.debug(f"opcode: {opcode} cmd:{subcmd} waiting ACK.")
            ack_timeout = timeout if (timeout and timeout > DEFAULT_TIMEOUT) else FLASH_OP_TIMEOUT
            resp_hdr = self.dev.read_resp(expected_service_id=SERVICE_ID_BOOT, expected_opcode=opcode, timeout=ack_timeout)
        finally:
            if old_timeout is not None:
                self.dev.timeout = old_timeout

        if not resp_hdr or len(resp_hdr) != HOST_HDR_SIZE:
            logging.error(f"Device response timeout {timeout}s, please check connection/device status.")
            return -1
        if resp_hdr[0] != HOST_SYNC1 or resp_hdr[1] != HOST_SYNC2:
            logging.error("Invalid Sync Bytes in response")
            return -1

        rc_u32 = struct.unpack("<I", resp_hdr[4:8])[0]
        rc = ctypes.c_int32(rc_u32).value
        if rc != 0:
            logging.error(f"opcode: {opcode} cmd:{subcmd} ACK RC {rc}")
        else :
            logging.debug(f"opcode: {opcode} cmd:{subcmd} ACK RC {rc}")
        if delay_sec > 0:
            time.sleep(delay_sec)
        return rc

    def send_emmc_cmd(self, subcmd, param1, param2, param3=0, timeout=DEFAULT_TIMEOUT, delay_sec=0.1):
        if subcmd == EMMC_SVC_INIT:
            if not self._emmc_initialized:
                rc = self._send_cmd_manual(OPCODE_EMMC_OP, subcmd, param1, param2, param3=param3, timeout=timeout, delay_sec=delay_sec)
                if rc == 0:
                    self._emmc_initialized = True
                return rc

        if not self._emmc_initialized:
            rc = self._send_cmd_manual(OPCODE_EMMC_OP, EMMC_SVC_INIT, 0, 0, param3=0, timeout=DEFAULT_TIMEOUT, delay_sec=delay_sec)
            if rc != 0:
                return rc
            self._emmc_initialized = True

        return self._send_cmd_manual(OPCODE_EMMC_OP, subcmd, param1, param2, param3=param3, timeout=timeout, delay_sec=delay_sec)

    def send_xspi_cmd(self, subcmd, param1, param2, param3=0, timeout=DEFAULT_TIMEOUT, delay_sec=0.1):
        if subcmd == XSPI_SVC_INIT:
            if not self._xspi_initialized:
                rc = self._send_cmd_manual(OPCODE_XSPI_OP, subcmd, param1, param2, param3=param3, timeout=timeout, delay_sec=delay_sec)
                if rc == 0:
                    self._xspi_initialized = True
                return rc

        if not self._xspi_initialized:
            rc = self._send_cmd_manual(OPCODE_XSPI_OP, XSPI_SVC_INIT, 0, 0, param3=0, timeout=DEFAULT_TIMEOUT, delay_sec=delay_sec)
            if rc != 0:
                return rc
            self._xspi_initialized = True

        return self._send_cmd_manual(OPCODE_XSPI_OP, subcmd, param1, param2, param3=param3, timeout=timeout, delay_sec=delay_sec)

    def send_nand_cmd(self, subcmd, param1=0, param2=0, param3=0, param4=NAND_ACCESS_FTL,
                      param5=0, timeout=DEFAULT_TIMEOUT, delay_sec=0.1,
                      flash_page_mode=NAND_PAGE_MODE_2K_ON_4K, verify_write=False,
                      page_addressing=False):
        """Send a NAND command.

        param1 is a byte offset by default. With page_addressing=True it is a page
        number which the device converts using its own NAND page size (raw access only).
        """
        param4 = int(param4)
        param5 = int(param5)
        flash_page_mode = int(flash_page_mode)
        verify_write = bool(verify_write)
        page_addressing = bool(page_addressing)
        if param4 not in (NAND_ACCESS_FTL, NAND_ACCESS_RAW):
            raise ValueError(f"Invalid NAND flash access selector: {param4}")
        if page_addressing and param4 != NAND_ACCESS_RAW:
            raise ValueError("NAND page_num addressing is supported only for raw access")
        if flash_page_mode not in (NAND_PAGE_MODE_2K, NAND_PAGE_MODE_4K, NAND_PAGE_MODE_2K_ON_4K):
            raise ValueError(f"Invalid NAND flash page mode selector: {flash_page_mode}")
        if subcmd == NAND_SVC_INIT:
            if self._nand_initialized:
                return 0
            rc = self._send_cmd_manual(OPCODE_NAND_OP, subcmd, param1, param2,
                                       param3=param3, timeout=timeout, delay_sec=delay_sec,
                                       param4=param4, param5=flash_page_mode)
            if rc == 0:
                self._nand_initialized = True
            return rc

        if not self._nand_initialized:
            rc = self._send_cmd_manual(OPCODE_NAND_OP, NAND_SVC_INIT, 0, 0,
                                       timeout=DEFAULT_TIMEOUT, delay_sec=delay_sec,
                                       param4=NAND_ACCESS_FTL, param5=flash_page_mode)
            if rc != 0:
                return rc
            self._nand_initialized = True

        placeholder = (NAND_FLAG_VERIFY_WRITE if verify_write else 0) | \
                      (NAND_FLAG_OFFSET_IS_PAGE if page_addressing else 0)
        return self._send_cmd_manual(OPCODE_NAND_OP, subcmd, param1, param2, param3=param3,
                         timeout=timeout, delay_sec=delay_sec, param4=param4, param5=flash_page_mode,
                         placeholder=placeholder)

    def prepare_emmc_read(self, partition, offset_blocks, size_bytes, addr):
        blks = int((size_bytes + BLOCK_SIZE - 1) / BLOCK_SIZE)
        if self.send_emmc_cmd(EMMC_SVC_SWITCH_PART, partition, 0, delay_sec=0.1) != 0:
            return False
        if self.send_emmc_cmd(EMMC_SVC_READ, offset_blocks, blks, param3=addr, timeout=FLASH_OP_TIMEOUT, delay_sec=0.1) != 0:
            return False
        return True

    def prepare_xspi_read(self, offset_bytes, size_bytes, addr):
        if self.send_xspi_cmd(XSPI_SVC_INIT, 0, 0, delay_sec=0.1) != 0:
            return False
        if self.send_xspi_cmd(XSPI_SVC_READ, offset_bytes, size_bytes, param3=addr, timeout=FLASH_OP_TIMEOUT, delay_sec=0.1) != 0:
            return False
        return True

    def prepare_nand_read(self, offset_bytes, size_bytes, addr, flash_access, flash_page_mode=NAND_PAGE_MODE_2K_ON_4K,
                          page_addressing=False):
        if self.send_nand_cmd(NAND_SVC_INIT, 0, 0, delay_sec=0.1) != 0:
            return False
        if self.send_nand_cmd(NAND_SVC_READ, offset_bytes, size_bytes, param3=addr,
                      param4=flash_access, timeout=FLASH_OP_TIMEOUT,
                      delay_sec=0.1, flash_page_mode=flash_page_mode,
                      page_addressing=page_addressing) != 0:
            return False
        return True

    def read(self, offset, size, buffer_addr, partition=0, flash_access=0, flash_page_mode=NAND_PAGE_MODE_2K_ON_4K,
             page_addressing=False):
        if self.storage == STORAGE_EMMC:
            logging.info(f"eMMC read {size} bytes offset:{offset} (partition {partition})")
            return self.prepare_emmc_read(partition, offset, size, buffer_addr)
        if self.storage == STORAGE_XSPI:
            logging.info(f"XSPI read {size} bytes offset:{offset}")
            return self.prepare_xspi_read(offset, size, buffer_addr)
        if self.storage == STORAGE_NAND:
            logging.info(f"NAND read {size} bytes {'page' if page_addressing else 'offset'}:0x{offset:X}")
            if not self.prepare_nand_read(offset, size, buffer_addr, flash_access, flash_page_mode,
                                          page_addressing=page_addressing):
                return False
            return True

        logging.error(f"Unsupported storage type: {self.storage}")
        return False

    def erase(self, offset, size, partition=0, flash_access=0, flash_page_mode=NAND_PAGE_MODE_2K_ON_4K,
              page_addressing=False):
        if self.storage == STORAGE_EMMC:
            logging.info(f"eMMC erase {size} bytes offset:{offset} (partition {partition})")
            block_size = (int(size) + BLOCK_SIZE - 1) // BLOCK_SIZE
            block_offset = (int(offset) + BLOCK_SIZE - 1) // BLOCK_SIZE
            if self.send_emmc_cmd(EMMC_SVC_SWITCH_PART, int(partition), 0, delay_sec=0.1) != 0:
                return False

            if self.send_emmc_cmd(EMMC_SVC_ERASE, int(offset), block_size, delay_sec=0.1) != 0:
                return False
            return True
        if self.storage == STORAGE_XSPI:
            logging.info(f"XSPI erase {size} bytes offset:{offset}")
            if self.send_xspi_cmd(XSPI_SVC_ERASE, int(offset), int(size), timeout=FLASH_OP_TIMEOUT, delay_sec=0.1) != 0:
                return False
            return True
        if self.storage == STORAGE_NAND:
            logging.info(f"NAND erase {size} bytes {'page' if page_addressing else 'offset'}:0x{offset:X}")
            if self.send_nand_cmd(NAND_SVC_ERASE, int(offset), int(size),
                                  param4=flash_access,
                                  timeout=FLASH_OP_TIMEOUT, delay_sec=0.1,
                                  flash_page_mode=flash_page_mode,
                                  page_addressing=page_addressing) != 0:
                return False
            return True

        logging.error(f"Unsupported storage type: {self.storage}")
        return False

    def write(self, offset, size, buffer_addr, partition=0, flash_access=0,
              flash_page_mode=NAND_PAGE_MODE_2K_ON_4K, verify_write=False, page_addressing=False):
        if self.storage == STORAGE_EMMC:
            logging.info(f"eMMC write {size} bytes offset:{offset} (partition {partition})")
            blocks = (int(size) + BLOCK_SIZE - 1) // BLOCK_SIZE
            if self.send_emmc_cmd(EMMC_SVC_SWITCH_PART, int(partition), 0, delay_sec=0.1) != 0:
                return False
            if self.send_emmc_cmd(EMMC_SVC_WRITE, int(offset), blocks, param3=int(buffer_addr), timeout=FLASH_OP_TIMEOUT, delay_sec=0.1) != 0:
                return False
            return True
        if self.storage == STORAGE_XSPI:
            logging.info(f"XSPI write {size} bytes offset:{offset}")
            if self.send_xspi_cmd(XSPI_SVC_WRITE, int(offset), int(size), param3=int(buffer_addr), timeout=FLASH_OP_TIMEOUT, delay_sec=0.1) != 0:
                return False
            return True

        if self.storage == STORAGE_NAND:
            logging.info(f"NAND write {size} bytes {'page' if page_addressing else 'offset'}:0x{int(offset):X}")
            if self.send_nand_cmd(NAND_SVC_WRITE, int(offset), int(size),
                                  param3=int(buffer_addr), param4=flash_access,
                                  param5=1 if verify_write else 0,
                                  timeout=FLASH_OP_TIMEOUT, delay_sec=0.1,
                                  flash_page_mode=flash_page_mode,
                                  page_addressing=page_addressing) != 0:
                return False
            return True

        logging.error(f"Unsupported storage type: {self.storage}")
        return False

    def program(self, offset, size, buffer_addr, partition=0, set_boot_partition=None,
                flash_access=0, flash_page_mode=NAND_PAGE_MODE_2K_ON_4K, verify_write=False):
        if self.storage not in (STORAGE_EMMC, STORAGE_XSPI, STORAGE_NAND):
            logging.error(f"Unsupported storage type: {self.storage}")
            return False

        if not self.erase(int(offset), int(size), partition=partition,
                         flash_access=flash_access, flash_page_mode=flash_page_mode):
            return False
        if not self.write(int(offset), int(size), int(buffer_addr), partition=partition,
                  flash_access=flash_access, flash_page_mode=flash_page_mode,
                  verify_write=verify_write):
            return False

        if set_boot_partition is not None and self.storage == STORAGE_EMMC:
            ack_flag = 1 if int(set_boot_partition.get("ack", 0)) else 0
            part = int(set_boot_partition.get("partition", 0))
            boot_bus_config = _build_boot_bus_config(
                set_boot_partition.get("boot_mode", DEFAULT_EMMC_BOOT_MODE),
                set_boot_partition.get("boot_bus_cond_reset", DEFAULT_EMMC_BOOT_BUS_COND_RESET),
                set_boot_partition.get("boot_bus_width", DEFAULT_EMMC_BOOT_BUS_WIDTH),
            )
            if self.send_emmc_cmd(EMMC_SVC_BOOT_PT, part, ack_flag, boot_bus_config,
                                  timeout=FLASH_OP_TIMEOUT, delay_sec=0.1) != 0:
                return False

        return True

    def read_jedec_id(self, buffer_addr, timeout=FLASH_OP_TIMEOUT, delay_sec=0.1):
        """Store the packed JEDEC ID in a four-byte device-memory buffer."""
        buffer_addr = int(buffer_addr)
        if buffer_addr <= 0 or buffer_addr > 0xFFFFFFFC or buffer_addr % 4:
            raise ValueError("JEDEC-ID buffer must be a nonzero, aligned 32-bit address")
        if self.storage == STORAGE_NAND:
            return self.send_nand_cmd(NAND_SVC_JEDEC_ID, param3=buffer_addr,
                                      timeout=timeout, delay_sec=delay_sec) == 0
        if self.storage == STORAGE_XSPI:
            return self.send_xspi_cmd(XSPI_SVC_JEDEC_ID, 0, 0, param3=buffer_addr,
                                      timeout=timeout, delay_sec=delay_sec) == 0
        raise ValueError("JEDEC-ID is supported only for XSPI and NAND storage")

    def get_flash_info(self, buffer_addr, refresh=False, timeout=DEFAULT_TIMEOUT, delay_sec=0.1):
        """Query page/erase/block size, capacity and capabilities from the device.

        The device writes a host_flash_info_t into the scratch buffer at buffer_addr
        (its contents are overwritten), then the result is read back. The result is
        cached per storage service; pass refresh=True to query again.
        Returns a dict, or None on failure.
        """
        if self.storage not in (STORAGE_XSPI, STORAGE_NAND):
            raise ValueError("Flash info is supported only for XSPI and NAND storage")
        if self._flash_info is not None and not refresh:
            return self._flash_info

        buffer_addr = int(buffer_addr)
        if buffer_addr <= 0 or buffer_addr > 0xFFFFFFFF - HOST_FLASH_INFO_SIZE + 1:
            raise ValueError("Flash-info buffer must be a nonzero 32-bit device address")

        # STORAGE_XSPI/STORAGE_NAND values match the device HOST_STORAGE_* selectors.
        rc = self._send_cmd_manual(OPCODE_FLASH_INFO, self.storage, 0, 0, param3=buffer_addr,
                                   timeout=timeout, delay_sec=delay_sec)
        if rc != 0:
            logging.error(f"Flash info query failed rc={rc}")
            return None

        # SPI firmware sends nothing for len <= 4; the 32-byte structure is safely larger.
        ok, data = download_payload(self.dev, addr=buffer_addr, size=HOST_FLASH_INFO_SIZE, show_progress=False)
        if not ok or data is None or len(data) < HOST_FLASH_INFO_SIZE:
            logging.error("Failed to read back flash info")
            return None

        (struct_size, storage, page_size, erase_size, block_size,
         capabilities, cap_lo, cap_hi) = struct.unpack_from(HOST_FLASH_INFO_FORMAT, data, 0)
        if struct_size != HOST_FLASH_INFO_SIZE or storage != self.storage:
            logging.error(f"Unexpected flash info response: struct_size={struct_size} storage={storage}")
            return None

        self._flash_info = {
            "page_size": page_size,
            "erase_size": erase_size,
            "block_size": block_size,
            "capabilities": capabilities,
            "capacity": (cap_hi << 32) | cap_lo,
        }
        return self._flash_info

    @staticmethod
    def _fmt_size(value):
        """Format a byte count as 'N bytes' plus the largest fitting KiB/MiB/GiB unit."""
        value = int(value)
        text = f"{value} bytes"
        for shift, unit in ((30, "GiB"), (20, "MiB"), (10, "KiB")):
            if value >= (1 << shift):
                scaled = value / (1 << shift)
                num = f"{int(scaled)}" if value % (1 << shift) == 0 else f"{scaled:.2f}"
                return f"{text} ({num} {unit})"
        return text

    def log_flash_info(self, info):
        """Print a flash info dict returned by get_flash_info()."""
        label = "NAND" if self.storage == STORAGE_NAND else "XSPI"
        caps = info["capabilities"]
        cap_names = [name for bit, name in (
            (HOST_FLASH_CAP_RAW_ACCESS, "raw"),
            (HOST_FLASH_CAP_FTL_ACCESS, "ftl"),
            (HOST_FLASH_CAP_PAGE_ADDRESSING, "page_addressing"),
            (HOST_FLASH_CAP_BAD_BLOCK_CHECK, "bad_block_check")) if caps & bit]
        logging.info(f"{label} page size : {self._fmt_size(info['page_size'])}")
        logging.info(f"{label} erase size: {self._fmt_size(info['erase_size'])}")
        logging.info(f"{label} block size: {self._fmt_size(info['block_size'])}")
        logging.info(f"{label} capacity  : {self._fmt_size(info['capacity'])} (0x{info['capacity']:X})")
        logging.info(f"{label} caps      : 0x{caps:X} ({', '.join(cap_names) or 'none'})")

    def chip_erase(self, timeout=FLASH_OP_TIMEOUT, delay_sec=0.1):
        """Erase the entire xSPI NOR chip."""
        if self.storage == STORAGE_XSPI:
            return self.send_xspi_cmd(XSPI_SVC_CHIP_ERASE, 0, 0,
                                      timeout=timeout, delay_sec=delay_sec) == 0
        raise ValueError("Chip erase is supported only for XSPI storage")

    def format_nand(self, timeout=FLASH_OP_TIMEOUT, delay_sec=0.1):
        """Logically format the NAND Dhara FTL map."""
        if self.storage == STORAGE_NAND:
            return self.send_nand_cmd(NAND_SVC_FORMAT, timeout=timeout,
                                      delay_sec=delay_sec) == 0
        raise ValueError("NAND FTL format is supported only for NAND storage")

    def read_csd(self, buffer_addr, timeout=FLASH_OP_TIMEOUT, delay_sec=0.1):
        logging.info(f"eMMC read EXT CSD to buffer at 0x{buffer_addr:X}")
        if self.storage != STORAGE_EMMC:
            logging.error("read_csd is supported only for eMMC storage")
            return False
        if self.send_emmc_cmd(EMMC_SVC_EXT_CSD, 0, 0, param3=int(buffer_addr), timeout=timeout, delay_sec=delay_sec) != 0:
            return False
        return True

    def cfg_boot_part(self, partition, ack=0, boot_mode=DEFAULT_EMMC_BOOT_MODE, boot_bus_cond_reset=DEFAULT_EMMC_BOOT_BUS_COND_RESET, boot_bus_width=DEFAULT_EMMC_BOOT_BUS_WIDTH,
                      timeout=FLASH_OP_TIMEOUT, delay_sec=0.1):
        logging.info(
            f"eMMC configure boot partition to {partition} (ack={ack}, boot_mode={boot_mode}, "
            f"reset={boot_bus_cond_reset}, width={boot_bus_width})"
        )
        if self.storage != STORAGE_EMMC:
            logging.error("cfg_boot_part is supported only for eMMC storage")
            return False
        if int(partition) < 0 or int(partition) > 7:
            logging.error(f"Invalid partition config value: {partition} (expected 0-7)")
            return False
        ack_flag = 1 if ack else 0
        boot_bus_config = _build_boot_bus_config(boot_mode, boot_bus_cond_reset, boot_bus_width)
        if self.send_emmc_cmd(EMMC_SVC_BOOT_PT, int(partition), ack_flag, boot_bus_config,
                              timeout=timeout, delay_sec=delay_sec) != 0:
            return False
        return True

def format_hexdump(data, width=16):
    lines = []
    for offset in range(0, len(data), width):
        chunk = data[offset:offset + width]
        hex_part = ' '.join(f'{byte:02x}' for byte in chunk)
        hex_part = hex_part.ljust(width * 3 - 1)
        ascii_part = ''.join(chr(byte) if 32 <= byte < 127 else '.' for byte in chunk)
        lines.append(f'{offset:04x}: {hex_part} |{ascii_part}|')
    return '\n'.join(lines)

def _ext_csd_rev_name(rev: int) -> str:
    return {
        8: "MMC 5.1",
        7: "MMC 5.0",
        6: "MMC 4.5",
        5: "MMC 4.4",
        3: "MMC 4.3",
        2: "MMC 4.2",
        1: "MMC 4.1",
        0: "MMC 4.0",
    }.get(rev, "Unknown")

def _ext_csd_bus_width_name(bus_width: int) -> str:
    return {
        0: "x1 (SDR)",
        1: "x4 (SDR)",
        2: "x8 (SDR)",
        5: "x4 (DDR)",
        6: "x8 (DDR)",
    }.get(bus_width, "Unknown")

def _ext_csd_timing_name(hs_timing: int) -> str:
    return {
        0: "Legacy",
        1: "High Speed",
        2: "HS200",
        3: "HS400",
    }.get(hs_timing, "Unknown")

def parse_ext_csd_human(data: bytes) -> dict:
    # EXT_CSD multi-byte fields are little-endian in the register map.
    sec_count = int.from_bytes(data[212:216], byteorder='little')
    cache_kib = int.from_bytes(data[249:253], byteorder='little') // 1024
    part_cfg = data[179]

    total_bytes = sec_count * 512
    size_mb = total_bytes / (1000.0 * 1000.0)
    size_gb = total_bytes / (1000.0 * 1000.0 * 1000.0)
    size_mib = total_bytes / float(1 << 20)
    size_gib = total_bytes / float(1 << 30)

    return {
        "rev": data[192],
        "rev_name": _ext_csd_rev_name(data[192]),
        "sec_count": sec_count,
        "bus_width": data[183],
        "bus_width_name": _ext_csd_bus_width_name(data[183]),
        "hs_timing": data[185],
        "hs_timing_name": _ext_csd_timing_name(data[185]),
        "cache_kib": cache_kib,
        "part_cfg": part_cfg,
        "boot_ack": (part_cfg >> 6) & 0x1,
        "boot_part_en": (part_cfg >> 3) & 0x7,
        "partition_access": part_cfg & 0x7,
        "size_mb": size_mb,
        "size_gb": size_gb,
        "size_mib": size_mib,
        "size_gib": size_gib,
    }

def _log_ext_csd_report(data: bytes) -> bool:
    if len(data) < HOST_EMMC_EXT_CSD_BYTES:
        logging.error("EXT_CSD read too short: %d bytes", len(data))
        return False

    info = parse_ext_csd_human(data)

    logging.info("EXT_CSD (%d bytes):", len(data))
    logging.info("Card size: %.2f MB (%.2f GB) / %.2f MiB (%.2f GiB)", info["size_mb"], info["size_gb"], info["size_mib"], info["size_gib"])
    logging.info("EXT_CSD revision: %d (%s)", info["rev"], info["rev_name"])
    logging.info("Bus width: %d (%s), HS timing: %d (%s)", info["bus_width"], info["bus_width_name"], info["hs_timing"], info["hs_timing_name"])
    logging.info("Sector count: %d (512-byte sectors)", info["sec_count"])
    logging.info("Cache size: %d KiB", info["cache_kib"])
    logging.info("PARTITION_CONFIG (EXT_CSD[179]): 0x%02X (BOOT_ACK=%d BOOT_PART_EN=%d PARTITION_ACCESS=%d)", info["part_cfg"], info["boot_ack"], info["boot_part_en"], info["partition_access"])
    logging.debug("\n%s", format_hexdump(data))
    logging.info("EXT_CSD summary complete")
    return True

def upload_payload(dev, file_path, addr=0, chunk_size=None, show_progress=True, file_offset=0, payload_size=None):
    file_size = os.path.getsize(file_path)
    if file_offset < 0 or file_offset >= file_size:
        logging.error(f"Invalid file offset: {file_offset}")
        return False

    size = (file_size - file_offset) if payload_size is None else payload_size
    logging.info(f"Uploading {size} bytes to device at address 0x{addr:X}")
    if size <= 0:
        logging.error(f"Invalid upload size: {size}")
        return False
    if (file_offset + size) > file_size:
        logging.error("Upload range exceeds input file size")
        return False

    if chunk_size is None:
        # Large default chunks finish quickly but only refresh progress once.
        chunk_size = 4096 if show_progress else STREAM_CHUNK_SIZE

    with open(file_path, "rb") as f:
        sent = 0
        remaining = size
        f.seek(file_offset)
        dev.reset_input_buffer()
        dev.reset_output_buffer()
        rc, _ = dev.send_packet(SERVICE_ID_BOOT, OPCODE_UPLOAD, payload=b"",
                                w2=addr,  num_words=size, flags=HOST_UPLOAD_FLAG_WRITE)
        if rc != 0:
            if rc == -1:
                logging.error("Setup Failed: No valid response from firmware")
                return False
            logging.error(f"Setup Failed. FW returned RC=0x{rc:X}")
            return False

        t_start = time.monotonic()
        while True:
            if remaining <= 0:
                break
            cur_chunk = min(remaining, chunk_size)
            chunk = f.read(cur_chunk)
            if not chunk: break

            dev.write(chunk)
            dev.flush()

            sent += len(chunk)
            remaining -= len(chunk)
            percent = int((sent * 100) / size)

            if show_progress:
                elapsed = time.monotonic() - t_start
                rate_kbps = (sent / 1024.0 / elapsed) if elapsed > 0 else 0.0
                print_progress_bar(percent, rate_kbps=rate_kbps)

    if show_progress:
        elapsed = time.monotonic() - t_start
        rate_kbps = (sent / 1024.0 / elapsed) if elapsed > 0 else 0.0
        print_progress_bar(100, final=True, rate_kbps=rate_kbps)

    # Upload write is completed asynchronously by firmware; consume its final
    # OPCODE_UPLOAD ACK here so it does not appear as stale header for RUN_IMG.
    resp_hdr = dev.read_resp(expected_service_id=SERVICE_ID_BOOT, expected_opcode=OPCODE_UPLOAD)

    if not resp_hdr or len(resp_hdr) != HOST_HDR_SIZE:
        logging.error("Timeout waiting for upload completion ACK")
        return False

    if resp_hdr[0] != HOST_SYNC1 or resp_hdr[1] != HOST_SYNC2:
        logging.error("Invalid Sync Bytes in upload completion ACK")
        return False

    rc_u32 = struct.unpack("<I", resp_hdr[4:8])[0]
    rc = ctypes.c_int32(rc_u32).value
    logging.debug(f"UPLOAD completion ACK raw={resp_hdr.hex()} rc={rc} (0x{rc_u32:08X})")
    if rc != 0:
        logging.error(f"Upload completion failed: rc={rc} ({_errno_name(rc)}: {_errno_text(rc)})")
        return False
    logging.info(f"Transfer completed! size {sent}")
    return True

def download_payload(dev, addr=0, size=0, show_progress=True):
    if size <= 0:
        logging.error("Download size must be greater than zero")
        return False, None
    logging.info(f"Downloading {size} bytes from device at address 0x{addr:X}")
    dev.reset_input_buffer()
    dev.reset_output_buffer()

    t_start = time.monotonic()
    last_percent = -1

    def _progress(received, total):
        nonlocal last_percent
        if not show_progress or total <= 0:
            return
        percent = int((received * 100) / total)
        if percent != last_percent and percent < 100:
            elapsed = time.monotonic() - t_start
            rate_kbps = (received / 1024.0 / elapsed) if elapsed > 0 else 0.0
            print_progress_bar(percent, rate_kbps=rate_kbps)
            last_percent = percent

    _, data = dev.send_packet(SERVICE_ID_BOOT, OPCODE_UPLOAD, payload=b"", w1=0, w2=addr, img_type=IMG_TYPE_GENERIC, flags=HOST_UPLOAD_FLAG_READ, num_words=size, timeout=0, progress_cb=_progress)

    if not isinstance(data, (bytes, bytearray)):
        logging.error("Download failed: no data received from target")
        return False, None

    if show_progress:
        elapsed = time.monotonic() - t_start
        rate_kbps = (len(data) / 1024.0 / elapsed) if elapsed > 0 else 0.0
        print_progress_bar(100, final=True, rate_kbps=rate_kbps)

    logging.debug(f"read {addr:X} size {len(data)}")
    return True, data


def _prepare_output_path(path_arg, err_context):
    if not path_arg or path_arg == USE_DEFAULT:
        logging.error(f"{err_context} requires explicit output path: --img <output_file>")
        return None

    output_path = os.path.abspath(path_arg)
    output_dir = os.path.dirname(output_path)

    if os.path.exists(output_path):
        os.remove(output_path)

    if output_dir and not os.path.exists(output_dir):
        os.makedirs(output_dir, exist_ok=True)

    return output_path


def _save_payload_to_file(output_path, data):
    if not data:
        logging.error("No data received from device")
        return False
    with open(output_path, "wb") as out:
        out.write(data)
    return True


def boot_apbl(args, apbl_wait_ack=False):
    """Upload stage1 boot images: keys.bin, spk.bin, apbl.bin."""
    if not do_version_rom(args):
        logging.error("ROM version pre-check failed; aborting APBL boot")
        return False

    transport = open_transport(args, spi_clock_hz=STAGE1_FTDI_SPI_CLOCK_HZ)
    if not transport:
        return False

    fpath = resolve_file_path(args.keys)
    if not fpath:
        logging.error(f"File not found: {args.keys}")
    if fpath:
        if not upload_stage1_file(transport, 0x1, fpath):
            return False

    fpath = resolve_file_path(args.spk)
    if not fpath:
        logging.error(f"File not found: {args.spk}")
        return False
    if not upload_stage1_file(transport, 0x2, fpath):
        return False

    fpath = resolve_file_path(args.apbl)
    if not fpath:
        logging.error(f"File not found: {args.apbl}")
        return False
    if not upload_stage1_file(transport, 0x4, fpath, wait_ack=apbl_wait_ack):
        return False

    return True

def _read_version_value(dev, opcode, version_label):
    read_version_hdr = dev._build_op_header(SERVICE_ID_BOOT, opcode)
    dev.reset_input_buffer()
    dev.reset_output_buffer()
    time.sleep(0.1)
    logging.debug(f"{version_label} read request: {read_version_hdr.hex()}")
    dev.write(read_version_hdr)
    dev.flush()
    time.sleep(0.2)
    resp_hdr = dev.read_resp(expected_service_id=SERVICE_ID_BOOT, expected_opcode=opcode)

    if not resp_hdr or len(resp_hdr) != HOST_HDR_SIZE:
        logging.debug(f"{version_label} read failed: no response header")
        return None

    if resp_hdr[0] != HOST_SYNC1 or resp_hdr[1] != HOST_SYNC2:
        logging.debug(f"{version_label} read failed: invalid sync bytes")
        return None

    raw_value = struct.unpack("<I", resp_hdr[4:8])[0]
    return ctypes.c_int32(raw_value).value


def host_ping(args):
    spi_clock_hz = STAGE1_FTDI_SPI_CLOCK_HZ if getattr(args, "transport", None) == "spi" else None
    transport = open_transport(args, spi_clock_hz=spi_clock_hz)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=True) as dev:
        cfg_path = os.path.abspath(getattr(args, "cfg", CONFIG_FILE_PATH))
        expected_ver = get_configured_rom_version(config_path=cfg_path)

        rom_ver = _read_version_value(dev, OPCODE_ROM_VERSION, "ROM")
        if rom_ver is None:
            logging.error("Connection failed: ROM version read returned no response")
            return False

        if rom_ver == -3:
            apbl_ver = _read_version_value(dev, OPCODE_APBL_VERSION, "APBL")
            if apbl_ver is None:
                logging.error("Connection failed: ROM returned -3 and APBL version read failed")
                return False
            logging.info(f"APBL Version: 0x{(apbl_ver & 0xFFFFFFFF):08X}")
            logging.info(f"Host connected to APBL over {args.transport}")
            return True

        logging.info(f"ROM Version: 0x{(rom_ver & 0xFFFFFFFF):08X}")
        if expected_ver is None or rom_ver == expected_ver:
            logging.info(f"Host connected to ROM over {args.transport}")
            return True

        logging.error(f"ROM version mismatch. Expected 0x{expected_ver:08X}, read 0x{(rom_ver & 0xFFFFFFFF):08X}")
        return False

def do_version_rom(args):
    spi_clock_hz = STAGE1_FTDI_SPI_CLOCK_HZ if getattr(args, "transport", None) == "spi" else None
    transport = open_transport(args, spi_clock_hz=spi_clock_hz)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=True) as dev:
        cfg_path = os.path.abspath(getattr(args, "cfg", CONFIG_FILE_PATH))
        expected_ver = get_configured_rom_version(config_path=cfg_path)

        rom_ver = _read_version_value(dev, OPCODE_ROM_VERSION, "ROM")
        if rom_ver is None:
            logging.error("Connection failed: ROM version read returned no response")
            return False

        logging.info(f"ROM Version: 0x{(rom_ver & 0xFFFFFFFF):08X}")
        if expected_ver is None or rom_ver == expected_ver:
            logging.info(f"Host connected to ROM over {args.transport}")
            return True

        logging.error(f"ROM version mismatch. Expected 0x{expected_ver:08X}, read 0x{(rom_ver & 0xFFFFFFFF):08X}")
        return False


def do_version_bl(args):
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=True) as dev:
        apbl_ver = _read_version_value(dev, OPCODE_APBL_VERSION, "APBL")
        if apbl_ver is None:
            logging.error("APBL version failed")
            return False
        logging.info(f"APBL Version: 0x{(apbl_ver & 0xFFFFFFFF):08X}")
        return True


def _resolve_fw_name(args):
    op_fw_default = {
        "bootm52": "m52",
        "boothifi1": "hifi1",
        "boothifi5": "hifi5",
        "bootm85": "m85",
    }

    fw_name = op_fw_default.get(args.op)

    if not fw_name:
        fw_name = getattr(args, "core", None)
        if fw_name:
            fw_name = str(fw_name).strip().lower()
            if fw_name in ("m52", "hifi1", "hifi5", "m85"):
                return fw_name
            logging.error(f"Unsupported image type/core: {fw_name}")
            return None

    if not fw_name:
        logging.error("Unable to infer target core. Use --core m52|hifi1|hifi5|m85 or --op bootm52|boothifi1|boothifi5|bootm85.")
        return None

    return fw_name


def _prepare_boot_image(fpath, raw_image, default_addr):
    upload_offset = 0
    upload_size = None

    if raw_image:
        load_addr = int(default_addr)
        entry_addr = int(default_addr)
    else:
        header = parse_header(fpath)
        if header["type"] == "MCUBOOT":
            load_addr = int(header["load_addr"])
            entry_addr = int(header["load_addr"] + header["raw"][2])
        else:
            load_addr = int(header["load_addr"])
            entry_addr = int(header["entry_point"] if header["entry_point"] else header["load_addr"])
            # For legacy IMAGER layout, copy payload only (skip full image header block).
            upload_offset = HEADER_SIZE
            upload_size = int(header["image_size"]) - HEADER_SIZE
            if upload_size <= 0:
                raise ValueError(f"Invalid IMAGER payload size: total={header['image_size']}, header={HEADER_SIZE}")

    return load_addr, entry_addr, upload_offset, upload_size


def _load_img_with_dev(args, dev):
    if not args.img or args.img == USE_DEFAULT:
        logging.error("Load image requires explicit path: --img <path>")
        return False

    fpath = resolve_file_path(args.img)
    if not fpath:
        logging.error(f"File not found: {args.img}")
        return False

    try:
        load_addr, entry_addr, upload_offset, upload_size = _prepare_boot_image(fpath, args.raw_image, args.addr)
        logging.info(f"loadaddr {load_addr:X} entry {entry_addr:X} upload_offset {upload_offset} upload_size {upload_size}")
    except Exception as e:
        logging.error(str(e))
        return False

    rc = upload_payload(dev, fpath, load_addr,
                        file_offset=upload_offset,
                        payload_size=upload_size)
    if not rc:
        return False

    logging.info(f"LOAD complete: load=0x{load_addr:08X}, suggested run addr=0x{entry_addr:08X}")
    if entry_addr != 0 :
        args.run_addr = entry_addr
    return True


def do_load_img(args):
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=True) as dev:
        return _load_img_with_dev(args, dev)


def _run_img_with_dev(args, dev):
    fw_map = {
        "m52": 0,
        "hifi1": 1,
        "hifi5": 2,
        "m85": 3,
    }

    fw_name = _resolve_fw_name(args)
    if fw_name not in fw_map:
        logging.error(f"Unsupported fw type: {fw_name}")
        return False

    fw_id = fw_map[fw_name]
    entry_addr = None

    if args.run_addr is not None:
        entry_addr = int(args.run_addr)
    elif fw_name == "m85":
        if args.img and args.img != USE_DEFAULT:
            fpath = resolve_file_path(args.img)
            if not fpath:
                logging.error(f"File not found: {args.img}")
                return False
            try:
                _, entry_addr, _, _ = _prepare_boot_image(fpath, args.raw_image, args.addr)
            except Exception as e:
                logging.error(str(e))
                return False
        else:
            logging.error("runimg for m85 requires --run-addr or --img to derive entry address")
            return False
    else:
        logging.error(f"runimg for {fw_name} requires --run-addr")
        return False

    wait_ack = _should_wait_runimg_ack(dev, fw_name)
    run_rc, _ = dev.send_packet(SERVICE_ID_BOOT, OPCODE_RUN_IMG, w1=entry_addr, num_words=fw_id, timeout=DEFAULT_TIMEOUT, wait_ack=wait_ack)

    if run_rc != 0:
        logging.error(f"RUN_IMG failed with rc={run_rc}")
        return False

    if wait_ack:
        logging.info("RUN_IMG acknowledged")
    else:
        logging.info("RUN_IMG sent (no ACK wait)")
        if dev._is_ftdi_transport():
            time.sleep(FTDI_SETTLE_SEC)
    return True


def do_run_img(args):
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=True) as dev:
        return _run_img_with_dev(args, dev)

def do_boot_img(args):
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=True) as dev:
        load_ok = _load_img_with_dev(args, dev)
        if not load_ok:
            return False
        return _run_img_with_dev(args, dev)

def _parse_int(value):
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value.strip(), 0)
    raise ValueError(f"Invalid numeric value: {value}")


def _build_boot_bus_config(boot_mode, boot_bus_cond_reset, boot_bus_width):
    boot_mode = int(boot_mode)
    boot_bus_cond_reset = int(boot_bus_cond_reset)
    boot_bus_width = int(boot_bus_width)

    if boot_mode < 0 or boot_mode > 3:
        raise ValueError(f"Invalid boot_mode: {boot_mode} (expected 0-3)")
    if boot_bus_cond_reset < 0 or boot_bus_cond_reset > 1:
        raise ValueError(f"Invalid boot_bus_cond_reset: {boot_bus_cond_reset} (expected 0 or 1)")
    if boot_bus_width < 0 or boot_bus_width > 3:
        raise ValueError(f"Invalid boot_bus_width: {boot_bus_width} (expected 0-3)")

    boot_bus_config = (((boot_mode & 0x3) << 3) |
                       (((boot_bus_cond_reset) & 0x1) << 2) |
                       ((boot_bus_width) & 0x3))

    if boot_bus_config > 0xFF:
        raise ValueError(f"boot_bus_config out of range: 0x{boot_bus_config:X}")
    if boot_bus_config == 0xFF:
        logging.warning("boot_bus_config is maxed out at 0xFF")

    return boot_bus_config


def _resolve_partition_number(partition):
    if partition is None:
        return 0
    if isinstance(partition, int):
        return partition
    part = str(partition).strip().lower()
    if not part:
        return 0
    if part in ("b1", "boot1", "boot_1"):
        return 1
    if part in ("b2", "boot2", "boot_2"):
        return 2
    if part.startswith("sd"):
        return 0
    if part in ("user", "0"):
        return 0
    try:
        return int(part, 0)
    except ValueError:
        raise ValueError(f"Unsupported partition identifier: {partition}")


def parse_gpt_entries(data: bytes):
    """Parse GPT partition entries from raw binary data."""
    MBR_SIZE = 512
    HDR_SIZE = 512

    if len(data) < MBR_SIZE + HDR_SIZE + PART_ENTRY_SIZE:
        raise ValueError("GPT data is too small to contain partition entries")

    hdr = data[MBR_SIZE:MBR_SIZE + HDR_SIZE]
    sig = hdr[0:8]
    if sig != b"EFI PART":
        raise ValueError(f"Bad GPT signature: {sig!r}")

    num_entries = struct.unpack_from("<I", hdr, 80)[0]
    entry_size = struct.unpack_from("<I", hdr, 84)[0]
    if entry_size != PART_ENTRY_SIZE:
        raise ValueError(f"Unsupported GPT entry size: {entry_size}")

    entries_blob = data[MBR_SIZE + HDR_SIZE: MBR_SIZE + HDR_SIZE + num_entries * entry_size]
    entries = []
    for idx in range(num_entries):
        entry = entries_blob[idx * entry_size:(idx + 1) * entry_size]
        if entry[:16] == b"\x00" * 16:
            continue
        name = entry[56:128].decode("utf-16le", errors="ignore").rstrip("\x00")
        start_lba = struct.unpack_from("<Q", entry, 32)[0]
        end_lba = struct.unpack_from("<Q", entry, 40)[0]
        entries.append({
            "index": idx,
            "name": name,
            "start_lba": start_lba,
            "end_lba": end_lba,
        })
    return entries


def load_emmc_manifest(manifest_path: str):
    with open(manifest_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return data
    raise ValueError("Expected image manifest to be a JSON object or array")


def _find_gpt_entry_by_name(entries, name):
    target = str(name).strip().lower()
    for entry in entries:
        if str(entry.get("name", "")).strip().lower() == target:
            return entry
    return None


def _manifest_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y", "on")
    return default


def _manifest_offset_value(entry):
    """Return the raw offset from a manifest entry; 'flash_offset' and 'offset' are aliases."""
    for key in ("flash_offset", "offset"):
        if entry.get(key) is not None:
            return entry[key]
    return None


def _manifest_size_value(entry):
    """Return the raw size from a manifest entry; 'flash_size' and 'size' are aliases."""
    for key in ("flash_size", "size"):
        if entry.get(key) is not None:
            return entry[key]
    return None


def _manifest_nand_access(entry):
    access = str(entry.get("flash_access", "disk-ftl")).strip().lower()
    if access in ("disk-ftl", "disk", "ftl"):
        return NAND_ACCESS_FTL
    if access in ("raw", "raw-access"):
        return NAND_ACCESS_RAW
    raise ValueError(f"Unsupported NAND flash_access '{access}'; use 'disk-ftl' or 'raw'")


def _parse_nand_page_mode(value, default=NAND_PAGE_MODE_2K_ON_4K):
    if value is None:
        return int(default)
    if isinstance(value, int):
        mode = value
    else:
        mode = str(value).strip().lower()
        if mode in ("2k", "2k_page", "two_k_page", "twok", "twok_page"):
            return NAND_PAGE_MODE_2K
        if mode in ("4k", "4k_page", "four_k_page", "fourk", "fourk_page"):
            return NAND_PAGE_MODE_4K
        if mode in ("2k_on_4k", "2k-on-4k", "two_k_on_four_k_page", "twok_on_fourk", "2k-on-4k-page"):
            return NAND_PAGE_MODE_2K_ON_4K
        try:
            mode = int(mode, 0)
        except (TypeError, ValueError):
            raise ValueError(f"Unsupported NAND flash_page_mode '{value}'; use '2k', '4k', or '2k_on_4k'")

    if mode not in (NAND_PAGE_MODE_2K, NAND_PAGE_MODE_4K, NAND_PAGE_MODE_2K_ON_4K):
        raise ValueError(f"Unsupported NAND flash_page_mode '{value}'; use '2k', '4k', or '2k_on_4k'")
    return int(mode)


def _manifest_nand_page_mode(entry):
    return _parse_nand_page_mode(entry.get("flash_page_mode", "2k_on_4k"))


def _should_wait_runimg_ack(dev, fw_name: str) -> bool:
    return fw_name != "m85"


def _settle_after_upload_if_ftdi(dev):
    if dev._is_ftdi_transport():
        time.sleep(FTDI_SETTLE_SEC)


def run_image_via_host_cmd(dev, image_path, fw_name, default_addr, raw_image=False, run_addr=None):
    fw_map = {
        "m52": 0,
        "hifi1": 1,
        "hifi5": 2,
        "m85": 3,
    }

    fw_name = str(fw_name).strip().lower()
    if fw_name not in fw_map:
        logging.error(f"Unsupported fw type for run action: {fw_name}")
        return False

    try:
        load_addr, entry_addr, upload_offset, upload_size = _prepare_boot_image(image_path, raw_image, default_addr)
    except Exception as e:
        logging.error(str(e))
        return False

    rc = upload_payload(dev, image_path, load_addr,
                        file_offset=upload_offset,
                        payload_size=upload_size)
    if not rc:
        return False
    _settle_after_upload_if_ftdi(dev)

    if run_addr is not None:
        entry_addr = int(run_addr)
    elif entry_addr is None:
        logging.error(f"run action for {fw_name} requires run_addr")
        return False

    fw_id = fw_map[fw_name]
    wait_ack = _should_wait_runimg_ack(dev, fw_name)
    run_rc, _ = dev.send_packet(SERVICE_ID_BOOT, OPCODE_RUN_IMG, w1=entry_addr, num_words=fw_id, timeout=DEFAULT_TIMEOUT, wait_ack=wait_ack)

    if run_rc != 0:
        logging.error(f"RUN_IMG failed with rc={run_rc}")
        return False

    if wait_ack:
        logging.info("RUN_IMG acknowledged")
    else:
        logging.info("RUN_IMG sent (no ACK wait)")
        if dev._is_ftdi_transport():
            time.sleep(FTDI_SETTLE_SEC)

    return True

def flash_emmc_image(dev, file_path: str, load_addr, partition: int, offset_blocks: int):
    fsize = os.path.getsize(file_path)
    if not upload_payload(dev, file_path, int(load_addr)):
        logging.error(f"Upload failed for {file_path}")
        return False
    _settle_after_upload_if_ftdi(dev)
    emmc = StorageService(dev, STORAGE_EMMC)
    boot_cfg = {"partition": DEFAULT_EMMC_BOOT_PARTITION, "ack": DEFAULT_EMMC_BOOT_ACK}
    return emmc.program(offset_blocks, fsize, int(load_addr), partition=partition, set_boot_partition=boot_cfg)


def flash_xspi_image(dev, file_path: str, load_addr, offset_bytes: int):
    fsize = os.path.getsize(file_path)
    if not upload_payload(dev, file_path, int(load_addr)):
        logging.error(f"Upload failed for {file_path}")
        return False
    _settle_after_upload_if_ftdi(dev)
    xspi = StorageService(dev, STORAGE_XSPI)
    return xspi.program(offset_bytes, fsize, int(load_addr))

def flash_nand_image(dev, file_path: str, load_addr, offset_bytes: int, flash_access: int,
                     flash_page_mode: int = NAND_PAGE_MODE_2K_ON_4K,
                     verify_write=False, num_tries=1, inc_offset=0, page_addressing=False):
    """Flash an image to NAND.

    With page_addressing=True, offset_bytes is a page number and inc_offset is a page
    increment; the device converts them using its own page size (raw access only).
    """
    fsize = os.path.getsize(file_path)
    num_tries = int(num_tries)
    inc_offset = int(inc_offset)
    verify_write = bool(verify_write or num_tries > 1)
    flash_page_mode = int(flash_page_mode)
    unit = "page" if page_addressing else "offset"
    if flash_page_mode not in (NAND_PAGE_MODE_2K, NAND_PAGE_MODE_4K, NAND_PAGE_MODE_2K_ON_4K):
        raise ValueError(f"Unsupported NAND flash_page_mode '{flash_page_mode}'")
    if page_addressing and flash_access != NAND_ACCESS_RAW:
        logging.error("NAND page_num addressing is supported only for raw NAND")
        return False

    if num_tries < 1 or inc_offset < 0 or (num_tries > 1 and inc_offset == 0):
        logging.error("NAND retries require num_tries >= 1 and a positive %s increment for multiple tries", unit)
        return False
    if num_tries > 1 and flash_access != NAND_ACCESS_RAW:
        logging.error("NAND retries with inc_offset are supported only for raw NAND")
        return False

    nand = StorageService(dev, STORAGE_NAND)
    # Init before the upload so the flash info reply (written to load_addr) cannot clobber the image.
    if nand.send_nand_cmd(NAND_SVC_INIT, delay_sec=0.1) != 0:
        return False
    if page_addressing or num_tries > 1:
        # Ask the device for its geometry instead of assuming a page size. The image has
        # not been uploaded yet, so load_addr is a safe scratch buffer for the reply.
        info = nand.get_flash_info(int(load_addr))
        if info is None or info["page_size"] == 0:
            logging.error("Unable to determine NAND page size from device")
            return False
        if page_addressing and not (info["capabilities"] & HOST_FLASH_CAP_PAGE_ADDRESSING):
            logging.error("Device does not support NAND page_num addressing")
            return False
        logging.info("NAND geometry: page=%u erase=%u block=%u capacity=0x%X",
                     info["page_size"], info["erase_size"], info["block_size"], info["capacity"])
        if num_tries > 1:
            inc_bytes = inc_offset * info["page_size"] if page_addressing else inc_offset
            if fsize > inc_bytes:
                logging.error("NAND image size (%u bytes) must not exceed the retry increment (%u bytes)",
                              fsize, inc_bytes)
                return False
    if not upload_payload(dev, file_path, int(load_addr)):
        logging.error(f"Upload failed for {file_path}")
        return False
    _settle_after_upload_if_ftdi(dev)
    for attempt in range(num_tries):
        target_offset = int(offset_bytes) + attempt * inc_offset
        if target_offset < 0 or target_offset > 0xFFFFFFFF:
            logging.error("NAND retry %s exceeds the 32-bit command range: 0x%X", unit, target_offset)
            return False

        logging.info("NAND attempt %u/%u: erase/write %s=0x%X page_mode=%u verify=%s",
                     attempt + 1, num_tries, unit, target_offset, flash_page_mode, verify_write)
        if not nand.erase(target_offset, fsize, flash_access=flash_access,
                          flash_page_mode=flash_page_mode, page_addressing=page_addressing):
            logging.error("NAND erase failed at %s=0x%X", unit, target_offset)
            return False

        logging.info(f"NAND write {fsize} bytes {unit}:0x{target_offset:X}")
        rc = nand.send_nand_cmd(NAND_SVC_WRITE, target_offset, fsize,
                                param3=int(load_addr), param4=flash_access,
                                param5=1 if verify_write else 0,
                                timeout=FLASH_OP_TIMEOUT, delay_sec=0.1,
                                flash_page_mode=flash_page_mode,
                                page_addressing=page_addressing)
        if rc == 0:
            return True
        if rc != NAND_VERIFY_MISMATCH_RC or not verify_write:
            logging.error("NAND write failed at %s=0x%X with rc=%d", unit, target_offset, rc)
            return False

        logging.warning("NAND read-back verification failed at %s 0x%X; erasing before retry",
                        unit, target_offset)
        if not nand.erase(target_offset, fsize, flash_access=flash_access,
                          flash_page_mode=flash_page_mode, page_addressing=page_addressing):
            logging.error("Failed to erase verification-failed NAND location %s 0x%X", unit, target_offset)
            return False

    logging.error("NAND write verification failed after %u attempts", num_tries)
    return False

MANIFEST_READ_ACTIONS = ("read", "dump", "download")


def run_manifest_actions(args):
    manifest_arg = args.img
    if not manifest_arg or manifest_arg == USE_DEFAULT:
        default_name = "run.json"
        if getattr(args, "op", None) == "flash":
            default_name = "flash.json"

        default_manifest = os.path.join(os.getcwd(), default_name)
        if os.path.exists(default_manifest):
            manifest_arg = default_manifest
            logging.debug(f"Using manifest: {manifest_arg}")
        else:
            logging.error(f"Manifest not provided and {default_name} not found in current directory")
            return False

    manifest_path = resolve_file_path(manifest_arg)
    if not manifest_path:
        logging.error(f"manifest file not found: {manifest_arg}")
        return False

    try:
        manifest = load_emmc_manifest(manifest_path)
    except Exception as e:
        logging.error(f"Failed to parse manifest: {e}")
        return False

    base_dir = os.path.dirname(manifest_path)
    gpt_entries = None

    # Check if any image in manifest requires gpt_name resolution
    if any(item.get("gpt_name") for item in manifest):
        gpt_data = None

        # Prefer local gpt.bin when provided with manifest inputs.
        gpt_path = None

        # First check manifest entries for gpt.bin filename.
        for item in manifest:
            if item.get("filename", "").lower().endswith("gpt.bin"):
                candidate = os.path.join(base_dir, item["filename"])
                if os.path.exists(candidate):
                    gpt_path = resolve_file_path(candidate)
                    break

        # If not found in manifest entries, check manifest directory.
        if not gpt_path:
            gpt_candidate = os.path.join(base_dir, "gpt.bin")
            if os.path.exists(gpt_candidate):
                gpt_path = resolve_file_path(gpt_candidate)

        if gpt_path:
            try:
                with open(gpt_path, "rb") as f:
                    gpt_data = f.read()
                gpt_entries = parse_gpt_entries(gpt_data)
                logging.info(f"Loaded GPT entries from {gpt_path} ({len(gpt_entries)} partitions)")
            except Exception as e:
                logging.error(f"Failed to load or parse GPT binary from file: {e}")
                return False
        else:
            # No local gpt.bin was provided, so try reading from device.
            logging.info("Attempting to read GPT table from device...")
            rc, gpt_data = read_gpt_tbl(args, GPT_TABLE_SIZE)

            if rc and gpt_data:
                try:
                    gpt_entries = parse_gpt_entries(gpt_data)
                    logging.info(f"Successfully read and parsed GPT table from device ({len(gpt_entries)} partitions)")
                except Exception as e:
                    logging.error(f"Invalid or corrupted GPT data read from device: {e}")
                    return False
            else:
                logging.error("GPT table not available from device or file")
                return False

    transport = open_transport(args)
    if not transport:
        return False

    default_flash_page_mode = _parse_nand_page_mode(getattr(args, "flash_page_mode", "2k_on_4k"))

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        for entry in manifest:
            action = str(entry.get("action", "flash")).strip().lower()

            # Erase and read actions don't need an existing input file
            if action in MANIFEST_READ_ACTIONS:
                filename = entry.get("filename")
                if not filename:
                    logging.error("read action requires 'filename' as the output file")
                    return False
                image_path = None
            elif action not in ("erase",):
                filename = entry.get("filename")
                if not filename:
                    logging.warning("Skipping manifest entry without filename")
                    continue

                image_path = resolve_file_path(os.path.join(base_dir, filename))
                if not image_path:
                    logging.warning(f"Skipping manifest entry, image file not found: {filename}")
                    continue
            else:
                filename = entry.get("filename", "")
                image_path = None

            if action in ("flash", "program"):
                storage = str(entry.get("storage", entry.get("device", "emmc"))).strip().lower()
                is_xspi = storage in ("xspi", "spi", "nor", "spinor", "spi-nor")
                is_nand = storage in ("xspi-nand", "nand", "spinand", "spi-nand", "nand-flash")
                if not (is_xspi or is_nand or storage in ("emmc", "mmc")):
                    logging.error(f"Unsupported storage type in manifest: {storage}")
                    return False

                partition = 0
                if not (is_xspi or is_nand):
                    try:
                        partition = _resolve_partition_number(entry.get("partition"))
                    except ValueError as e:
                        logging.error(str(e))
                        return False

                offset = None
                byte_offset = None
                page_num = None
                flash_offset_val = _manifest_offset_value(entry)
                has_flash_offset = flash_offset_val is not None
                has_flash_page_num = entry.get("flash_page_num") is not None
                if has_flash_offset and has_flash_page_num:
                    logging.error(f"Specify only one of flash_offset or flash_page_num for {filename}")
                    return False
                if has_flash_page_num:
                    if not is_nand:
                        logging.error(f"flash_page_num is supported only for NAND storage ({filename})")
                        return False
                    try:
                        page_num = _parse_int(entry["flash_page_num"])
                        if page_num < 0 or page_num > 0xFFFFFFFF:
                            raise ValueError(f"page number out of 32-bit range: {page_num}")
                    except Exception as e:
                        logging.error(f"Invalid flash_page_num for {filename}: {e}")
                        return False
                    offset = page_num
                elif has_flash_offset:
                    try:
                        byte_offset = _parse_int(flash_offset_val)
                        offset = byte_offset // BLOCK_SIZE
                    except Exception as e:
                        logging.error(f"Invalid flash_offset for {filename}: {e}")
                        return False
                elif entry.get("gpt_name"):
                    if gpt_entries is None:
                        logging.error("GPT entries not available to resolve gpt_name")
                        return False
                    gpt_entry = _find_gpt_entry_by_name(gpt_entries, entry["gpt_name"])
                    if not gpt_entry:
                        logging.error(f"GPT partition not found: {entry['gpt_name']}")
                        return False
                    offset = gpt_entry["start_lba"]
                elif filename.lower() == "gpt.bin":
                    offset = 0
                else:
                    logging.error(f"No flash_offset or gpt_name defined for {filename}")
                    return False
                if is_nand:
                    try:
                        flash_access_val = _manifest_nand_access(entry)
                        flash_page_mode_val = _manifest_nand_page_mode(entry) if "flash_page_mode" in entry else default_flash_page_mode
                    except ValueError as e:
                        logging.error(str(e))
                        return False
                    if page_num is not None and flash_access_val != NAND_ACCESS_RAW:
                        logging.error(f"flash_page_num requires raw flash_access for {filename}")
                        return False

                load_addr = _parse_int(entry["load_addr"]) if entry.get("load_addr") is not None else args.addr
                if is_xspi:
                    logging.info(f"Flashing {filename} to xSPI-NOR: offset=0x{byte_offset:X}")
                    if not flash_xspi_image(dev, image_path, load_addr, byte_offset):
                        return False
                elif is_nand:
                    if flash_access_val == NAND_ACCESS_RAW:
                        use_page = page_num is not None
                        nand_start = page_num if use_page else byte_offset
                        try:
                            num_tries = _parse_int(entry.get("num_tries", 1))
                            if use_page:
                                if entry.get("inc_offset") is not None:
                                    logging.error(f"Use inc_page_num (not inc_offset) with flash_page_num for {filename}")
                                    return False
                                inc_offset = _parse_int(entry.get("inc_page_num", 0))
                            else:
                                if entry.get("inc_page_num") is not None:
                                    logging.error(f"inc_page_num requires flash_page_num for {filename}")
                                    return False
                                inc_offset = _parse_int(entry.get("inc_offset", 0))
                        except (TypeError, ValueError) as e:
                            logging.error(f"Invalid raw NAND retry parameters for {filename}: {e}")
                            return False

                        if num_tries < 1 or inc_offset < 0 or (num_tries > 1 and inc_offset == 0):
                            logging.error("NAND retries require num_tries >= 1 and a positive increment for multiple tries")
                            return False
                        image_size = os.path.getsize(image_path)
                        if not use_page and num_tries > 1 and image_size > inc_offset:
                            logging.error(
                                "NAND image size (%u bytes) must not exceed inc_offset (%u bytes) "
                                "when trying multiple locations", image_size, inc_offset
                            )
                            return False
                        logging.info("Flashing %s to raw NAND: %s=0x%X size=%u bytes attempts=%u increment=0x%X",
                                     filename, "page" if use_page else "offset", nand_start,
                                     image_size, num_tries, inc_offset)
                        if not flash_nand_image(dev, image_path, load_addr, nand_start,
                                                flash_access=flash_access_val,
                                                flash_page_mode=flash_page_mode_val,
                                                verify_write=True,
                                                num_tries=num_tries,
                                                inc_offset=inc_offset,
                                                page_addressing=use_page):
                            return False
                    else:
                        verify_write = _manifest_bool(entry.get("verify_write"), False)
                        if not flash_nand_image(dev, image_path, load_addr, byte_offset,
                                                flash_access=flash_access_val,
                                                flash_page_mode=flash_page_mode_val,
                                                verify_write=verify_write):
                            return False
                else:
                    logging.info(f"Flashing {filename} to eMMC: partition={partition}, lba=0x{offset:X}")
                    if not flash_emmc_image(dev, image_path, load_addr, partition, offset):
                        return False

            elif action in ("erase",):
                storage = str(entry.get("storage", entry.get("device", "emmc"))).strip().lower()
                is_xspi = storage in ("xspi", "spi", "nor", "spinor", "spi-nor")
                is_nand = storage in ("xspi-nand", "nand", "spinand", "spi-nand", "nand-flash")
                if not (is_xspi or is_nand or storage in ("emmc", "mmc")):
                    logging.error(f"Unsupported storage type in manifest: {storage}")
                    return False

                partition = 0
                if not (is_xspi or is_nand):
                    try:
                        partition = _resolve_partition_number(entry.get("partition"))
                    except ValueError as e:
                        logging.error(str(e))
                        return False

                # Resolve offset
                offset = None
                erase_page_num = None
                erase_offset_val = _manifest_offset_value(entry)
                if entry.get("page_num") is not None:
                    if erase_offset_val is not None:
                        logging.error("Specify only one of offset or page_num for erase")
                        return False
                    if not is_nand:
                        logging.error("page_num is supported only for NAND storage")
                        return False
                    try:
                        erase_page_num = _parse_int(entry["page_num"])
                        if erase_page_num < 0 or erase_page_num > 0xFFFFFFFF:
                            raise ValueError(f"page number out of 32-bit range: {erase_page_num}")
                    except Exception as e:
                        logging.error(f"Invalid page_num for erase: {e}")
                        return False
                    offset = erase_page_num
                elif erase_offset_val is not None:
                    try:
                        offset = _parse_int(erase_offset_val)
                    except Exception as e:
                        logging.error(f"Invalid offset for erase: {e}")
                        return False
                elif entry.get("gpt_name"):
                    if gpt_entries is None:
                        logging.error("GPT entries not available to resolve gpt_name")
                        return False
                    gpt_entry = _find_gpt_entry_by_name(gpt_entries, entry["gpt_name"])
                    if not gpt_entry:
                        logging.error(f"GPT partition not found: {entry['gpt_name']}")
                        return False
                    offset = gpt_entry["start_lba"]
                else:
                    offset = 0

                # Get erase size
                size = None
                erase_size_val = _manifest_size_value(entry)
                if erase_size_val is not None:
                    try:
                        size = _parse_int(erase_size_val)
                    except Exception as e:
                        logging.error(f"Invalid size for erase: {e}")
                        return False
                elif entry.get("gpt_name") and gpt_entries:
                    gpt_entry = _find_gpt_entry_by_name(gpt_entries, entry["gpt_name"])
                    if gpt_entry:
                        size = (gpt_entry["end_lba"] - gpt_entry["start_lba"] + 1) * BLOCK_SIZE

                if size is None:
                    logging.error(f"Erase requires 'size' parameter or valid gpt_name")
                    return False

                flash_access_val = NAND_ACCESS_FTL
                flash_page_mode_val = default_flash_page_mode
                if is_nand:
                    try:
                        flash_access_val = _manifest_nand_access(entry)
                        flash_page_mode_val = _manifest_nand_page_mode(entry) if "flash_page_mode" in entry else default_flash_page_mode
                    except ValueError as e:
                        logging.error(str(e))
                        return False

                if is_xspi:
                    logging.info(f"Erasing xSPI at offset=0x{offset:X}, size=0x{size:X}")
                    xspi = StorageService(dev, STORAGE_XSPI)
                    if not xspi.erase(offset, size):
                        return False
                elif is_nand:
                    logging.info(f"Erasing NAND at {'page' if erase_page_num is not None else 'offset'}=0x{offset:X}, size=0x{size:X}")
                    nand = StorageService(dev, STORAGE_NAND)
                    if erase_page_num is not None and flash_access_val != NAND_ACCESS_RAW:
                        logging.error("page_num requires raw flash_access for NAND erase")
                        return False
                    if not nand.erase(offset, size, flash_access=flash_access_val,
                                      flash_page_mode=flash_page_mode_val,
                                      page_addressing=erase_page_num is not None):
                        return False
                else:
                    if erase_offset_val is not None:
                        if offset % BLOCK_SIZE:
                            logging.error(f"eMMC erase offset must be a multiple of {BLOCK_SIZE} bytes: 0x{offset:X}")
                            return False
                        offset //= BLOCK_SIZE
                    size_blocks = (size + BLOCK_SIZE - 1) // BLOCK_SIZE
                    logging.info(f"Erasing eMMC partition={partition}, lba=0x{offset:X}, blocks=0x{size_blocks:X}")
                    emmc = StorageService(dev, STORAGE_EMMC)
                    if not emmc.erase(offset, size, partition=partition):
                        return False

            elif action in MANIFEST_READ_ACTIONS:
                storage = str(entry.get("storage", entry.get("device", "emmc"))).strip().lower()
                is_xspi = storage in ("xspi", "spi", "nor", "spinor", "spi-nor")
                if not (is_xspi or storage in ("emmc", "mmc")):
                    logging.error(f"Unsupported storage type for read action: {storage}")
                    return False

                partition = 0
                if not is_xspi:
                    try:
                        partition = _resolve_partition_number(entry.get("partition"))
                    except ValueError as e:
                        logging.error(str(e))
                        return False

                # Resolve start offset in bytes
                gpt_entry = None
                if entry.get("gpt_name"):
                    if gpt_entries is None:
                        logging.error("GPT entries not available to resolve gpt_name")
                        return False
                    gpt_entry = _find_gpt_entry_by_name(gpt_entries, entry["gpt_name"])
                    if not gpt_entry:
                        logging.error(f"GPT partition not found: {entry['gpt_name']}")
                        return False

                read_offset_val = _manifest_offset_value(entry)
                read_size_val = _manifest_size_value(entry)
                try:
                    if read_offset_val is not None:
                        byte_offset = _parse_int(read_offset_val)
                    elif gpt_entry:
                        byte_offset = gpt_entry["start_lba"] * BLOCK_SIZE
                    else:
                        byte_offset = 0

                    if read_size_val is not None:
                        size = _parse_int(read_size_val)
                    elif gpt_entry:
                        size = (gpt_entry["end_lba"] - gpt_entry["start_lba"] + 1) * BLOCK_SIZE
                    else:
                        size = 0
                except Exception as e:
                    logging.error(f"Invalid offset/size for read of {filename}: {e}")
                    return False

                if size <= 0:
                    logging.error(f"read action requires 'size' or a valid gpt_name for {filename}")
                    return False
                if not is_xspi and byte_offset % BLOCK_SIZE:
                    logging.error(f"eMMC read offset must be a multiple of {BLOCK_SIZE} bytes: 0x{byte_offset:X}")
                    return False

                output_path = _prepare_output_path(os.path.join(base_dir, filename), "manifest read")
                if not output_path:
                    return False

                load_addr = _parse_int(entry["load_addr"]) if entry.get("load_addr") is not None else args.addr
                if is_xspi:
                    logging.info(f"Reading xSPI offset=0x{byte_offset:X}, size=0x{size:X} -> {filename}")
                    xspi = StorageService(dev, STORAGE_XSPI)
                    if not xspi.read(byte_offset, size, load_addr):
                        return False
                else:
                    logging.info(f"Reading eMMC partition={partition}, lba=0x{byte_offset // BLOCK_SIZE:X}, size=0x{size:X} -> {filename}")
                    emmc = StorageService(dev, STORAGE_EMMC)
                    if not emmc.read(byte_offset // BLOCK_SIZE, size, load_addr, partition=partition):
                        return False

                rc, data = download_payload(dev, addr=load_addr, size=size)
                if not rc or data is None:
                    return False
                logging.info(f"saving {output_path}")
                if not _save_payload_to_file(output_path, data):
                    return False

            elif action in ("run", "boot"):
                fw_name = entry.get("fw_type") or entry.get("core")
                if not fw_name:
                    logging.error(f"run action requires fw_type/core for {filename}")
                    return False

                raw_image = _manifest_bool(entry.get("raw_image"), args.raw_image)
                default_addr = _parse_int(entry["load_addr"]) if entry.get("load_addr") is not None else args.addr
                run_addr = _parse_int(entry["run_addr"]) if entry.get("run_addr") is not None else None

                logging.info(f"Running {filename}: fw={fw_name}, raw={raw_image}")
                if not run_image_via_host_cmd(dev, image_path, fw_name, default_addr,
                                              raw_image=raw_image, run_addr=run_addr):
                    return False

            else:
                logging.error(f"Unsupported action '{action}' for {filename}. Use flash, erase, read, or run")
                return False

    logging.info("=== manifest actions completed ===")
    return True

def update_emmc_image(args):
    clean_file = resolve_file_path(args.img)
    if not clean_file:
        logging.error(f"emmc image file not found: {args.img}")
        return False
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        logging.info("Uploading {} to eMMC...".format(clean_file))
        size_bytes = os.path.getsize(clean_file)
        if not upload_payload(dev, clean_file, int(args.addr)):
            logging.error("Upload failed")
            return False
        _settle_after_upload_if_ftdi(dev)
        emmc = StorageService(dev, STORAGE_EMMC)
        if not emmc.program(args.offset, size_bytes, int(args.addr), partition=args.partition):
            return False
        logging.info("=== eMMC FLASH OPERATION COMPLETED ===")
        return True


def update_xspi_image(args):
    clean_file = resolve_file_path(args.img)
    if not clean_file:
        logging.error(f"xspi image file not found: {args.img}")
        return False

    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        logging.info(f"Preparing xSPI update for {clean_file}...")
        size_bytes = os.path.getsize(clean_file)
        if not upload_payload(dev, clean_file, int(args.addr)):
            logging.error("Upload failed")
            return False
        _settle_after_upload_if_ftdi(dev)
        xspi = StorageService(dev, STORAGE_XSPI)
        if not xspi.program(args.offset, size_bytes, int(args.addr)):
            return False
        logging.info("=== xSPI FLASH OPERATION COMPLETED ===")
        return True


def download_xspi_image(args):
    if not getattr(args, 'size', None) or args.size <= 0:
        args.size = 20*1024

    output_path = _prepare_output_path(args.img, "xspi dump")
    if not output_path:
        return False

    transport = open_transport(args)
    if not transport:
        return False
    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        logging.info(f"reading xSPI offset=0x{args.offset:X}, size=0x{args.size:X}...")
        xspi = StorageService(dev, STORAGE_XSPI)
        if not xspi.read(args.offset, args.size, args.addr):
            return False
        rc, data = download_payload(dev, addr=args.addr, size=args.size)
        if not rc or data is None:
            return False
        logging.info(f"saving {output_path}")
        return _save_payload_to_file(output_path, data)

def read_flash_jedec_id(args):
    """Query the JEDEC ID of the xSPI NOR or SPI-NAND device."""
    storage = STORAGE_NAND if args.storage == "nand" else STORAGE_XSPI
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        svc = StorageService(dev, storage)
        try:
            ok = svc.read_jedec_id(args.addr)
        except ValueError as e:
            logging.error(str(e))
            return False
        if not ok:
            return False

        # SPI firmware (host_spi_write) sends nothing for len <= 4, so read more than 4 bytes.
        rc, data = download_payload(dev, addr=args.addr, size=16, show_progress=False)
        if not rc or data is None or len(data) < 4:
            logging.error("Failed to read back JEDEC ID")
            return False

        value = struct.unpack_from("<I", data, 0)[0]
        logging.info(f"{args.storage.upper()} JEDEC ID: 0x{value:08X} (bytes: {data[:4].hex(' ')})")
        return True

def read_flash_info(args):
    """Print page/erase/block size, capacity and capabilities of the xSPI NOR or SPI-NAND device."""
    storage = STORAGE_NAND if args.storage == "nand" else STORAGE_XSPI
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        try:
            svc = StorageService(dev, storage)
            info = svc.get_flash_info(args.addr, refresh=True)
        except ValueError as e:
            logging.error(str(e))
            return False
        if info is None:
            return False

        svc.log_flash_info(info)
        return True

def format_nand(args):
    """Send the NAND logical-format command."""
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        nand = StorageService(dev, STORAGE_NAND)
        if not nand.format_nand(timeout=FLASH_OP_TIMEOUT, delay_sec=0.1):
            logging.error("NAND FTL format failed")
            return False

    logging.info("NAND FTL logically formatted")
    return True

def read_gpt_tbl(args, size):
    logging.info("read gpt tbl from device...")
    transport = open_transport(args)
    if not transport:
        return False, None
    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        logging.info(f"reading eMMC offset=0x{args.offset:X}, size=0x{size:X}...")
        emmc = StorageService(dev, STORAGE_EMMC)
        if not emmc.read(args.offset, size, args.addr, partition=args.partition):
            return False, None
        rc, data = download_payload(dev, addr=args.addr, size=size, show_progress=False)
        if not rc or data is None:
            return False, None
        return True, data

def memory_2file(args):
    output_path = _prepare_output_path(args.img, "mem read")
    if not output_path:
        return False
    if not getattr(args, 'size', None) or args.size <= 0:
        logging.error("mem read requires --size <bytes>")
        return False

    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        logging.info(f"dump to {output_path} file")
        rc, data = download_payload(dev, addr=args.addr, size=args.size)
        logging.info(f"saving {output_path} file")
        if not rc or data is None:
            return False
        if _save_payload_to_file(output_path, data):
            return True
        else:
            return False

def download_emmc_image(args):
    if not getattr(args, 'size', None) or args.size <= 0:
        logging.error("emmc download requires --size <bytes>")
        return False

    output_path = _prepare_output_path(args.img, "emmc download")
    if not output_path:
        return False

    transport = open_transport(args)
    if not transport:
        return False
    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        logging.info(f"reading eMMC offset=0x{args.offset:X}, size=0x{args.size:X}...")
        emmc = StorageService(dev, STORAGE_EMMC)
        if not emmc.read(args.offset, args.size, args.addr, partition=args.partition):
            return False
        rc, data = download_payload(dev, addr=args.addr, size=args.size)
        if not rc or data is None:
            return False
        logging.info(f"saving {output_path}")
        return _save_payload_to_file(output_path, data)

def read_emmc_ext_csd(args):
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        logging.info("Reading eMMC EXT_CSD to 0x%08X...", args.addr)
        emmc = StorageService(dev, STORAGE_EMMC)
        if not emmc.read_csd(args.addr, timeout=FLASH_OP_TIMEOUT, delay_sec=0.1):
            return False

        rc, data = download_payload(dev, addr=args.addr, size=HOST_EMMC_EXT_CSD_BYTES, show_progress=False)
        if not rc or data is None:
            return False

        return _log_ext_csd_report(data)


def set_emmc_part_cfg(args):
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        logging.info("Configuring eMMC partition config...")
        emmc = StorageService(dev, STORAGE_EMMC)
        logging.info(
            f"Setting eMMC partition config to {args.partition} (ack={1 if args.boot_ack else 0}, "
            f"boot_mode={args.boot_mode}, reset={args.boot_bus_cond_reset}, width={args.boot_bus_width})"
        )
        if not emmc.cfg_boot_part(args.partition, args.boot_ack, args.boot_mode,
                                  args.boot_bus_cond_reset, args.boot_bus_width,
                                  timeout=FLASH_OP_TIMEOUT, delay_sec=0.1):
            logging.error("Partition config update failed")
            return False

        logging.info("eMMC partition config update completed")
        return True

def build_arg_parser():
    int_arg = lambda value: int(value, 0)

    parser = argparse.ArgumentParser(description="Synaptics Syna MCU Host Tool", formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("-v", "--verbose", action="count", default=0, help="Increase logging verbosity. Use -v for INFO, -vv or more for DEBUG")
    parser.add_argument("--cfg", default=CONFIG_FILE_PATH, help="Path to config file")

    parser.add_argument("--op", default="ping", choices=OP_CHOICES, help="Operation to run")
    parser.add_argument("input_path", nargs='?', help="Optional positional image or manifest path; equivalent to --img")

    transport_group = parser.add_argument_group("transport")
    transport_group.add_argument("--transport", choices=TRANSPORT_CHOICES, default=None, help="Transport interface to use; when omitted, the last saved value is used")
    transport_group.add_argument("--port", default=PORT_DEFAULT, help="Serial port for usb/uart, or FTDI device index for spi")
    transport_group.add_argument("--baud", type=int, default=DEFAULT_BAUD, help="UART baud rate")
    transport_group.add_argument("--mcumgr-conn", help="MCUmgr connection string, for example serial:/dev/ttyACM0")

    target_group = parser.add_argument_group("target memory")
    target_group.add_argument("--offset", type=int_arg, default=0, help="Memory or media offset, for example 0x1000 or 4096")
    target_group.add_argument("--addr", type=int_arg, default=ADDR_AC_LOAD, help="Target RAM address, for example 0x12000000")
    target_group.add_argument("--size", type=int_arg, default=0, help="Byte count for readback operations")
    target_group.add_argument("--partition", type=int, default=0, help="eMMC boot partition value [0-7]")
    target_group.add_argument("--storage", choices=["xspi", "nand"], default="xspi", help="Flash device for jedec_id and flash_info")
    target_group.add_argument("--boot-ack", type=int, choices=[0, 1], default=1, help="eMMC boot partition ACK flag")
    target_group.add_argument("--boot-mode", type=int, choices=[0, 1, 2, 3], default=DEFAULT_EMMC_BOOT_MODE, help="eMMC boot mode value [0-3]")
    target_group.add_argument("--boot-bus-cond-reset", type=int, choices=[0, 1], default=DEFAULT_EMMC_BOOT_BUS_COND_RESET, help="eMMC reset boot bus conditions flag [0-1]")
    target_group.add_argument("--boot-bus-width", type=int, choices=[0, 1, 2, 3], default=DEFAULT_EMMC_BOOT_BUS_WIDTH, help="eMMC boot bus width value [0-3]")

    image_group = parser.add_argument_group("images and boot")
    image_group.add_argument("--img", nargs='?', const=USE_DEFAULT, help="Image, manifest, or output file path")
    image_group.add_argument("--spk", default="spk.bin", help="SynaPROT SPK image file")
    image_group.add_argument("--keys", default="keys.bin", help="SynaPROT keys file")
    image_group.add_argument("--apbl", default="bootloader.bin", help="M85 bootloader image file")
    image_group.add_argument("--raw-image", action="store_true", help="Treat --img as a raw payload and upload from --addr without header parsing")
    image_group.add_argument("--flash-page-mode", default="2k_on_4k", choices=["2k", "4k", "2k_on_4k", "2k-on-4k", "twok_on_fourk"], help="NAND page mode for flash and erase operations")
    image_group.add_argument("--run-addr", type=int_arg, default=None, help="Entry address for runimg, for example 0x13000000")
    image_group.add_argument("--core", choices=CORE_CHOICES, help="Target core for loadimg or runimg")
    return parser


def _handler_probe_ftdi(args):
    probe_ftdi_devices()
    return True


def _handler_xspi_dump(args):
    if not download_xspi_image(args):
        logging.error("xSPI dump failed")
        return False
    parse_xspi_bin(args.img)
    return True


def _handler_dump_gpt(args):
    args.partition = 0
    args.offset = 0
    args.size = 0x4400
    if not download_emmc_image(args):
        logging.error("GPT dump failed")
        return False
    parse_gpt_bin(args.img)
    return True


def _handler_emmc_download(args):
    return download_emmc_image(args)


def read_chip_info(args):
    """Read memory region 0x32000000-0x32001000 and decode chip part number."""
    transport = open_transport(args)
    if not transport:
        return False

    with DeviceHandler(transport, args.baud, raw_mode=False) as dev:
        logging.info(f"Reading chip info from 0x{CHIP_INFO_BASE_ADDR:08X}, size=0x{CHIP_INFO_READ_SIZE:X}...")
        rc, data = download_payload(dev, addr=CHIP_INFO_BASE_ADDR, size=CHIP_INFO_READ_SIZE, show_progress=False)
        if not rc or data is None:
            logging.error("Failed to read chip info memory region")
            return False

    if len(data) < CHIP_PART_NUM_OFFSET + 4:
        logging.error(f"Read data too short ({len(data)} bytes) to contain part number at offset 0x{CHIP_PART_NUM_OFFSET:X}")
        return False

    part_num_raw = struct.unpack_from("<I", data, CHIP_PART_NUM_OFFSET)[0]
    chip_entry = CHIP_PART_NUM_MAP.get(part_num_raw)
    chip_model = chip_entry if chip_entry else "Unknown"
    apsram_size_mb = decode_apsram_size_mb(part_num_raw)

    lfrcosc_raw = struct.unpack_from("<I", data, CHIP_LFRCOSC_OFFSET)[0]
    hfrcosc_raw = struct.unpack_from("<I", data, CHIP_HFRCOSC_OFFSET)[0]
    lfrcosc_present = lfrcosc_raw != 0
    hfrcosc_present = hfrcosc_raw != 0

    logging.info("=" * 56)
    logging.info("Chip Info")
    logging.info("=" * 56)
    logging.info(f"  Part Number (0x{CHIP_INFO_BASE_ADDR + CHIP_PART_NUM_OFFSET:08X}): 0x{part_num_raw:08X}")
    logging.info(f"  Chip Model  : {chip_model}")
    logging.info(f"  APSRAM size : {apsram_size_mb} MB" if apsram_size_mb is not None else "  APSRAM size : Unknown")
    logging.info(f"  LFRCOSC trim (0x{CHIP_INFO_BASE_ADDR + CHIP_LFRCOSC_OFFSET:08X}): 0x{lfrcosc_raw:08X}  {'[PRESENT]' if lfrcosc_present else '[NOT PRESENT]'}")
    logging.info(f"  HFRCOSC trim (0x{CHIP_INFO_BASE_ADDR + CHIP_HFRCOSC_OFFSET:08X}): 0x{hfrcosc_raw:08X}  {'[PRESENT]' if hfrcosc_present else '[NOT PRESENT]'}")
    logging.info("=" * 56)
    return True


def _handler_boot(args):
    """Handle boot operations (bootm85, bootm52, boothifi1, boothifi5)"""
    return do_boot_img(args)


def _configure_logging(verbose_level):
    """Configure logger with colors and optional timestamps based on verbosity.

    Args:
        verbose_level: 0 = WARNING, 1 = INFO, 2+ = DEBUG with timestamps
    """
    # Map full level names to single letters
    SHORT_LEVELS = {
        logging.DEBUG: 'D',
        logging.INFO: 'I',
        logging.WARNING: 'W',
        logging.ERROR: 'E',
        logging.CRITICAL: 'C',
    }

    class ColoredLevelFormatter(logging.Formatter):
        def __init__(self, verbose_level):
            self.verbose_level = verbose_level
            # Add timestamp for -vv (verbose >= 2)
            if verbose_level >= 2:
                fmt = '%(asctime)s %(shortlevel)s: %(message)s'
                datefmt = '%Y-%m-%d %H:%M:%S'
            else:
                fmt = '%(shortlevel)s: %(message)s'
                datefmt = None
            super().__init__(fmt=fmt, datefmt=datefmt)

        def format(self, record):
            record.shortlevel = SHORT_LEVELS.get(record.levelno, record.levelname[0])

            if HAS_COLORAMA:
                # Add colors based on log level
                if record.levelno >= logging.CRITICAL:
                    record.shortlevel = f"{Fore.RED}{Style.BRIGHT}{record.shortlevel}{Style.RESET_ALL}"
                elif record.levelno >= logging.ERROR:
                    record.shortlevel = f"{Fore.RED}{record.shortlevel}{Style.RESET_ALL}"
                elif record.levelno >= logging.WARNING:
                    record.shortlevel = f"{Fore.YELLOW}{record.shortlevel}{Style.RESET_ALL}"
                elif record.levelno >= logging.INFO:
                    record.shortlevel = f"{Fore.GREEN}{record.shortlevel}{Style.RESET_ALL}"
                else:  # DEBUG
                    record.shortlevel = f"{Fore.CYAN}{record.shortlevel}{Style.RESET_ALL}"

            return super().format(record)

    # Configure logger with colored formatter
    handler = logging.StreamHandler()
    formatter = ColoredLevelFormatter(verbose_level)
    handler.setFormatter(formatter)
    logger = logging.getLogger()
    logger.handlers.clear()
    logger.addHandler(handler)


def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    if args.img in (None, USE_DEFAULT) and getattr(args, "input_path", None):
        args.img = args.input_path

    # Configure logging with colors and timestamps based on verbosity
    _configure_logging(args.verbose)
    logger = logging.getLogger()

    config_path = os.path.abspath(args.cfg)

    # Load hardware configuration from selected cfg file (with fallback to defaults)
    load_hardware_config(config_path=config_path)

    # Set log level: verbose flags take precedence over config file
    if args.verbose >= 2:
        logger.setLevel(logging.DEBUG)
    elif args.verbose >= 1:
        logger.setLevel(logging.INFO)
    else:
        # Use configured log level only if no verbose flags were provided
        logger.setLevel(get_configured_log_level(config_path))

    if args.verbose >= 1:
        print_current_cfg(args, config_path=config_path)
    args.transport = resolve_transport_preference(args)

    # Dispatch table mapping operation names to handler functions
    op_dispatch = {
        "probe-ftdi": _handler_probe_ftdi,
        "rom_version": do_version_rom,
        "ping": host_ping,
        "apbl": boot_apbl,
        "bootm85": _handler_boot,
        "bootm52": _handler_boot,
        "boothifi1": _handler_boot,
        "boothifi5": _handler_boot,
        "loadimg": do_load_img,
        "runimg": do_run_img,
        "flash": run_manifest_actions,
        "emmc_update": update_emmc_image,
        "emmc_ext_csd": read_emmc_ext_csd,
        "emmc_part_cfg": set_emmc_part_cfg,
        "xspi_update": update_xspi_image,
        "xspi_dump": _handler_xspi_dump,
        "jedec_id": read_flash_jedec_id,
        "flash_info": read_flash_info,
        "nand_format": format_nand,
        "emmc_download": _handler_emmc_download,
        "dump_gpt": _handler_dump_gpt,
        "dump_mem": memory_2file,
        "chip_info": read_chip_info,
    }

    handler = op_dispatch.get(args.op)
    if handler:
        try:
            result = handler(args)
            # Handle operations that may return False on error
            if result is False:
                logging.error(f"Operation '{args.op}' failed")
        except Exception as e:
            logging.exception(f"Operation '{args.op}' failed with exception")
    else:
        logging.error(f"Unknown operation: {args.op}")

if __name__ == "__main__":
    try: main()
    except KeyboardInterrupt: pass
    except Exception as e: logging.exception("Fatal error:")
