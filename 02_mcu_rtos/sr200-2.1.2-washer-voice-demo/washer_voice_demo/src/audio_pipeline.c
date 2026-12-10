/*
 * SPDX-License-Identifier: Apache-2.0
 * CM85 Audio Pipeline IPC Client -> HiFi5 Audio DSP Server (over ipc0)
 */
#include "audio_pipeline.h"
#include "audio_ipc_proto.h"

#include <errno.h>
#include <string.h>

#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/ipc/ipc_service.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>
#include <zephyr/sys/atomic.h>
#include <zephyr/sys/util.h>

LOG_MODULE_REGISTER(audio_pipeline, CONFIG_LOG_DEFAULT_LEVEL);

static const struct device *const ipc_dev = DEVICE_DT_GET(DT_NODELABEL(ipc0));
static struct ipc_ept ipc_ep;
static atomic_t ipc_bound = ATOMIC_INIT(0);
static K_MUTEX_DEFINE(state_lock);

static struct audio_status status_snapshot;
static uint16_t cmd_seq;
static bool initialized;

const char *audio_mode_str(enum audio_mode mode)
{
	switch (mode) {
	case AUDIO_MODE_IDLE:
		return "IDLE";
	case AUDIO_MODE_TONE:
		return "1kHz TONE";
	case AUDIO_MODE_MIC_MONITOR:
		return "MIC MONITOR";
	case AUDIO_MODE_RECORD:
		return "RECORDING";
	case AUDIO_MODE_PLAYBACK:
		return "PLAYBACK";
	case AUDIO_MODE_PASSTHROUGH:
		return "PASSTHROUGH";
	default:
		return "UNKNOWN";
	}
}

static int send_ipc_cmd(enum audio_ipc_msg_type type, int32_t arg0, int32_t arg1)
{
	if (atomic_get(&ipc_bound) == 0) {
		LOG_WRN("HiFi5 IPC not bound yet (cmd=%u)", (unsigned int)type);
		return -ENOTCONN;
	}

	struct audio_ipc_cmd cmd = {
		.magic = AUDIO_IPC_MAGIC,
		.version = AUDIO_IPC_VERSION,
		.type = (uint8_t)type,
		.seq = ++cmd_seq,
		.arg0 = arg0,
		.arg1 = arg1,
	};

	int ret = ipc_service_send(&ipc_ep, &cmd, sizeof(cmd));

	if (ret < 0) {
		LOG_ERR("ipc_service_send(type=%u) failed: %d", (unsigned int)type, ret);
	}
	return ret;
}

static void ipc_bound_cb(void *priv)
{
	ARG_UNUSED(priv);
	atomic_set(&ipc_bound, 1);

	k_mutex_lock(&state_lock, K_FOREVER);
	status_snapshot.hifi5_connected = true;
	k_mutex_unlock(&state_lock);

	LOG_INF("CM85 IPC bound to HiFi5 Audio DSP");
	(void)send_ipc_cmd(AUDIO_IPC_CMD_GET_STATUS, 0, 0);
}

static void ipc_recv_cb(const void *data, size_t len, void *priv)
{
	ARG_UNUSED(priv);

	if (len < sizeof(struct audio_ipc_status_evt)) {
		return;
	}

	const struct audio_ipc_status_evt *evt = (const struct audio_ipc_status_evt *)data;

	if (evt->magic != AUDIO_IPC_MAGIC || evt->version != AUDIO_IPC_VERSION ||
	    evt->type != AUDIO_IPC_EVT_STATUS) {
		return;
	}

	k_mutex_lock(&state_lock, K_FOREVER);
	status_snapshot.hifi5_connected = true;
	status_snapshot.mode = (enum audio_mode)evt->mode;
	status_snapshot.dmic_ready = (evt->flags & AUDIO_IPC_FLAG_DMIC_READY) != 0U;
	status_snapshot.i2s_ready = (evt->flags & AUDIO_IPC_FLAG_I2S_READY) != 0U;
	status_snapshot.codec_ready = (evt->flags & AUDIO_IPC_FLAG_CODEC_READY) != 0U;
	status_snapshot.nr_enabled = (evt->flags & AUDIO_IPC_FLAG_NR_ENABLED) != 0U;
	status_snapshot.aec_enabled = (evt->flags & AUDIO_IPC_FLAG_AEC_ENABLED) != 0U;
	status_snapshot.volume = evt->volume;
	status_snapshot.mic_gain_shift = evt->mic_gain_shift;
	status_snapshot.dbfs_l = evt->dbfs_l;
	status_snapshot.dbfs_r = evt->dbfs_r;
	status_snapshot.level_pct_l = evt->level_pct_l;
	status_snapshot.level_pct_r = evt->level_pct_r;
	status_snapshot.rec_ms = evt->rec_ms;
	status_snapshot.rec_max_ms = evt->rec_max_ms;
	status_snapshot.play_ms = evt->play_ms;
	status_snapshot.rx_blocks = evt->rx_blocks;
	status_snapshot.tx_blocks = evt->tx_blocks;
	status_snapshot.dsp_frame_cnt = evt->dsp_frame_cnt;
	status_snapshot.last_error = evt->last_error;
	k_mutex_unlock(&state_lock);
}

