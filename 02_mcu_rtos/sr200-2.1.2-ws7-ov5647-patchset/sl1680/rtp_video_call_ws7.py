#!/usr/bin/env python3
"""Minimal GStreamer host endpoint for the standalone RTP video call sample."""

import argparse
import fcntl
import ipaddress
import json
import logging
import os
import queue
import shlex
import signal
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path


LOGGER = logging.getLogger("rtp_video_call")


def interface_broadcasts() -> set[str]:
    broadcasts = set()
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _, name in socket.if_nameindex():
            request = struct.pack("256s", name.encode()[:15])
            try:
                result = fcntl.ioctl(probe.fileno(), 0x8919, request)
                address = socket.inet_ntoa(result[20:24])
                if address != "0.0.0.0":
                    broadcasts.add(address)
            except OSError:
                continue
    finally:
        probe.close()
    try:
        output = subprocess.check_output(
            ["ip", "-4", "-o", "addr", "show"], text=True, timeout=1
        )
        for field in output.split():
            if "/" not in field or "." not in field:
                continue
            address, prefix = field.split("/", 1)
            if prefix.isdigit() and not ipaddress.ip_address(address).is_loopback:
                interface = ipaddress.ip_interface(field)
                broadcasts.add(str(interface.network.broadcast_address))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return broadcasts


def configure_logging(level: str) -> None:
    if level == "off":
        logging.disable(logging.CRITICAL)
        return
    logging.disable(logging.NOTSET)
    logging.basicConfig(
        level=getattr(logging, level.upper()),
        format="[%(levelname)s] %(message)s",
    )


def discover_board(discovery_port: int, timeout: float = 3.0,
                   control_port: int = 6000) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as discovery:
        discovery.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        discovery.settimeout(timeout)
        targets = {"255.255.255.255"}
        try:
            route_probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            route_probe.connect(("8.8.8.8", 80))
            local_address = ipaddress.IPv4Address(route_probe.getsockname()[0])
            route_probe.close()
            subnet_broadcast = ipaddress.IPv4Address(
                (int(local_address) & 0xffffff00) | 0xff
            )
            targets.add(str(subnet_broadcast))
        except (OSError, ValueError) as error:
            LOGGER.debug("could not determine local broadcast: %s", error)
            try:
                for address in socket.gethostbyname_ex(socket.gethostname())[2]:
                    local_address = ipaddress.IPv4Address(address)
                    if not local_address.is_loopback:
                        targets.add(str(ipaddress.IPv4Address(
                            (int(local_address) & 0xffffff00) | 0xff)))
            except (OSError, ValueError):
                pass
        targets.update(interface_broadcasts())
        LOGGER.debug("discovery targets: %s", ", ".join(sorted(targets)))
        probe_targets = set(targets)
        for broadcast in targets:
            if not broadcast.endswith(".255"):
                continue
            prefix = broadcast.rsplit(".", 1)[0]
            probe_targets.update(
                f"{prefix}.{host}" for host in range(1, 255)
            )
        for target in targets:
            LOGGER.debug("sending CALL_DISCOVER to %s:%s", target, discovery_port)
            discovery.sendto(b"CALL_DISCOVER\n", (target, discovery_port))
        for target in sorted(probe_targets - targets):
            discovery.sendto(b"CALL_DISCOVER\n", (target, discovery_port))

        def find_control_board(address: str) -> str | None:
            try:
                with socket.create_connection((address, control_port), timeout=0.15) as control:
                    control.sendall(b"CALL_STATUS\n")
                    response = control.recv(64).decode("ascii", errors="replace")
                    return address if response.startswith("CALL ") else None
            except (OSError, UnicodeError):
                return None

        candidates = sorted(probe_targets - {"255.255.255.255"})
        with ThreadPoolExecutor(max_workers=32) as executor:
            for result in executor.map(find_control_board, candidates):
                if result is not None:
                    LOGGER.debug("board found by TCP control probe at %s", result)
                    return result
        while True:
            payload, address = discovery.recvfrom(128)
            if payload.strip() == b"CALL_HOST":
                return address[0]


def send_control(board_ip: str, control_port: int, command: str,
                 timeout: float = 30.0) -> str:
    LOGGER.debug("connecting to %s:%s for %s", board_ip, control_port, command)
    with socket.create_connection((board_ip, control_port), timeout=timeout) as control:
        LOGGER.debug("connected; waiting for board response")
        control.settimeout(timeout)
        LOGGER.debug("sending %s", command)
        control.sendall(f"{command}\n".encode("ascii"))
        LOGGER.debug("command sent")
        response = b""
        while not response.endswith(b"\n"):
            chunk = control.recv(128)
            if not chunk:
                raise RuntimeError("board closed the TCP control connection")
            response += chunk
            if len(response) > 256:
                raise RuntimeError("oversized TCP control response")
        return response.decode("ascii").strip()


@dataclass(frozen=True)
class CallStatus:
    call_id: int
    state: str

    @classmethod
    def parse(cls, response: str):
        fields = response.split()
        if (len(fields) != 3 or fields[0] != "CALL" or
                not fields[1].isdigit() or
                fields[2] not in {"IDLE", "INCOMING", "OUTGOING", "ACCEPTED", "ACTIVE"}):
            raise RuntimeError(f"Call control failed: {response}")
        call_id = int(fields[1])
        if call_id > 0xffffffff or (call_id == 0 and fields[2] != "IDLE"):
            raise RuntimeError(f"Invalid call identifier: {response}")
        return cls(call_id, fields[2])


class CallLink:
    """Network-only call control; all methods run outside the GUI thread."""

    def __init__(self, board_ip: str, port: int):
        self.board_ip = board_ip
        self.port = port

    def exchange(self, command: str) -> CallStatus:
        timeout = 30.0 if command.startswith(("START;", "HANGUP;")) else 5.0
        response = send_control(self.board_ip, self.port, command, timeout=timeout)
        return CallStatus.parse(response)

    def invite(self) -> CallStatus:
        host_ip = local_ip(self.board_ip, self.port)
        return self.exchange(f"INVITE;ip={host_ip}")

    def action(self, command: str, call_id: int) -> CallStatus:
        return self.exchange(f"{command};id={call_id}")

    def poll(self) -> CallStatus:
        return self.exchange("CALL_STATUS")

    def send_chat(self, call_id: int, text: str) -> CallStatus:
        response = send_control(
            self.board_ip, self.port,
            f"CHAT_SEND;id={call_id};text={text}",
        )
        return CallStatus.parse(response)

    def poll_chat(self, call_id: int) -> str | None:
        response = send_control(
            self.board_ip, self.port, f"CHAT_POLL;id={call_id}",
        )
        if response == "CHAT_EMPTY":
            return None
        if response.startswith("CHAT "):
            return response[5:]
        if response.startswith("CALL "):
            return None
        raise RuntimeError(f"Chat poll failed: {response}")


def local_ip(board_ip: str, port: int) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((board_ip, port))
        return sock.getsockname()[0]


