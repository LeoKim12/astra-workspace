"""
Torq NPU Audio Front-End (Synaptics NNNR3 380k + Synaptics AI-VAD).

Runs both compiled SL2610 VMFB models directly on /dev/torq via iree.runtime:
  - NNNR3 380k : ~2.1 ms / 16ms frame (Neural Network Noise Reduction)
  - AI-VAD     : ~0.7 ms / 16ms frame (Neural Voice Activity Detection, 2-ch mic+ref)

Uses a shared 512-point Hann STFT (256-sample hop = 16 ms @ 16 kHz) on the primary DMIC channel:
  - NNNR3  : normalized [-1.0, 1.0] Hann analysis / unit synthesis (corr=0.9990 vs ref), mask floor 0.06
  - AI-VAD : int16-scaled STFT magnitude stacked as [mag_i16, mag_i16]
"""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np

try:
    import ml_dtypes
    import iree.runtime as ireert

    _TORQ_AVAILABLE = True
except Exception:
    ml_dtypes = None
    ireert = None
    _TORQ_AVAILABLE = False

_TORQ_FLAGS_SET = False


def ensure_torq_dmabuf_flags() -> None:
    """Configure shared Torq runtime flags once before loading any VMFB."""
    global _TORQ_FLAGS_SET
    if not _TORQ_AVAILABLE or _TORQ_FLAGS_SET:
        return
    try:
        ireert.flags.parse_flags(
            "--torq_hw_type=astra_machina",
            "--torq_device_allocator=dmabuf",
        )
    except Exception:
        pass
    _TORQ_FLAGS_SET = True


