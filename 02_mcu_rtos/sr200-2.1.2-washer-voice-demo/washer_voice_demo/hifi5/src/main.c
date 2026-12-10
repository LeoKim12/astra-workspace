/*
 * SPDX-License-Identifier: Apache-2.0
 * HiFi5 Audio DSP Server for SR257 Washer Voice Demo
 *
 * Owns DMIC + I2S0 + TAS2572, runs Gain / AEC / NR DSP chain on HiFi5,
 * and communicates with CM85 UI/Shell over ipc0 (ipc-icbmsg / MBOX).
 */
#include "audio_ipc_proto.h"
#include "audio_pipeline.h"
#include "dsp_proc.h"

#include <errno.h>
#include <string.h>

#include <zephyr/audio/codec.h>
#include <zephyr/audio/dmic.h>
#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/i2s.h>
#include <zephyr/ipc/ipc_service.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>
#include <zephyr/sys/atomic.h>
#include <zephyr/sys/util.h>

LOG_MODULE_REGISTER(hifi5_audio, CONFIG_LOG_DEFAULT_LEVEL);

int tas2572_set_loopback_mode(const struct device *dev, bool enable);

#define AUDIO_BLOCK_BYTES    (AUDIO_BLOCK_FRAMES * AUDIO_CHANNELS * sizeof(int32_t))
#define AUDIO_SLAB_BLOCKS    8U
#define AUDIO_SLAB_BYTES     (AUDIO_BLOCK_BYTES * AUDIO_SLAB_BLOCKS)
#define AUDIO_REC_MAX_FRAMES (AUDIO_SAMPLE_RATE_HZ * AUDIO_REC_MAX_SEC)
#define AUDIO_REC_BUF_BYTES  (AUDIO_REC_MAX_FRAMES * AUDIO_CHANNELS * sizeof(int32_t))
#define IO_TIMEOUT_MS        2000
#define WORKER_STACK_SIZE    8192
#define WORKER_PRIORITY      4

/* Place DMA slabs & 5s recording buffer in HiFi5 non-cached APSRAM window */
#define APSRAM_NODE          DT_NODELABEL(apsram_noncache_heap)
#define APSRAM_BASE \
	((uintptr_t)DT_RANGES_PARENT_BUS_ADDRESS_BY_IDX(DT_PARENT(APSRAM_NODE), 0) + \
	 (uintptr_t)DT_REG_ADDR(APSRAM_NODE))

/* Reserve offset 0x00100000 in non-cached APSRAM for HiFi5 audio buffers */
#define HIFI5_AUDIO_APSRAM_BASE (APSRAM_BASE + 0x00100000U)
#define DMIC_SLAB_ADDR          (HIFI5_AUDIO_APSRAM_BASE)
#define I2S_TX_SLAB_ADDR        (DMIC_SLAB_ADDR + AUDIO_SLAB_BYTES)
#define REC_BUF_ADDR            (I2S_TX_SLAB_ADDR + AUDIO_SLAB_BYTES)

static const struct device *const dmic_dev = DEVICE_DT_GET(DT_NODELABEL(dmic));
static const struct device *const i2s_dev = DEVICE_DT_GET(DT_NODELABEL(i2s0));
static const struct device *const codec_dev = DEVICE_DT_GET(DT_NODELABEL(tas2572_l));
static const struct device *const ipc_dev = DEVICE_DT_GET(DT_NODELABEL(ipc0));

static struct k_mem_slab dmic_mem_slab;
static struct k_mem_slab i2s_tx_mem_slab;
static int32_t *const rec_buffer = (int32_t *)REC_BUF_ADDR;
static size_t rec_frames;

/* Speaker reference block for AEC in passthrough mode */
static int32_t aec_ref_block[AUDIO_BLOCK_FRAMES * AUDIO_CHANNELS];

static K_THREAD_STACK_DEFINE(worker_stack, WORKER_STACK_SIZE);
static struct k_thread worker_thread;
static K_MUTEX_DEFINE(state_lock);
static K_SEM_DEFINE(cmd_sem, 0, 1);

static struct ipc_ept ipc_ep;
static atomic_t ipc_bound = ATOMIC_INIT(0);
static atomic_t stop_flag = ATOMIC_INIT(0);
static atomic_t worker_active = ATOMIC_INIT(0);

static enum audio_mode current_mode = AUDIO_MODE_IDLE;
static enum audio_mode requested_mode = AUDIO_MODE_IDLE;
static int current_volume = AUDIO_VOL_DEFAULT;
static struct dsp_proc_cfg dsp_cfg = {
	.mic_gain_shift = 2, /* default 4x */
	.nr_enabled = false,
	.aec_enabled = false,
};
static bool codec_active;
static uint16_t evt_seq;

static struct audio_ipc_status_evt status_evt;