static struct ipc_ept_cfg ipc_ep_cfg = {
	.name = "audio_ipc",
	.cb = {
		.bound = ipc_bound_cb,
		.received = ipc_recv_cb,
	},
};

int audio_pipeline_init(void)
{
	int ret;

	if (initialized) {
		return 0;
	}

	k_mutex_lock(&state_lock, K_FOREVER);
	memset(&status_snapshot, 0, sizeof(status_snapshot));
	status_snapshot.mode = AUDIO_MODE_IDLE;
	status_snapshot.volume = AUDIO_VOL_DEFAULT;
	status_snapshot.mic_gain_shift = 2; /* 4x default */
	status_snapshot.dbfs_l = -96;
	status_snapshot.dbfs_r = -96;
	status_snapshot.rec_max_ms = AUDIO_REC_MAX_SEC * 1000U;
	k_mutex_unlock(&state_lock);

	if (!device_is_ready(ipc_dev)) {
		LOG_ERR("ipc0 device not ready");
		return -ENODEV;
	}

	/*
	 * soc_late_init_hook() already released HiFi5 from reset at 0x32500800.
	 * Wait briefly so HiFi5 finishes its reset vector at 0x32501000 before
	 * ipc0 reuses 0x32500000..0x32501FFF for icbmsg.
	 */
	k_sleep(K_MSEC(300));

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

	initialized = true;
	LOG_INF("CM85 Audio IPC client initialized (waiting for HiFi5 DSP)");
	return 0;
}

int audio_pipeline_start(enum audio_mode mode)
{
	if (!initialized) {
		return -EINVAL;
	}
	if (mode == AUDIO_MODE_IDLE) {
		return audio_pipeline_stop();
	}
	return send_ipc_cmd(AUDIO_IPC_CMD_START_MODE, (int32_t)mode, 0);
}

int audio_pipeline_stop(void)
{
	if (!initialized) {
		return -EINVAL;
	}
	return send_ipc_cmd(AUDIO_IPC_CMD_STOP, 0, 0);
}

int audio_pipeline_set_volume(int vol)
{
	vol = CLAMP(vol, AUDIO_VOL_MIN, AUDIO_VOL_MAX);

	k_mutex_lock(&state_lock, K_FOREVER);
	status_snapshot.volume = vol;
	k_mutex_unlock(&state_lock);

	return send_ipc_cmd(AUDIO_IPC_CMD_SET_VOL, vol, 0);
}

int audio_pipeline_get_volume(void)
{
	k_mutex_lock(&state_lock, K_FOREVER);
	int vol = status_snapshot.volume;
	k_mutex_unlock(&state_lock);
	return vol;
}

int audio_pipeline_set_mic_gain(int shift)
{
	shift = CLAMP(shift, 0, 6);

	k_mutex_lock(&state_lock, K_FOREVER);
	status_snapshot.mic_gain_shift = shift;
	k_mutex_unlock(&state_lock);

	return send_ipc_cmd(AUDIO_IPC_CMD_SET_GAIN, shift, 0);
}

int audio_pipeline_get_mic_gain(void)
{
	k_mutex_lock(&state_lock, K_FOREVER);
	int shift = status_snapshot.mic_gain_shift;
	k_mutex_unlock(&state_lock);
	return shift;
}

int audio_pipeline_set_nr(bool enable)
{
	k_mutex_lock(&state_lock, K_FOREVER);
	status_snapshot.nr_enabled = enable;
	k_mutex_unlock(&state_lock);

	return send_ipc_cmd(AUDIO_IPC_CMD_SET_NR, enable ? 1 : 0, 0);
}

int audio_pipeline_set_aec(bool enable)
{
	k_mutex_lock(&state_lock, K_FOREVER);
	status_snapshot.aec_enabled = enable;
	k_mutex_unlock(&state_lock);

	return send_ipc_cmd(AUDIO_IPC_CMD_SET_AEC, enable ? 1 : 0, 0);
}

void audio_pipeline_get_status(struct audio_status *out)
{
	if (out == NULL) {
		return;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	*out = status_snapshot;
	k_mutex_unlock(&state_lock);
}