class TorqAudioFrontEnd:
    N_FFT = 512
    HOP = 256  # 16 ms @ 16 kHz

    def __init__(self, models_dir: str | Path) -> None:
        self.models_dir = Path(models_dir)
        self.nnnr_ready = False
        self.vad_ready = False
        self._nnnr_fn = None
        self._vad_fn = None

        # Hann analysis window (unit synthesis window = exact COLA @ 50% overlap)
        self._hann = np.hanning(self.N_FFT).astype(np.float32)
        self._mic_l_hist = np.zeros(self.HOP, dtype=np.float32)
        self._mic_r_hist = np.zeros(self.HOP, dtype=np.float32)
        self._ola_tail = np.zeros(self.HOP, dtype=np.float32)

        self._nnnr_state = None
        self._vad_state = None

        self.last_vad_prob: float = 0.0
        self.last_vad_speech: bool = False
        self._vad_hangover: int = 0
        self._vad_hangover_frames: int = 25  # 400 ms @ 16 ms/frame
        self._vad_enter_th: float = 0.30
        self._vad_exit_th: float = 0.15
        self._mask_floor: float = 0.06  # ~-24 dB max attenuation to preserve consonant clarity
        self.last_npu_ms: float = 0.0

        self._load_models()

    @property
    def ready(self) -> bool:
        return self.nnnr_ready or self.vad_ready

    def _load_vmfb(self, path: Path):
        cfg = ireert.Config("torq")
        ctx = ireert.SystemContext(config=cfg)
        vm_mod = ireert.VmModule.mmap(cfg.vm_instance, str(path))
        ctx.add_vm_module(vm_mod)
        mod_name = vm_mod.name
        funcs = [
            f
            for f in vm_mod.function_names
            if not f.startswith("__") and not f.startswith("$")
        ]
        return cfg, ctx, vm_mod, ctx.modules[mod_name][funcs[0]]

    def _load_models(self) -> None:
        if not _TORQ_AVAILABLE:
            return
        ensure_torq_dmabuf_flags()
        nnnr_path = self.models_dir / "nnnr3_380k_sl2610.vmfb"
        vad_path = self.models_dir / "aec_vad_sl2610.vmfb"

        if nnnr_path.exists():
            try:
                self._nnnr_handles = self._load_vmfb(nnnr_path)
                self._nnnr_fn = self._nnnr_handles[3]
                self.nnnr_ready = True
            except Exception:
                self.nnnr_ready = False

        if vad_path.exists():
            try:
                self._vad_handles = self._load_vmfb(vad_path)
                self._vad_fn = self._vad_handles[3]
                self.vad_ready = True
            except Exception:
                self.vad_ready = False

        self.reset()

    def reset(self) -> None:
        self._mic_l_hist.fill(0.0)
        self._mic_r_hist.fill(0.0)
        self._ola_tail.fill(0.0)
        self.last_vad_prob = 0.0
        self.last_vad_speech = False
        self._vad_hangover = 0
        self.last_npu_ms = 0.0
        if _TORQ_AVAILABLE:
            self._nnnr_state = np.zeros((1, 16, 128), dtype=ml_dtypes.bfloat16)
            self._vad_state = np.zeros((1, 16, 64), dtype=ml_dtypes.bfloat16)

    def process_frame(
        self,
        mic_l_s16: np.ndarray,
        mic_r_s16: np.ndarray,
        run_nnnr: bool = False,
        run_vad: bool = False,
    ) -> tuple[np.ndarray, float, float]:
        """Process one 256-sample stereo frame in raw int16 float32 scale [-32768, 32767].

        Uses single-channel primary DMIC (mic_l_s16) to avoid spatial comb-filtering:
        - NNNR3 : [1, 1, 1, 256] normalized [-1, 1] Hann STFT mag (bins 0:256), unit synthesis OLA,
                  mask floored at 0.06 (~-24 dB) to prevent muffled consonants
        - AI-VAD: [1, 2, 1, 256] int16-scaled STFT mag stacked as [mag_i16, mag_i16]

        Returns:
            (out_mono_s16_f32, vad_prob, npu_ms)
        """
        mic_mono = mic_l_s16
        if not self.ready or (not run_nnnr and not run_vad):
            self._mic_l_hist = mic_l_s16.copy()
            self._mic_r_hist = mic_r_s16.copy()
            self.last_npu_ms = 0.0
            if not run_vad:
                self.last_vad_prob = 0.0
                self.last_vad_speech = False
                self._vad_hangover = 0
            return mic_mono, self.last_vad_prob, 0.0

        # 512-point Hann STFT on primary DMIC (buf_l) in normalized [-1, 1] scale
        buf_l = np.concatenate([self._mic_l_hist, mic_l_s16])
        self._mic_l_hist = mic_l_s16.copy()
        self._mic_r_hist = mic_r_s16.copy()

        buf_m_norm = buf_l / 32768.0
        spec_m = np.fft.rfft(buf_m_norm * self._hann)
        mag_norm = np.abs(spec_m[:256]).astype(np.float32)

        t0 = time.perf_counter()
        out_mono = mic_mono

        # 1) Torq NPU NNNR3 (Neural Network Noise Reduction)
        if run_nnnr and self.nnnr_ready and self._nnnr_fn is not None:
            in_mag = mag_norm.reshape(1, 1, 1, 256).astype(ml_dtypes.bfloat16)
            mask_dev, state_dev = self._nnnr_fn(in_mag, self._nnnr_state)
            mask = np.asarray(mask_dev.to_host(), dtype=np.float32).reshape(256)
            self._nnnr_state = state_dev.to_host()

            np.clip(mask, self._mask_floor, 1.0, out=mask)
            clean_spec = spec_m.copy()
            clean_spec[:256] *= mask
            clean_spec[256] *= mask[255]
            time_512 = np.fft.irfft(clean_spec, n=self.N_FFT).astype(np.float32)
            out_mono_norm = self._ola_tail + time_512[: self.HOP]
            self._ola_tail = time_512[self.HOP :].copy()
            out_mono = out_mono_norm * 32768.0
        else:
            self._ola_tail = (buf_m_norm[self.HOP :] * self._hann[self.HOP :]).copy()

        # 2) Torq NPU AI-VAD (2-ch AEC-VAD: ch0=raw mic mag, ch1=AEC residual mag)
        # When no speaker echo is cancelled, residual == mic -> [mag_i16, mag_i16].
        if run_vad and self.vad_ready and self._vad_fn is not None:
            mag_i16 = mag_norm * 32768.0
            vad_in = np.stack([mag_i16, mag_i16], axis=0).reshape(1, 2, 1, 256).astype(ml_dtypes.bfloat16)
            vad_dev, vstate_dev = self._vad_fn(vad_in, self._vad_state)
            self._vad_state = vstate_dev.to_host()
            raw_v = float(np.asarray(vad_dev.to_host(), dtype=np.float32).flat[0])
            raw_v = max(0.0, min(1.0, raw_v))
            # Fast attack / smooth release for probability readout
            if raw_v >= self.last_vad_prob:
                self.last_vad_prob = 0.7 * raw_v + 0.3 * self.last_vad_prob
            else:
                self.last_vad_prob = 0.15 * raw_v + 0.85 * self.last_vad_prob

            # Dual-threshold hysteresis (0.30 / 0.15) + 400 ms hangover
            # prevents flickering on unvoiced consonants & inter-word pauses.
            if raw_v >= self._vad_enter_th:
                self.last_vad_speech = True
                self._vad_hangover = self._vad_hangover_frames
            elif self.last_vad_speech:
                if raw_v >= self._vad_exit_th:
                    self._vad_hangover = self._vad_hangover_frames
                elif self._vad_hangover > 0:
                    self._vad_hangover -= 1
                else:
                    self.last_vad_speech = False
        else:
            self.last_vad_prob = 0.0
            self.last_vad_speech = False
            self._vad_hangover = 0

        self.last_npu_ms = (time.perf_counter() - t0) * 1000.0
        return out_mono, self.last_vad_prob, self.last_npu_ms