static void send_status_evt(void)
{
	if (atomic_get(&ipc_bound) == 0) {
		return;
	}

	struct audio_ipc_status_evt pkt;

	k_mutex_lock(&state_lock, K_FOREVER);
	pkt = status_evt;
	pkt.magic = AUDIO_IPC_MAGIC;
	pkt.version = AUDIO_IPC_VERSION;
	pkt.type = AUDIO_IPC_EVT_STATUS;
	pkt.seq = ++evt_seq;
	pkt.volume = (int16_t)current_volume;
	pkt.mic_gain_shift = (int16_t)dsp_cfg.mic_gain_shift;
	pkt.flags &= ~(AUDIO_IPC_FLAG_NR_ENABLED | AUDIO_IPC_FLAG_AEC_ENABLED);
	if (dsp_cfg.nr_enabled) {
		pkt.flags |= AUDIO_IPC_FLAG_NR_ENABLED;
	}
	if (dsp_cfg.aec_enabled) {
		pkt.flags |= AUDIO_IPC_FLAG_AEC_ENABLED;
	}
	k_mutex_unlock(&state_lock);

	(void)ipc_service_send(&ipc_ep, &pkt, sizeof(pkt));
}

static void update_meter_state(const struct dsp_meter *m)
{
	k_mutex_lock(&state_lock, K_FOREVER);
	status_evt.dbfs_l = m->dbfs_l;
	status_evt.dbfs_r = m->dbfs_r;
	status_evt.level_pct_l = m->level_pct_l;
	status_evt.level_pct_r = m->level_pct_r;
	k_mutex_unlock(&state_lock);
}

static void clear_meter_state(void)
{
	k_mutex_lock(&state_lock, K_FOREVER);
	status_evt.dbfs_l = -96;
	status_evt.dbfs_r = -96;
	status_evt.level_pct_l = 0;
	status_evt.level_pct_r = 0;
	k_mutex_unlock(&state_lock);
}

static int apply_codec_volume(int vol)
{
	audio_property_value_t prop = {
		.vol = CLAMP(vol, AUDIO_VOL_MIN, AUDIO_VOL_MAX),
	};

	if (!device_is_ready(codec_dev)) {
		return -ENODEV;
	}
	return audio_codec_set_property(codec_dev,
					AUDIO_PROPERTY_OUTPUT_VOLUME,
					AUDIO_CHANNEL_ALL,
					prop);
}

static void sort_blocks_by_addr(void **blocks, uint32_t count)
{
	for (uint32_t i = 0U; i < count; i++) {
		for (uint32_t j = i + 1U; j < count; j++) {
			if ((uintptr_t)blocks[j] < (uintptr_t)blocks[i]) {
				void *tmp = blocks[i];

				blocks[i] = blocks[j];
				blocks[j] = tmp;
			}
		}
	}
}

static int i2s_tx_setup(void)
{
	struct i2s_config i2s_cfg = {
		.word_size = AUDIO_WORD_SIZE_BITS,
		.channels = AUDIO_CHANNELS,
		.format = I2S_FMT_DATA_FORMAT_I2S,
		.options = I2S_OPT_FRAME_CLK_CONTROLLER | I2S_OPT_BIT_CLK_CONTROLLER,
		.frame_clk_freq = AUDIO_SAMPLE_RATE_HZ,
		.block_size = AUDIO_BLOCK_BYTES,
		.mem_slab = &i2s_tx_mem_slab,
		.timeout = IO_TIMEOUT_MS,
	};
	struct audio_codec_cfg codec_cfg = {
		.dai_type = AUDIO_DAI_TYPE_I2S,
		.dai_cfg.i2s = i2s_cfg,
	};
	int ret;

	if (!device_is_ready(i2s_dev) || !device_is_ready(codec_dev)) {
		return -ENODEV;
	}

	ret = i2s_configure(i2s_dev, I2S_DIR_TX, &i2s_cfg);
	if (ret < 0) {
		LOG_ERR("HiFi5 I2S0 TX configure failed: %d", ret);
		return ret;
	}

	ret = tas2572_set_loopback_mode(codec_dev, false);
	if (ret < 0) {
		LOG_ERR("TAS2572 loopback_mode(false) failed: %d", ret);
		return ret;
	}

	ret = audio_codec_configure(codec_dev, &codec_cfg);
	if (ret < 0) {
		LOG_ERR("TAS2572 configure failed: %d", ret);
		return ret;
	}

	k_mutex_lock(&state_lock, K_FOREVER);
	int vol = current_volume;
	codec_active = true;
	k_mutex_unlock(&state_lock);

	(void)apply_codec_volume(vol);
	return 0;
}

