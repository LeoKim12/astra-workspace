/*
 * SPDX-License-Identifier: Apache-2.0
 * Audio pipeline control API for SR257 Washer Voice Demo
 * (CM85 IPC client -> HiFi5 Audio DSP server over ipc0)
 */
#ifndef WASHER_AUDIO_PIPELINE_H_
#define WASHER_AUDIO_PIPELINE_H_

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AUDIO_SAMPLE_RATE_HZ     16000U
#define AUDIO_CHANNELS           2U
#define AUDIO_WORD_SIZE_BITS     32U
#define AUDIO_BLOCK_FRAMES       256U /* 16 ms @ 16 kHz */
#define AUDIO_REC_MAX_SEC        5U
#define AUDIO_VOL_MIN            0
#define AUDIO_VOL_MAX            42
#define AUDIO_VOL_DEFAULT        24

enum audio_mode {
	AUDIO_MODE_IDLE = 0,
	AUDIO_MODE_TONE,
	AUDIO_MODE_MIC_MONITOR,
	AUDIO_MODE_RECORD,
	AUDIO_MODE_PLAYBACK,
	AUDIO_MODE_PASSTHROUGH,
};

struct audio_status {
	enum audio_mode mode;
	bool hifi5_connected;
	bool dmic_ready;
	bool i2s_ready;
	bool codec_ready;
	bool nr_enabled;
	bool aec_enabled;
	int volume;              /* 0..42 half-dB units */
	int mic_gain_shift;      /* 0..6 (1x..64x software gain on HiFi5) */
	int32_t dbfs_l;          /* -96..0 dBFS */
	int32_t dbfs_r;          /* -96..0 dBFS */
	uint8_t level_pct_l;     /* 0..100 for UI meter */
	uint8_t level_pct_r;     /* 0..100 for UI meter */
	uint32_t rec_ms;         /* recorded duration in ms */
	uint32_t rec_max_ms;     /* max recording capacity in ms */
	uint32_t play_ms;        /* current playback position in ms */
	uint32_t rx_blocks;      /* DMIC blocks read in current/last run */
	uint32_t tx_blocks;      /* I2S blocks written in current/last run */
	uint32_t dsp_frame_cnt;  /* total frames processed by HiFi5 DSP */
	int last_error;          /* 0 or negative errno */
};

int audio_pipeline_init(void);
int audio_pipeline_start(enum audio_mode mode);
int audio_pipeline_stop(void);

int audio_pipeline_set_volume(int vol);
int audio_pipeline_get_volume(void);

int audio_pipeline_set_mic_gain(int shift);
int audio_pipeline_get_mic_gain(void);

int audio_pipeline_set_nr(bool enable);
int audio_pipeline_set_aec(bool enable);

void audio_pipeline_get_status(struct audio_status *out);
const char *audio_mode_str(enum audio_mode mode);

#ifdef __cplusplus
}
#endif

#endif /* WASHER_AUDIO_PIPELINE_H_ */
