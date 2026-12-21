# SL2619 Offline 4-Language Speech-to-Speech Translator Demo

Synaptics **Astra Machina SL2619 Rev A RDK** (`SL2610` family, 2 GB DDR4, Torq T1 NPU 1 TOPS) 기반의 완전 오프라인 **4개국어(`KO ↔ EN / JA / ZH`) 음성 통역 데모**입니다.

Waveshare 7" MIPI-DSI 800×480 풀터치 LCD 위에서 `PyQt6` GUI로 동작하며, **Torq NPU 오디오 전처리(NNNR3 + AI-VAD)**, **다국어 STT(SenseVoice-Small)**, **Torq NPU LLM 번역(Qwen3-0.6B INT4 + CJK+EN LM Head)**, **다국어 TTS(Supertonic-3 + VITS-ZH)**를 단일 프로세스·하프듀플렉스(Half-Duplex) 구조로 통합했습니다.

---

## 1. 하드웨어 및 OS 환경

| 항목 | 사양 / 설정 |
| :--- | :--- |
| **보드** | Synaptics Astra Machina SL2619 Rev A RDK (`scarthgap_6.12_v2.7.0`, Linux 6.12.113 aarch64) |
| **NPU / 런타임** | Synaptics Torq T1 (`/dev/torq`, Torq Runtime `2.3.1`, `iree.runtime` + `ml_dtypes==0.5.1`) |
| **디스플레이** | Waveshare 7" MIPI-DSI (`800×480`, Weston Wayland, `Noto Sans CJK` 폰트) |
| **오디오 입력** | 온보드 2-DMIC (`plughw:1,3`, 4ch 캡처 중 `ch2:ch3` 추출, 16 kHz) |
| **오디오 출력** | 40-pin I2S2 → 외부 MAX98357A + Speaker (`hw:1,1`, 48 kHz S16_LE Stereo) |
| **기타 패키지** | `PyQt6`, `numpy`, `sherpa-onnx==2.0.4`, `sherpa-onnx-core==2.0.4`, `tokenizers==1.0.0` |

---

## 2. 전체 파이프라인 아키텍처 (Half-Duplex)

```mermaid
flowchart LR
    MIC["Onboard 2-DMIC<br/>plughw:1,3 (16 kHz)"] --> GAIN["Digital Mic Gain<br/>(1x/4x/16x/32x)"]
    GAIN --> NPU_FE["Torq NPU Front-End<br/>NNNR3 (2.1ms) + AI-VAD (0.7ms)"]
    NPU_FE -->|"Speech Onset/End<br/>320ms Pre-roll"| CLOSE_MIC["Close arecord<br/>(Half-Duplex)"]
    CLOSE_MIC --> STT["SenseVoice-Small INT8<br/>(2024-07-17, Auto KO/EN/JA/ZH)"]
    STT --> MT["Qwen3-0.6B INT4 on Torq NPU<br/>transformer v2.3.0 + lm_head_cjk (130,432)"]
    MT -->|"Live Token Stream"| TTS["MultiLang TTS<br/>Supertonic-3 (KO/EN/JA) / VITS-ZH"]
    TTS -->|"600ms Lead + 48kHz Resample"| SPK["I2S2 -> MAX98357A<br/>hw:1,1 (48 kHz Stereo)"]
```

- **Strict Half-Duplex**: 발화 종료(AI-VAD) 또는 `Send Now` 직후 `arecord`를 완전히 닫은 뒤 Qwen3 Torq NPU 번역과 TTS 재생을 수행하므로, 스피커 출력이 마이크에 재유입되는 에코 오동작과 `/dev/torq` 경합이 발생하지 않습니다.

---

## 3. 소스 파일 구성