static void i2s_tx_teardown(void)
{
	(void)i2s_trigger(i2s_dev, I2S_DIR_TX, I2S_TRIGGER_DROP);

	k_mutex_lock(&state_lock, K_FOREVER);
	bool was_active = codec_active;
	codec_active = false;
	k_mutex_unlock(&state_lock);

	if (was_active) {
		audio_codec_stop_output(codec_dev);
	}

	(void)i2s_trigger(i2s_dev, I2S_DIR_TX, I2S_TRIGGER_DROP);

	for (int i = 0; i < 20; i++) {
		if (k_mem_slab_num_free_get(&i2s_tx_mem_slab) == AUDIO_SLAB_BLOCKS) {
			break;
		}
		k_sleep(K_MSEC(5));
	}

	const struct i2s_config *cur = i2s_config_get(i2s_dev, I2S_DIR_TX);

	if (cur != NULL) {
		struct i2s_config rst = *cur;

		rst.frame_clk_freq = 0U;
		(void)i2s_configure(i2s_dev, I2S_DIR_TX, &rst);
	}
}

static int dmic_rx_setup(void)
{
	struct pcm_stream_cfg stream = {
		.pcm_rate = AUDIO_SAMPLE_RATE_HZ,
		.pcm_width = AUDIO_WORD_SIZE_BITS,
		.block_size = AUDIO_BLOCK_BYTES,
		.mem_slab = &dmic_mem_slab,
	};
	struct dmic_cfg cfg = {
		.io = {
			.min_pdm_clk_freq = 500000,
			.max_pdm_clk_freq = 3500000,
			.min_pdm_clk_dc = 40,
			.max_pdm_clk_dc = 60,
		},
		.streams = &stream,
		.channel = {
			.req_num_streams = 1,
			.req_num_chan = AUDIO_CHANNELS,
			.req_chan_map_lo =
				dmic_build_channel_map(0, 0, PDM_CHAN_LEFT) |
				dmic_build_channel_map(1, 1, PDM_CHAN_RIGHT),
		},
	};

	if (!device_is_ready(dmic_dev)) {
		return -ENODEV;
	}

	int ret = dmic_configure(dmic_dev, &cfg);

	if (ret < 0) {
		LOG_ERR("HiFi5 DMIC configure failed: %d", ret);
	}
	return ret;
}

static void dmic_rx_teardown(void)
{
	(void)dmic_trigger(dmic_dev, DMIC_TRIGGER_STOP);

	for (int i = 0; i < (int)AUDIO_SLAB_BLOCKS; i++) {
		void *buf = NULL;
		size_t sz = 0U;

		if (dmic_read(dmic_dev, 0, &buf, &sz, 10) == 0 && buf != NULL) {
			k_mem_slab_free(&dmic_mem_slab, buf);
		} else {
			break;
		}
	}
}

static int run_tone_mode(void)
{
	void *blocks[AUDIO_SLAB_BLOCKS] = { 0 };
	uint32_t phase_idx = 0U;
	uint32_t tx_cnt = 0U;
	int64_t last_evt = 0;
	int ret;

	ret = i2s_tx_setup();
	if (ret < 0) {
		return ret;
	}

	for (uint32_t i = 0U; i < AUDIO_SLAB_BLOCKS; i++) {
		ret = k_mem_slab_alloc(&i2s_tx_mem_slab, &blocks[i], K_NO_WAIT);
		if (ret < 0) {
			for (uint32_t j = 0U; j < i; j++) {
				k_mem_slab_free(&i2s_tx_mem_slab, blocks[j]);
			}
			i2s_tx_teardown();
			return ret;
		}
	}
	sort_blocks_by_addr(blocks, AUDIO_SLAB_BLOCKS);

	for (uint32_t i = 0U; i < AUDIO_SLAB_BLOCKS; i++) {
		dsp_proc_fill_1khz_tone((int32_t *)blocks[i], AUDIO_BLOCK_FRAMES, &phase_idx);
		ret = i2s_write(i2s_dev, blocks[i], AUDIO_BLOCK_BYTES);
		if (ret < 0) {
			for (uint32_t j = i; j < AUDIO_SLAB_BLOCKS; j++) {
				k_mem_slab_free(&i2s_tx_mem_slab, blocks[j]);
			}
			i2s_tx_teardown();
			return ret;
		}
		tx_cnt++;
	}

	ret = i2s_trigger(i2s_dev, I2S_DIR_TX, I2S_TRIGGER_START);
	if (ret < 0) {
		i2s_tx_teardown();
		return ret;
	}
	audio_codec_start_output(codec_dev);
	LOG_INF("HiFi5 Tone started");

	while (atomic_get(&stop_flag) == 0) {
		void *blk = NULL;

		ret = k_mem_slab_alloc(&i2s_tx_mem_slab, &blk, K_MSEC(50));
		if (ret == -EAGAIN) {
			continue;
		}
		if (ret < 0) {
			break;
		}

		dsp_proc_fill_1khz_tone((int32_t *)blk, AUDIO_BLOCK_FRAMES, &phase_idx);
		ret = i2s_write(i2s_dev, blk, AUDIO_BLOCK_BYTES);
		if (ret < 0) {
			k_mem_slab_free(&i2s_tx_mem_slab, blk);
			break;
		}
		tx_cnt++;

		k_mutex_lock(&state_lock, K_FOREVER);
		status_evt.tx_blocks = tx_cnt;
		status_evt.dsp_frame_cnt += AUDIO_BLOCK_FRAMES;
		k_mutex_unlock(&state_lock);

		int64_t now = k_uptime_get();

		if (now - last_evt >= 100) {
			last_evt = now;
			send_status_evt();
		}
	}

	i2s_tx_teardown();
	LOG_INF("HiFi5 Tone stopped (tx=%u)", tx_cnt);
	return (atomic_get(&stop_flag) != 0) ? 0 : ret;
}

