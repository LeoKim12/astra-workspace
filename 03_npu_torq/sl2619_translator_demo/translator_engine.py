#!/usr/bin/env python3
"""
SL2619 Offline 4-Language Speech-to-Speech Translation Backend (KO <-> EN / JA / ZH).

Components (no dependency on torq.runtime — runs directly on SL2619 Yocto OOBE):
  - STT : SenseVoice-Small INT8 (sherpa-onnx, auto lang detect, KO/EN/JA/ZH)
  - MT  : Qwen3-0.6B GPTQ-INT4 on Synaptics Torq T1 NPU (/dev/torq via iree.runtime)
          with CJK+EN trimmed LM head (lm_head_cjk.vmfb, 130,432 tokens)
  - TTS : Supertonic-3 INT8 (KO/EN/JA, 44.1 kHz, no espeak-ng)
          + vits-icefall-zh-aishell3 (ZH, 8 kHz, pure lexicon + FSTs)
"""

from __future__ import annotations

import gc
import json
import mmap
import re
import time
import wave
from pathlib import Path
from typing import Callable

import numpy as np

try:
    import ml_dtypes
    import iree.runtime as ireert

    _IREE_AVAILABLE = True
except Exception:
    ml_dtypes = None
    ireert = None
    _IREE_AVAILABLE = False

try:
    from tokenizers import Tokenizer

    _TOKENIZERS_AVAILABLE = True
except Exception:
    Tokenizer = None
    _TOKENIZERS_AVAILABLE = False

try:
    import sherpa_onnx

    _SHERPA_AVAILABLE = True
except Exception:
    sherpa_onnx = None
    _SHERPA_AVAILABLE = False


DEMO_ROOT = Path(__file__).resolve().parent
DEFAULT_MODELS_DIR = DEMO_ROOT / "models"
DEFAULT_QWEN_DIR = DEFAULT_MODELS_DIR / "qwen3"
DEFAULT_SPEECH_DIR = DEFAULT_MODELS_DIR / "speech"

DEFAULT_SENSEVOICE_DIR = (
    DEFAULT_SPEECH_DIR / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
)
DEFAULT_SUPERTONIC_DIR = (
    DEFAULT_SPEECH_DIR / "sherpa-onnx-supertonic-3-tts-int8-2026-05-11"
)
DEFAULT_ZH_VITS_DIR = DEFAULT_SPEECH_DIR / "vits-icefall-zh-aishell3"

_NPU_DEVFREQ_DIR = Path("/sys/class/devfreq/f7600000.synpu")

LANG_NAMES = {
    "ko": "Korean",
    "en": "English",
    "ja": "Japanese",
    "zh": "Chinese",
}

SUPPORTED_LANGS = ("ko", "en", "ja", "zh")


def set_npu_max_freq(enable: bool = True) -> tuple[bool, str]:
    """Configure SL2619 Torq NPU devfreq governor to max (or min) frequency."""
    gov_path = _NPU_DEVFREQ_DIR / "governor"
    if not gov_path.exists():
        return False, "NPU devfreq not available"
    try:
        cur_gov = gov_path.read_text().strip()
        if cur_gov != "userspace":
            gov_path.write_text("userspace")
        set_freq_path = _NPU_DEVFREQ_DIR / "userspace" / "set_freq"
        bound_path = _NPU_DEVFREQ_DIR / ("max_freq" if enable else "min_freq")
        if set_freq_path.exists() and bound_path.exists():
            freq = bound_path.read_text().strip()
            if freq:
                set_freq_path.write_text(freq)
                return True, f"NPU freq set to {freq} Hz"
        return False, "userspace set_freq control not present"
    except Exception as exc:
        return False, f"NPU freq update skipped: {exc}"


def _infer_lang_from_text(text: str) -> str:
    """Fallback script-based language detector when SenseVoice lang tag is missing."""
    has_hangul = False
    has_kana = False
    has_han = False
    has_latin = False
    for ch in text:
        cp = ord(ch)
        if 0xAC00 <= cp <= 0xD7AF or 0x1100 <= cp <= 0x11FF or 0x3130 <= cp <= 0x318F:
            has_hangul = True
        elif 0x3040 <= cp <= 0x30FF or 0x31F0 <= cp <= 0x31FF:
            has_kana = True
        elif 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF:
            has_han = True
        elif ("A" <= ch <= "Z") or ("a" <= ch <= "z"):
            has_latin = True
    if has_hangul:
        return "ko"
    if has_kana:
        return "ja"
    if has_han:
        return "zh"
    if has_latin:
        return "en"
    return "en"


