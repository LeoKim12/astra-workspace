#!/usr/bin/env python3
"""
SL2619 Audio Pipeline & 4-Language Translator GUI
(PyQt6, 800x480 Full-Touch for Waveshare 7" DSI LCD).

Page 1 — Audio Test (reproduces SR200 ui_audio_test.c):
  - Header with Translator > page switcher & live Mode Badge
  - Card 1: MIC L / MIC R dBFS bars + Torq/DMIC/I2S2/RX/TX/AI-VAD status
  - Card 2: 3x2 Mode buttons (1kHz Tone, Mic Monitor, Record 5s, Play Rec, Passthrough, STOP)
  - Card 3: Speaker Volume (- / slider / +)
  - Card 4: DSP Controls (1x / 4x / 16x / 32x Mic Gain, NNNR, VAD toggles)

Page 2 — 4-Language Offline Speech-to-Speech Translator (KO <-> EN / JA / ZH):
  - Half-Duplex: DMIC + Torq NNNR3/AI-VAD -> SenseVoice STT -> Qwen3 Torq NPU -> TTS -> I2S2
  - Language pair buttons (KO<->EN, KO<->JA, KO<->ZH) + AUTO/fixed direction toggle
  - Large Source & Live-Streamed Translation cards with Noto Sans CJK fonts
  - Auto Listen (AI-VAD endpointing), Tap to Talk (manual), Replay, NNNR, Volume +/-
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from torq_audio_npu import ensure_torq_dmabuf_flags

ensure_torq_dmabuf_flags()

from audio_pipeline import AudioMode, SL2619AudioPipeline
from translator_controller import TranslatorController, TranslatorState


MODE_COLORS = {
    AudioMode.IDLE: "#475569",
    AudioMode.TONE: "#2563eb",
    AudioMode.MIC_MONITOR: "#0d9488",
    AudioMode.RECORD: "#dc2626",
    AudioMode.PLAYBACK: "#16a34a",
    AudioMode.PASSTHROUGH: "#d97706",
}

TR_STATE_COLORS = {
    TranslatorState.IDLE: "#475569",
    TranslatorState.LOADING: "#7c3aed",
    TranslatorState.LISTENING: "#0d9488",
    TranslatorState.RECORDING: "#dc2626",
    TranslatorState.STT: "#d97706",
    TranslatorState.TRANSLATING: "#0284c7",
    TranslatorState.TTS: "#9333ea",
    TranslatorState.PLAYING: "#16a34a",
    TranslatorState.ERROR: "#b91c1c",
}


class AudioTestWindow(QMainWindow):
    def __init__(self, pipeline: SL2619AudioPipeline, fullscreen: bool = True) -> None:
        super().__init__()
        self.pipeline = pipeline
        self.translator = TranslatorController(pipeline)

        self.setWindowTitle("SL2619 Audio & 4-Lang Translator")
        self.setFixedSize(800, 480)
        self.setStyleSheet("QMainWindow, QWidget { background-color: #0f172a; color: #f8fafc; }")

        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)

        self.audio_page = self._build_audio_test_page()
        self.translator_page = self._build_translator_page()
        self.stack.addWidget(self.audio_page)
        self.stack.addWidget(self.translator_page)
        self.stack.setCurrentWidget(self.audio_page)

        # Style caches to avoid redundant 20 Hz setStyleSheet() calls
        self._last_gain: int | None = None
        self._last_nr: bool | None = None
        self._last_vad: bool | None = None
        self._last_mode: AudioMode | None = None

        self._last_tr_state: TranslatorState | None = None
        self._last_tr_pair: str | None = None
        self._last_tr_dir: str | None = None
        self._last_tr_mode: str | None = None
        self._last_tr_nr: bool | None = None
        self._last_tr_vad_speech: bool | None = None
        self._last_tr_has_replay: bool | None = None

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._refresh_ui)
        self.timer.start(50)  # 20 Hz refresh

        if fullscreen:
            self.showFullScreen()
        else:
            self.show()

    @staticmethod
    def _make_card() -> QFrame:
        card = QFrame()
        card.setStyleSheet(
            "QFrame { background-color: #1e293b; border: 1px solid #334155; border-radius: 12px; }"
            "QLabel { background-color: transparent; border: none; }"
        )
        return card

    def _open_translator_page(self) -> None:
        self.pipeline.stop()
        self.stack.setCurrentWidget(self.translator_page)
        self.translator.ensure_models_async()

    def _open_audio_page(self) -> None:
        self.translator.stop_session()
        self.stack.setCurrentWidget(self.audio_page)

    def _make_exit_btn(self) -> QPushButton:
        btn = QPushButton("✕")
        btn.setFixedSize(44, 42)
        btn.setStyleSheet(
            "QPushButton { background-color: #7f1d1d; color: #fecaca; border-radius: 10px; "
            "font-size: 16px; font-weight: bold; border: none; }"
            "QPushButton:pressed { background-color: #991b1b; }"
        )
        btn.clicked.connect(self.close)
        return btn

    # ------------------------------------------------------------------
    # Page 1: Audio Test (SR200 ui_audio_test.c layout)
    # ------------------------------------------------------------------
    def _build_audio_test_page(self) -> QWidget:
        root = QWidget()
        vbox = QVBoxLayout(root)
        vbox.setContentsMargins(16, 10, 16, 10)
        vbox.setSpacing(10)

        # ---- Header ----
        hdr = QHBoxLayout()
        hdr.setSpacing(12)

        btn_trans = QPushButton("Translator >")
        btn_trans.setFixedSize(128, 42)
        btn_trans.setStyleSheet(
            "QPushButton { background-color: #0284c7; color: #f8fafc; border-radius: 10px; "
            "font-size: 14px; font-weight: bold; border: none; }"
            "QPushButton:pressed { background-color: #0369a1; }"
        )
        btn_trans.clicked.connect(self._open_translator_page)
        hdr.addWidget(btn_trans)

        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        lbl_title = QLabel("SL2619 Audio Pipeline Test")
        lbl_title.setFont(QFont("Sans Serif", 17, QFont.Weight.Bold))
        lbl_title.setStyleSheet("color: #f8fafc;")
        lbl_sub = QLabel("16 kHz / 2-DMIC -> Torq NPU (NNNR3 + AI-VAD) -> 48 kHz I2S2 -> MAX98357A")
        lbl_sub.setStyleSheet("color: #94a3b8; font-size: 11px;")
        title_box.addWidget(lbl_title)
        title_box.addWidget(lbl_sub)
        hdr.addLayout(title_box, 1)

        self.mode_badge = QLabel("IDLE")
        self.mode_badge.setFixedSize(148, 40)
        self.mode_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mode_badge.setStyleSheet(
            "background-color: #475569; color: white; border-radius: 20px; "
            "font-size: 14px; font-weight: bold;"
        )
        hdr.addWidget(self.mode_badge)
        hdr.addWidget(self._make_exit_btn())
        vbox.addLayout(hdr)

        # ---- Card 1: Mic Level Meter & HW Status ----
        meter_card = self._make_card()
        m_lay = QVBoxLayout(meter_card)
        m_lay.setContentsMargins(12, 8, 12, 8)
        m_lay.setSpacing(6)

        self.bar_l, self.lbl_dbfs_l = self._make_meter_row(m_lay, "MIC L", "#22c55e")
        self.bar_r, self.lbl_dbfs_r = self._make_meter_row(m_lay, "MIC R", "#38bdf8")

        self.lbl_hw_info = QLabel("IN:--  OUT:--  |  RX:0 TX:0")
        self.lbl_hw_info.setStyleSheet("color: #cbd5e1; font-size: 12px;")
        m_lay.addWidget(self.lbl_hw_info)

        self.lbl_rec_info = QLabel("Rec: 0.0 / 5.0 s   Play: 0.0 s   DSP: 0 fr")
        self.lbl_rec_info.setStyleSheet("color: #38bdf8; font-size: 12px;")
        m_lay.addWidget(self.lbl_rec_info)
        vbox.addWidget(meter_card)

        # ---- Card 2: Test Mode Buttons (3x2 grid) ----
        ctrl_card = self._make_card()
        c_lay = QGridLayout(ctrl_card)
        c_lay.setContentsMargins(10, 10, 10, 10)
        c_lay.setSpacing(10)

        buttons = [
            ("1kHz Tone", "#2563eb", AudioMode.TONE, 0, 0),
            ("Mic Monitor", "#0d9488", AudioMode.MIC_MONITOR, 0, 1),
            ("Record (5s)", "#dc2626", AudioMode.RECORD, 0, 2),
            ("Play Rec", "#16a34a", AudioMode.PLAYBACK, 1, 0),
            ("Passthrough", "#d97706", AudioMode.PASSTHROUGH, 1, 1),
            ("STOP", "#475569", AudioMode.IDLE, 1, 2),
        ]
        for text, color, mode, r, c in buttons:
            btn = QPushButton(text)
            btn.setFixedHeight(52)
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {color}; color: white; border-radius: 10px; "
                f"font-size: 16px; font-weight: bold; border: none; }}"
                f"QPushButton:pressed {{ background-color: #1e293b; border: 2px solid {color}; }}"
            )
            btn.clicked.connect(lambda _checked=False, m=mode: self._on_mode_clicked(m))
            c_lay.addWidget(btn, r, c)
        vbox.addWidget(ctrl_card)

        # ---- Bottom Row: Card 3 (Volume) + Card 4 (DSP Gain / NNNR / VAD) ----
        bot = QHBoxLayout()
        bot.setSpacing(10)

        vol_card = self._make_card()
        vol_card.setFixedWidth(330)
        v_lay = QVBoxLayout(vol_card)
        v_lay.setContentsMargins(12, 8, 12, 8)
        v_lay.setSpacing(6)

        self.lbl_vol = QLabel("Vol: 60%")
        self.lbl_vol.setStyleSheet("color: #f8fafc; font-size: 13px; font-weight: bold;")
        v_lay.addWidget(self.lbl_vol)

        v_row = QHBoxLayout()
        v_row.setSpacing(8)
        btn_vdown = QPushButton("-")
        btn_vdown.setFixedSize(44, 36)
        btn_vdown.setStyleSheet(
            "QPushButton { background-color: #334155; color: white; border-radius: 8px; "
            "font-size: 18px; font-weight: bold; border: none; }"
        )
        btn_vdown.clicked.connect(lambda: self._step_vol(-10))
        v_row.addWidget(btn_vdown)

        self.slider_vol = QSlider(Qt.Orientation.Horizontal)
        self.slider_vol.setRange(0, 100)
        self.slider_vol.setValue(60)
        self.slider_vol.setStyleSheet(
            "QSlider::groove:horizontal { height: 10px; background: #0f172a; border-radius: 5px; }"
            "QSlider::handle:horizontal { width: 22px; height: 22px; margin: -6px 0; "
            "background: #38bdf8; border-radius: 11px; }"
            "QSlider::sub-page:horizontal { background: #0284c7; border-radius: 5px; }"
        )
        self.slider_vol.valueChanged.connect(self.pipeline.set_volume)
        v_row.addWidget(self.slider_vol, 1)

        btn_vup = QPushButton("+")
        btn_vup.setFixedSize(44, 36)
        btn_vup.setStyleSheet(btn_vdown.styleSheet())
        btn_vup.clicked.connect(lambda: self._step_vol(10))
        v_row.addWidget(btn_vup)
        v_lay.addLayout(v_row)
        bot.addWidget(vol_card)

        dsp_card = self._make_card()
        d_lay = QVBoxLayout(dsp_card)
        d_lay.setContentsMargins(12, 8, 12, 8)
        d_lay.setSpacing(6)

        lbl_dsp = QLabel("Torq NPU DSP: Mic Gain / NNNR / AI-VAD")
        lbl_dsp.setStyleSheet("color: #f8fafc; font-size: 13px; font-weight: bold;")
        d_lay.addWidget(lbl_dsp)

        d_row = QHBoxLayout()
        d_row.setSpacing(6)
        self.gain_btns: dict[int, QPushButton] = {}
        for mult in (1, 4, 16, 32):
            b = QPushButton(f"{mult}x")
            b.setFixedHeight(36)
            b.clicked.connect(lambda _c=False, m=mult: self.pipeline.set_mic_gain(m))
            self.gain_btns[mult] = b
            d_row.addWidget(b)

        self.btn_nr = QPushButton("NNNR")
        self.btn_nr.setFixedHeight(36)
        self.btn_nr.clicked.connect(lambda: self.pipeline.toggle_nr())
        d_row.addWidget(self.btn_nr)

        self.btn_vad = QPushButton("VAD")
        self.btn_vad.setFixedHeight(36)
        self.btn_vad.clicked.connect(lambda: self.pipeline.toggle_vad())
        d_row.addWidget(self.btn_vad)

        d_lay.addLayout(d_row)
        bot.addWidget(dsp_card, 1)

        vbox.addLayout(bot)
        return root

    @staticmethod
    def _make_meter_row(
        parent_layout: QVBoxLayout, name: str, bar_color: str
    ) -> tuple[QProgressBar, QLabel]:
        row = QHBoxLayout()
        row.setSpacing(8)
        lbl = QLabel(name)
        lbl.setFixedWidth(52)
        lbl.setStyleSheet("color: #e2e8f0; font-size: 13px; font-weight: bold;")
        row.addWidget(lbl)

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setTextVisible(False)
        bar.setFixedHeight(20)
        bar.setStyleSheet(
            "QProgressBar { background-color: #0f172a; border: none; border-radius: 6px; }"
            f"QProgressBar::chunk {{ background-color: {bar_color}; border-radius: 6px; }}"
        )
        row.addWidget(bar, 1)

        dbfs = QLabel("-96 dBFS")
        dbfs.setFixedWidth(74)
        dbfs.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        dbfs.setStyleSheet("color: #94a3b8; font-size: 13px; font-family: monospace;")
        row.addWidget(dbfs)
        parent_layout.addLayout(row)
        return bar, dbfs

    # ------------------------------------------------------------------
    # Page 2: 4-Language Offline Translator (800x480 Touch)
    # ------------------------------------------------------------------
    def _build_translator_page(self) -> QWidget:
        page = QWidget()
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(14, 10, 14, 10)
        vbox.setSpacing(10)

        # ---- Header Row ----
        hdr = QHBoxLayout()
        hdr.setSpacing(8)

        btn_back = QPushButton("< Audio")
        btn_back.setFixedSize(94, 42)
        btn_back.setStyleSheet(
            "QPushButton { background-color: #334155; color: #f8fafc; border-radius: 10px; "
            "font-size: 14px; font-weight: bold; border: none; }"
            "QPushButton:pressed { background-color: #475569; }"
        )
        btn_back.clicked.connect(self._open_audio_page)
        hdr.addWidget(btn_back)

        self.pair_btns: dict[str, QPushButton] = {}
        for pair, label in (("ko-en", "KO↔EN"), ("ko-ja", "KO↔JA"), ("ko-zh", "KO↔ZH")):
            b = QPushButton(label)
            b.setFixedSize(86, 42)
            b.clicked.connect(lambda _c=False, p=pair: self.translator.set_pair(p))
            self.pair_btns[pair] = b
            hdr.addWidget(b)

        self.btn_dir = QPushButton("AUTO")
        self.btn_dir.setFixedSize(86, 42)
        self.btn_dir.setStyleSheet(
            "QPushButton { background-color: #0d9488; color: white; border-radius: 10px; "
            "font-size: 13px; font-weight: bold; border: none; }"
            "QPushButton:pressed { background-color: #0f766e; }"
        )
        self.btn_dir.clicked.connect(lambda: self.translator.cycle_direction())
        hdr.addWidget(self.btn_dir)

        hdr.addStretch(1)

        self.tr_badge = QLabel("IDLE")
        self.tr_badge.setFixedSize(128, 42)
        self.tr_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tr_badge.setStyleSheet(
            "background-color: #475569; color: white; border-radius: 21px; "
            "font-size: 13px; font-weight: bold;"
        )
        hdr.addWidget(self.tr_badge)
        hdr.addWidget(self._make_exit_btn())
        vbox.addLayout(hdr)

        # ---- Source Speech Card ----
        src_card = self._make_card()
        src_card.setFixedHeight(152)
        s_lay = QVBoxLayout(src_card)
        s_lay.setContentsMargins(14, 10, 14, 10)
        s_lay.setSpacing(6)

        s_hdr = QHBoxLayout()
        s_hdr.setSpacing(10)
        self.lbl_src_tag = QLabel("SPEECH [KO]")
        self.lbl_src_tag.setStyleSheet("color: #94a3b8; font-size: 12px; font-weight: bold;")
        s_hdr.addWidget(self.lbl_src_tag)

        self.lbl_tr_vad = QLabel("quiet (0.00)")
        self.lbl_tr_vad.setFixedWidth(120)
        self.lbl_tr_vad.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_tr_vad.setStyleSheet(
            "background-color: #334155; color: #cbd5e1; border-radius: 8px; "
            "font-size: 11px; font-weight: bold; padding: 2px 6px;"
        )
        s_hdr.addWidget(self.lbl_tr_vad)

        self.tr_level_bar = QProgressBar()
        self.tr_level_bar.setRange(0, 100)
        self.tr_level_bar.setValue(0)
        self.tr_level_bar.setTextVisible(False)
        self.tr_level_bar.setFixedHeight(10)
        self.tr_level_bar.setStyleSheet(
            "QProgressBar { background-color: #0f172a; border: none; border-radius: 5px; }"
            "QProgressBar::chunk { background-color: #22c55e; border-radius: 5px; }"
        )
        s_hdr.addWidget(self.tr_level_bar, 1)
        s_lay.addLayout(s_hdr)

        self.lbl_src_text = QLabel("Tap Auto Listen or Tap to Talk to begin.")
        self.lbl_src_text.setWordWrap(True)
        self.lbl_src_text.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_src_text.setStyleSheet("color: #f8fafc; font-size: 20px;")
        s_lay.addWidget(self.lbl_src_text, 1)
        vbox.addWidget(src_card)

        # ---- Translation Output Card ----
        tgt_card = self._make_card()
        t_lay = QVBoxLayout(tgt_card)
        t_lay.setContentsMargins(14, 10, 14, 10)
        t_lay.setSpacing(6)

        t_hdr = QHBoxLayout()
        t_hdr.setSpacing(10)
        self.lbl_tgt_tag = QLabel("TRANSLATION [EN]")
        self.lbl_tgt_tag.setStyleSheet("color: #38bdf8; font-size: 12px; font-weight: bold;")
        t_hdr.addWidget(self.lbl_tgt_tag)
        t_hdr.addStretch(1)

        self.lbl_tr_metrics = QLabel("Torq NPU Ready")
        self.lbl_tr_metrics.setStyleSheet("color: #94a3b8; font-size: 11px;")
        t_hdr.addWidget(self.lbl_tr_metrics)
        t_lay.addLayout(t_hdr)

        self.lbl_tgt_text = QLabel("")
        self.lbl_tgt_text.setWordWrap(True)
        self.lbl_tgt_text.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_tgt_text.setStyleSheet("color: #38bdf8; font-size: 22px; font-weight: bold;")
        t_lay.addWidget(self.lbl_tgt_text, 1)

        self.lbl_tr_status = QLabel("")
        self.lbl_tr_status.setStyleSheet("color: #cbd5e1; font-size: 12px;")
        t_lay.addWidget(self.lbl_tr_status)
        vbox.addWidget(tgt_card, 1)

        # ---- Bottom Control Bar ----
        bar = QHBoxLayout()
        bar.setSpacing(8)

        self.btn_auto = QPushButton("Auto Listen")
        self.btn_auto.setFixedHeight(58)
        self.btn_auto.clicked.connect(self._on_auto_clicked)
        bar.addWidget(self.btn_auto, 2)

        self.btn_talk = QPushButton("Tap to Talk")
        self.btn_talk.setFixedHeight(58)
        self.btn_talk.clicked.connect(self._on_talk_clicked)
        bar.addWidget(self.btn_talk, 2)

        self.btn_replay = QPushButton("Replay")
        self.btn_replay.setFixedSize(96, 58)
        self.btn_replay.clicked.connect(self.translator.replay_last)
        bar.addWidget(self.btn_replay)

        self.btn_tr_nr = QPushButton("NNNR")
        self.btn_tr_nr.setFixedSize(82, 58)
        self.btn_tr_nr.clicked.connect(lambda: self.translator.toggle_nr())
        bar.addWidget(self.btn_tr_nr)

        # Compact speaker volume controls
        vol_box = QHBoxLayout()
        vol_box.setSpacing(4)
        btn_vd = QPushButton("-")
        btn_vd.setFixedSize(40, 58)
        btn_vd.setStyleSheet(
            "QPushButton { background-color: #334155; color: white; border-radius: 10px; "
            "font-size: 20px; font-weight: bold; border: none; }"
        )
        btn_vd.clicked.connect(lambda: self._step_vol(-10))
        vol_box.addWidget(btn_vd)

        self.lbl_tr_vol = QLabel("60%")
        self.lbl_tr_vol.setFixedWidth(44)
        self.lbl_tr_vol.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_tr_vol.setStyleSheet("color: #f8fafc; font-size: 13px; font-weight: bold;")
        vol_box.addWidget(self.lbl_tr_vol)

        btn_vu = QPushButton("+")
        btn_vu.setFixedSize(40, 58)
        btn_vu.setStyleSheet(btn_vd.styleSheet())
        btn_vu.clicked.connect(lambda: self._step_vol(10))
        vol_box.addWidget(btn_vu)
        bar.addLayout(vol_box)

        vbox.addLayout(bar)
        return page

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _on_mode_clicked(self, mode: AudioMode) -> None:
        if mode == AudioMode.IDLE:
            self.pipeline.stop()
        else:
            self.pipeline.start_mode(mode)

    def _on_auto_clicked(self) -> None:
        st = self.translator.get_status()
        if st.mode == "auto_vad":
            self.translator.stop_session()
        else:
            self.translator.start_auto_vad()

    def _on_talk_clicked(self) -> None:
        st = self.translator.get_status()
        if st.mode == "manual" and st.state == TranslatorState.RECORDING:
            self.translator.finish_manual_record()
        elif st.mode == "manual":
            self.translator.stop_session()
        else:
            self.translator.start_manual_record()

    def _step_vol(self, delta: int) -> None:
        nxt = max(0, min(100, self.pipeline.get_status().volume + delta))
        self.pipeline.set_volume(nxt)
        self.slider_vol.blockSignals(True)
        self.slider_vol.setValue(nxt)
        self.slider_vol.blockSignals(False)

    # ------------------------------------------------------------------
    # 20 Hz UI Refresh
    # ------------------------------------------------------------------
    def _refresh_ui(self) -> None:
        if self.stack.currentWidget() is self.translator_page:
            self._refresh_translator_ui()
        else:
            self._refresh_audio_ui()

    def _refresh_audio_ui(self) -> None:
        st = self.pipeline.get_status()

        if st.mode != self._last_mode:
            self._last_mode = st.mode
            col = MODE_COLORS.get(st.mode, "#475569")
            self.mode_badge.setText(st.mode.label)
            self.mode_badge.setStyleSheet(
                f"background-color: {col}; color: white; border-radius: 20px; "
                "font-size: 14px; font-weight: bold;"
            )

        self.bar_l.setValue(st.level_pct_l)
        self.bar_r.setValue(st.level_pct_r)
        self.lbl_dbfs_l.setText(f"{int(st.dbfs_l):4d} dBFS")
        self.lbl_dbfs_r.setText(f"{int(st.dbfs_r):4d} dBFS")

        in_st = "OK" if st.capture_ready else "--"
        out_st = "OK" if st.playback_ready else "--"
        torq_st = "OK" if (st.torq_nnnr_ready or st.torq_vad_ready) else "OFF"
        err_part = f"  Err: {st.last_error}" if st.last_error else ""
        self.lbl_hw_info.setText(
            f"Torq:{torq_st}({st.npu_ms:.1f}ms)  DMIC:{in_st}  I2S2:{out_st}  |  "
            f"RX:{st.rx_blocks} TX:{st.tx_blocks}{err_part}"
        )

        vad_str = (
            f"SPEECH ({st.vad_prob:.2f})" if (st.vad_enabled and st.vad_speech)
            else (f"quiet ({st.vad_prob:.2f})" if st.vad_enabled else "OFF")
        )
        vad_col = "#22c55e" if (st.vad_enabled and st.vad_speech) else "#38bdf8"
        self.lbl_rec_info.setStyleSheet(f"color: {vad_col}; font-size: 12px; font-weight: bold;")
        self.lbl_rec_info.setText(
            f"Rec: {st.rec_ms / 1000.0:.1f} / {st.rec_max_ms / 1000.0:.1f} s   "
            f"Play: {st.play_ms / 1000.0:.1f} s   |   AI-VAD: {vad_str}"
        )

        self.lbl_vol.setText(f"Vol: {st.volume}%")
        if not self.slider_vol.isSliderDown():
            self.slider_vol.blockSignals(True)
            self.slider_vol.setValue(st.volume)
            self.slider_vol.blockSignals(False)

        if st.mic_gain != self._last_gain:
            self._last_gain = st.mic_gain
            for mult, btn in self.gain_btns.items():
                bg = "#0284c7" if st.mic_gain == mult else "#334155"
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {bg}; color: white; border-radius: 8px; "
                    f"font-size: 13px; font-weight: bold; border: none; }}"
                )

        if st.nr_enabled != self._last_nr:
            self._last_nr = st.nr_enabled
            nr_bg = "#16a34a" if st.nr_enabled else "#334155"
            self.btn_nr.setStyleSheet(
                f"QPushButton {{ background-color: {nr_bg}; color: white; border-radius: 8px; "
                f"font-size: 13px; font-weight: bold; border: none; }}"
            )

        if st.vad_enabled != self._last_vad:
            self._last_vad = st.vad_enabled
            vad_bg = "#16a34a" if st.vad_enabled else "#334155"
            self.btn_vad.setStyleSheet(
                f"QPushButton {{ background-color: {vad_bg}; color: white; border-radius: 8px; "
                f"font-size: 13px; font-weight: bold; border: none; }}"
            )

    def _refresh_translator_ui(self) -> None:
        st = self.translator.get_status()
        ast = self.pipeline.get_status()

        if st.state != self._last_tr_state:
            self._last_tr_state = st.state
            col = TR_STATE_COLORS.get(st.state, "#475569")
            self.tr_badge.setText(st.state.label)
            self.tr_badge.setStyleSheet(
                f"background-color: {col}; color: white; border-radius: 21px; "
                "font-size: 13px; font-weight: bold;"
            )

        if st.pair != self._last_tr_pair:
            self._last_tr_pair = st.pair
            for p, btn in self.pair_btns.items():
                bg = "#0284c7" if st.pair == p else "#334155"
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {bg}; color: white; border-radius: 10px; "
                    f"font-size: 13px; font-weight: bold; border: none; }}"
                )

        dir_lbl = self.translator.direction_label(st)
        if dir_lbl != self._last_tr_dir:
            self._last_tr_dir = dir_lbl
            self.btn_dir.setText(dir_lbl)

        self.lbl_src_tag.setText(f"SPEECH [{st.src_lang.upper()}]")
        self.lbl_tgt_tag.setText(f"TRANSLATION [{st.tgt_lang.upper()}]")

        if st.vad_speech != self._last_tr_vad_speech:
            self._last_tr_vad_speech = st.vad_speech
            if st.vad_speech:
                self.lbl_tr_vad.setStyleSheet(
                    "background-color: #16a34a; color: white; border-radius: 8px; "
                    "font-size: 11px; font-weight: bold; padding: 2px 6px;"
                )
            else:
                self.lbl_tr_vad.setStyleSheet(
                    "background-color: #334155; color: #cbd5e1; border-radius: 8px; "
                    "font-size: 11px; font-weight: bold; padding: 2px 6px;"
                )
        self.lbl_tr_vad.setText(f"{'SPEECH' if st.vad_speech else 'quiet'} ({st.vad_prob:.2f})")
        self.tr_level_bar.setValue(st.level_pct)

        if st.src_text:
            self.lbl_src_text.setText(st.src_text)
        elif st.state == TranslatorState.LOADING:
            self.lbl_src_text.setText(st.loading_progress or "Loading offline models...")
        else:
            self.lbl_src_text.setText(st.status_msg)

        self.lbl_tgt_text.setText(st.tgt_text)

        parts = []
        if st.stt_ms > 0:
            parts.append(f"STT {st.stt_ms / 1000.0:.1f}s")
        if st.mt_ms > 0:
            parts.append(f"MT {st.mt_ms / 1000.0:.1f}s ({st.mt_tps:.1f} t/s)")
        if st.tts_ms > 0:
            parts.append(f"TTS {st.tts_ms / 1000.0:.1f}s")
        self.lbl_tr_metrics.setText("  |  ".join(parts) if parts else ("Models Ready" if st.models_loaded else "Loading..."))
        self.lbl_tr_status.setText(st.last_error if st.last_error else st.status_msg)

        self.lbl_tr_vol.setText(f"{ast.volume}%")

        mode_key = f"{st.mode}:{st.state.name}"
        if mode_key != self._last_tr_mode:
            self._last_tr_mode = mode_key
            if st.mode == "auto_vad":
                self.btn_auto.setText("STOP Auto")
                self.btn_auto.setStyleSheet(
                    "QPushButton { background-color: #dc2626; color: white; border-radius: 10px; "
                    "font-size: 15px; font-weight: bold; border: none; }"
                )
            else:
                self.btn_auto.setText("Auto Listen")
                self.btn_auto.setStyleSheet(
                    "QPushButton { background-color: #16a34a; color: white; border-radius: 10px; "
                    "font-size: 15px; font-weight: bold; border: none; }"
                )

            if st.mode == "manual" and st.state == TranslatorState.RECORDING:
                self.btn_talk.setText("Send Now")
                self.btn_talk.setStyleSheet(
                    "QPushButton { background-color: #d97706; color: white; border-radius: 10px; "
                    "font-size: 15px; font-weight: bold; border: none; }"
                )
            else:
                self.btn_talk.setText("Tap to Talk")
                self.btn_talk.setStyleSheet(
                    "QPushButton { background-color: #2563eb; color: white; border-radius: 10px; "
                    "font-size: 15px; font-weight: bold; border: none; }"
                )

        if st.has_last_tts != self._last_tr_has_replay:
            self._last_tr_has_replay = st.has_last_tts
            self.btn_replay.setEnabled(st.has_last_tts)
            r_bg = "#0284c7" if st.has_last_tts else "#1e293b"
            r_fg = "white" if st.has_last_tts else "#64748b"
            self.btn_replay.setStyleSheet(
                f"QPushButton {{ background-color: {r_bg}; color: {r_fg}; border-radius: 10px; "
                f"font-size: 14px; font-weight: bold; border: 1px solid #334155; }}"
            )

        if st.nr_enabled != self._last_tr_nr:
            self._last_tr_nr = st.nr_enabled
            nr_bg = "#16a34a" if st.nr_enabled else "#334155"
            self.btn_tr_nr.setStyleSheet(
                f"QPushButton {{ background-color: {nr_bg}; color: white; border-radius: 10px; "
                f"font-size: 14px; font-weight: bold; border: none; }}"
            )

    def closeEvent(self, event) -> None:
        self.translator.stop_session()
        self.pipeline.stop()
        super().closeEvent(event)


def _setup_cjk_fonts(app: QApplication) -> None:
    font_dir = Path("/usr/share/fonts/noto-cjk")
    loaded_family = None
    for fn in ("NotoSansCJK-Regular.ttc", "NotoSansCJK-Bold.ttc"):
        p = font_dir / fn
        if p.exists():
            fid = QFontDatabase.addApplicationFont(str(p))
            if fid >= 0 and loaded_family is None:
                fams = QFontDatabase.applicationFontFamilies(fid)
                if fams:
                    loaded_family = "Noto Sans CJK KR" if "Noto Sans CJK KR" in fams else fams[0]
    if loaded_family:
        app.setFont(QFont(loaded_family, 11))


def main() -> int:
    parser = argparse.ArgumentParser(description="SL2619 Audio & 4-Lang Translator GUI")
    parser.add_argument("--windowed", action="store_true", help="Run in 800x480 window instead of fullscreen")
    parser.add_argument("--capture-dev", default=None, help="Override ALSA capture device (e.g. plughw:1,3)")
    parser.add_argument("--playback-dev", default=None, help="Override ALSA playback device (e.g. hw:1,1)")
    parser.add_argument("--translator", action="store_true", help="Open directly on Translator page")
    args = parser.parse_args()

    pipeline = SL2619AudioPipeline()
    pipeline.set_devices(args.capture_dev, args.playback_dev)

    app = QApplication(sys.argv)
    _setup_cjk_fonts(app)
    win = AudioTestWindow(pipeline, fullscreen=not args.windowed)
    if args.translator:
        win._open_translator_page()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