static int run_dmic_mode(bool record_to_buf)
{
	uint32_t rx_cnt = 0U;
	int64_t last_evt = 0;
	int ret;

	dsp_proc_reset();
	ret = dmic_rx_setup();
	if (ret < 0) {
		return ret;
	}

	if (record_to_buf) {
		k_mutex_lock(&state_lock, K_FOREVER);
		rec_frames = 0U;
		status_evt.rec_ms = 0U;
		k_mutex_unlock(&state_lock);
	}

	ret = dmic_trigger(dmic_dev, DMIC_TRIGGER_START);
	if (ret < 0) {
		return ret;
	}
	LOG_INF("HiFi5 %s started", record_to_buf ? "Record" : "Mic Monitor");

	while (atomic_get(&stop_flag) == 0) {
		void *buf = NULL;
		size_t size = 0U;

		ret = dmic_read(dmic_dev, 0, &buf, &size, 200);
		if (ret == -EAGAIN || ret == -ETIMEDOUT) {
			continue;
		}
		if (ret < 0) {
			break;
		}

		size_t frames = size / (AUDIO_CHANNELS * sizeof(int32_t));
		struct dsp_proc_cfg cfg_copy;
		struct dsp_meter meter;

		k_mutex_lock(&state_lock, K_FOREVER);
		cfg_copy = dsp_cfg;
		k_mutex_unlock(&state_lock);

		dsp_proc_capture_block((int32_t *)buf, NULL, frames, &cfg_copy, &meter);
		update_meter_state(&meter);

		if (record_to_buf) {
			size_t avail = AUDIO_REC_MAX_FRAMES - rec_frames;
			size_t to_copy = MIN(frames, avail);

			memcpy(&rec_buffer[rec_frames * AUDIO_CHANNELS], buf,
			       to_copy * AUDIO_CHANNELS * sizeof(int32_t));
			rec_frames += to_copy;

			k_mutex_lock(&state_lock, K_FOREVER);
			status_evt.rec_ms = (uint32_t)((rec_frames * 1000U) / AUDIO_SAMPLE_RATE_HZ);
			k_mutex_unlock(&state_lock);
		}

		k_mem_slab_free(&dmic_mem_slab, buf);
		rx_cnt++;

		k_mutex_lock(&state_lock, K_FOREVER);
		status_evt.rx_blocks = rx_cnt;
		status_evt.dsp_frame_cnt += (uint32_t)frames;
		k_mutex_unlock(&state_lock);

		int64_t now = k_uptime_get();

		if (now - last_evt >= 80) {
			last_evt = now;
			send_status_evt();
		}

		if (record_to_buf && rec_frames >= AUDIO_REC_MAX_FRAMES) {
			break;
		}
	}

	dmic_rx_teardown();
	clear_meter_state();
	LOG_INF("HiFi5 %s stopped (rx=%u, rec_frames=%zu)",
		record_to_buf ? "Record" : "Mic Monitor", rx_cnt, rec_frames);
	return (atomic_get(&stop_flag) != 0) ? 0 : ret;
}

static void fill_rec_block(int32_t *out, size_t *frame_pos, uint32_t gain_q8)
{
	size_t remain = (*frame_pos < rec_frames) ? (rec_frames - *frame_pos) : 0U;
	size_t to_copy = MIN(remain, (size_t)AUDIO_BLOCK_FRAMES);

	if (to_copy > 0U) {
		const int32_t *src = &rec_buffer[*frame_pos * AUDIO_CHANNELS];
		size_t total = to_copy * AUDIO_CHANNELS;

		for (size_t i = 0U; i < total; i++) {
			int64_t v = ((int64_t)src[i] * (int64_t)gain_q8) >> 8;

			if (v > (int64_t)INT32_MAX) {
				out[i] = INT32_MAX;
			} else if (v < (int64_t)INT32_MIN) {
				out[i] = INT32_MIN;
			} else {
				out[i] = (int32_t)v;
			}
		}
		*frame_pos += to_copy;
	}
	if (to_copy < AUDIO_BLOCK_FRAMES) {
		memset(&out[to_copy * AUDIO_CHANNELS], 0,
		       (AUDIO_BLOCK_FRAMES - to_copy) * AUDIO_CHANNELS * sizeof(int32_t));
	}
}

