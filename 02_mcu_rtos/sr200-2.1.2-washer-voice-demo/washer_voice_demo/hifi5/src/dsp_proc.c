/*
 * SPDX-License-Identifier: Apache-2.0
 * HiFi5 Audio DSP Processing Chain (Gain -> AEC Hook -> NR Hook -> Meter)
 */
#include "dsp_proc.h"

#include <string.h>
#include <zephyr/sys/util.h>

/* Exact 1 kHz sine table @ 16 kHz sample rate (16 samples/cycle), amplitude ~0.22 * INT32_MAX */
static const int32_t sine_1khz_16k[16] = {
	         0,  180793250,  334077550,  436476150,
	 472446400,  436476150,  334077550,  180793250,
	         0, -180793250, -334077550, -436476150,
	-472446400, -436476150, -334077550, -180793250,
};

/* --- Lightweight NLMS AEC state (placeholder hook for full HiFi5 AEC library) --- */
#define AEC_TAPS 32U
static int32_t aec_x[AEC_TAPS];      /* Q15 speaker reference delay line */
static int32_t aec_w[AEC_TAPS];      /* Q15 adaptive filter weights */
static uint32_t aec_idx;

/* --- Lightweight adaptive Noise Gate NR state (placeholder hook for HiFi5 NR) --- */
static uint32_t nr_noise_floor;      /* smoothed abs noise floor (Q15) */
static uint32_t nr_gain_q15;         /* smoothed attenuation gain (0..32768) */
static uint32_t nr_hangover_blocks;  /* hold gate open across syllable gaps */
#define NR_HANGOVER_MAX_BLOCKS 16U   /* 16 * 16 ms = 256 ms */

static inline int32_t sat_i32(int64_t v)
{
	if (v > (int64_t)INT32_MAX) {
		return INT32_MAX;
	}
	if (v < (int64_t)INT32_MIN) {
		return INT32_MIN;
	}
	return (int32_t)v;
}

static inline uint32_t abs_i32(int32_t v)
{
	return (v == INT32_MIN) ? (uint32_t)INT32_MAX : (uint32_t)(v < 0 ? -v : v);
}

static int16_t level_to_dbfs(uint32_t avg_abs)
{
	if (avg_abs == 0U) {
		return -96;
	}
	/*
	 * Approximate 20*log10(avg_abs / 2^31) using leading zeros:
	 * Each bit = 6.02 dB. Add +3 dB for RMS vs mean-abs of speech/sine.
	 */
	int lz = __builtin_clz(avg_abs);
	int32_t dbfs = -(lz - 1) * 6;

	/* Refine within the 6 dB octave using top 2 mantissa bits */
	uint32_t norm = avg_abs << lz; /* MSB at bit 31 */
	uint32_t frac = (norm >> 29) & 0x3U; /* 0..3 => +0..+4 dB */

	dbfs += (int32_t)frac;
	return (int16_t)CLAMP(dbfs, -96, 0);
}

void dsp_proc_init(void)
{
	dsp_proc_reset();
}

void dsp_proc_reset(void)
{
	memset(aec_x, 0, sizeof(aec_x));
	memset(aec_w, 0, sizeof(aec_w));
	aec_idx = 0U;
	nr_noise_floor = 64U;
	nr_gain_q15 = 32768U;
	nr_hangover_blocks = 0U;
}

/*
 * Stage 2 Hook: Acoustic Echo Cancellation (NLMS Q15 reference implementation)
 * Replace body with Cadence/Synaptics HiFi5 AEC library when integrating production AEC.
 */
static void dsp_aec_process(int32_t *mic_lr, const int32_t *ref_lr, size_t frames)
{
	for (size_t i = 0U; i < frames; i++) {
		int32_t ref_q15 = (ref_lr[i * 2U] >> 16);
		int32_t mic_l_q15 = (mic_lr[i * 2U] >> 16);
		int32_t mic_r_q15 = (mic_lr[i * 2U + 1U] >> 16);

		aec_x[aec_idx] = ref_q15;

		int64_t y_hat = 0;
		int64_t energy = 1024; /* regularization */

		for (uint32_t k = 0U; k < AEC_TAPS; k++) {
			uint32_t pos = (aec_idx + AEC_TAPS - k) % AEC_TAPS;
			int32_t xk = aec_x[pos];

			y_hat += (int64_t)aec_w[k] * (int64_t)xk;
			energy += (int64_t)xk * (int64_t)xk;
		}
		int32_t echo_est = (int32_t)(y_hat >> 15);
		int32_t err_l = mic_l_q15 - echo_est;
		int32_t err_r = mic_r_q15 - echo_est;

		/* NLMS weight update (step mu ~ 0.125) */
		int32_t norm_div = (int32_t)(energy >> 12);

		if (norm_div > 0) {
			int32_t step = (err_l << 10) / norm_div;

			for (uint32_t k = 0U; k < AEC_TAPS; k++) {
				uint32_t pos = (aec_idx + AEC_TAPS - k) % AEC_TAPS;
				int32_t delta = (int32_t)(((int64_t)step * aec_x[pos]) >> 15);

				aec_w[k] = CLAMP(aec_w[k] + delta, -32767, 32767);
			}
		}

		aec_idx = (aec_idx + 1U) % AEC_TAPS;
		mic_lr[i * 2U] = sat_i32((int64_t)err_l << 16);
		mic_lr[i * 2U + 1U] = sat_i32((int64_t)err_r << 16);
	}
}

