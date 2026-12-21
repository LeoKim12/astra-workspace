"""
Lightweight NumPy Audio DSP chain for SL2619 Audio Pipeline Verification.
Mirrors SR257 HiFi5 DSP stages (16 kHz Stereo S16_LE):
  Stage 1: Digital Mic Gain (1x / 4x / 16x / 32x) with int16 saturation
  Stage 2: NLMS AEC hook (uses speaker playback reference frame)
  Stage 3: Hangover Noise Gate NR hook (256 ms hangover, speech floor freeze)
  Stage 4: L/R dBFS and 0..100% level meter
"""

from __future__ import annotations

import math
from pathlib import Path
import numpy as np

from torq_audio_npu import TorqAudioFrontEnd


class AudioDSP:
    def __init__(
        self,
        sample_rate: int = 16000,
        frame_samples: int = 256,
        models_dir: str | Path | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.frame_samples = frame_samples
        self.gain_mult: int = 1
        self.nr_enabled: bool = False
        self.vad_enabled: bool = True
        self.aec_enabled: bool = False

        if models_dir is None:
            models_dir = Path(__file__).resolve().parent / "models"
        self.torq = TorqAudioFrontEnd(models_dir)
        self.vad_prob: float = 0.0
        self.vad_speech: bool = False
        self.npu_ms: float = 0.0

        # NR state (256 ms hangover = 16 frames @ 16 ms/frame)
        self._noise_floor: float = 120.0
        self._nr_gain: float = 1.0
        self._hangover_cnt: int = 0
        self._hangover_frames: int = max(1, int(0.256 * sample_rate / frame_samples))

        # Lightweight 32-tap NLMS AEC state (mono reference)
        self._aec_taps: int = 32
        self._aec_w: np.ndarray = np.zeros(self._aec_taps, dtype=np.float32)
        self._aec_hist: np.ndarray = np.zeros(self._aec_taps, dtype=np.float32)

        self.frame_count: int = 0

    def reset(self) -> None:
        self._noise_floor = 120.0
        self._nr_gain = 1.0
        self._hangover_cnt = 0
        self._aec_w.fill(0.0)
        self._aec_hist.fill(0.0)
        self.frame_count = 0
        self.vad_prob = 0.0
        self.vad_speech = False
        self.npu_ms = 0.0
        self.torq.reset()

    def set_gain(self, mult: int) -> None:
        self.gain_mult = max(1, min(64, int(mult)))

    def process_capture(
        self,
        stereo_s16: np.ndarray,
        ref_mono_s16: np.ndarray | None = None,
    ) -> tuple[np.ndarray, float, float, int, int]:
        """Process a stereo int16 frame of shape (N, 2).

        Returns:
            (processed_s16, dbfs_l, dbfs_r, pct_l, pct_r)
        """
        x = stereo_s16.astype(np.float32)

        # Stage 1: Digital Mic Gain
        if self.gain_mult > 1:
            x *= float(self.gain_mult)
            np.clip(x, -32768.0, 32767.0, out=x)

        # Stage 2: NLMS AEC hook (when playback reference is available)
        if self.aec_enabled and ref_mono_s16 is not None and len(ref_mono_s16) == len(x):
            x = self._apply_aec(x, ref_mono_s16.astype(np.float32))

        # Stage 3: Neural NR (Torq NPU NNNR3) + AI-VAD (Torq NPU 2-ch stereo VAD)
        if self.torq.ready and (self.nr_enabled or self.vad_enabled):
            clean_s16, vad_p, npu_ms = self.torq.process_frame(
                x[:, 0],
                x[:, 1],
                run_nnnr=self.nr_enabled,
                run_vad=self.vad_enabled,
            )
            self.vad_prob = vad_p
            self.vad_speech = self.torq.last_vad_speech
            self.npu_ms = npu_ms
            if self.nr_enabled and self.torq.nnnr_ready:
                x[:, 0] = clean_s16
                x[:, 1] = clean_s16
        else:
            self.vad_prob = 0.0
            self.vad_speech = False
            self.npu_ms = 0.0
            if self.nr_enabled:
                x = self._apply_nr(x)

        np.clip(x, -32768.0, 32767.0, out=x)
        out = x.astype(np.int16)

        # Stage 4: L/R dBFS meter
        dbfs_l, pct_l = self._calc_level(x[:, 0])
        dbfs_r, pct_r = self._calc_level(x[:, 1])

        self.frame_count += 1
        return out, dbfs_l, dbfs_r, pct_l, pct_r

    def _apply_aec(self, x: np.ndarray, ref: np.ndarray) -> np.ndarray:
        """Simple block-level 32-tap NLMS echo cancellation hook."""
        taps = self._aec_taps
        # Normalize to [-1, 1] for stable NLMS step
        ref_n = ref / 32768.0
        mic_m = (0.5 * (x[:, 0] + x[:, 1])) / 32768.0
        padded = np.concatenate([self._aec_hist, ref_n])
        self._aec_hist = ref_n[-taps:].copy() if len(ref_n) >= taps else padded[-taps:].copy()

        # Vectorized strided view for FIR prediction
        n = len(ref_n)
        stride = padded.strides[0]
        mat = np.lib.stride_tricks.as_strided(
            padded, shape=(n, taps), strides=(stride, stride)
        )
        y_hat = mat @ self._aec_w[::-1]
        err = mic_m - y_hat

        # Block NLMS weight update
        power = float(np.mean(ref_n * ref_n)) + 1e-4
        mu = 0.08
        grad = (err @ mat) / float(n)
        self._aec_w += (mu / power) * grad[::-1]
        np.clip(self._aec_w, -1.5, 1.5, out=self._aec_w)

        echo_s16 = y_hat * 32768.0
        x[:, 0] -= echo_s16
        x[:, 1] -= echo_s16
        return x

    def _apply_nr(self, x: np.ndarray) -> np.ndarray:
        """Hangover noise gate with noise-floor freeze during speech."""
        rms = float(np.sqrt(np.mean(x * x) + 1e-6))
        threshold = self._noise_floor * 1.6

        if rms > threshold:
            # Speech detected: freeze noise floor, reset hangover, fast attack
            self._hangover_cnt = self._hangover_frames
            target_gain = 1.0
            alpha = 0.65
        else:
            if self._hangover_cnt > 0:
                self._hangover_cnt -= 1
                target_gain = 1.0
                alpha = 0.20
            else:
                # Track background noise floor slowly
                self._noise_floor = 0.96 * self._noise_floor + 0.04 * max(rms, 40.0)
                target_gain = 0.25  # -12 dB attenuation
                alpha = 0.12

        self._nr_gain = (1.0 - alpha) * self._nr_gain + alpha * target_gain
        return x * self._nr_gain

    @staticmethod
    def _calc_level(ch: np.ndarray) -> tuple[float, int]:
        rms = float(np.sqrt(np.mean(ch * ch)))
        if rms < 1.0:
            return -96.0, 0
        dbfs = 20.0 * math.log10(rms / 32768.0)
        dbfs = max(-96.0, min(0.0, dbfs))
        # Map [-72 dBFS .. 0 dBFS] -> [0 .. 100%]
        pct = int(max(0.0, min(100.0, (dbfs + 72.0) * (100.0 / 72.0))))
        return dbfs, pct
