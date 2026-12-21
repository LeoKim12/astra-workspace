#!/usr/bin/env python3
"""
Half-Duplex Offline 4-Language Speech-to-Speech Translator Controller for SL2619.

Integrates:
  - SL2619AudioPipeline (2-DMIC 16 kHz capture + Torq NPU NNNR3 / AI-VAD + hw:1,1 I2S2 playback)
  - SenseVoiceSTT (SenseVoice-Small INT8 2024-07-17, auto language detect)
  - Qwen3TorqTranslator (Qwen3-0.6B GPTQ-INT4 on Torq NPU with CJK+EN lm_head_cjk.vmfb)
  - MultiLangTTS (Supertonic-3 INT8 for KO/EN/JA + vits-icefall-zh-aishell3 for ZH)

Strict Half-Duplex guarantee:
  `arecord` (and NNNR3/AI-VAD) is ALWAYS closed before running Qwen3 Torq NPU or TTS playback,
  eliminating self-echo triggers and keeping /dev/torq contention at zero.
"""

from __future__ import annotations

import collections
import enum
import threading
import time
from dataclasses import dataclass

import numpy as np

from audio_pipeline import SL2619AudioPipeline
from translator_engine import (
    MultiLangTTS,
    Qwen3TorqTranslator,
    SenseVoiceSTT,
    set_npu_max_freq,
)


PAIR_PARTNER = {
    "ko-en": "en",
    "ko-ja": "ja",
    "ko-zh": "zh",
}


class TranslatorState(enum.IntEnum):
    IDLE = 0
    LOADING = 1
    LISTENING = 2
    RECORDING = 3
    STT = 4
    TRANSLATING = 5
    TTS = 6
    PLAYING = 7
    ERROR = 8

    @property
    def label(self) -> str:
        return {
            TranslatorState.IDLE: "IDLE",
            TranslatorState.LOADING: "LOADING",
            TranslatorState.LISTENING: "LISTENING",
            TranslatorState.RECORDING: "RECORDING",
            TranslatorState.STT: "STT",
            TranslatorState.TRANSLATING: "TRANSLATING",
            TranslatorState.TTS: "TTS",
            TranslatorState.PLAYING: "PLAYING",
            TranslatorState.ERROR: "ERROR",
        }[self]


@dataclass
class TranslatorStatus:
    state: TranslatorState = TranslatorState.IDLE
    status_msg: str = "Tap Auto Listen or Talk to begin"
    models_loaded: bool = False
    loading_progress: str = ""
    pair: str = "ko-en"          # "ko-en" | "ko-ja" | "ko-zh"
    direction: str = "auto"      # "auto" | "ko-to-other" | "other-to-ko"
    mode: str = "idle"           # "idle" | "auto_vad" | "manual"
    src_lang: str = "ko"
    tgt_lang: str = "en"
    src_text: str = ""
    tgt_text: str = ""
    vad_speech: bool = False
    vad_prob: float = 0.0
    level_pct: int = 0
    nr_enabled: bool = False
    stt_ms: float = 0.0
    mt_ms: float = 0.0
    mt_tps: float = 0.0
    tts_ms: float = 0.0
    has_last_tts: bool = False
    last_error: str = ""