/*
 * Stage 3 Hook: Noise Reduction (adaptive noise-floor soft gate with hangover)
 * Replace body with HiFi5 NatureDSP / NN-NS model when integrating production NR.
 */
static void dsp_nr_process(int32_t *mic_lr, size_t frames)
{
	uint64_t block_abs = 0U;

	for (size_t i = 0U; i < frames; i++) {
		block_abs += (abs_i32(mic_lr[i * 2U]) >> 16);
		block_abs += (abs_i32(mic_lr[i * 2U + 1U]) >> 16);
	}
	uint32_t avg_q15 = (uint32_t)(block_abs / (frames * 2U));

	/* Open threshold = 1.6x floor; freeze floor tracking during active speech */
	uint32_t open_thresh = (nr_noise_floor * 8U) / 5U + 24U;
	bool speech_now = (avg_q15 > open_thresh);

	if (speech_now) {
		nr_hangover_blocks = NR_HANGOVER_MAX_BLOCKS;
	} else {
		if (nr_hangover_blocks > 0U) {
			nr_hangover_blocks--;
		}
		/* Only adapt noise floor during quiet/non-speech frames */
		if (avg_q15 < nr_noise_floor) {
			nr_noise_floor = (nr_noise_floor * 7U + avg_q15) / 8U;
		} else if (nr_hangover_blocks == 0U) {
			nr_noise_floor = (nr_noise_floor * 63U + avg_q15) / 64U;
		}
	}
	nr_noise_floor = CLAMP(nr_noise_floor, 16U, 2048U);

	/* Target gain: 0 dB when open/hangover, -12 dB (8192/32768) during silence */
	uint32_t target_gain = (speech_now || nr_hangover_blocks > 0U) ? 32768U : 8192U;

	for (size_t i = 0U; i < frames; i++) {
		if (target_gain > nr_gain_q15) {
			/* Fast attack (~2 ms) so word onsets are never clipped */
			nr_gain_q15 += MIN(1024U, target_gain - nr_gain_q15);
		} else if (target_gain < nr_gain_q15) {
			/* Slow smooth release (~120 ms) so silence fades naturally */
			nr_gain_q15 -= MIN(16U, nr_gain_q15 - target_gain);
		}
		int64_t l = ((int64_t)mic_lr[i * 2U] * (int64_t)nr_gain_q15) >> 15;
		int64_t r = ((int64_t)mic_lr[i * 2U + 1U] * (int64_t)nr_gain_q15) >> 15;

		mic_lr[i * 2U] = sat_i32(l);
		mic_lr[i * 2U + 1U] = sat_i32(r);
	}
}

void dsp_proc_measure_block(const int32_t *pcm_lr, size_t frames,
			    struct dsp_meter *meter_out)
{
	if (meter_out == NULL || frames == 0U) {
		return;
	}

	uint64_t sum_l = 0U;
	uint64_t sum_r = 0U;
	uint32_t peak_l = 0U;
	uint32_t peak_r = 0U;

	for (size_t i = 0U; i < frames; i++) {
		uint32_t al = abs_i32(pcm_lr[i * 2U]);
		uint32_t ar = abs_i32(pcm_lr[i * 2U + 1U]);

		sum_l += al;
		sum_r += ar;
		if (al > peak_l) {
			peak_l = al;
		}
		if (ar > peak_r) {
			peak_r = ar;
		}
	}

	int16_t dbfs_l = level_to_dbfs((uint32_t)(sum_l / frames));
	int16_t dbfs_r = level_to_dbfs((uint32_t)(sum_r / frames));

	meter_out->dbfs_l = dbfs_l;
	meter_out->dbfs_r = dbfs_r;
	meter_out->level_pct_l = (uint8_t)CLAMP(((dbfs_l + 60) * 100) / 60, 0, 100);
	meter_out->level_pct_r = (uint8_t)CLAMP(((dbfs_r + 60) * 100) / 60, 0, 100);
	meter_out->peak_l = peak_l;
	meter_out->peak_r = peak_r;
}

void dsp_proc_capture_block(int32_t *mic_lr, const int32_t *ref_lr,
			    size_t frames, const struct dsp_proc_cfg *cfg,
			    struct dsp_meter *meter_out)
{
	/* Stage 1: Digital Mic Gain on HiFi5 */
	int shift = (cfg != NULL) ? CLAMP(cfg->mic_gain_shift, 0, 6) : 0;

	if (shift > 0) {
		size_t total = frames * 2U;

		for (size_t i = 0U; i < total; i++) {
			mic_lr[i] = sat_i32((int64_t)mic_lr[i] << shift);
		}
	}

	/* Stage 2: AEC Hook */
	if (cfg != NULL && cfg->aec_enabled && ref_lr != NULL) {
		dsp_aec_process(mic_lr, ref_lr, frames);
	}

	/* Stage 3: NR Hook */
	if (cfg != NULL && cfg->nr_enabled) {
		dsp_nr_process(mic_lr, frames);
	}

	/* Stage 4: Stereo Level Meter */
	dsp_proc_measure_block(mic_lr, frames, meter_out);
}

void dsp_proc_fill_1khz_tone(int32_t *out_lr, size_t frames, uint32_t *phase_idx)
{
	uint32_t p = (phase_idx != NULL) ? *phase_idx : 0U;

	for (size_t i = 0U; i < frames; i++) {
		int32_t s = sine_1khz_16k[p & 15U];

		out_lr[i * 2U] = s;
		out_lr[i * 2U + 1U] = s;
		p = (p + 1U) & 15U;
	}
	if (phase_idx != NULL) {
		*phase_idx = p;
	}
}