static int run_playback_mode(void)
{
	void *blocks[AUDIO_SLAB_BLOCKS] = { 0 };
	size_t frame_pos = 0U;
	uint32_t tx_cnt = 0U;
	uint32_t rec_peak = 0U;
	uint32_t gain_q8 = 256U; /* 1.0x in Q8 */
	int64_t last_evt = 0;
	int ret;

	if (rec_frames == 0U) {
		return -ENODATA;
	}

	/* Auto-normalize to ~-3 dBFS (max 64x = 16384 in Q8) */
	for (size_t i = 0U; i < rec_frames * AUDIO_CHANNELS; i++) {
		int32_t s = rec_buffer[i];
		uint32_t a = (s == INT32_MIN) ? (uint32_t)INT32_MAX : (uint32_t)(s < 0 ? -s : s);

		if (a > rec_peak) {
			rec_peak = a;
		}
	}
	if (rec_peak > 1024U) {
		uint64_t target = 1503238553ULL; /* 0.70 * INT32_MAX */
		uint64_t g = (target << 8) / rec_peak;

		gain_q8 = (uint32_t)CLAMP(g, 256ULL, 16384ULL);
	}
	LOG_INF("HiFi5 Playback peak=0x%08x gain_q8=%u", rec_peak, gain_q8);

	ret = i2s_tx_setup();
	if (ret < 0) {
		return ret;
	}

	for (uint32_t i = 0U; i < AUDIO_SLAB_BLOCKS; i++) {
		ret = k_mem_slab_alloc(&i2s_tx_mem_slab, &blocks[i], K_NO_WAIT);
		if (ret < 0) {
			for (uint32_t j = 0U; j < i; j++) {
				k_mem_slab_free(&i2s_tx_mem_slab, blocks[j]);
			}
			i2s_tx_teardown();
			return ret;
		}
	}
	sort_blocks_by_addr(blocks, AUDIO_SLAB_BLOCKS);

	for (uint32_t i = 0U; i < AUDIO_SLAB_BLOCKS; i++) {
		fill_rec_block((int32_t *)blocks[i], &frame_pos, gain_q8);
		ret = i2s_write(i2s_dev, blocks[i], AUDIO_BLOCK_BYTES);
		if (ret < 0) {
			for (uint32_t j = i; j < AUDIO_SLAB_BLOCKS; j++) {
				k_mem_slab_free(&i2s_tx_mem_slab, blocks[j]);
			}
			i2s_tx_teardown();
			return ret;
		}
		tx_cnt++;
	}

	ret = i2s_trigger(i2s_dev, I2S_DIR_TX, I2S_TRIGGER_START);
	if (ret < 0) {
		i2s_tx_teardown();
		return ret;
	}
	audio_codec_start_output(codec_dev);

	while (frame_pos < rec_frames && atomic_get(&stop_flag) == 0) {
		void *blk = NULL;
		struct dsp_meter meter;

		ret = k_mem_slab_alloc(&i2s_tx_mem_slab, &blk, K_MSEC(50));
		if (ret == -EAGAIN) {
			continue;
		}
		if (ret < 0) {
			break;
		}

		fill_rec_block((int32_t *)blk, &frame_pos, gain_q8);
		dsp_proc_measure_block((const int32_t *)blk, AUDIO_BLOCK_FRAMES, &meter);
		update_meter_state(&meter);

		ret = i2s_write(i2s_dev, blk, AUDIO_BLOCK_BYTES);
		if (ret < 0) {
			k_mem_slab_free(&i2s_tx_mem_slab, blk);
			break;
		}
		tx_cnt++;

		k_mutex_lock(&state_lock, K_FOREVER);
		status_evt.tx_blocks = tx_cnt;
		status_evt.play_ms = (uint32_t)((frame_pos * 1000U) / AUDIO_SAMPLE_RATE_HZ);
		status_evt.dsp_frame_cnt += AUDIO_BLOCK_FRAMES;
		k_mutex_unlock(&state_lock);

		int64_t now = k_uptime_get();

		if (now - last_evt >= 80) {
			last_evt = now;
			send_status_evt();
		}
	}

	if (atomic_get(&stop_flag) == 0 && ret >= 0) {
		(void)i2s_trigger(i2s_dev, I2S_DIR_TX, I2S_TRIGGER_DRAIN);
		k_sleep(K_MSEC(150));
	}

	i2s_tx_teardown();
	clear_meter_state();
	LOG_INF("HiFi5 Playback finished (tx=%u)", tx_cnt);
	return (atomic_get(&stop_flag) != 0) ? 0 : ret;
}

