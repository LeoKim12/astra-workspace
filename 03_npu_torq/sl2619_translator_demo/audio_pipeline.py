"""
ALSA-based Audio Pipeline for SL2619 RDK Verification.
Uses standard alsa-utils (arecord / aplay) + numpy so it runs out-of-the-box
on the SL2619 Yocto OOBE image without extra C audio extensions.

Default hardware target:
  - Capture : SL2619 onboard 2-ch DMIC (auto-detected 'soc-dmic', e.g. plughw:0,2)
  - Playback: SL2619 I2S out -> external MAX98357A + speaker ('soc-i2so1' / default)
"""

from __future__ import annotations

import enum
import math
import re
import subprocess
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from audio_dsp import AudioDSP


class AudioMode(enum.IntEnum):
    IDLE = 0
    TONE = 1
    MIC_MONITOR = 2
    RECORD = 3
    PLAYBACK = 4
    PASSTHROUGH = 5

    @property
    def label(self) -> str:
        return {
            AudioMode.IDLE: "IDLE",
            AudioMode.TONE: "1kHz TONE",
            AudioMode.MIC_MONITOR: "MIC MONITOR",
            AudioMode.RECORD: "RECORDING",
            AudioMode.PLAYBACK: "PLAYBACK",
            AudioMode.PASSTHROUGH: "PASSTHROUGH",
        }[self]


@dataclass
class AudioStatus:
    mode: AudioMode = AudioMode.IDLE
    dbfs_l: float = -96.0
    dbfs_r: float = -96.0
    level_pct_l: int = 0
    level_pct_r: int = 0
    capture_dev: str = "default"
    playback_dev: str = "default"
    capture_ready: bool = False
    playback_ready: bool = False
    rx_blocks: int = 0
    tx_blocks: int = 0
    last_error: str = ""
    rec_ms: int = 0
    rec_max_ms: int = 5000
    play_ms: int = 0
    dsp_frame_cnt: int = 0
    volume: int = 60  # 0..100 software volume (MAX98357A has no I2C vol ctrl)
    mic_gain: int = 16  # 1, 4, 16, 32 (SL2619 PDM DMIC raw level is ~-48 dBFS)
    nr_enabled: bool = False
    vad_enabled: bool = True
    aec_enabled: bool = False
    torq_nnnr_ready: bool = False
    torq_vad_ready: bool = False
    vad_prob: float = 0.0
    vad_speech: bool = False
    npu_ms: float = 0.0


def list_alsa_devices(cmd: str) -> list[tuple[str, str]]:
    """Parse `arecord -l` or `aplay -l` into [(plughw:card,dev, description), ...]."""
    devices: list[tuple[str, str]] = []
    try:
        res = subprocess.run(
            [cmd, "-l"], capture_output=True, text=True, timeout=3, check=False
        )
        pattern = re.compile(r"^card\s+(\d+):\s+([^\[]+)\[([^\]]*)\],\s+device\s+(\d+):\s+([^\[]+)\[([^\]]*)\]")
        for line in res.stdout.splitlines():
            m = pattern.match(line.strip())
            if m:
                card, _cname, cdesc, dev, dname, ddesc = m.groups()
                dev_id = f"plughw:{card},{dev}"
                label = f"{dev_id} ({dname.strip()} / {ddesc.strip()})"
                devices.append((dev_id, label))
    except Exception:
        pass
    return devices


def detect_default_devices() -> tuple[str, str]:
    """Auto-detect SL2619 onboard DMIC and I2S out (MAX98357A)."""
    cap_devs = list_alsa_devices("arecord")
    play_devs = list_alsa_devices("aplay")

    cap_dev = "default"
    for dev_id, label in cap_devs:
        low = label.lower()
        if "dmic" in low or "pdm" in low:
            cap_dev = dev_id
            break
    if cap_dev == "default" and cap_devs:
        cap_dev = cap_devs[0][0]

    play_dev = "default"
    # On SL2619 RDK, 40-pin header I2S out (MAX98357A) is asoc-i2s2 (plughw:1,1),
    # while asoc-i2s1 (plughw:1,0) drives the onboard 3.5mm Line-Out DAC.
    for dev_id, label in play_devs:
        low = label.lower()
        if "i2s2" in low:
            play_dev = dev_id
            break
    if play_dev == "default":
        for dev_id, label in play_devs:
            low = label.lower()
            if "i2so" in low or "i2s" in low or "pri" in low:
                play_dev = dev_id
                break
    if play_dev == "default" and play_devs:
        play_dev = play_devs[0][0]

    return cap_dev, play_dev