def discover_camera() -> str:
    fallback = "/dev/video0"
    try:
        result = subprocess.run(["v4l2-ctl", "--list-devices"],
                                capture_output=True, text=True, check=True)
    except (OSError, subprocess.SubprocessError):
        return fallback
    last_group = []
    current_group = []
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if not line[:1].isspace() and stripped.endswith(":"):
            if current_group:
                last_group = current_group
            current_group = []
        elif stripped.startswith("/dev/video"):
            current_group.append(stripped)
    if current_group:
        last_group = current_group
    return last_group[0] if last_group else fallback


def local_interface_addresses() -> str:
    try:
        result = subprocess.run(["ip", "-o", "-4", "addr", "show", "up"],
                                capture_output=True, text=True, check=True)
    except (OSError, subprocess.SubprocessError):
        return "Network addresses unavailable"
    addresses = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 4 or fields[1] == "lo":
            continue
        interface = fields[1]
        label = "WiFi" if interface.startswith(("wl", "wlan")) else \
            "Ethernet" if interface.startswith(("eth", "en")) else None
        if label:
            addresses.append(f"{label}: {fields[3].split('/', 1)[0]}")
    return "\n".join(addresses) or "Network addresses unavailable"


def gst_import():
    try:
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import GLib, Gst
    except (ImportError, ValueError) as error:
        raise RuntimeError(f"GStreamer Python bindings are unavailable: {error}")
    Gst.init(None)
    return Gst, GLib


def build_rx_pipeline(listen_port: int, appsink: bool = False) -> list[str]:
    pipeline = [
        "gst-launch-1.0",
        "-e",
        "udpsrc",
        f"port={listen_port}",
        "buffer-size=524288",
        "caps=application/x-rtp,media=video,encoding-name=H264,"
        "clock-rate=90000,payload=96",
        "!",
        "rtpjitterbuffer",
        "latency=80",
        "!",
        "rtph264depay",
        "!",
        "h264parse",
        "config-interval=-1",
        "!",
        "v4l2h264dec",
        "!",
        "queue",
        "max-size-buffers=1",
        "leaky=downstream",
        "!",
        "videoconvert",
        "!",
        "videoscale",
    ]
    if appsink:
        pipeline.extend([
            "!",
            "video/x-raw,format=RGB,width=640,height=360",
            "!",
            "appsink",
            "name=video_sink",
            "emit-signals=false",
            "sync=false",
            "max-buffers=3",
            "drop=false",
        ])
    else:
        pipeline.extend(["!", "waylandsink", "fullscreen=true"])
    return pipeline


def build_tx_pipeline(device: str, board_ip: str, board_port: int,
                      width: int, height: int, fps: int,
                      bitrate: int = 2_000_000) -> list[str]:
    return [
        "gst-launch-1.0",
        "-e",
        "v4l2src",
        f"device={device}",
        "!",
        "video/x-raw,"
        f"width={width},height={height},framerate={fps}/1",
        "!",
        "videoconvert",
        "!",
        "videoscale",
        "!",
        "video/x-raw,format=I420,"
        f"width={width},height={height},framerate={fps}/1",
        "!",
        "queue",
        "max-size-buffers=2",
        "leaky=downstream",
        "!",
        "v4l2h264enc",
        "output-io-mode=mmap",
        "capture-io-mode=mmap",
        f"extra-controls=controls,h264_profile=0,video_gop_size={fps},video_bitrate={bitrate},"
        "video_bitrate_mode=1,generate_access_unit_delimiters=0",
        "!",
        "h264parse",
        "!",
        "video/x-h264,stream-format=byte-stream,alignment=au",
        "!",
        "rtph264pay",
        "pt=96",
        "mtu=1200",
        "config-interval=-1",
        "aggregate-mode=none",
        "!",
        "udpsink",
        f"host={board_ip}",
        f"port={board_port}",
        "sync=false",
        "async=false",
    ]


def build_tx_pipeline_description(device: str, board_ip: str, board_port: int,
                                  width: int, height: int, fps: int,
                                  bitrate: int = 2_000_000) -> str:
    return (
    f"v4l2src device={shlex.quote(str(device))} ! "
        f"video/x-raw,width={width},height={height},framerate={fps}/1 ! "
        "tee name=camera_tee "
        "camera_tee. ! queue max-size-buffers=1 leaky=downstream ! "
        "videoconvert ! videoscale ! "
        f"video/x-raw,format=I420,width={width},height={height},framerate={fps}/1 ! "
        "v4l2h264enc output-io-mode=mmap capture-io-mode=mmap "
        f"extra-controls=controls,h264_profile=0,video_gop_size={fps},video_bitrate={bitrate},"
        "video_bitrate_mode=1,generate_access_unit_delimiters=0 ! h264parse ! "
        "video/x-h264,stream-format=byte-stream,alignment=au ! "
        "rtph264pay pt=96 mtu=1200 config-interval=-1 aggregate-mode=none ! "
        f"udpsink host={shlex.quote(str(board_ip))} port={board_port} sync=false async=false "
        "camera_tee. ! queue max-size-buffers=1 leaky=downstream ! "
        "videoconvert ! videoscale ! "
        "video/x-raw,format=RGB,width=320,height=180 ! "
        "appsink name=self_sink emit-signals=false sync=false max-buffers=1 drop=true"
    )