static int run_passthrough_mode(void)
{
	void *blocks[AUDIO_SLAB_BLOCKS] = { 0 };
	uint32_t rx_cnt = 0U;
	uint32_t tx_cnt = 0U;
	int64_t last_evt = 0;
	const int32_t pass_ceiling = 380000000;
	int ret;

	dsp_proc_reset();
	memset(aec_ref_block, 0, sizeof(aec_ref_block));

	ret = i2s_tx_setup();
	if (ret < 0) {
		return ret;
	}

	int safe_vol = MIN(current_volume, 16);
	(void)apply_codec_volume(safe_vol);

	ret = dmic_rx_setup();
	if (ret < 0) {
		i2s_tx_teardown();
		return ret;
	}

	for (uint32_t i = 0U; i < AUDIO_SLAB_BLOCKS; i++) {
		ret = k_mem_slab_alloc(&i2s_tx_mem_slab, &blocks[i], K_NO_WAIT);
		if (ret < 0) {
			for (uint32_t j = 0U; j < i; j++) {
				k_mem_slab_free(&i2s_tx_mem_slab, blocks[j]);
			}
			i2s_tx_teardown();
			return ret;
		}
	}
	sort_blocks_by_addr(blocks, AUDIO_SLAB_BLOCKS);

	for (uint32_t i = 0U; i < AUDIO_SLAB_BLOCKS; i++) {
		memset(blocks[i], 0, AUDIO_BLOCK_BYTES);
		ret = i2s_write(i2s_dev, blocks[i], AUDIO_BLOCK_BYTES);
		if (ret < 0) {
			for (uint32_t j = i; j < AUDIO_SLAB_BLOCKS; j++) {
				k_mem_slab_free(&i2s_tx_mem_slab, blocks[j]);
			}
			i2s_tx_teardown();
			return ret;
		}
		tx_cnt++;
	}

	ret = dmic_trigger(dmic_dev, DMIC_TRIGGER_START);
	if (ret < 0) {
		i2s_tx_teardown();
		return ret;
	}
	ret = i2s_trigger(i2s_dev, I2S_DIR_TX, I2S_TRIGGER_START);
	if (ret < 0) {
		dmic_rx_teardown();
		i2s_tx_teardown();
		return ret;
	}
	audio_codec_start_output(codec_dev);
	LOG_INF("HiFi5 Passthrough started (safe_vol=%d)", safe_vol);

	while (atomic_get(&stop_flag) == 0) {
		void *rx_buf = NULL;
		void *tx_buf = NULL;
		size_t rx_size = 0U;

		ret = dmic_read(dmic_dev, 0, &rx_buf, &rx_size, 200);
		if (ret == -EAGAIN || ret == -ETIMEDOUT) {
			continue;
		}
		if (ret < 0) {
			break;
		}

		size_t frames = MIN(rx_size / (AUDIO_CHANNELS * sizeof(int32_t)),
				    (size_t)AUDIO_BLOCK_FRAMES);
		struct dsp_proc_cfg cfg_copy;
		struct dsp_meter meter;

		k_mutex_lock(&state_lock, K_FOREVER);
		cfg_copy = dsp_cfg;
		k_mutex_unlock(&state_lock);

		/* Cap gain at 1x..4x in live passthrough to avoid feedback */
		if (cfg_copy.mic_gain_shift > 2) {
			cfg_copy.mic_gain_shift = 2;
		}

		/* Run full HiFi5 DSP chain (Gain -> AEC with speaker ref -> NR -> Meter) */
		dsp_proc_capture_block((int32_t *)rx_buf, aec_ref_block,
				       frames, &cfg_copy, &meter);
		update_meter_state(&meter);
		rx_cnt++;

		ret = k_mem_slab_alloc(&i2s_tx_mem_slab, &tx_buf, K_MSEC(50));
		if (ret == 0) {
			const int32_t *src = (const int32_t *)rx_buf;
			int32_t *dst = (int32_t *)tx_buf;

			for (size_t i = 0U; i < frames * AUDIO_CHANNELS; i++) {
				dst[i] = CLAMP(src[i], -pass_ceiling, pass_ceiling);
			}
			if (frames < AUDIO_BLOCK_FRAMES) {
				memset(&dst[frames * AUDIO_CHANNELS], 0,
				       (AUDIO_BLOCK_FRAMES - frames) * AUDIO_CHANNELS * sizeof(int32_t));
			}
			/* Save speaker output as reference for next AEC frame */
			memcpy(aec_ref_block, dst, AUDIO_BLOCK_BYTES);

			ret = i2s_write(i2s_dev, tx_buf, AUDIO_BLOCK_BYTES);
			if (ret < 0) {
				k_mem_slab_free(&i2s_tx_mem_slab, tx_buf);
				k_mem_slab_free(&dmic_mem_slab, rx_buf);
				break;
			}
			tx_cnt++;
		}

		k_mem_slab_free(&dmic_mem_slab, rx_buf);

		k_mutex_lock(&state_lock, K_FOREVER);
		status_evt.rx_blocks = rx_cnt;
		status_evt.tx_blocks = tx_cnt;
		status_evt.dsp_frame_cnt += (uint32_t)frames;
		k_mutex_unlock(&state_lock);

		int64_t now = k_uptime_get();

		if (now - last_evt >= 80) {
			last_evt = now;
			send_status_evt();
		}
	}

	dmic_rx_teardown();
	i2s_tx_teardown();
	clear_meter_state();
	LOG_INF("HiFi5 Passthrough stopped (rx=%u tx=%u)", rx_cnt, tx_cnt);
	return (atomic_get(&stop_flag) != 0) ? 0 : ret;
}