def _normalize_lang(raw_tag: str, text: str = "") -> str:
    tag = (raw_tag or "").strip().lower().strip("<|>")
    if tag in ("ko", "korean"):
        return "ko"
    if tag in ("en", "english"):
        return "en"
    if tag in ("ja", "japanese"):
        return "ja"
    if tag in ("zh", "yue", "chinese"):
        # SenseVoice occasionally tags short Mandarin/Korean clips as <|yue|>
        if text:
            inferred = _infer_lang_from_text(text)
            if inferred in ("ko", "ja", "en"):
                return inferred
        return "zh"
    return _infer_lang_from_text(text)


def resample_audio_f32(pcm: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """Resample 1-D float32 audio with anti-aliasing FIR low-pass when downsampling."""
    pcm = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if src_sr == dst_sr or len(pcm) == 0:
        return pcm
    if dst_sr < src_sr and len(pcm) > 64:
        fc = 0.42 * float(dst_sr) / float(src_sr)
        ntap = 63
        n = np.arange(ntap, dtype=np.float64) - (ntap - 1) / 2.0
        h = 2.0 * fc * np.sinc(2.0 * fc * n) * np.blackman(ntap)
        h /= np.sum(h)
        pcm = np.convolve(pcm, h.astype(np.float32), mode="same")
    n_out = max(1, int(round(len(pcm) * float(dst_sr) / float(src_sr))))
    x_old = np.arange(len(pcm), dtype=np.float64)
    x_new = np.linspace(0.0, len(pcm) - 1, n_out, dtype=np.float64)
    return np.interp(x_new, x_old, pcm).astype(np.float32)


def to_i2s_48k_stereo_s16(pcm_f32: np.ndarray, src_sr: int) -> np.ndarray:
    """Convert mono float32 TTS audio to 48 kHz stereo int16 for SL2619 hw:1,1."""
    pcm = np.asarray(pcm_f32, dtype=np.float32).reshape(-1)
    if len(pcm) == 0:
        return np.zeros((0, 2), dtype=np.int16)
    peak = float(np.max(np.abs(pcm)))
    if peak > 0.95:
        pcm = pcm * (0.92 / peak)
    pcm_48k = resample_audio_f32(pcm, src_sr, 48000)
    mono_s16 = np.clip(pcm_48k * 32767.0, -32768.0, 32767.0).astype(np.int16)
    return np.column_stack((mono_s16, mono_s16))


def _get_vm_rss_mb() -> float:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    except Exception:
        pass
    return 0.0


def _get_free_mem_summary() -> str:
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] in ("MemTotal:", "MemAvailable:", "MemFree:"):
                info[parts[0][:-1]] = int(parts[1]) / 1024.0
        return (
            f"total={info.get('MemTotal', 0):.0f}MB "
            f"avail={info.get('MemAvailable', 0):.0f}MB "
            f"free={info.get('MemFree', 0):.0f}MB"
        )
    except Exception:
        return "unknown"


class SenseVoiceSTT:
    """Offline multilingual STT (KO/EN/JA/ZH) using SenseVoice-Small INT8."""

    def __init__(
        self,
        model_dir: str | Path = DEFAULT_SENSEVOICE_DIR,
        num_threads: int = 2,
    ) -> None:
        if not _SHERPA_AVAILABLE:
            raise RuntimeError("sherpa_onnx is not installed")
        self.model_dir = Path(model_dir)
        model_path = self.model_dir / "model.int8.onnx"
        tokens_path = self.model_dir / "tokens.txt"
        if not model_path.exists():
            raise FileNotFoundError(f"SenseVoice model not found: {model_path}")
        t0 = time.perf_counter()
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model_path),
            tokens=str(tokens_path),
            num_threads=num_threads,
            use_itn=True,
            language="auto",
        )
        self.load_ms = (time.perf_counter() - t0) * 1000.0

    def transcribe(
        self, samples_f32_16k: np.ndarray, sample_rate: int = 16000
    ) -> tuple[str, str, float]:
        """Return (normalized_lang, text, elapsed_ms)."""
        pcm = np.asarray(samples_f32_16k, dtype=np.float32).reshape(-1)
        if sample_rate != 16000:
            pcm = resample_audio_f32(pcm, sample_rate, 16000)
        if len(pcm) == 0:
            return "en", "", 0.0
        t0 = time.perf_counter()
        stream = self._recognizer.create_stream()
        stream.accept_waveform(16000, pcm)
        self._recognizer.decode_stream(stream)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        res = stream.result
        text = (res.text or "").strip()
        lang = _normalize_lang(getattr(res, "lang", ""), text)
        return lang, text, dt_ms

    def unload(self) -> None:
        self._recognizer = None
        gc.collect()