class TranslatorController:
    SAMPLE_RATE = 16000
    FRAME_SAMPLES = 256  # 16 ms @ 16 kHz

    PRE_ROLL_FRAMES = 20       # 320 ms pre-roll
    VAD_ONSET_FRAMES = 3       # 48 ms consecutive speech to start
    VAD_END_FRAMES = 30        # ~480 ms quiet after 400 ms AI-VAD hangover = ~880 ms pause
    MIN_UTTERANCE_FRAMES = 22  # ~350 ms minimum valid utterance
    MAX_AUTO_FRAMES = 500      # 8.0 s max auto utterance
    MAX_MANUAL_FRAMES = 625    # 10.0 s max manual utterance

    def __init__(self, pipeline: SL2619AudioPipeline) -> None:
        self.pipeline = pipeline
        self._lock = threading.Lock()
        self._status = TranslatorStatus(nr_enabled=pipeline.dsp.nr_enabled)

        self._models_ready_evt = threading.Event()
        self._loading = False
        self._stt: SenseVoiceSTT | None = None
        self._mt: Qwen3TorqTranslator | None = None
        self._tts: MultiLangTTS | None = None

        self._worker: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._manual_done_evt = threading.Event()

        self._last_tts: tuple[np.ndarray, int] | None = None

    def get_status(self) -> TranslatorStatus:
        with self._lock:
            self._status.nr_enabled = self.pipeline.dsp.nr_enabled
            return TranslatorStatus(**self._status.__dict__)

    def set_pair(self, pair: str) -> None:
        if pair not in PAIR_PARTNER:
            return
        with self._lock:
            self._status.pair = pair
            partner = PAIR_PARTNER[pair]
            if self._status.direction == "other-to-ko":
                self._status.src_lang = partner
                self._status.tgt_lang = "ko"
            else:
                self._status.src_lang = "ko"
                self._status.tgt_lang = partner

    def cycle_direction(self) -> str:
        order = ("auto", "ko-to-other", "other-to-ko")
        with self._lock:
            cur = self._status.direction
            nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "auto"
            self._status.direction = nxt
            partner = PAIR_PARTNER[self._status.pair]
            if nxt == "other-to-ko":
                self._status.src_lang = partner
                self._status.tgt_lang = "ko"
            else:
                self._status.src_lang = "ko"
                self._status.tgt_lang = partner
            return nxt

    def direction_label(self, status: TranslatorStatus | None = None) -> str:
        st = status if status is not None else self.get_status()
        partner = PAIR_PARTNER[st.pair].upper()
        if st.direction == "auto":
            return f"AUTO"
        if st.direction == "ko-to-other":
            return f"KO→{partner}"
        return f"{partner}→KO"

    def toggle_nr(self) -> bool:
        val = self.pipeline.toggle_nr()
        with self._lock:
            self._status.nr_enabled = val
        return val

    def _set_state(
        self,
        state: TranslatorState,
        msg: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._lock:
            self._status.state = state
            if msg is not None:
                self._status.status_msg = msg
            if error is not None:
                self._status.last_error = error[:100]

    def ensure_models_async(self) -> None:
        if self._models_ready_evt.is_set() or self._loading:
            return
        with self._lock:
            if self._models_ready_evt.is_set() or self._loading:
                return
            self._loading = True
            self._status.state = TranslatorState.LOADING
            self._status.loading_progress = "Initializing Torq NPU..."
            self._status.status_msg = "Loading offline models..."
            self._status.last_error = ""
        t = threading.Thread(target=self._load_models_worker, name="tr_loader", daemon=True)
        t.start()

    def _load_models_worker(self) -> None:
        try:
            set_npu_max_freq(True)
            with self._lock:
                self._status.loading_progress = "Loading Qwen3 Torq NPU..."
                self._status.status_msg = "Loading Qwen3-0.6B (Torq NPU)..."
            mt = Qwen3TorqTranslator()

            with self._lock:
                self._status.loading_progress = "Loading SenseVoice STT..."
                self._status.status_msg = "Loading SenseVoice-Small STT..."
            stt = SenseVoiceSTT(num_threads=2)

            with self._lock:
                self._status.loading_progress = "Ready"
            tts = MultiLangTTS(num_threads=2, supertonic_steps=5)

            with self._lock:
                self._mt = mt
                self._stt = stt
                self._tts = tts
                self._status.models_loaded = True
                self._loading = False
                if self._status.state == TranslatorState.LOADING:
                    self._status.state = TranslatorState.IDLE
                    self._status.status_msg = "Ready — tap Auto Listen or Tap to Talk"
            self._models_ready_evt.set()
        except Exception as exc:
            with self._lock:
                self._loading = False
                self._status.state = TranslatorState.ERROR
                self._status.last_error = f"Load err: {exc}"[:100]
                self._status.status_msg = f"Model load failed: {exc}"

    def _stop_worker_only(self) -> None:
        self._stop_evt.set()
        self._manual_done_evt.set()
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=3.0)
        self._worker = None

    def stop_session(self) -> None:
        self._stop_worker_only()
        with self._lock:
            self._status.mode = "idle"
            self._status.vad_speech = False
            self._status.vad_prob = 0.0
            self._status.level_pct = 0
            if self._status.state not in (TranslatorState.LOADING, TranslatorState.ERROR):
                self._status.state = TranslatorState.IDLE
                self._status.status_msg = (
                    "Ready — tap Auto Listen or Tap to Talk"
                    if self._status.models_loaded
                    else "Loading offline models..."
                )

    def start_auto_vad(self) -> None:
        self._stop_worker_only()
        self.pipeline.stop()
        self.ensure_models_async()
        self._stop_evt.clear()
        self._manual_done_evt.clear()
        with self._lock:
            self._status.mode = "auto_vad"
            self._status.last_error = ""
        self._worker = threading.Thread(target=self._run_auto_vad_loop, name="tr_auto", daemon=True)
        self._worker.start()

    def start_manual_record(self) -> None:
        self._stop_worker_only()
        self.pipeline.stop()
        self.ensure_models_async()
        self._stop_evt.clear()
        self._manual_done_evt.clear()
        with self._lock:
            self._status.mode = "manual"
            self._status.last_error = ""
        self._worker = threading.Thread(target=self._run_manual_once, name="tr_manual", daemon=True)
        self._worker.start()

    def finish_manual_record(self) -> None:
        self._manual_done_evt.set()

    def replay_last(self) -> None:
        with self._lock:
            cached = self._last_tts
        if cached is None:
            return
        self._stop_worker_only()
        self.pipeline.stop()
        self._stop_evt.clear()
        self._worker = threading.Thread(target=self._run_replay, args=(cached,), name="tr_replay", daemon=True)
        self._worker.start()

    def _run_replay(self, cached: tuple[np.ndarray, int]) -> None:
        pcm, sr = cached
        self._set_state(TranslatorState.PLAYING, "Replaying translation...")
        self.pipeline.play_pcm_f32(pcm, sr, stop_evt=self._stop_evt)
        with self._lock:
            self._status.mode = "idle"
            if self._status.state == TranslatorState.PLAYING:
                self._status.state = TranslatorState.IDLE
                self._status.status_msg = "Ready — tap Auto Listen or Tap to Talk"

    def _wait_for_models(self) -> bool:
        while not self._models_ready_evt.is_set():
            if self._stop_evt.is_set():
                return False
            with self._lock:
                if self._status.state == TranslatorState.ERROR:
                    return False
                prog = self._status.loading_progress or "Loading models..."
                self._status.state = TranslatorState.LOADING
                self._status.status_msg = prog
            time.sleep(0.1)
        return True

    def _resolve_langs(self, detected_lang: str) -> tuple[str, str]:
        with self._lock:
            pair = self._status.pair
            direction = self._status.direction
        partner = PAIR_PARTNER[pair]
        if direction == "ko-to-other":
            return "ko", partner
        if direction == "other-to-ko":
            return partner, "ko"
        # Auto mode: Korean -> partner, anything else -> Korean
        if detected_lang == "ko":
            return "ko", partner
        return (detected_lang if detected_lang in ("en", "ja", "zh") else partner), "ko"

    def _read_exact(self, stream, nbytes: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < nbytes and not self._stop_evt.is_set():
            chunk = stream.read(nbytes - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf) if len(buf) == nbytes else None

    def _capture_auto_utterance(self) -> np.ndarray | None:
        prev_vad = self.pipeline.dsp.vad_enabled
        self.pipeline.dsp.vad_enabled = True
        self.pipeline.dsp.reset()
        arecord = None
        pre_roll: collections.deque[np.ndarray] = collections.deque(maxlen=self.PRE_ROLL_FRAMES)
        rec_frames: list[np.ndarray] = []
        speech_on = False
        onset_cnt = 0
        quiet_cnt = 0
        nbytes = self.pipeline._capture_frame_bytes()
        try:
            arecord = self.pipeline._spawn_arecord()
            with self._lock:
                self._status.state = TranslatorState.LISTENING
                self._status.status_msg = "Listening (Torq AI-VAD)..."
                self._status.vad_speech = False
                self._status.vad_prob = 0.0

            while not self._stop_evt.is_set():
                raw = self._read_exact(arecord.stdout, nbytes)
                if raw is None:
                    if not self._stop_evt.is_set():
                        err = arecord.stderr.read().decode(errors="ignore").strip()
                        self._set_state(TranslatorState.ERROR, err or "arecord EOF", error=err or "arecord EOF")
                    return None
                frame = self.pipeline._unpack_capture_stereo(raw)
                proc_f, _db_l, _db_r, pct_l, _pct_r = self.pipeline.dsp.process_capture(frame)
                mono = proc_f[:, 0].copy()
                is_speech = bool(self.pipeline.dsp.vad_speech)
                vad_p = float(self.pipeline.dsp.vad_prob)

                with self._lock:
                    self._status.vad_speech = is_speech
                    self._status.vad_prob = vad_p
                    self._status.level_pct = pct_l

                if not speech_on:
                    pre_roll.append(mono)
                    if is_speech:
                        onset_cnt += 1
                        if onset_cnt >= self.VAD_ONSET_FRAMES:
                            speech_on = True
                            quiet_cnt = 0
                            rec_frames = list(pre_roll)
                            self._set_state(TranslatorState.RECORDING, "Listening... (speaking)")
                    else:
                        onset_cnt = 0
                else:
                    rec_frames.append(mono)
                    if is_speech:
                        quiet_cnt = 0
                    else:
                        quiet_cnt += 1
                    if quiet_cnt >= self.VAD_END_FRAMES or len(rec_frames) >= self.MAX_AUTO_FRAMES:
                        if len(rec_frames) < self.MIN_UTTERANCE_FRAMES:
                            # Too short — discard noise burst and stay listening
                            speech_on = False
                            onset_cnt = 0
                            quiet_cnt = 0
                            rec_frames = []
                            pre_roll.clear()
                            self._set_state(TranslatorState.LISTENING, "Listening (Torq AI-VAD)...")
                            continue
                        pcm_s16 = np.concatenate(rec_frames, axis=0)
                        return pcm_s16.astype(np.float32) / 32768.0
            return None
        finally:
            self.pipeline._close_proc(arecord)
            self.pipeline.dsp.vad_enabled = prev_vad
            with self._lock:
                self._status.vad_speech = False
                self._status.vad_prob = 0.0
                self._status.level_pct = 0

    def _capture_manual_utterance(self) -> np.ndarray | None:
        self.pipeline.dsp.reset()
        arecord = None
        rec_frames: list[np.ndarray] = []
        nbytes = self.pipeline._capture_frame_bytes()
        try:
            arecord = self.pipeline._spawn_arecord()
            self._set_state(TranslatorState.RECORDING, "Recording... tap Send Now when done")
            while not self._stop_evt.is_set() and not self._manual_done_evt.is_set():
                if len(rec_frames) >= self.MAX_MANUAL_FRAMES:
                    break
                raw = self._read_exact(arecord.stdout, nbytes)
                if raw is None:
                    if not self._stop_evt.is_set():
                        err = arecord.stderr.read().decode(errors="ignore").strip()
                        self._set_state(TranslatorState.ERROR, err or "arecord EOF", error=err or "arecord EOF")
                    return None
                frame = self.pipeline._unpack_capture_stereo(raw)
                proc_f, _db_l, _db_r, pct_l, _pct_r = self.pipeline.dsp.process_capture(frame)
                rec_frames.append(proc_f[:, 0].copy())
                with self._lock:
                    self._status.vad_speech = bool(self.pipeline.dsp.vad_speech)
                    self._status.vad_prob = float(self.pipeline.dsp.vad_prob)
                    self._status.level_pct = pct_l
            if self._stop_evt.is_set() or len(rec_frames) < 10:
                return None
            pcm_s16 = np.concatenate(rec_frames, axis=0)
            return pcm_s16.astype(np.float32) / 32768.0
        finally:
            self.pipeline._close_proc(arecord)
            with self._lock:
                self._status.vad_speech = False
                self._status.vad_prob = 0.0
                self._status.level_pct = 0

    def _process_utterance(self, mono_f32_16k: np.ndarray) -> bool:
        """Run STT -> Qwen3 Torq NPU MT -> TTS -> Speaker Playback (strictly half-duplex)."""
        pcm = np.asarray(mono_f32_16k, dtype=np.float32).reshape(-1)
        if len(pcm) == 0:
            return False

        # Gentle peak normalization for quiet DMIC utterances
        peak = float(np.max(np.abs(pcm)))
        if 0.01 < peak < 0.30:
            pcm = np.clip(pcm * min(10.0, 0.70 / peak), -1.0, 1.0)

        # 1. STT (SenseVoice-Small INT8)
        self._set_state(TranslatorState.STT, "Recognizing speech...")
        det_lang, src_text, stt_ms = self._stt.transcribe(pcm, self.SAMPLE_RATE)
        print(f"[TR] STT det={det_lang} ms={stt_ms:.0f} text={src_text!r}", flush=True)
        if self._stop_evt.is_set():
            return False
        if not src_text:
            with self._lock:
                self._status.stt_ms = stt_ms
                self._status.status_msg = "No speech detected"
            return False

        src_lang, tgt_lang = self._resolve_langs(det_lang)
        with self._lock:
            self._status.src_lang = src_lang
            self._status.tgt_lang = tgt_lang
            self._status.src_text = src_text
            self._status.tgt_text = ""
            self._status.stt_ms = stt_ms
            self._status.mt_ms = 0.0
            self._status.mt_tps = 0.0
            self._status.tts_ms = 0.0

        # 2. MT (Qwen3-0.6B Torq NPU) with live token streaming
        self._set_state(TranslatorState.TRANSLATING, f"Translating {src_lang.upper()}→{tgt_lang.upper()}...")

        def _on_partial(partial: str) -> None:
            with self._lock:
                self._status.tgt_text = partial

        mt_res = self._mt.translate(
            src_text, src_lang, tgt_lang, max_new_tokens=64, on_token=_on_partial
        )
        if self._stop_evt.is_set():
            return False
        tgt_text = mt_res["text"].strip()
        print(
            f"[TR] MT {src_lang}->{tgt_lang} ms={mt_res['total_ms']:.0f} "
            f"tps={mt_res['tok_per_sec']:.1f} text={tgt_text!r}",
            flush=True,
        )
        with self._lock:
            self._status.tgt_text = tgt_text
            self._status.mt_ms = mt_res["total_ms"]
            self._status.mt_tps = mt_res["tok_per_sec"]
        if not tgt_text:
            self._set_state(TranslatorState.IDLE, "Empty translation")
            return False

        # 3. TTS (Supertonic-3 KO/EN/JA + VITS-ZH)
        self._set_state(TranslatorState.TTS, f"Synthesizing {tgt_lang.upper()} voice...")
        tts_pcm, tts_sr, tts_ms = self._tts.synthesize(tgt_text, tgt_lang, speed=0.80)
        print(
            f"[TR] TTS {tgt_lang} sr={tts_sr} dur={len(tts_pcm)/tts_sr if tts_sr else 0:.2f}s "
            f"ms={tts_ms:.0f} stopped={self._stop_evt.is_set()}",
            flush=True,
        )
        if self._stop_evt.is_set():
            return False
        with self._lock:
            self._status.tts_ms = tts_ms
            if len(tts_pcm) > 0:
                self._last_tts = (tts_pcm.copy(), tts_sr)
                self._status.has_last_tts = True

        # 4. Playback on hw:1,1 (I2S2 -> MAX98357A)
        if len(tts_pcm) > 0:
            self._set_state(TranslatorState.PLAYING, f"Playing {tgt_lang.upper()}...")
            print(f"[TR] AUTO-PLAY start ({tgt_lang}, {len(tts_pcm)/tts_sr:.2f}s)", flush=True)
            self.pipeline.play_pcm_f32(tts_pcm, tts_sr, stop_evt=self._stop_evt)
            print("[TR] AUTO-PLAY done", flush=True)
        return True

    def _run_auto_vad_loop(self) -> None:
        if not self._wait_for_models():
            return
        while not self._stop_evt.is_set():
            try:
                utt = self._capture_auto_utterance()
                if self._stop_evt.is_set():
                    break
                if utt is not None:
                    self._process_utterance(utt)
                    # Brief speaker reverb guard before re-opening DMIC
                    if not self._stop_evt.is_set():
                        time.sleep(0.2)
            except Exception as exc:
                self._set_state(TranslatorState.ERROR, f"Err: {exc}", error=str(exc))
                break
        with self._lock:
            self._status.mode = "idle"
            if self._status.state not in (TranslatorState.ERROR, TranslatorState.LOADING):
                self._status.state = TranslatorState.IDLE
                self._status.status_msg = "Ready — tap Auto Listen or Tap to Talk"

    def _run_manual_once(self) -> None:
        if not self._wait_for_models():
            return
        try:
            utt = self._capture_manual_utterance()
            if not self._stop_evt.is_set() and utt is not None:
                self._process_utterance(utt)
        except Exception as exc:
            self._set_state(TranslatorState.ERROR, f"Err: {exc}", error=str(exc))
        finally:
            with self._lock:
                self._status.mode = "idle"
                if self._status.state not in (TranslatorState.ERROR, TranslatorState.LOADING):
                    self._status.state = TranslatorState.IDLE
                    self._status.status_msg = "Ready — tap Auto Listen or Tap to Talk"