static void audio_worker_entry(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1);
	ARG_UNUSED(p2);
	ARG_UNUSED(p3);

	while (true) {
		k_sem_take(&cmd_sem, K_FOREVER);

		k_mutex_lock(&state_lock, K_FOREVER);
		enum audio_mode mode = requested_mode;
		current_mode = mode;
		status_evt.mode = (uint8_t)mode;
		status_evt.rx_blocks = 0U;
		status_evt.tx_blocks = 0U;
		status_evt.play_ms = 0U;
		status_evt.last_error = 0;
		k_mutex_unlock(&state_lock);

		send_status_evt();

		if (mode == AUDIO_MODE_IDLE) {
			continue;
		}

		atomic_set(&stop_flag, 0);
		atomic_set(&worker_active, 1);

		int ret = 0;

		switch (mode) {
		case AUDIO_MODE_TONE:
			ret = run_tone_mode();
			break;
		case AUDIO_MODE_MIC_MONITOR:
			ret = run_dmic_mode(false);
			break;
		case AUDIO_MODE_RECORD:
			ret = run_dmic_mode(true);
			break;
		case AUDIO_MODE_PLAYBACK:
			ret = run_playback_mode();
			break;
		case AUDIO_MODE_PASSTHROUGH:
			ret = run_passthrough_mode();
			break;
		default:
			break;
		}

		atomic_set(&worker_active, 0);

		k_mutex_lock(&state_lock, K_FOREVER);
		current_mode = AUDIO_MODE_IDLE;
		status_evt.mode = AUDIO_MODE_IDLE;
		status_evt.last_error = ret;
		k_mutex_unlock(&state_lock);

		send_status_evt();
	}
}

static void handle_ipc_cmd(const struct audio_ipc_cmd *cmd)
{
	if (cmd->magic != AUDIO_IPC_MAGIC || cmd->version != AUDIO_IPC_VERSION) {
		return;
	}

	switch (cmd->type) {
	case AUDIO_IPC_CMD_START_MODE: {
		enum audio_mode m = (enum audio_mode)cmd->arg0;

		atomic_set(&stop_flag, 1);
		int64_t dl = k_uptime_get() + 1500;

		while (atomic_get(&worker_active) != 0 && k_uptime_get() < dl) {
			k_sleep(K_MSEC(5));
		}
		k_mutex_lock(&state_lock, K_FOREVER);
		requested_mode = m;
		k_mutex_unlock(&state_lock);
		k_sem_give(&cmd_sem);
		break;
	}
	case AUDIO_IPC_CMD_STOP:
		atomic_set(&stop_flag, 1);
		break;
	case AUDIO_IPC_CMD_SET_VOL: {
		int vol = CLAMP(cmd->arg0, AUDIO_VOL_MIN, AUDIO_VOL_MAX);

		k_mutex_lock(&state_lock, K_FOREVER);
		current_volume = vol;
		bool act = codec_active;
		k_mutex_unlock(&state_lock);
		if (act) {
			(void)apply_codec_volume(vol);
		}
		send_status_evt();
		break;
	}
	case AUDIO_IPC_CMD_SET_GAIN:
		k_mutex_lock(&state_lock, K_FOREVER);
		dsp_cfg.mic_gain_shift = CLAMP(cmd->arg0, 0, 6);
		k_mutex_unlock(&state_lock);
		send_status_evt();
		break;
	case AUDIO_IPC_CMD_SET_NR:
		k_mutex_lock(&state_lock, K_FOREVER);
		dsp_cfg.nr_enabled = (cmd->arg0 != 0);
		k_mutex_unlock(&state_lock);
		LOG_INF("HiFi5 NR %s", dsp_cfg.nr_enabled ? "ENABLED" : "DISABLED");
		send_status_evt();
		break;
	case AUDIO_IPC_CMD_SET_AEC:
		k_mutex_lock(&state_lock, K_FOREVER);
		dsp_cfg.aec_enabled = (cmd->arg0 != 0);
		k_mutex_unlock(&state_lock);
		LOG_INF("HiFi5 AEC %s", dsp_cfg.aec_enabled ? "ENABLED" : "DISABLED");
		send_status_evt();
		break;
	case AUDIO_IPC_CMD_GET_STATUS:
		send_status_evt();
		break;
	default:
		break;
	}
}