def _parse_abi_shapes(decl: str) -> tuple[list[tuple[int, ...]], list[tuple[int, ...]]]:
    """Parse tensor shapes from IREE `iree.abi.declaration` string."""
    if "->" not in decl:
        return [], []
    in_part, out_part = decl.split("->", 1)

    def _extract(seg: str) -> list[tuple[int, ...]]:
        shapes: list[tuple[int, ...]] = []
        for m in re.finditer(r"tensor<([^>]+)>", seg):
            dims = m.group(1).split("x")[:-1]  # strip dtype token
            shape = tuple(int(d) for d in dims if d.isdigit())
            shapes.append(shape)
        return shapes

    return _extract(in_part), _extract(out_part)


class Qwen3TorqTranslator:
    """
    Offline 4-language translator running Qwen3-0.6B GPTQ-INT4 directly on Torq NPU.

    Uses:
      - transformer.vmfb (v2.3.0, @main): ReadOnlyKVCache (28 layers x [1, 256, 16, 128] bf16)
      - lm_head_cjk.vmfb (2.3.1, @lm_head_cjk): CJK+EN trimmed LM head (130,432 logits)
      - token_embeddings.npy (mmap, raw |V2 -> bfloat16)
      - token_id_lut_cjk.npy (int32 vocab remap)
    """

    def __init__(
        self,
        model_dir: str | Path = DEFAULT_QWEN_DIR,
        transformer_name: str = "transformer.vmfb",
        lm_head_name: str = "lm_head_cjk.vmfb",
        lut_name: str = "token_id_lut_cjk.npy",
    ) -> None:
        if not _IREE_AVAILABLE:
            raise RuntimeError("iree.runtime / ml_dtypes not available")
        if not _TOKENIZERS_AVAILABLE:
            raise RuntimeError("tokenizers package not available")

        self.model_dir = Path(model_dir)
        t0 = time.perf_counter()

        # Load config, tokenizer, embeddings (mmap), and CJK LUT
        with open(self.model_dir / "config.json", "r", encoding="utf-8") as f:
            self._config = json.load(f)
        tok = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
        self._tokenizer = tok.compile() if hasattr(tok, "compile") else tok

        embs = np.load(str(self.model_dir / "token_embeddings.npy"), mmap_mode="r")
        if embs.dtype == np.dtype("V2"):
            embs = embs.view(ml_dtypes.bfloat16)
        self._embs = embs
        self._hidden_size = int(embs.shape[-1])
        self._lut = np.load(str(self.model_dir / lut_name)).astype(np.int32)

        # Special / stop tokens
        eos_cfg = self._config.get("eos_token_id", 151645)
        eos_list = eos_cfg if isinstance(eos_cfg, list) else [eos_cfg]
        self._stop_ids: set[int] = set(int(x) for x in eos_list)
        for tok in ("<|im_end|>", "<|endoftext|>"):
            tid = self._tokenizer.token_to_id(tok)
            if tid is not None:
                self._stop_ids.add(int(tid))

        # Shared Torq HAL device + VM instance (dmabuf + device_io matches torq-examples)
        try:
            ireert.flags.parse_flags(
                "--torq_hw_type=astra_machina",
                "--torq_device_allocator=dmabuf",
            )
        except Exception:
            pass
        self._dev = ireert.get_device("torq")
        self._inst = ireert.VmInstance()
        self._hal = ireert.create_hal_module(self._inst, self._dev)
        self._keepalive: list[object] = []

        self._body_fn, body_abi = self._load_vmfb(
            self.model_dir / transformer_name, preferred_fn="main"
        )
        self._lm_head_fn, lm_abi = self._load_vmfb(
            self.model_dir / lm_head_name, preferred_fn="lm_head_cjk"
        )

        # Parse KV cache layout from transformer ABI declaration
        in_shapes, out_shapes = _parse_abi_shapes(body_abi)
        if len(in_shapes) >= 3 and len(out_shapes) >= 2:
            self._n_kv = len(out_shapes) - 1
            self._n_non_kv_inputs = len(in_shapes) - self._n_kv
            self._kv_shape = in_shapes[self._n_non_kv_inputs]
            self._kv_out_shape = out_shapes[1]
        else:
            # Fallback matching verified SL2610 Qwen3-0.6B v2.3.0 export
            self._n_kv = 28
            self._n_non_kv_inputs = 2
            self._kv_shape = (1, 256, 16, 128)
            self._kv_out_shape = (1, 1, 16, 128)

        self._readonly_kv = self._kv_out_shape != self._kv_shape
        self._rows_axis = 1
        self._max_seq_len = int(self._kv_shape[self._rows_axis])
        self._row_bytes = int(np.prod(self._kv_shape[self._rows_axis + 1 :])) * 2  # bf16
        self._kv_zero_template = np.zeros(self._kv_shape, dtype=ml_dtypes.bfloat16)
        self._kv_total_bytes = int(np.prod(self._kv_shape)) * 2  # bf16
        self._kv_zero_dev = ireert.asdevicearray(
            self._dev, self._kv_zero_template, implicit_host_transfer=True
        )
        self._kv_caches: list[object] = [
            ireert.asdevicearray(
                self._dev, self._kv_zero_template, implicit_host_transfer=True
            )
            for _ in range(self._n_kv)
        ]
        self._copy_sem = self._dev.create_semaphore(0)
        self._copy_seq = 0

        lm_in_shapes, lm_out_shapes = _parse_abi_shapes(lm_abi)
        if lm_out_shapes and lm_out_shapes[0][-1] != len(self._lut):
            raise ValueError(
                f"LUT size {len(self._lut)} != lm_head logits {lm_out_shapes[0][-1]}"
            )

        self.load_ms = (time.perf_counter() - t0) * 1000.0

    @property
    def max_seq_len(self) -> int:
        return self._max_seq_len

    def _load_vmfb(self, path: Path, preferred_fn: str = "main"):
        if not path.exists():
            raise FileNotFoundError(f"VMFB not found: {path}")
        with open(path, "rb") as f:
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            mm.madvise(mmap.MADV_WILLNEED)
        except Exception:
            pass
        vm = ireert.VmModule.wrap_buffer(self._inst, mm)
        ctx = ireert.SystemContext(vm_modules=[self._hal, vm])
        mod = ctx.modules[vm.name]
        fn_names = [n for n in vm.function_names if not n.startswith("__") and not n.startswith("$")]
        fn_name = preferred_fn if preferred_fn in fn_names else fn_names[0]
        fn = mod[fn_name]
        abi = fn.vm_function.reflection.get("iree.abi.declaration", "")
        self._keepalive.append((mm, vm, ctx, mod))
        return fn, abi

    def reset_cache(self) -> None:
        if not self._kv_caches:
            return
        cb = ireert.HalCommandBuffer(self._dev)
        src = self._kv_zero_dev._buffer_view.get_buffer()
        for dst_arr in self._kv_caches:
            cb.copy(src, dst_arr._buffer_view.get_buffer(), 0, 0, self._kv_total_bytes)
        cb.end()
        self._copy_seq += 1
        self._dev.queue_execute(
            cb,
            [(self._copy_sem, self._copy_seq - 1)],
            [(self._copy_sem, self._copy_seq)],
        )
        self._copy_sem.wait(self._copy_seq)

    def unload(self) -> None:
        self._kv_caches = []
        self._kv_zero_dev = None
        self._body_fn = None
        self._lm_head_fn = None
        self._keepalive = []
        self._embs = None
        gc.collect()

    def _update_kv(self, kv_updates: list[object], pos: int) -> None:
        if not self._readonly_kv:
            self._kv_caches = kv_updates
            return
        cb = ireert.HalCommandBuffer(self._dev)
        offset = pos * self._row_bytes
        for i in range(self._n_kv):
            src = kv_updates[i]._buffer_view.get_buffer()
            dst = self._kv_caches[i]._buffer_view.get_buffer()
            cb.copy(src, dst, 0, offset, self._row_bytes)
        cb.end()
        self._copy_seq += 1
        self._dev.queue_execute(
            cb,
            [(self._copy_sem, self._copy_seq - 1)],
            [(self._copy_sem, self._copy_seq)],
        )
        self._copy_sem.wait(self._copy_seq)

    def _step(self, token_id: int, pos: int, run_lm_head: bool) -> int | None:
        # Fresh device copy prevents issues with output0 {iree.abi.tied = 0}
        emb = np.array(self._embs[token_id], copy=True).reshape(1, 1, self._hidden_size)
        pos_arr = np.array([[pos]], dtype=np.int32)
        emb_dev = ireert.asdevicearray(self._dev, emb, implicit_host_transfer=True)
        pos_dev = ireert.asdevicearray(self._dev, pos_arr, implicit_host_transfer=True)
        results = self._body_fn(emb_dev, pos_dev, *self._kv_caches)
        if not isinstance(results, tuple):
            results = (results,)
        hidden = results[0]
        self._update_kv(list(results[1 : 1 + self._n_kv]), pos)

        if not run_lm_head:
            del results, emb_dev, pos_dev
            return None

        lm_res = self._lm_head_fn(hidden)
        logits_dev = lm_res[0] if isinstance(lm_res, tuple) else lm_res
        logits = np.asarray(logits_dev.to_host()).reshape(-1)
        del results, hidden, lm_res, logits_dev, emb_dev, pos_dev
        # Convert bf16 -> float32 if needed for safe argmax
        if logits.dtype == np.dtype("V2"):
            logits = logits.view(ml_dtypes.bfloat16)
        logits_f32 = logits.astype(np.float32)
        idx = int(np.argmax(logits_f32))
        return int(self._lut[idx])

    def _build_prompt_ids(self, text: str, src_lang: str, tgt_lang: str) -> list[int]:
        src_name = LANG_NAMES.get(src_lang, "Korean")
        tgt_name = LANG_NAMES.get(tgt_lang, "English")
        sys_prompt = (
            f"You are a translator. Translate {src_name} to {tgt_name}. "
            "Output only the translation."
        )
        prompt = (
            f"<|im_start|>system\n{sys_prompt}<|im_end|>\n"
            f"<|im_start|>user\n{text.strip()}<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )
        return list(self._tokenizer.encode(prompt).ids)

    def translate(
        self,
        text: str,
        src_lang: str,
        tgt_lang: str,
        max_new_tokens: int = 64,
        on_token: Callable[[str], None] | None = None,
    ) -> dict:
        text = (text or "").strip()
        if not text:
            return {
                "text": "",
                "tokens": 0,
                "prefill_ms": 0.0,
                "decode_ms": 0.0,
                "total_ms": 0.0,
                "tok_per_sec": 0.0,
            }

        self.reset_cache()
        prompt_ids = self._build_prompt_ids(text, src_lang, tgt_lang)
        # Keep room for generation inside the 256-token KV window
        max_prompt = self._max_seq_len - 16
        if len(prompt_ids) > max_prompt:
            prompt_ids = prompt_ids[:max_prompt]

        avail_gen = min(max_new_tokens, self._max_seq_len - len(prompt_ids))

        t_prefill_start = time.perf_counter()
        next_tok = None
        for pos, tid in enumerate(prompt_ids):
            is_last = pos == len(prompt_ids) - 1
            next_tok = self._step(tid, pos, run_lm_head=is_last)
        prefill_ms = (time.perf_counter() - t_prefill_start) * 1000.0

        gen_ids: list[int] = []
        pos = len(prompt_ids)
        t_decode_start = time.perf_counter()
        for _ in range(max(0, avail_gen)):
            if next_tok is None or next_tok in self._stop_ids:
                break
            gen_ids.append(next_tok)
            if on_token is not None:
                on_token(self._tokenizer.decode(gen_ids, skip_special_tokens=True))
            if pos >= self._max_seq_len - 1:
                break
            next_tok = self._step(next_tok, pos, run_lm_head=True)
            pos += 1
        decode_ms = (time.perf_counter() - t_decode_start) * 1000.0

        out_text = self._tokenizer.decode(gen_ids, skip_special_tokens=True)
        out_text = re.sub(r"<think>.*?</think>", "", out_text, flags=re.DOTALL).strip()
        gc.collect()
        n_tok = len(gen_ids)
        total_ms = prefill_ms + decode_ms
        # Note: first token comes from last prefill step; decode rate uses decode steps
        tok_per_sec = (n_tok / (decode_ms / 1000.0)) if decode_ms > 0 and n_tok > 0 else 0.0
        return {
            "text": out_text,
            "tokens": n_tok,
            "prefill_tokens": len(prompt_ids),
            "prefill_ms": prefill_ms,
            "decode_ms": decode_ms,
            "total_ms": total_ms,
            "tok_per_sec": tok_per_sec,
        }


class MultiLangTTS:
    """
    Lazy-loading 4-language TTS backend:
      - KO / EN / JA : Supertonic-3 INT8 (44.1 kHz, no espeak-ng, fast flow-matching)
      - ZH           : vits-icefall-zh-aishell3 (8 kHz, pure lexicon + FSTs)
    """

    def __init__(
        self,
        supertonic_dir: str | Path = DEFAULT_SUPERTONIC_DIR,
        zh_vits_dir: str | Path = DEFAULT_ZH_VITS_DIR,
        num_threads: int = 2,
        supertonic_steps: int = 3,
        supertonic_sid: int = 0,
        zh_sid: int = 21,
    ) -> None:
        if not _SHERPA_AVAILABLE:
            raise RuntimeError("sherpa_onnx is not installed")
        self.supertonic_dir = Path(supertonic_dir)
        self.zh_vits_dir = Path(zh_vits_dir)
        self.num_threads = num_threads
        self.supertonic_steps = supertonic_steps
        self.supertonic_sid = supertonic_sid
        self.zh_sid = zh_sid
        self._st_tts = None
        self._zh_tts = None
        self.last_load_ms = 0.0

    def _ensure_supertonic(self):
        if self._st_tts is not None:
            return self._st_tts
        d = self.supertonic_dir
        t0 = time.perf_counter()
        cfg = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                supertonic=sherpa_onnx.OfflineTtsSupertonicModelConfig(
                    duration_predictor=str(d / "duration_predictor.int8.onnx"),
                    text_encoder=str(d / "text_encoder.int8.onnx"),
                    vector_estimator=str(d / "vector_estimator.int8.onnx"),
                    vocoder=str(d / "vocoder.int8.onnx"),
                    tts_json=str(d / "tts.json"),
                    unicode_indexer=str(d / "unicode_indexer.bin"),
                    voice_style=str(d / "voice.bin"),
                ),
                num_threads=self.num_threads,
            )
        )
        self._st_tts = sherpa_onnx.OfflineTts(cfg)
        self.last_load_ms = (time.perf_counter() - t0) * 1000.0
        return self._st_tts

    def _ensure_zh(self):
        if self._zh_tts is not None:
            return self._zh_tts
        d = self.zh_vits_dir
        fsts = ",".join(
            str(d / n)
            for n in ("phone.fst", "date.fst", "number.fst", "new_heteronym.fst")
            if (d / n).exists()
        )
        t0 = time.perf_counter()
        cfg = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                    model=str(d / "model.onnx"),
                    lexicon=str(d / "lexicon.txt"),
                    tokens=str(d / "tokens.txt"),
                ),
                num_threads=self.num_threads,
            ),
            rule_fsts=fsts,
        )
        self._zh_tts = sherpa_onnx.OfflineTts(cfg)
        self.last_load_ms = (time.perf_counter() - t0) * 1000.0
        return self._zh_tts

    def unload(self) -> None:
        self._st_tts = None
        self._zh_tts = None
        gc.collect()

    def synthesize(
        self, text: str, lang: str, speed: float = 1.0
    ) -> tuple[np.ndarray, int, float]:
        """Return (pcm_f32, sample_rate, elapsed_ms)."""
        text = (text or "").strip()
        lang = (lang or "en").lower()
        if not text:
            return np.zeros(0, dtype=np.float32), 16000, 0.0

        t0 = time.perf_counter()
        if lang == "zh":
            tts = self._ensure_zh()
            audio = tts.generate(text, sid=self.zh_sid, speed=speed)
        else:
            tts = self._ensure_supertonic()
            gc_cfg = sherpa_onnx.GenerationConfig()
            gc_cfg.sid = self.supertonic_sid
            gc_cfg.speed = speed
            gc_cfg.num_steps = self.supertonic_steps
            gc_cfg.extra = {"lang": lang if lang in ("ko", "en", "ja") else "en"}
            audio = tts.generate(text, gc_cfg)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        samples = np.asarray(audio.samples, dtype=np.float32)
        peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
        if peak > 0.95:
            samples = samples * (0.92 / peak)
        return samples, int(audio.sample_rate), dt_ms


