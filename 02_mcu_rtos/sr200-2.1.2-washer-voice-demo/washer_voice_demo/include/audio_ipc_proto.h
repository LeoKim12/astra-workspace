/*
 * SPDX-License-Identifier: Apache-2.0
 * Shared CM85 <-> HiFi5 Audio IPC protocol over ipc0 (ipc-icbmsg, <= 128 bytes)
 */
#ifndef WASHER_AUDIO_IPC_PROTO_H_
#define WASHER_AUDIO_IPC_PROTO_H_

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AUDIO_IPC_MAGIC          0x57415544U /* 'WAUD' */
#define AUDIO_IPC_VERSION        1U

enum audio_ipc_msg_type {
	AUDIO_IPC_CMD_START_MODE = 1,
	AUDIO_IPC_CMD_STOP       = 2,
	AUDIO_IPC_CMD_SET_VOL    = 3,
	AUDIO_IPC_CMD_SET_GAIN   = 4,
	AUDIO_IPC_CMD_SET_NR     = 5,
	AUDIO_IPC_CMD_SET_AEC    = 6,
	AUDIO_IPC_CMD_GET_STATUS = 7,
	AUDIO_IPC_EVT_STATUS     = 0x80,
};

struct audio_ipc_cmd {
	uint32_t magic;
	uint8_t  version;
	uint8_t  type;
	uint16_t seq;
	int32_t  arg0;
	int32_t  arg1;
};

struct audio_ipc_status_evt {
	uint32_t magic;
	uint8_t  version;
	uint8_t  type;           /* AUDIO_IPC_EVT_STATUS */
	uint16_t seq;
	uint8_t  mode;           /* enum audio_mode */
	uint8_t  flags;          /* bit0:dmic, bit1:i2s0, bit2:tas2572, bit3:nr_en, bit4:aec_en */
	uint8_t  level_pct_l;    /* 0..100 */
	uint8_t  level_pct_r;    /* 0..100 */
	int16_t  dbfs_l;         /* -96..0 */
	int16_t  dbfs_r;         /* -96..0 */
	int16_t  volume;         /* 0..42 */
	int16_t  mic_gain_shift; /* 0..6 */
	uint32_t rec_ms;
	uint32_t rec_max_ms;
	uint32_t play_ms;
	uint32_t rx_blocks;
	uint32_t tx_blocks;
	int32_t  last_error;
	uint32_t dsp_frame_cnt;  /* total frames processed through HiFi5 DSP chain */
};

#define AUDIO_IPC_FLAG_DMIC_READY  (1U << 0)
#define AUDIO_IPC_FLAG_I2S_READY   (1U << 1)
#define AUDIO_IPC_FLAG_CODEC_READY (1U << 2)
#define AUDIO_IPC_FLAG_NR_ENABLED  (1U << 3)
#define AUDIO_IPC_FLAG_AEC_ENABLED (1U << 4)

#ifdef __cplusplus
}
#endif

#endif /* WASHER_AUDIO_IPC_PROTO_H_ */