def run_ui(args: argparse.Namespace, board_ip: str) -> int:
    self_view_enabled = getattr(args, "self_view", False)
    try:
        from PyQt6.QtCore import Qt, QTimer
        from PyQt6.QtGui import QImage, QPixmap
        from PyQt6.QtWidgets import (
            QApplication, QComboBox, QDialog, QDialogButtonBox,
            QGridLayout, QHBoxLayout, QLabel, QLineEdit,
            QListWidget, QPushButton, QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
        )
    except ImportError as error:
        LOGGER.error("PyQt6 is required for --sl: %s", error)
        return 1

    app = QApplication(sys.argv)
    window = QWidget()
    window.setWindowTitle("Synaptics Video Call")
    window.resize(800, 420)
    window.setStyleSheet(
        "QWidget { background: #f4f2eb; color: #1f2937; }"
        "QPushButton { background: #0056a8; color: white; border: 0;"
        " border-radius: 5px; padding: 4px 8px; font-weight: bold; font-size: 12px; }"
        "QPushButton:disabled { background: #9ca3af; }"
        "QLineEdit { background: white; padding: 3px 6px; }"
    )
    layout = QVBoxLayout(window)
    layout.setContentsMargins(6, 4, 6, 4)
    layout.setSpacing(4)
    header = QGridLayout()
    brand = QHBoxLayout()
    logo_path = Path(__file__).with_name("synaptics_logo.png")
    if logo_path.is_file():
        logo = QLabel()
        logo.setPixmap(QPixmap(str(logo_path)).scaledToHeight(
            20, Qt.TransformationMode.SmoothTransformation,
        ))
        brand.addWidget(logo)
    title = QLabel("Video Call")
    title.setFixedHeight(20)
    title.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
    title.setStyleSheet("color: #075aa8; font-size: 14px; font-weight: bold;")
    brand.addWidget(title)
    addresses = QLabel(local_interface_addresses())
    addresses.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    addresses.setStyleSheet("color: #4b5563; font-size: 11px;")
    camera_button = QPushButton("Camera device")
    camera_button.setFixedWidth(130)
    header_actions = QHBoxLayout()
    header_actions.setAlignment(Qt.AlignmentFlag.AlignRight)
    header_actions.addWidget(addresses)
    header_actions.addWidget(camera_button)
    header.addLayout(brand, 0, 0, Qt.AlignmentFlag.AlignLeft)
    header.addLayout(header_actions, 0, 2, Qt.AlignmentFlag.AlignRight)
    header.setColumnStretch(0, 1)
    header.setColumnStretch(2, 1)
    layout.addLayout(header)

    board_input = QLineEdit(board_ip or "Enter board IP in Dialpad")
    board_input.setReadOnly(True)
    camera_input = QLineEdit(args.camera)
    camera_input.setReadOnly(True)

    video_surface = QWidget()
    video_surface.setMinimumSize(320, 180)
    video_surface.setStyleSheet("background: #0f172a; border-radius: 10px;")
    video_layout = QGridLayout(video_surface)
    video_layout.setContentsMargins(0, 0, 0, 0)
    video = QLabel("Video will play here")
    video.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
    video.setAlignment(Qt.AlignmentFlag.AlignCenter)
    video.setStyleSheet("color: #cbd5e1;")

    class DraggableLabel(QLabel):
        def __init__(self, parent=None):
            super().__init__("Self view", parent)
            self._drag_offset = None

        def mousePressEvent(self, event) -> None:
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.position().toPoint()
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event) -> None:
            if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
                position = self.mapToParent(event.position().toPoint() - self._drag_offset)
                parent = self.parentWidget()
                if parent is not None:
                    position.setX(max(0, min(position.x(), parent.width() - self.width())))
                    position.setY(max(0, min(position.y(), parent.height() - self.height())))
                    self.move(position)
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event) -> None:
            self._drag_offset = None
            super().mouseReleaseEvent(event)

    self_view = DraggableLabel(video_surface)
    self_view.setFixedSize(160, 96)
    self_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
    self_view.setStyleSheet("background: #111827; color: #cbd5e1; border: 0;")
    self_view.setVisible(self_view_enabled)
    video_layout.addWidget(video, 0, 0)
    self_view_layout = QVBoxLayout()
    self_view_layout.setContentsMargins(0, 0, 12, 12)
    if self_view_enabled:
        self_view.show()
        self_view.raise_()
        self_view.move(video_surface.width() - self_view.width() - 12,
                       video_surface.height() - self_view.height() - 12)
    content = QHBoxLayout()
    content.addWidget(video_surface, 1)
    chat_panel = QDialog(window)
    chat_panel.setWindowFlags(Qt.WindowType.Widget)
    chat_panel.setWindowModality(Qt.WindowModality.ApplicationModal)
    chat_panel.setModal(True)
    chat_panel.setFixedWidth(300)
    chat_panel.setMinimumHeight(340)
    chat_layout = QVBoxLayout(chat_panel)
    chat_log = QTextEdit()
    chat_log.setReadOnly(True)
    chat_history = []
    chat_input = QLineEdit()
    chat_input.setPlaceholderText("Message")
    chat_send = QPushButton("Send")
    chat_close = QPushButton("Close")
    chat_layout.addWidget(QLabel("Chat"))
    chat_layout.addWidget(chat_log, 1)
    chat_layout.addWidget(chat_input)
    chat_layout.addWidget(chat_send)
    chat_layout.addWidget(chat_close)
    layout.addLayout(content, 1)

    buttons = QHBoxLayout()
    start_button = QPushButton("Start Call")
    stop_button = QPushButton("End Call")
    dialpad_button = QPushButton("Dialpad")
    chat_button = QPushButton("Chat")
    chat_button.setEnabled(False)
    chat_button.setFixedWidth(95)
    start_button.setFixedWidth(110)
    stop_button.setFixedWidth(105)
    dialpad_button.setFixedWidth(105)
    def set_call_button_style(button, color: str) -> None:
        button.setStyleSheet(
            f"QPushButton {{ background: {color}; color: white; border: 0;"
            " border-radius: 5px; padding: 4px 8px; font-weight: bold; font-size: 12px; }"
            "QPushButton:disabled { background: #9ca3af; }"
        )

    set_call_button_style(start_button, "#16a34a")
    set_call_button_style(stop_button, "#dc2626")
    set_call_button_style(chat_button, "#2563eb")
    start_button.setEnabled(False)
    stop_button.setEnabled(False)
    buttons.addStretch()
    buttons.addWidget(start_button)
    buttons.addWidget(dialpad_button)
    buttons.addWidget(stop_button)
    buttons.addWidget(chat_button)
    exit_button = QPushButton("Exit")
    exit_button.setFixedWidth(80)
    exit_button.setStyleSheet(
        "QPushButton { background: #b42318; color: white; padding: 6px 10px; font-weight: bold; font-size: 13px; }"
        "QPushButton:hover { background: #8f1d14; }"
    )
    buttons.addWidget(exit_button)
    buttons.addStretch()
    layout.addLayout(buttons)

    tx_gst_pipeline = None
    self_sink = None
    gst = None
    glib = None
    rx_gst_pipeline = None
    rx_sink = None
    rx_thread = None
    rx_restart_pending = False
    self_thread = None
    rx_stop = threading.Event()
    self_stop = threading.Event()
    frame_lock = threading.Lock()
    latest_frame = None
    latest_self_frame = None
    call_started = False
    link = CallLink(board_ip, args.control_port)
    session = CallStatus(0, "IDLE")
    incoming_dialog = None
    incoming_id = None
    calling_dialog = None
    calling_id = None
    calling_timer = QTimer(window)
    calling_timer.setSingleShot(True)
    starting = False
    dialing = False
    closing = False
    ending = False
    legacy_mode = False
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="call_control")
    pending_actions = deque()
    board_announcements: queue.Queue[str] = queue.Queue()
    network_future = None
    network_callback = None
    next_poll = 0.0
    next_chat_poll = 0.0
    unread_chat = 0
    chat_open = False
    last_contact = time.monotonic()
    status_text = QLabel("Connect to a board using Dialpad, or wait for discovery")
    layout.insertWidget(2, status_text)

    def show_dialog(title_text: str, message: str, confirm: bool = False) -> bool:
        dialog = QDialog(window)
        dialog.setWindowFlags(Qt.WindowType.Widget)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setModal(True)
        dialog.setFixedWidth(340)
        dialog_layout = QVBoxLayout(dialog)
        title = QLabel(title_text)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        dialog_layout.addWidget(title)
        message_label = QLabel(message)
        message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        message_label.setWordWrap(True)
        dialog_layout.addWidget(message_label)
        buttons = QDialogButtonBox(
            (QDialogButtonBox.StandardButton.Yes |
             QDialogButtonBox.StandardButton.No) if confirm else
            QDialogButtonBox.StandardButton.Ok
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        dialog_layout.addWidget(buttons)
        dialog.adjustSize()
        dialog.show()
        app.processEvents()
        dialog.move((window.width() - dialog.width()) // 2,
                    (window.height() - dialog.height()) // 2)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def show_error(message: str) -> None:
        show_dialog("Video Call", message)

    def reset_video() -> None:
        video.clear()
        video.setText("Video will play here")

    def append_chat(prefix: str, message: str) -> None:
        chat_history.append(f"{prefix} {message}")
        chat_log.setPlainText("\n".join(chat_history))
        scrollbar = chat_log.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def chat_closed(_result: int) -> None:
        nonlocal chat_open
        chat_open = False

    chat_panel.finished.connect(chat_closed)

    def set_chat_visible(visible: bool) -> None:
        nonlocal unread_chat, chat_open
        if visible:
            chat_open = True
            unread_chat = 0
            chat_button.setText("Chat")
            chat_panel.adjustSize()
            chat_panel.move(
                (window.width() - chat_panel.width()) // 2,
                (window.height() - chat_panel.height()) // 2,
            )
            chat_panel.show()
            chat_panel.raise_()
            chat_panel.activateWindow()
        else:
            chat_open = False
            chat_button.setText("Chat" if unread_chat == 0 else f"Chat ({unread_chat})")
            chat_panel.close()

    def chat_sent(result, call_id: int, text: str) -> None:
        if session.call_id != call_id or session.state != "ACTIVE":
            return
        if isinstance(result, Exception):
            show_error(f"Chat send failed: {result}")
            return
        append_chat("You:", text)
        if chat_input.text().strip() == text:
            chat_input.clear()

    def send_chat() -> None:
        text = chat_input.text().strip()
        if text and session.state == "ACTIVE" and len(text) < 128:
            call_id = session.call_id
            queue_action(
                lambda: link.send_chat(call_id, text),
                lambda result: chat_sent(result, call_id, text),
            )

    def queue_action(operation, callback) -> None:
        pending_actions.append((operation, callback))

    def update_controls() -> None:
        idle = session.state == "IDLE" and not dialing and not starting and not ending
        start_button.setEnabled(bool(board_ip) and idle)
        stop_button.setEnabled(not idle)
        dialpad_button.setEnabled(idle)
        camera_button.setEnabled(idle)
        chat_button.setEnabled(session.state == "ACTIVE" and not ending)

    def receive_frames(sink, stop_event, is_self_view=False) -> None:
        nonlocal latest_frame, latest_self_frame
        while not stop_event.is_set():
            sample = sink.emit("try-pull-sample", 100_000_000)
            if sample is None:
                continue
            buffer = sample.get_buffer()
            ok, mapped = buffer.map(gst.MapFlags.READ)
            if not ok:
                continue
            try:
                frame = bytes(mapped.data)
            finally:
                buffer.unmap(mapped)
            with frame_lock:
                if not stop_event.is_set():
                    if is_self_view:
                        latest_self_frame = frame
                    else:
                        latest_frame = frame

    def start_media() -> None:
        nonlocal tx_gst_pipeline, self_sink, rx_stop, self_stop
        nonlocal gst, glib, rx_gst_pipeline, rx_sink, rx_thread, self_thread
        nonlocal starting
        starting = True
        update_controls()
        try:
            nonlocal latest_frame, latest_self_frame
            reset_video()
            with frame_lock:
                latest_frame = None
                latest_self_frame = None
            chat_history.clear()
            chat_log.clear()
            gst, glib = gst_import()
            tx_description = build_tx_pipeline_description(
                camera_input.text().strip(), board_ip, args.board_rx_port,
                args.width, args.height, args.fps,
                getattr(args, "bitrate", 2_000_000),
            )
            try:
                tx_gst_pipeline = gst.parse_launch(tx_description)
            except glib.Error as error:
                raise RuntimeError(f"Host transmit pipeline could not be created: {error}") from error
            if self_view_enabled:
                self_sink = tx_gst_pipeline.get_by_name("self_sink")
                if self_sink is None:
                    raise RuntimeError("Host transmit pipeline has no self-view sink")
            if tx_gst_pipeline.set_state(gst.State.PLAYING) == gst.StateChangeReturn.FAILURE:
                raise RuntimeError("Host transmit pipeline failed to start")
            ui_rx_pipeline = build_rx_pipeline(args.host_rx_port, appsink=True)
            description = " ".join(ui_rx_pipeline[2:])
            try:
                rx_gst_pipeline = gst.parse_launch(description)
            except glib.Error as error:
                raise RuntimeError(f"Host receive pipeline could not be created: {error}") from error
            rx_sink = rx_gst_pipeline.get_by_name("video_sink")
            if rx_sink is None:
                raise RuntimeError("Host receive pipeline has no video sink")
            rx_stop = threading.Event()
            self_stop = threading.Event()
            if rx_gst_pipeline.set_state(gst.State.PLAYING) == gst.StateChangeReturn.FAILURE:
                raise RuntimeError("Host receive pipeline failed to start")

            rx_thread = threading.Thread(target=receive_frames,
                                         args=(rx_sink, rx_stop),
                                         name="rtp_video_receiver", daemon=True)
            rx_thread.start()
            if self_view_enabled:
                self_thread = threading.Thread(target=receive_frames,
                                               args=(self_sink, self_stop, True),
                                               name="self_video_receiver", daemon=True)
                self_thread.start()
            call_id = session.call_id
            def commit():
                if legacy_mode:
                    response = send_control(board_ip, args.control_port, "START")
                    if not response.startswith("OK"):
                        raise RuntimeError(response)
                    return CallStatus(call_id, "ACTIVE")
                return link.action("START", call_id)
            queue_action(commit, media_started)
            status_text.setText("Accepted; starting both endpoints...")
        except (OSError, RuntimeError) as error:
            fail_call(str(error))

    def media_started(result) -> None:
        nonlocal starting, call_started
        if isinstance(result, Exception):
            fail_call(str(result))
            return
        if ending:
            return
        if result.state != "ACTIVE" or result.call_id != session.call_id:
            fail_call("Call changed while starting")
            return
        try:
            starting = False
            call_started = True
            handle_status(result)
        except (OSError, RuntimeError) as error:
            fail_call(str(error))

    def stop_media() -> None:
        nonlocal tx_gst_pipeline, self_sink, rx_gst_pipeline, rx_sink, rx_thread, self_thread, call_started
        nonlocal latest_frame, latest_self_frame
        nonlocal starting, rx_restart_pending
        call_started = False
        starting = False
        rx_restart_pending = False
        rx_stop.set()
        self_stop.set()
        if tx_gst_pipeline is not None and gst is not None:
            tx_gst_pipeline.set_state(gst.State.NULL)
        if rx_gst_pipeline is not None and gst is not None:
            rx_gst_pipeline.set_state(gst.State.NULL)
        if rx_thread is not None and rx_thread.is_alive():
            rx_thread.join(timeout=3)
        if self_thread is not None and self_thread.is_alive():
            self_thread.join(timeout=3)
        rx_thread = None
        self_thread = None
        rx_gst_pipeline = None
        rx_sink = None
        tx_gst_pipeline = None
        self_sink = None
        with frame_lock:
            latest_frame = None
            latest_self_frame = None
        self_view.clear()
        self_view.setText("Self view")
        reset_video()
        set_chat_visible(False)
        chat_history.clear()
        chat_log.clear()
        update_controls()

    def restart_rx_pipeline(failed_pipeline) -> None:
        nonlocal rx_gst_pipeline, rx_sink, rx_thread, rx_stop, rx_restart_pending
        if not call_started or failed_pipeline is not rx_gst_pipeline:
            return
        try:
            rx_stop.set()
            if rx_gst_pipeline is not None:
                rx_gst_pipeline.set_state(gst.State.NULL)
                rx_gst_pipeline.get_state(2 * gst.SECOND)
            if rx_thread is not None and rx_thread.is_alive():
                rx_thread.join(timeout=3)
            description = " ".join(build_rx_pipeline(args.host_rx_port, appsink=True)[2:])
            rx_gst_pipeline = gst.parse_launch(description)
            rx_sink = rx_gst_pipeline.get_by_name("video_sink")
            if rx_sink is None:
                raise RuntimeError("Host receive pipeline has no video sink")
            rx_stop = threading.Event()
            if rx_gst_pipeline.set_state(gst.State.PLAYING) == gst.StateChangeReturn.FAILURE:
                raise RuntimeError("Host receive pipeline failed to restart")

            rx_thread = threading.Thread(target=receive_frames,
                                         args=(rx_sink, rx_stop),
                                         name="rtp_video_receiver", daemon=True)
            rx_thread.start()
            status_text.setText("Call active; reconnecting host video...")
        except (OSError, RuntimeError, glib.Error) as error:
            fail_call(f"Host receive pipeline restart failed: {error}")
        finally:
            rx_restart_pending = False

    def close_incoming() -> None:
        nonlocal incoming_dialog, incoming_id
        if incoming_dialog is not None:
            dialog = incoming_dialog
            incoming_dialog = None
            incoming_id = None
            dialog.close()

    def close_calling() -> None:
        nonlocal calling_dialog, calling_id
        calling_timer.stop()
        if calling_dialog is not None:
            dialog = calling_dialog
            calling_dialog = None
            calling_id = None
            dialog.close()

    def calling_timeout() -> None:
        if calling_dialog is None:
            return
        status_text.setText("User didn't answer")
        stop()

    calling_timer.timeout.connect(calling_timeout)

    def show_calling(call_id: int) -> None:
        nonlocal calling_dialog, calling_id
        if calling_dialog is not None and calling_id == call_id:
            return
        close_calling()
        calling_id = call_id
        dialog = QDialog(window)
        calling_dialog = dialog
        dialog.setWindowFlags(Qt.WindowType.Widget)
        dialog.setWindowTitle("Video Call")
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setFixedWidth(360)
        dialog_layout = QVBoxLayout(dialog)
        dialog_layout.setContentsMargins(28, 24, 28, 24)
        dialog_layout.setSpacing(14)
        title = QLabel("Calling...")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 22px; font-weight: bold;")
        dialog_layout.addWidget(title)
        loading = QLabel("Loading...")
        loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        loading.setStyleSheet("font-size: 16px; color: #075aa8;")
        dialog_layout.addWidget(loading)
        message = QLabel(f"Waiting for {board_ip} to answer")
        message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        message.setWordWrap(True)
        dialog_layout.addWidget(message)
        dialog.adjustSize()
        dialog.move((window.width() - dialog.width()) // 2,
                    (window.height() - dialog.height()) // 2)
        dialog.finished.connect(lambda: None if calling_dialog is not dialog else close_calling())
        dialog.open()
        calling_timer.start(60_000)

    def fail_call(message: str) -> None:
        LOGGER.error("Call failed: %s", message)
        status_text.setText(message)
        stop()
        show_error(message)

    def action_result(result) -> None:
        if isinstance(result, Exception):
            LOGGER.error("Call action failed: %s", result)
            status_text.setText(str(result))
            update_controls()
            show_error(str(result))
        else:
            handle_status(result)

    def start() -> None:
        nonlocal dialing
        if session.state != "IDLE" or dialing or starting:
            return
        dialing = True
        status_text.setText("Calling board... waiting for acceptance")
        show_calling(session.call_id or 1)
        update_controls()
        if legacy_mode:
            def invite_legacy():
                host_ip = local_ip(board_ip, args.control_port)
                response = send_control(board_ip, args.control_port, f"SET_IP;ip={host_ip}")
                if not response.startswith("OK"):
                    raise RuntimeError(response)
                return CallStatus(1, "ACCEPTED")
            queue_action(invite_legacy, invite_result)
        else:
            queue_action(link.invite, invite_result)

    def invite_result(result) -> None:
        nonlocal dialing
        dialing = False
        action_result(result)

    def stop() -> None:
        nonlocal dialing, ending
        if ending:
            return
        dialing = False
        ending = True
        close_incoming()
        close_calling()
        target_id = session.call_id if session.state != "IDLE" else None
        # Also cancel an INVITE whose reply is still in flight, in queue order.
        def hangup():
            if legacy_mode:
                response = send_control(board_ip, args.control_port, "STOP")
                if not response.startswith("OK"):
                    raise RuntimeError(response)
                return CallStatus(1, "IDLE")
            state = link.poll()
            if state.state == "IDLE" or (target_id is not None and state.call_id != target_id):
                return state
            return link.action("HANGUP", state.call_id)
        if board_ip:
            queue_action(hangup, stopped)
        else:
            stopped(CallStatus(session.call_id, "IDLE"))

    def stopped(result) -> None:
        nonlocal ending
        stop_media()
        ending = False
        if isinstance(result, Exception):
            LOGGER.error("Remote hangup failed: %s", result)
            status_text.setText(f"Could not end remote call: {result}")
        else:
            handle_status(result)

    def incoming_call(call_id: int) -> None:
        nonlocal incoming_dialog, incoming_id
        incoming_id = call_id
        dialog = QDialog(window)
        incoming_dialog = dialog
        dialog.setWindowFlags(Qt.WindowType.Widget)
        dialog.setWindowTitle("Video Call")
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setModal(True)
        dialog.setFixedWidth(340)
        dialog_layout = QVBoxLayout(dialog)
        dialog_layout.setContentsMargins(24, 24, 24, 24)
        dialog_layout.setSpacing(16)
        title = QLabel("Incoming call")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        dialog_layout.addWidget(title)
        message = QLabel(f"Accept video call from {board_ip}?")
        message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        message.setWordWrap(True)
        dialog_layout.addWidget(message)
        buttons = QDialogButtonBox()
        buttons.setCenterButtons(True)
        accept = buttons.addButton("Accept", QDialogButtonBox.ButtonRole.AcceptRole)
        decline = buttons.addButton("Decline", QDialogButtonBox.ButtonRole.RejectRole)
        accept.clicked.connect(dialog.accept)
        decline.clicked.connect(dialog.reject)
        dialog_layout.addWidget(buttons)
        dialog.adjustSize()
        dialog.move((window.width() - dialog.width()) // 2,
                (window.height() - dialog.height()) // 2)
        dialog.raise_()
        dialog.activateWindow()
        def decided(result):
            nonlocal incoming_dialog, incoming_id
            if incoming_id != call_id:
                return
            incoming_dialog = None
            incoming_id = None
            command = "ACCEPT" if result == QDialog.DialogCode.Accepted else "DECLINE"
            queue_action(lambda: link.action(command, call_id), action_result)
        dialog.finished.connect(decided)
        dialog.open()

    def handle_status(result: CallStatus) -> None:
        nonlocal session
        old = session
        session = result
        if ending:
            return
        if incoming_id is not None and (incoming_id != result.call_id or
                                       result.state != "OUTGOING"):
            close_incoming()
        if result.state == "IDLE":
            if old.state != "IDLE":
                stop_media()
                status_text.setText("Call ended, declined, or timed out")
            if not dialing and calling_dialog is None:
                close_calling()
        elif result.state == "OUTGOING":
            status_text.setText("Incoming call from board")
            if incoming_id is None:
                incoming_call(result.call_id)
        elif result.state == "INCOMING":
            status_text.setText("Waiting for the board to accept...")
            if dialing or calling_dialog is not None:
                show_calling(result.call_id)
        elif result.state == "ACCEPTED" and not starting and not call_started:
            close_calling()
            start_media()
        elif result.state == "ACTIVE":
            if call_started:
                status_text.setText("Call active")
            elif not starting:
                fail_call("Board has an active call without host media")
        update_controls()

    def poll_result(result) -> None:
        nonlocal last_contact, legacy_mode, session, ending, dialing
        if isinstance(result, Exception):
            if "ERROR UNKNOWN_COMMAND" in str(result):
                legacy_mode = True
                status_text.setText("Connected to direct-display board (legacy control)")
                update_controls()
                return
            LOGGER.warning("Call polling failed: %s", result)
            status_text.setText(f"Board offline: {result}")
            if time.monotonic() - last_contact >= 15:
                close_incoming()
                stop_media()
                session = CallStatus(0, "IDLE")
                ending = False
                dialing = False
                update_controls()
        else:
            last_contact = time.monotonic()
            handle_status(result)

    def chat_poll_result(result) -> None:
        nonlocal unread_chat
        if isinstance(result, Exception):
            LOGGER.warning("Chat polling failed: %s", result)
            return
        if result is not None:
            append_chat("Peer:", result)
            if not chat_open:
                unread_chat += 1
                chat_button.setText(f"Chat ({unread_chat})")

    def network_tick() -> None:
        nonlocal network_future, network_callback, next_poll, next_chat_poll
        if closing:
            return
        if network_future is not None and network_future.done():
            try:
                result = network_future.result()
            except (OSError, RuntimeError, ValueError) as error:
                result = error
            callback = network_callback
            network_future = None
            callback(result)
        if network_future is None:
            if pending_actions:
                operation, network_callback = pending_actions.popleft()
                network_future = executor.submit(operation)
            elif board_ip and not legacy_mode and time.monotonic() >= next_poll:
                next_poll = time.monotonic() + 0.5
                network_callback = poll_result
                network_future = executor.submit(link.poll)
            elif (board_ip and not legacy_mode and session.state == "ACTIVE" and
                  time.monotonic() >= next_chat_poll):
                next_chat_poll = time.monotonic() + 0.25
                network_callback = chat_poll_result
                network_future = executor.submit(
                    lambda: link.poll_chat(session.call_id)
                )
            elif not board_ip and not board_announcements.empty():
                try:
                    announced = board_announcements.get_nowait()
                except queue.Empty:
                    announced = None
                if announced:
                    queue_action(lambda: register_board(announced), board_connected)
            elif not board_ip and time.monotonic() >= next_poll:
                next_poll = time.monotonic() + 5
                network_callback = discovered
                network_future = executor.submit(
                    lambda: discover_board(args.discovery_port, 1, args.control_port)
                )

    def open_dialpad() -> None:
        nonlocal board_ip
        saved_file = Path(__file__).with_name("saved_ips.json")
        try:
            saved_ips = [str(ipaddress.IPv4Address(value)) for value in
                         json.loads(saved_file.read_text(encoding="utf-8"))]
        except FileNotFoundError:
            saved_ips = []
        except (OSError, ValueError, TypeError) as error:
            show_error(f"Could not load saved IPs: {error}")
            return
        dialog = QDialog(window)
        dialog.setWindowFlags(Qt.WindowType.Widget)
        dialog.setWindowTitle("Enter IP address")
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setModal(True)
        dialog.setFixedWidth(340)
        dialog_layout = QVBoxLayout(dialog)
        dialog_title = QLabel("Enter IP address")
        dialog_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dialog_title.setStyleSheet("font-size: 20px; font-weight: bold;")
        dialog_layout.addWidget(dialog_title)
        number_input = QLineEdit(board_ip)
        number_input.setInputMethodHints(Qt.InputMethodHint.ImhFormattedNumbersOnly)
        number_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        number_input.setStyleSheet("font-size: 21px; padding: 9px;")
        dialog_layout.addWidget(number_input)
        saved_dropdown = QComboBox()
        saved_dropdown.addItems(saved_ips)
        saved_dropdown.setVisible(bool(saved_ips))
        saved_dropdown.currentTextChanged.connect(number_input.setText)
        dialog_layout.addWidget(saved_dropdown)
        keypad = QGridLayout()
        for index, digit in enumerate(("1", "2", "3", "4", "5", "6",
                                       "7", "8", "9", "0", ".")):
            key = QPushButton(digit)
            key.setMinimumHeight(34)
            key.clicked.connect(lambda _checked=False, value=digit:
                                number_input.insert(value))
            keypad.addWidget(key, index // 3, index % 3)
        backspace = QPushButton("Backspace")
        backspace.setMinimumHeight(34)
        backspace.clicked.connect(number_input.backspace)
        keypad.addWidget(backspace, 3, 2)
        dialog_layout.addLayout(keypad)
        save_button = QPushButton("Save IP")
        connect_button = QPushButton("Connect")
        dialog_layout.addWidget(save_button)
        dialog_layout.addWidget(connect_button)
        dialog_layout.addWidget(QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel))
        dialog_layout.itemAt(dialog_layout.count() - 1).widget().rejected.connect(dialog.reject)

        def save_ip() -> None:
            try:
                value = str(ipaddress.IPv4Address(number_input.text().strip()))
            except ipaddress.AddressValueError:
                show_error("Enter a valid IPv4 address")
                return
            if value not in saved_ips:
                try:
                    temporary = saved_file.with_suffix(".tmp")
                    temporary.write_text(json.dumps(saved_ips + [value], indent=2) + "\n",
                                         encoding="utf-8")
                    temporary.replace(saved_file)
                except OSError as error:
                    show_error(f"Could not save IP: {error}")
                    return
                saved_ips.append(value)
                saved_dropdown.addItem(value)
                saved_dropdown.setVisible(True)

        def connect_board() -> None:
            nonlocal board_ip
            try:
                value = str(ipaddress.IPv4Address(number_input.text().strip()))
            except ipaddress.AddressValueError as error:
                show_error(str(error))
                return
            queue_action(lambda: register_board(value), board_connected)
            dialog.accept()

        save_button.clicked.connect(save_ip)
        connect_button.clicked.connect(connect_board)
        number_input.returnPressed.connect(connect_board)
        number_input.setFocus()
        dialog.adjustSize()
        dialog.show()
        app.processEvents()
        dialog.move((window.width() - dialog.width()) // 2,
                (window.height() - dialog.height()) // 2)
        dialog.exec()

    def select_camera() -> None:
        try:
            result = subprocess.run(
                ["v4l2-ctl", "--list-devices"],
                capture_output=True, text=True, check=True,
            )
        except (OSError, subprocess.SubprocessError) as error:
            show_dialog("Camera devices", f"Could not list camera devices:\n{error}")
            return

        devices = []
        last_group = []
        current_group = []
        for line in result.stdout.splitlines():
            stripped = line.strip()
            if not line[:1].isspace() and stripped.endswith(":"):
                if current_group:
                    last_group = current_group
                current_group = []
            elif stripped.startswith("/dev/video"):
                current_group.append(stripped)
                devices.append(stripped)
        if current_group:
            last_group = current_group
        devices = list(dict.fromkeys(devices))
        default_camera = last_group[0] if last_group else "/dev/video0"

        dialog = QDialog(window)
        dialog.setWindowFlags(Qt.WindowType.Widget)
        dialog.setWindowTitle("Select camera device")
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setModal(True)
        dialog.setMinimumSize(540, 380)
        dialog_layout = QVBoxLayout(dialog)
        output = QTextEdit()
        output.setReadOnly(True)
        output.setPlainText(result.stdout.rstrip())
        output.setStyleSheet(
            "font-family: monospace; background: #111827; color: #e5e7eb;"
        )
        dialog_layout.addWidget(output)
        dialog_layout.addWidget(QLabel("Select a video device:"))
        device_list = QListWidget()
        device_list.addItems(devices)
        if devices:
            device_list.setCurrentRow(
                devices.index(args.camera) if args.camera in devices else
                devices.index(default_camera) if default_camera in devices else 0
            )
        dialog_layout.addWidget(device_list)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        dialog_layout.addWidget(buttons)

        if dialog.exec() != QDialog.DialogCode.Accepted or not device_list.currentItem():
            return

        selected = device_list.currentItem().text()
        if show_dialog("Confirm camera device",
                       f"Select {selected} as the camera device?", True):
            args.camera = selected
            camera_input.setText(selected)

    def close() -> None:
        nonlocal closing
        if closing:
            return
        closing = True
        close_incoming()
        pending_actions.clear()
        # Complete already-issued commands before ending the current session.
        try:
            if board_ip:
                def final_hangup():
                    try:
                        response = send_control(board_ip, args.control_port, "STOP", timeout=5)
                        if response != "OK STOPPED":
                            raise RuntimeError(response)
                    except (OSError, RuntimeError) as error:
                        LOGGER.error("Exit hangup failed: %s", error)
                executor.submit(final_hangup).result()
        finally:
            executor.shutdown(wait=True, cancel_futures=False)
            # Keep sending complete frames until the board has stopped its decoder.
            stop_media()

    def register_board(address: str) -> str:
        host_ip = local_ip(address, args.control_port)
        response = send_control(address, args.control_port, f"SET_IP;ip={host_ip}", timeout=5)
        if not response.startswith("OK"):
            raise RuntimeError(response)
        return address

    def board_connected(result) -> None:
        nonlocal board_ip, link, legacy_mode, last_contact
        if isinstance(result, Exception):
            status_text.setText(f"Board offline: {result}")
            LOGGER.error("Board offline: %s", result)
            return
        board_ip = result
        board_input.setText(board_ip)
        link = CallLink(board_ip, args.control_port)
        legacy_mode = False
        last_contact = time.monotonic()
        LOGGER.info("Board connected at %s; IP ready for rendering", board_ip)
        status_text.setText(f"Connected to {board_ip}; ready for rendering")
        update_controls()

    def discovered(result) -> None:
        if isinstance(result, Exception):
            status_text.setText("No board discovered; enter its IP in Dialpad")
        else:
            queue_action(lambda: register_board(result), board_connected)

    start_button.clicked.connect(start)
    stop_button.clicked.connect(stop)
    dialpad_button.clicked.connect(open_dialpad)
    camera_button.clicked.connect(select_camera)
    chat_button.clicked.connect(lambda: set_chat_visible(not chat_open))
    chat_close.clicked.connect(lambda: set_chat_visible(False))
    chat_send.clicked.connect(send_chat)
    chat_input.returnPressed.connect(send_chat)
    exit_button.clicked.connect(app.quit)
    timer = QTimer(window)

    def update_video() -> None:
        nonlocal rx_restart_pending
        if ending or closing:
            return
        if call_started and tx_gst_pipeline is not None:
            message = tx_gst_pipeline.get_bus().pop_filtered(
                gst.MessageType.ERROR | gst.MessageType.EOS)
            if message is not None:
                if message.type == gst.MessageType.ERROR:
                    error, debug = message.parse_error()
                    fail_call(f"Host transmit pipeline: {error} ({debug})")
                else:
                    fail_call("Host transmit pipeline ended")
                return
        if call_started and rx_gst_pipeline is not None:
            message = rx_gst_pipeline.get_bus().pop_filtered(
                gst.MessageType.ERROR | gst.MessageType.EOS)
            if message is not None:
                if message.type == gst.MessageType.ERROR:
                    error, debug = message.parse_error()
                    LOGGER.error("Host receive pipeline: %s (%s)", error, debug)
                    if not rx_restart_pending:
                        rx_restart_pending = True
                        failed_pipeline = rx_gst_pipeline
                        QTimer.singleShot(100, lambda: restart_rx_pipeline(failed_pipeline))
                else:
                    fail_call("Host receive pipeline ended")
                return
        with frame_lock:
            frame = latest_frame
            self_frame = latest_self_frame
        if not call_started or frame is None:
            reset_video()
            return
        if frame is not None:
            image = QImage(frame, 640, 360, QImage.Format.Format_RGB888)
            video.setPixmap(QPixmap.fromImage(image.copy()).scaledToHeight(
                video.height(),
                Qt.TransformationMode.FastTransformation,
            ))
        if self_view_enabled and self_frame is not None:
            image = QImage(self_frame, 320, 180, QImage.Format.Format_RGB888)
            self_view.setPixmap(QPixmap.fromImage(image.copy()))

    timer.timeout.connect(update_video)
    timer.start(40)
    control_timer = QTimer(window)
    control_timer.timeout.connect(network_tick)
    control_timer.start(100)

    def receive_board_announcements() -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("0.0.0.0", args.discovery_port))
            listener.settimeout(0.5)
            while not closing:
                try:
                    payload, source = listener.recvfrom(128)
                except socket.timeout:
                    continue
                text = payload.decode("ascii", errors="ignore").strip()
                if not text.startswith("CALL_INVITE;ip="):
                    continue
                announced = text.split("=", 1)[1]
                try:
                    if str(ipaddress.IPv4Address(announced)) != source[0]:
                        continue
                except ipaddress.AddressValueError:
                    continue
                LOGGER.info("Received board announcement from %s", announced)
                listener.sendto(b"CALL_INVITE_ACK", source)
                board_announcements.put(announced)
        except OSError as error:
            LOGGER.warning("Board announcement listener unavailable: %s", error)
        finally:
            listener.close()

    threading.Thread(target=receive_board_announcements,
                     name="board_discovery", daemon=True).start()
    if board_ip:
        queue_action(lambda: register_board(board_ip), board_connected)
    else:
        queue_action(lambda: discover_board(args.discovery_port, 3, args.control_port), discovered)
    window.showFullScreen()
    QTimer.singleShot(
        0,
        lambda: self_view.move(
            video_surface.width() - self_view.width() - 12,
            video_surface.height() - self_view.height() - 12,
        ),
    )
    app.aboutToQuit.connect(close)
    return app.exec()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--board-ip",
                        help="Board IPv4 address used for host TX; discovered if omitted")
    parser.add_argument("--camera",
                        help="Host V4L2 camera device")
    parser.add_argument("--width", type=int, default=640,
                        help="Encoded video width (default: 1280)")
    parser.add_argument("--height", type=int, default=360,
                        help="Encoded video height (default: 360)")
    parser.add_argument("--fps", type=int, default=15,
                        help="Encoded video frame rate (default: 15)")
    parser.add_argument("--bitrate", type=int, default=500_000,
                        help="Host TX bitrate in bits/s, CBR (default: 500000)")
    parser.add_argument("--host-rx-port", type=int, default=5001,
                        help="Port receiving board RTP TX (default: 5001)")
    parser.add_argument("--board-rx-port", type=int, default=5000,
                        help="Board port receiving host RTP TX (default: 5000)")
    parser.add_argument("--control-port", type=int, default=6000,
                        help="TCP control port (default: 6000)")
    parser.add_argument("--discovery-port", type=int, default=6001,
                        help="UDP discovery port (default: 6001)")
    parser.add_argument("--sl", action="store_true",
                        help="Launch the native video-call UI")
    parser.add_argument("--self-view", action="store_true",
                        help="Show the local camera self view (default: disabled)")
    parser.add_argument("--log-level", choices=("off", "error", "info", "debug"),
                        default="off", help="Enable Python logs (default: off)")
    args = parser.parse_args()
    os.environ.setdefault("LANG", "C.UTF-8")
    os.environ.setdefault("LC_ALL", "C.UTF-8")
    args.camera = args.camera or discover_camera()
    configure_logging(args.log_level)

    if shutil.which("gst-launch-1.0") is None:
        LOGGER.error("gst-launch-1.0 was not found in PATH")
        return 1

    board_ip = args.board_ip
    if not args.sl:
        try:
            LOGGER.info("broadcasting CALL_DISCOVER on port %s", args.discovery_port)
            discovered_ip = discover_board(args.discovery_port, 3, args.control_port)
            board_ip = discovered_ip if board_ip is None else board_ip
            LOGGER.info("board found at %s", board_ip)
        except (OSError, RuntimeError) as error:
            if board_ip is None:
                LOGGER.error("board discovery failed: %s", error)
                return 1
            LOGGER.info("discovery unavailable (%s); using configured board %s",
                        error, board_ip)
    board_ip = board_ip or ""

    if args.sl:
        os.environ.setdefault("XDG_RUNTIME_DIR", "/var/run/user/0")
        os.environ.setdefault("WAYLAND_DISPLAY", "wayland-1")
        os.environ.setdefault("QT_QPA_PLATFORM", "wayland")
        return run_ui(args, board_ip)

    processes: list[subprocess.Popen[bytes]] = []

    try:
        response = send_control(board_ip, args.control_port, "CALL_STATUS")
        if response.startswith("CALL "):
            print("This board requires call-acceptance popups. Relaunch with --sl.", file=sys.stderr)
            return 1
    except (OSError, RuntimeError) as error:
        print(f"Could not query board call mode: {error}", file=sys.stderr)
        return 1

    rx_pipeline = build_rx_pipeline(args.host_rx_port)
    tx_pipeline = build_tx_pipeline(args.camera, board_ip, args.board_rx_port,
                                   args.width, args.height, args.fps, args.bitrate)

    def stop_processes(signum, frame):
        del signum, frame
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        processes.clear()

    signal.signal(signal.SIGINT, stop_processes)
    signal.signal(signal.SIGTERM, stop_processes)

    try:
        while True:
            command = input("rtp_call> ").strip().lower()
            if command in ("start", "stop", "quit"):
                if command == "start":
                    host_ip = local_ip(board_ip, args.control_port)
                    ip_response = send_control(
                        board_ip, args.control_port, f"SET_IP;ip={host_ip}"
                    )
                    LOGGER.info("TCP control: %s", ip_response)
                    if not ip_response.startswith("OK"):
                        continue
                response = send_control(board_ip, args.control_port, command.upper())
                LOGGER.info("TCP control: %s", response)
                if command == "start" and response.startswith("OK"):
                    if not processes:
                        processes.append(subprocess.Popen(rx_pipeline))
                        processes.append(subprocess.Popen(tx_pipeline))
                elif command in ("stop", "quit"):
                    stop_processes(None, None)
                    if command == "quit":
                        break
            elif command in ("help", ""):
                LOGGER.info("commands: start, stop, quit")
            else:
                LOGGER.error("unknown command: use start, stop, or quit")
        return_code = 0
    except (EOFError, KeyboardInterrupt, OSError, RuntimeError) as error:
        LOGGER.error("stopping: %s", error)
        return_code = 0
    finally:
        try:
            send_control(board_ip, args.control_port, "QUIT")
        except (OSError, RuntimeError) as error:
            LOGGER.error("Console exit hangup failed: %s", error)
        finally:
            stop_processes(None, None)

    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