def _self_test() -> int:
    print(f"=== SL2619 Translator Backend Self-Test ===")
    print(f"Memory before: {_get_free_mem_summary()} | VmRSS={_get_vm_rss_mb():.1f} MB")
    ok_clk, msg_clk = set_npu_max_freq(True)
    print(f"NPU clock: {ok_clk} ({msg_clk})")

    # 1. Qwen3 Torq NPU Translation (all 6 directions)
    print("\n--- [1/3] Qwen3-0.6B Torq NPU Translation (6 directions) ---")
    mt = Qwen3TorqTranslator()
    print(f"Loaded Qwen3 (transformer + lm_head_cjk) in {mt.load_ms:.0f} ms | VmRSS={_get_vm_rss_mb():.1f} MB")

    tests = [
        ("ko", "en", "안녕하세요, 반갑습니다. 오늘 날씨가 좋네요."),
        ("en", "ko", "Hello, nice to meet you. Where is the nearest subway station?"),
        ("ko", "ja", "안녕하세요, 만나서 반갑습니다."),
        ("ja", "ko", "こんにちは、お元気ですか？"),
        ("ko", "zh", "안녕하세요, 오늘 점심 뭐 먹을까요?"),
        ("zh", "ko", "你好，请问今天天气怎么样？"),
    ]
    for src, tgt, src_txt in tests:
        res = mt.translate(src_txt, src, tgt, max_new_tokens=64)
        print(
            f"  [{src.upper()}->{tgt.upper()}] {src_txt!r} => {res['text']!r} | "
            f"in={res['prefill_tokens']}t ({res['prefill_ms']:.0f}ms) "
            f"out={res['tokens']}t ({res['decode_ms']:.0f}ms, {res['tok_per_sec']:.2f} tok/s)"
        )
    print(f"Memory after Qwen3: {_get_free_mem_summary()} | VmRSS={_get_vm_rss_mb():.1f} MB")

    # 2. Multi-language TTS (KO/EN/JA Supertonic-3 + ZH VITS)
    print("\n--- [2/3] Multi-Language TTS (Supertonic-3 + VITS-ZH) ---")
    tts = MultiLangTTS(num_threads=2, supertonic_steps=3)
    tts_samples: dict[str, tuple[np.ndarray, int]] = {}
    for lang, txt in [
        ("ko", "안녕하세요, 반갑습니다."),
        ("en", "Hello, nice to meet you."),
        ("ja", "こんにちは、お元気ですか？"),
        ("zh", "你好，请问今天天气怎么样？"),
    ]:
        pcm, sr, dt_ms = tts.synthesize(txt, lang)
        dur = len(pcm) / sr if sr else 0.0
        rtf = (dt_ms / 1000.0) / dur if dur > 0 else -1.0
        peak = float(np.max(np.abs(pcm))) if len(pcm) else 0.0
        print(
            f"  [{lang.upper()}] sr={sr:5d} dur={dur:.2f}s peak={peak:.3f} "
            f"synth={dt_ms:.0f}ms RTF={rtf:.2f} text={txt!r}"
        )
        tts_samples[lang] = (pcm, sr)
    print(f"Memory after Qwen3+TTS: {_get_free_mem_summary()} | VmRSS={_get_vm_rss_mb():.1f} MB")

    # 3. SenseVoice STT round-trip on TTS audio
    print("\n--- [3/3] SenseVoice-Small STT Round-Trip ---")
    stt = SenseVoiceSTT(num_threads=2)
    print(f"Loaded SenseVoice in {stt.load_ms:.0f} ms | VmRSS={_get_vm_rss_mb():.1f} MB")
    for lang, (pcm, sr) in tts_samples.items():
        pcm16 = resample_audio_f32(pcm, sr, 16000)
        det_lang, txt, dt_ms = stt.transcribe(pcm16, 16000)
        dur = len(pcm16) / 16000.0
        rtf = (dt_ms / 1000.0) / dur if dur > 0 else -1.0
        print(f"  [{lang.upper()}] det={det_lang} dur={dur:.2f}s stt={dt_ms:.0f}ms RTF={rtf:.2f} text={txt!r}")

    print(f"\nFinal Memory: {_get_free_mem_summary()} | VmRSS={_get_vm_rss_mb():.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(_self_test())