class SL2619AudioPipeline:
    SAMPLE_RATE = 16000
    PLAY_RATE = 48000  # SL2619 I2S2 -> MAX98357A works reliably at 48 kHz
    PLAY_RATIO = PLAY_RATE // SAMPLE_RATE  # exact 3x
    CHANNELS = 2
    FRAME_SAMPLES = 256  # 16 ms @ 16 kHz
    PLAY_FRAME_SAMPLES = FRAME_SAMPLES * PLAY_RATIO  # 768 samples = 16 ms @ 48 kHz
    FRAME_BYTES = FRAME_SAMPLES * CHANNELS * 2  # S16_LE stereo
    REC_MAX_MS = 5000
    REC_WAV_PATH = Path("/tmp/sl2619_audio_test_rec.wav")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._worker: threading.Thread | None = None

        self.dsp = AudioDSP(self.SAMPLE_RATE, self.FRAME_SAMPLES)
        self.dsp.set_gain(16)
        cap_dev, play_dev = detect_default_devices()

        self._status = AudioStatus(
            capture_dev=cap_dev,
            playback_dev=play_dev,
            rec_max_ms=self.REC_MAX_MS,
            mic_gain=16,
            vad_enabled=self.dsp.vad_enabled,
            torq_nnnr_ready=self.dsp.torq.nnnr_ready,
            torq_vad_ready=self.dsp.torq.vad_ready,
        )
        self._dmic_hw_initialized = False
        self._rec_frames: list[np.ndarray] = []

        # 3-phase windowed-sinc FIR kernel for 16 kHz -> 48 kHz upsampling
        # (taps_per_phase=8, total=24 taps, cutoff=0.90 * 16 kHz Nyquist / 48 kHz = 0.15 = 7.2 kHz)
        taps_per_phase = 8
        total_taps = taps_per_phase * self.PLAY_RATIO
        center = (total_taps - 1) / 2.0
        fc = 0.90 / (2.0 * float(self.PLAY_RATIO))
        k = np.arange(total_taps, dtype=np.float64)
        h = 2.0 * fc * np.sinc(2.0 * fc * (k - center)) * np.blackman(total_taps)
        phases = []
        for p in range(self.PLAY_RATIO):
            hp = h[p :: self.PLAY_RATIO].copy()
            hp /= np.sum(hp)
            # Reverse so dot product aligns with [oldest ... newest] window
            phases.append(hp[::-1].astype(np.float32))
        self._upsample_phases = np.stack(phases, axis=0)  # shape (3, 8)
        self._upsample_hist = np.zeros((taps_per_phase - 1, self.CHANNELS), dtype=np.float32)

        # Precompute 1 kHz sine wave @ 48 kHz (48 samples/cycle -> 768 = 16 exact cycles)
        t = np.arange(self.PLAY_FRAME_SAMPLES, dtype=np.float32)
        sine = np.sin(2.0 * math.pi * 1000.0 * t / self.PLAY_RATE) * (32767.0 * 0.45)
        self._tone_stereo = np.stack([sine, sine], axis=1)

    def get_status(self) -> AudioStatus:
        with self._lock:
            st = AudioStatus(**self._status.__dict__)
            st.dsp_frame_cnt = self.dsp.frame_count
            st.vad_prob = self.dsp.vad_prob
            st.vad_speech = self.dsp.vad_speech
            st.npu_ms = self.dsp.npu_ms
            return st

    def set_devices(self, capture_dev: str | None = None, playback_dev: str | None = None) -> None:
        with self._lock:
            if capture_dev:
                self._status.capture_dev = capture_dev
            if playback_dev:
                self._status.playback_dev = playback_dev

    def set_volume(self, vol: int) -> None:
        vol = max(0, min(100, int(vol)))
        with self._lock:
            self._status.volume = vol

    def set_mic_gain(self, mult: int) -> None:
        self.dsp.set_gain(mult)
        with self._lock:
            self._status.mic_gain = self.dsp.gain_mult

    def toggle_nr(self) -> bool:
        self.dsp.nr_enabled = not self.dsp.nr_enabled
        with self._lock:
            self._status.nr_enabled = self.dsp.nr_enabled
        return self.dsp.nr_enabled

    def toggle_vad(self) -> bool:
        self.dsp.vad_enabled = not self.dsp.vad_enabled
        with self._lock:
            self._status.vad_enabled = self.dsp.vad_enabled
        return self.dsp.vad_enabled

    def toggle_aec(self) -> bool:
        self.dsp.aec_enabled = not self.dsp.aec_enabled
        with self._lock:
            self._status.aec_enabled = self.dsp.aec_enabled
        return self.dsp.aec_enabled

    def start_mode(self, mode: AudioMode) -> None:
        self.stop()
        if mode == AudioMode.IDLE:
            return

        self._stop_evt.clear()
        self.dsp.reset()
        self._upsample_hist.fill(0.0)
        with self._lock:
            self._status.mode = mode
            self._status.rx_blocks = 0
            self._status.tx_blocks = 0
            self._status.last_error = ""
            self._status.capture_ready = False
            self._status.playback_ready = False
            self._status.dbfs_l = -96.0
            self._status.dbfs_r = -96.0
            self._status.level_pct_l = 0
            self._status.level_pct_r = 0
            if mode == AudioMode.RECORD:
                self._status.rec_ms = 0
                self._rec_frames = []
            elif mode == AudioMode.PLAYBACK:
                self._status.play_ms = 0

        target = {
            AudioMode.TONE: self._run_tone,
            AudioMode.MIC_MONITOR: self._run_mic_monitor,
            AudioMode.RECORD: self._run_record,
            AudioMode.PLAYBACK: self._run_playback,
            AudioMode.PASSTHROUGH: self._run_passthrough,
        }[mode]

        self._worker = threading.Thread(target=target, name=f"audio_{mode.name}", daemon=True)
        self._worker.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=2.0)
        self._worker = None
        with self._lock:
            self._status.mode = AudioMode.IDLE
            self._status.capture_ready = False
            self._status.playback_ready = False
            self._status.dbfs_l = -96.0
            self._status.dbfs_r = -96.0
            self._status.level_pct_l = 0
            self._status.level_pct_r = 0

    def _is_onboard_dmic(self) -> bool:
        return self._status.capture_dev in ("plughw:1,3", "hw:1,3")

    def _ensure_dmic_pinmux(self) -> None:
        """Enable GPIO9 OPT5 (PDM_DI1) pinmux & DC filter for SL2619 onboard 2-DMIC.

        In SL2619 v2.7.0 default DTB, SM_GPIO32 (PDM_CLKIO) is muxed to pdm,
        but GPIO9 (group 46, 0xf7e18010 bits[20:18]) is left in mode 0 (GPIO)
        instead of mode 4 (OPT5 = PDM_DI1). Onboard 2-DMICs appear on ch2 & ch3.
        """
        if self._dmic_hw_initialized or not self._is_onboard_dmic():
            return
        try:
            res = subprocess.run(
                ["devmem", "0xf7e18010"], capture_output=True, text=True, timeout=2, check=False
            )
            if res.returncode == 0 and res.stdout.strip().startswith("0x"):
                val = int(res.stdout.strip(), 16)
                new_val = (val & ~(0x7 << 18)) | (0x4 << 18)
                if new_val != val:
                    subprocess.run(
                        ["devmem", "0xf7e18010", "32", f"0x{new_val:08x}"],
                        capture_output=True, timeout=2, check=False,
                    )
            subprocess.run(["amixer", "-c", "1", "cset", "numid=21", "1"], capture_output=True, timeout=2, check=False)
            subprocess.run(["amixer", "-c", "1", "cset", "numid=19", "0"], capture_output=True, timeout=2, check=False)
            subprocess.run(["amixer", "-c", "1", "cset", "numid=20", "0"], capture_output=True, timeout=2, check=False)
            self._dmic_hw_initialized = True
        except Exception:
            pass

    def _capture_channels(self) -> int:
        # Onboard 2-DMICs are wired to PDM_DI1 -> channels 2 & 3 of 4-ch capture
        return 4 if self._is_onboard_dmic() else self.CHANNELS

    def _capture_frame_bytes(self) -> int:
        return self.FRAME_SAMPLES * self._capture_channels() * 2

    def _unpack_capture_stereo(self, raw: bytes) -> np.ndarray:
        ch = self._capture_channels()
        arr = np.frombuffer(raw, dtype=np.int16).reshape(-1, ch)
        if ch == 4 and self._is_onboard_dmic():
            return arr[:, 2:4].copy()
        return arr[:, :2]

    def _spawn_arecord(self) -> subprocess.Popen:
        self._ensure_dmic_pinmux()
        dev = self._status.capture_dev
        ch = self._capture_channels()
        cmd = [
            "arecord",
            "-q",
            "-D", dev,
            "-f", "S16_LE",
            "-r", str(self.SAMPLE_RATE),
            "-c", str(ch),
            "-t", "raw",
            "--buffer-time=64000",
            "--period-time=16000",
        ]
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _spawn_aplay(self) -> subprocess.Popen:
        dev = self._status.playback_dev
        # Use direct hw: device @ 48 kHz for SL2619 I2S2 -> MAX98357A
        if dev.startswith("plughw:1,"):
            dev = dev.replace("plughw:", "hw:", 1)
        cmd = [
            "aplay",
            "-q",
            "-D", dev,
            "-f", "S16_LE",
            "-r", str(self.PLAY_RATE),
            "-c", str(self.CHANNELS),
            "-t", "raw",
            "--buffer-size=6144",
            "--period-size=1536",
        ]
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def _upsample_16k_to_48k(self, stereo_f32: np.ndarray) -> np.ndarray:
        """Continuous 3x polyphase windowed-sinc upsampling (16 kHz -> 48 kHz)."""
        n = len(stereo_f32)
        taps = self._upsample_phases.shape[1]
        ext = np.vstack([self._upsample_hist, stereo_f32])
        self._upsample_hist = ext[-(taps - 1) :].copy()

        # Vectorized sliding window view: shape (n, taps, ch)
        win = np.lib.stride_tricks.sliding_window_view(ext, taps, axis=0)  # (n, ch, taps)
        # Contract taps with each phase kernel: (n, ch, 3) -> (n, 3, ch) -> (3*n, ch)
        out = np.einsum("nct,pt->npc", win, self._upsample_phases)
        return out.reshape(n * self.PLAY_RATIO, stereo_f32.shape[1]).astype(np.float32)

    @staticmethod
    def _close_proc(proc: subprocess.Popen | None) -> None:
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _scale_volume(self, stereo_f32: np.ndarray, passthrough_limit: bool = False) -> bytes:
        with self._lock:
            vol = self._status.volume / 100.0
        # Quadratic curve feels more natural on speakers
        gain = vol * vol
        if passthrough_limit:
            # Cap passthrough volume at 50% and -15 dBFS soft limiter to avoid howling
            gain = min(gain, 0.35)
            scaled = stereo_f32 * gain
            limit = 32767.0 * 0.1778  # -15 dBFS
            scaled = np.tanh(scaled / limit) * limit
        else:
            scaled = np.clip(stereo_f32 * gain, -32768.0, 32767.0)
        return scaled.astype(np.int16).tobytes()

    def _read_exact(self, stream, nbytes: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < nbytes and not self._stop_evt.is_set():
            chunk = stream.read(nbytes - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf) if len(buf) == nbytes else None

    def _set_error(self, msg: str) -> None:
        with self._lock:
            self._status.last_error = msg[:80]
            self._status.mode = AudioMode.IDLE
            self._status.capture_ready = False
            self._status.playback_ready = False

    def _run_tone(self) -> None:
        aplay = None
        try:
            aplay = self._spawn_aplay()
            with self._lock:
                self._status.playback_ready = True
            while not self._stop_evt.is_set():
                data = self._scale_volume(self._tone_stereo)
                aplay.stdin.write(data)
                aplay.stdin.flush()
                with self._lock:
                    self._status.tx_blocks += 1
        except Exception as exc:
            self._set_error(f"Tone err: {exc}")
        finally:
            self._close_proc(aplay)

    def _run_mic_monitor(self) -> None:
        arecord = None
        try:
            arecord = self._spawn_arecord()
            with self._lock:
                self._status.capture_ready = True
            nbytes = self._capture_frame_bytes()
            while not self._stop_evt.is_set():
                raw = self._read_exact(arecord.stdout, nbytes)
                if raw is None:
                    err = arecord.stderr.read().decode(errors="ignore").strip()
                    if not self._stop_evt.is_set():
                        self._set_error(err or "arecord EOF")
                    break
                frame = self._unpack_capture_stereo(raw)
                _, db_l, db_r, pct_l, pct_r = self.dsp.process_capture(frame)
                with self._lock:
                    self._status.rx_blocks += 1
                    self._status.dbfs_l = db_l
                    self._status.dbfs_r = db_r
                    self._status.level_pct_l = pct_l
                    self._status.level_pct_r = pct_r
        except Exception as exc:
            self._set_error(f"Monitor err: {exc}")
        finally:
            self._close_proc(arecord)

    def _run_record(self) -> None:
        arecord = None
        max_frames = int(self.REC_MAX_MS * self.SAMPLE_RATE / (1000 * self.FRAME_SAMPLES))
        try:
            arecord = self._spawn_arecord()
            with self._lock:
                self._status.capture_ready = True
            frames: list[np.ndarray] = []
            nbytes = self._capture_frame_bytes()
            while not self._stop_evt.is_set() and len(frames) < max_frames:
                raw = self._read_exact(arecord.stdout, nbytes)
                if raw is None:
                    err = arecord.stderr.read().decode(errors="ignore").strip()
                    if not self._stop_evt.is_set():
                        self._set_error(err or "arecord EOF")
                    break
                frame = self._unpack_capture_stereo(raw)
                proc_f, db_l, db_r, pct_l, pct_r = self.dsp.process_capture(frame)
                frames.append(proc_f.copy())
                rec_ms = int(len(frames) * self.FRAME_SAMPLES * 1000 / self.SAMPLE_RATE)
                with self._lock:
                    self._status.rx_blocks += 1
                    self._status.rec_ms = rec_ms
                    self._status.dbfs_l = db_l
                    self._status.dbfs_r = db_r
                    self._status.level_pct_l = pct_l
                    self._status.level_pct_r = pct_r

            self._rec_frames = frames
            if frames:
                self._save_wav(frames)
            with self._lock:
                self._status.mode = AudioMode.IDLE
                self._status.capture_ready = False
        except Exception as exc:
            self._set_error(f"Record err: {exc}")
        finally:
            self._close_proc(arecord)

    def _save_wav(self, frames: list[np.ndarray]) -> None:
        try:
            pcm = np.concatenate(frames, axis=0)
            with wave.open(str(self.REC_WAV_PATH), "wb") as wf:
                wf.setnchannels(self.CHANNELS)
                wf.setsampwidth(2)
                wf.setframerate(self.SAMPLE_RATE)
                wf.writeframes(pcm.tobytes())
        except Exception:
            pass

    def _run_playback(self) -> None:
        if not self._rec_frames:
            self._set_error("No recorded audio (Record first)")
            return
        aplay = None
        try:
            # Peak-scan and auto-normalize to -3 dBFS (max 64x), matching SR200 behavior
            all_pcm = np.concatenate(self._rec_frames, axis=0).astype(np.float32)
            peak = float(np.max(np.abs(all_pcm)))
            norm_gain = 1.0
            if peak > 1.0:
                target = 32767.0 * 0.7079  # -3 dBFS
                norm_gain = min(64.0, target / peak)

            aplay = self._spawn_aplay()
            with self._lock:
                self._status.playback_ready = True

            for idx, frame in enumerate(self._rec_frames):
                if self._stop_evt.is_set():
                    break
                f32 = np.clip(frame.astype(np.float32) * norm_gain, -32768.0, 32767.0)
                f32_48k = self._upsample_16k_to_48k(f32)
                aplay.stdin.write(self._scale_volume(f32_48k))
                aplay.stdin.flush()
                play_ms = int((idx + 1) * self.FRAME_SAMPLES * 1000 / self.SAMPLE_RATE)
                with self._lock:
                    self._status.tx_blocks += 1
                    self._status.play_ms = play_ms

            with self._lock:
                self._status.mode = AudioMode.IDLE
                self._status.playback_ready = False
        except Exception as exc:
            self._set_error(f"Play err: {exc}")
        finally:
            self._close_proc(aplay)

    def _run_passthrough(self) -> None:
        arecord = None
        aplay = None
        last_ref = np.zeros(self.FRAME_SAMPLES, dtype=np.int16)
        try:
            arecord = self._spawn_arecord()
            aplay = self._spawn_aplay()
            with self._lock:
                self._status.capture_ready = True
                self._status.playback_ready = True
            nbytes = self._capture_frame_bytes()
            while not self._stop_evt.is_set():
                raw = self._read_exact(arecord.stdout, nbytes)
                if raw is None:
                    err = arecord.stderr.read().decode(errors="ignore").strip()
                    if not self._stop_evt.is_set():
                        self._set_error(err or "arecord EOF")
                    break
                frame = self._unpack_capture_stereo(raw)
                proc_f, db_l, db_r, pct_l, pct_r = self.dsp.process_capture(frame, ref_mono_s16=last_ref)
                out_16k = self._scale_volume(proc_f.astype(np.float32), passthrough_limit=True)
                out_48k = self._scale_volume(self._upsample_16k_to_48k(proc_f.astype(np.float32)), passthrough_limit=True)
                aplay.stdin.write(out_48k)
                aplay.stdin.flush()

                # Feed back 16 kHz speaker frame as AEC reference for next block
                out_arr = np.frombuffer(out_16k, dtype=np.int16).reshape(-1, self.CHANNELS)
                last_ref = ((out_arr[:, 0].astype(np.int32) + out_arr[:, 1].astype(np.int32)) // 2).astype(np.int16)

                with self._lock:
                    self._status.rx_blocks += 1
                    self._status.tx_blocks += 1
                    self._status.dbfs_l = db_l
                    self._status.dbfs_r = db_r
                    self._status.level_pct_l = pct_l
                    self._status.level_pct_r = pct_r
        except Exception as exc:
            self._set_error(f"Pass err: {exc}")
        finally:
            self._close_proc(arecord)
            self._close_proc(aplay)

    def play_pcm_f32(
        self,
        pcm_f32: np.ndarray,
        src_sr: int,
        stop_evt: threading.Event | None = None,
    ) -> None:
        """Play mono float32 PCM (at src_sr) cleanly on hw:1,1 (48 kHz stereo)."""
        pcm = np.asarray(pcm_f32, dtype=np.float32).reshape(-1)
        if len(pcm) == 0 or src_sr <= 0:
            return
        peak = float(np.max(np.abs(pcm)))
        if peak > 0.02:
            pcm = np.clip(pcm * min(6.0, 0.85 / peak), -1.0, 1.0)

        # Resample to 48 kHz stereo float32 in int16 scale
        if src_sr != self.PLAY_RATE:
            n_out = max(1, int(round(len(pcm) * float(self.PLAY_RATE) / float(src_sr))))
            x_old = np.arange(len(pcm), dtype=np.float64)
            x_new = np.linspace(0.0, len(pcm) - 1, n_out, dtype=np.float64)
            pcm_48k = np.interp(x_new, x_old, pcm).astype(np.float32)
        else:
            pcm_48k = pcm
        stereo_f32 = np.column_stack((pcm_48k, pcm_48k)) * 32767.0
        # Prepend 600 ms leading silence so hw:1,1 / MAX98357A unmutes before first syllable,
        # and append 200 ms trailing silence so ALSA drains the last syllable cleanly.
        lead_sil = np.zeros((28800, 2), dtype=np.float32)
        tail_sil = np.zeros((9600, 2), dtype=np.float32)
        stereo_f32 = np.vstack([lead_sil, stereo_f32, tail_sil])

        cancel_evt = stop_evt if stop_evt is not None else self._stop_evt
        aplay = None
        chunk = 1536  # 32 ms @ 48 kHz
        cancelled = False
        n_chunks = 0
        err_msg = ""
        t0 = time.perf_counter()
        try:
            aplay = self._spawn_aplay()
            with self._lock:
                self._status.playback_ready = True
            for start in range(0, len(stereo_f32), chunk):
                if cancel_evt.is_set():
                    cancelled = True
                    break
                block = stereo_f32[start : start + chunk]
                aplay.stdin.write(self._scale_volume(block))
                aplay.stdin.flush()
                n_chunks += 1
                with self._lock:
                    self._status.tx_blocks += 1
            if not cancelled and aplay.stdin is not None:
                try:
                    aplay.stdin.close()
                except Exception:
                    pass
                try:
                    aplay.wait(timeout=6.0)
                except Exception:
                    pass
        except Exception as exc:
            err_msg = str(exc)
            self._set_error(f"TTS play err: {exc}")
        finally:
            self._close_proc(aplay)
            with self._lock:
                self._status.playback_ready = False
            dt = time.perf_counter() - t0
            print(
                f"[PLAY] src_sr={src_sr} dur={len(pcm)/src_sr:.2f}s "
                f"chunks={n_chunks} elapsed={dt:.2f}s cancelled={cancelled} err={err_msg!r}",
                flush=True,
            )