K_MSGQ_DEFINE(ipc_rx_q, sizeof(struct audio_ipc_cmd), 16, 4);

static void ipc_bound_cb(void *priv)
{
	ARG_UNUSED(priv);
	atomic_set(&ipc_bound, 1);
	LOG_INF("HiFi5 IPC endpoint bound to CM85");
}

static void ipc_recv_cb(const void *data, size_t len, void *priv)
{
	ARG_UNUSED(priv);
	if (len >= sizeof(struct audio_ipc_cmd)) {
		(void)k_msgq_put(&ipc_rx_q, data, K_NO_WAIT);
	}
}

static struct ipc_ept_cfg ipc_ep_cfg = {
	.name = "audio_ipc",
	.cb = {
		.bound = ipc_bound_cb,
		.received = ipc_recv_cb,
	},
};

int main(void)
{
	int ret;

	LOG_INF("=== HiFi5 Audio DSP Server Starting (APSRAM=%p) ===",
		(void *)HIFI5_AUDIO_APSRAM_BASE);

	dsp_proc_init();

	ret = k_mem_slab_init(&dmic_mem_slab, (void *)DMIC_SLAB_ADDR,
			      AUDIO_BLOCK_BYTES, AUDIO_SLAB_BLOCKS);
	if (ret < 0) {
		LOG_ERR("DMIC slab init failed: %d", ret);
		return ret;
	}
	ret = k_mem_slab_init(&i2s_tx_mem_slab, (void *)I2S_TX_SLAB_ADDR,
			      AUDIO_BLOCK_BYTES, AUDIO_SLAB_BLOCKS);
	if (ret < 0) {
		LOG_ERR("I2S TX slab init failed: %d", ret);
		return ret;
	}

	memset(&status_evt, 0, sizeof(status_evt));
	status_evt.dbfs_l = -96;
	status_evt.dbfs_r = -96;
	status_evt.rec_max_ms = AUDIO_REC_MAX_SEC * 1000U;
	if (device_is_ready(dmic_dev)) {
		status_evt.flags |= AUDIO_IPC_FLAG_DMIC_READY;
	}
	if (device_is_ready(i2s_dev)) {
		status_evt.flags |= AUDIO_IPC_FLAG_I2S_READY;
	}
	if (device_is_ready(codec_dev)) {
		status_evt.flags |= AUDIO_IPC_FLAG_CODEC_READY;
	}

	LOG_INF("HiFi5 Audio devices: DMIC=%s I2S0=%s TAS2572=%s",
		(status_evt.flags & AUDIO_IPC_FLAG_DMIC_READY) ? "OK" : "ERR",
		(status_evt.flags & AUDIO_IPC_FLAG_I2S_READY) ? "OK" : "ERR",
		(status_evt.flags & AUDIO_IPC_FLAG_CODEC_READY) ? "OK" : "ERR");

	k_thread_create(&worker_thread, worker_stack, K_THREAD_STACK_SIZEOF(worker_stack),
			audio_worker_entry, NULL, NULL, NULL,
			WORKER_PRIORITY, 0, K_NO_WAIT);
	k_thread_name_set(&worker_thread, "hifi5_audio");

	if (!device_is_ready(ipc_dev)) {
		LOG_ERR("ipc0 device not ready");
		return -ENODEV;
	}
	ret = ipc_service_open_instance(ipc_dev);
	if (ret < 0 && ret != -EALREADY) {
		LOG_ERR("ipc_service_open_instance failed: %d", ret);
		return ret;
	}
	ret = ipc_service_register_endpoint(ipc_dev, &ipc_ep, &ipc_ep_cfg);
	if (ret < 0) {
		LOG_ERR("ipc_service_register_endpoint failed: %d", ret);
		return ret;
	}

	LOG_INF("HiFi5 Audio DSP Server ready, waiting for CM85 IPC commands");

	struct audio_ipc_cmd cmd;

	while (true) {
		if (k_msgq_get(&ipc_rx_q, &cmd, K_MSEC(500)) == 0) {
			handle_ipc_cmd(&cmd);
		} else if (atomic_get(&ipc_bound) != 0 && current_mode == AUDIO_MODE_IDLE) {
			/* Periodic heartbeat status while idle */
			send_status_evt();
		}
	}

	return 0;
}
