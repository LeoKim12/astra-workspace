/*
 * SPDX-License-Identifier: Apache-2.0
 * HiFi5 Audio DSP Processing Chain (Gain -> NR Hook -> AEC Hook -> Level Meter)
 */
#ifndef WASHER_HIFI5_DSP_PROC_H_
#define WASHER_HIFI5_DSP_PROC_H_

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

struct dsp_proc_cfg {
	int  mic_gain_shift; /* 0..6 (1x..64x) */
	bool nr_enabled;
	bool aec_enabled;
};

struct dsp_meter {
	int16_t  dbfs_l;
	int16_t  dbfs_r;
	uint8_t  level_pct_l;
	uint8_t  level_pct_r;
	uint32_t peak_l;
	uint32_t peak_r;
};

void dsp_proc_init(void);
void dsp_proc_reset(void);

/*
 * Capture DSP front-end executed on HiFi5 for every DMIC frame block:
 *   1. Digital Mic Gain (with 32-bit saturation)
 *   2. AEC Hook (if cfg->aec_enabled && ref_lr != NULL)
 *   3. NR Hook  (if cfg->nr_enabled)
 *   4. Stereo RMS / Peak / dBFS meter
 */
void dsp_proc_capture_block(int32_t *mic_lr, const int32_t *ref_lr,
			    size_t frames, const struct dsp_proc_cfg *cfg,
			    struct dsp_meter *meter_out);

/* Compute meter on playback or arbitrary stereo 32-bit PCM block */
void dsp_proc_measure_block(const int32_t *pcm_lr, size_t frames,
			    struct dsp_meter *meter_out);

/* Exact 1 kHz sine wave @ 16 kHz (16 samples/period, -15 dBFS) */
void dsp_proc_fill_1khz_tone(int32_t *out_lr, size_t frames, uint32_t *phase_idx);

#ifdef __cplusplus
}
#endif

#endif /* WASHER_HIFI5_DSP_PROC_H_ */