| 파일 | 역할 |
| :--- | :--- |
| [app.py](app.py) | 800×480 `PyQt6` 터치 GUI (`Audio Test` 페이지 + `Translator` 페이지, `Noto Sans CJK` 로드, 20 Hz UI 갱신 및 스타일 캐싱) |
| [audio_pipeline.py](audio_pipeline.py) | ALSA `arecord`/`aplay` 제어, 온보드 DMIC `GPIO9 PDM_DI1` 핀먹스 자동 설정, 16→48 kHz 3-phase Blackman windowed-sinc FIR 업샘플러, `play_pcm_f32()`(600 ms 콜드스타트 패딩 + 200 ms tail) |
| [audio_dsp.py](audio_dsp.py) | 디지털 마이크 게인(`1x`/`4x`/`16x`/`32x`), NLMS AEC 훅, `TorqAudioFrontEnd` 연동, L/R dBFS 미터 |
| [torq_audio_npu.py](torq_audio_npu.py) | Torq NPU 오디오 전처리 (`nnnr3_380k_sl2610.vmfb` + `aec_vad_sl2610.vmfb`), 공용 `--torq_device_allocator=dmabuf` 플래그 초기화 (`ensure_torq_dmabuf_flags()`) |
| [translator_controller.py](translator_controller.py) | 비동기 모델 로더, `Auto Listen`(320 ms 프리롤 + 48 ms onset + 480 ms 침묵 엔드포인팅) / `Tap to Talk` / `Replay` 상태 머신 |
| [translator_engine.py](translator_engine.py) | `SenseVoiceSTT`, `Qwen3TorqTranslator`(`iree.runtime` `ReadOnlyKVCache` 인플레이스 리셋 + 토큰 스트리밍), `MultiLangTTS`(lazy-load) 및 CLI 통합 벤치마크 |
| [build_qwen3_cjk_lm_head.py](build_qwen3_cjk_lm_head.py) | 호스트(`torq-compiler==2.3.1`)에서 `Synaptics/Qwen3-0.6B-GPTQ-int4-torq`용 CJK+EN 통합 LM Head(`lm_head_cjk.vmfb`, 130,432 토큰) 및 `token_id_lut_cjk.npy` 빌드 스크립트 |

---

## 4. 모델 스택 & 핵심 설계 결정

1. **Torq NPU 오디오 전처리 (`Synaptics/NNNR3`, `Synaptics/AI-VAD`)**
   - `nnnr3_380k_sl2610.vmfb`: 정규화 `[-1, 1]` Hann STFT 입력 기준 공식 출력과 **0.9990 상관계수**, `mask_floor=0.06`으로 자음 뭉개짐 완화 (~2.09 ms/frame).
   - `aec_vad_sl2610.vmfb`: `int16` 스케일 2채널 `[mag_i16, mag_i16]` STFT 입력, 히스테리시스(`0.30 / 0.15`) + 400 ms 행오버 (~0.74 ms/frame).
2. **STT: `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17`**
   - `2025-09-09` 체크포인트는 광둥어(`WSYue-ASR`) 파인튜닝본으로 한국어/일본어를 `<|yue|>`로 오인식하는 문제가 있어 공식 다국어 기준본(`2024-07-17`)을 사용합니다.
   - `RTF ≈ 0.39`, `KO`/`EN`/`JA`/`ZH` 자동 언어 감지 지원.
3. **번역 LLM: `Synaptics/Qwen3-0.6B-GPTQ-int4-torq` (`v2.3.0`) + `lm_head_cjk.vmfb`**
   - `main`(`v3.0.0`)의 `transformer.vmfb`는 Torq Runtime `2.3.1`에서 미지원 VM 기능(`[Ch]`)을 요구하므로 **`v2.3.0`** 태그의 `transformer.vmfb`를 사용합니다.
   - 기본 제공 `lm_head.vmfb.trim`은 영어 위주라 한·일·중 토큰이 빠져 있으므로, [build_qwen3_cjk_lm_head.py](build_qwen3_cjk_lm_head.py)로 한글·히라가나·가타카나·한자·라틴·특수토큰을 포함한 **130,432 토큰 `lm_head_cjk.vmfb` (`80.15 MB`)** 를 별도 컴파일했습니다.
   - `ReadOnlyKVCache`(28 layers × `[1, 256, 16, 128] bf16`)는 매 번역 호출 시 새 dmabuf를 재할당하지 않고 `HalCommandBuffer.copy`로 **인플레이스 제로 리셋**하여 반복 호출 시 메모리 누수를 제거했습니다.
4. **TTS: `Supertonic-3 INT8` (`KO/EN/JA`) + `vits-icefall-zh-aishell3` (`ZH`)**
   - `sherpa-onnx>=2.0.0`에서 `espeak-ng` 내장 프론트엔드가 제거되어 `vits-mimic3-ko` 및 Kokoro 일본어가 동작하지 않고, `Kokoro v1.0 INT8`은 Cortex-A55에서 `RTF 8.8~11.4`(15~23초)로 느립니다.
   - `Supertonic-3 INT8` (`44.1 kHz`, `unicode_indexer.bin` 기반, `espeak-ng` 불필요)은 `KO`/`EN`/`JA`를 빠르고 명료하게 생성하며(`supertonic_steps=5`, `speed=0.80`), 미지원인 `ZH`는 순수 lexicon+FST 기반 `vits-icefall-zh-aishell3` (`8 kHz`)로 처리합니다.

---

## 5. SL2619 실보드 검증 수치

- **Qwen3-0.6B Torq NPU** (`1.0 GHz`, `--torq_device_allocator=dmabuf`):
  - 로드 시간: **3.31초** (`VmRSS = 506.9 MB`)
  - 6개 방향(`KO↔EN`, `KO↔JA`, `KO↔ZH`) 디코드 속도: **7.90 – 8.17 tok/s**
  - 컨텍스트: 최대 **256 토큰** (입력 + 출력 합산, `max_new_tokens=64`)
- **음성 입력 제한**: `Auto Listen` 0.35~8.0초, `Tap to Talk` 최대 10.0초
- **단일 프로세스 전체 적재 메모리** (`app.py` / `TorqAudioFrontEnd` + `Qwen3 Torq` + `SenseVoice` + `Supertonic-3` 동시 실행):
  - `VmRSS = 1128.7 MB`, **`MemAvailable = 575 MB`** (`1916 MB` 중)

---

## 6. 배포 및 실행 요약 (SL2619)

1. **호스트에서 CJK LM Head 빌드** (필요 시):
   ```bash
   /home/leo-kim/astra-workspace/03_npu_torq/.venv-py312/bin/python build_qwen3_cjk_lm_head.py
   ```
2. **모델 파일 배치** (`/home/root/sl2619_translator_demo/models/`):
   - `nnnr3_380k_sl2610.vmfb`, `aec_vad_sl2610.vmfb`
   - `qwen3/{transformer.vmfb(v2.3.0), lm_head_cjk.vmfb, token_id_lut_cjk.npy, token_embeddings.npy, tokenizer.json, config.json}`
   - `speech/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/`
   - `speech/sherpa-onnx-supertonic-3-tts-int8-2026-05-11/`
   - `speech/vits-icefall-zh-aishell3/`
3. **Noto Sans CJK 폰트 설치** (`/usr/share/fonts/noto-cjk/` + `fc-cache -f`).
4. **Weston 7" 터치 GUI 실행**:
   ```bash
   LANG=en_US.utf8 LC_ALL=en_US.utf8 PYTHONUTF8=1 \
   XDG_RUNTIME_DIR=/run/user/0 WAYLAND_DISPLAY=wayland-1 QT_QPA_PLATFORM=wayland \
   python3 -u /home/root/sl2619_translator_demo/app.py
   ```

---

## 7. 트러블슈팅 노트

- **온보드 2-DMIC 무음(`-32768`)**: `v2.7.0` DTB에서 `GPIO9`(`0xf7e18010` bits[20:18])가 `GPIO(0)`으로 남아있어 `PDM_DI1(4)`로 전환하고 4채널 캡처의 `ch2:ch3`을 추출해야 정상 동작합니다 (`audio_pipeline.py` 자동 처리).
- **I2S2 스피커 앞부분 짤림**: `hw:1,1` + `MAX98357A`는 open 직후 약 0.5~0.8초 unmute 지연이 있어, `play_pcm_f32()`에서 앞 600 ms / 뒤 200 ms 무음 패딩을 삽입합니다.
- **Torq `xram_write` out-of-bounds**: `torq-runtime 2.3.1`에서 `--torq_hw_type=astra_machina --torq_device_allocator=dmabuf` 플래그와 `iree.runtime.asdevicearray()` 입력 전달이 필요합니다.
