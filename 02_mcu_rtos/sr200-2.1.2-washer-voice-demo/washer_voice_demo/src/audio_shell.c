/*
 * SPDX-License-Identifier: Apache-2.0
 * UART Shell commands for SR257 Audio Pipeline (CM85 -> HiFi5 IPC)
 */
#include "audio_pipeline.h"

#include <stdlib.h>
#include <zephyr/shell/shell.h>

static int cmd_tone(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	int ret = audio_pipeline_start(AUDIO_MODE_TONE);

	shell_print(sh, "HiFi5: Starting 1 kHz tone -> TAS2572 (ret=%d)", ret);
	return ret;
}

static int cmd_monitor(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	int ret = audio_pipeline_start(AUDIO_MODE_MIC_MONITOR);

	shell_print(sh, "HiFi5: Starting DMIC monitor (ret=%d)", ret);
	return ret;
}

static int cmd_rec(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	int ret = audio_pipeline_start(AUDIO_MODE_RECORD);

	shell_print(sh, "HiFi5: Recording up to %u sec from DMIC (ret=%d)", AUDIO_REC_MAX_SEC, ret);
	return ret;
}

static int cmd_play(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	int ret = audio_pipeline_start(AUDIO_MODE_PLAYBACK);

	shell_print(sh, "HiFi5: Playing back recorded audio -> TAS2572 (ret=%d)", ret);
	return ret;
}

static int cmd_pass(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	int ret = audio_pipeline_start(AUDIO_MODE_PASSTHROUGH);

	shell_print(sh, "HiFi5: Starting live passthrough DMIC -> DSP -> TAS2572 (ret=%d)", ret);
	return ret;
}

static int cmd_stop(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	int ret = audio_pipeline_stop();

	shell_print(sh, "HiFi5: Audio pipeline stopped (ret=%d)", ret);
	return ret;
}

static int cmd_vol(const struct shell *sh, size_t argc, char **argv)
{
	if (argc < 2) {
		shell_print(sh, "Current volume: %d (range %d..%d half-dB)",
			    audio_pipeline_get_volume(), AUDIO_VOL_MIN, AUDIO_VOL_MAX);
		return 0;
	}
	int vol = atoi(argv[1]);
	int ret = audio_pipeline_set_volume(vol);

	shell_print(sh, "Volume set to %d (ret=%d)", audio_pipeline_get_volume(), ret);
	return ret;
}

static int cmd_gain(const struct shell *sh, size_t argc, char **argv)
{
	if (argc < 2) {
		int shf = audio_pipeline_get_mic_gain();

		shell_print(sh, "Current HiFi5 mic gain: %dx (shift=%d, range 0..6)", 1 << shf, shf);
		return 0;
	}
	int shf = atoi(argv[1]);
	int ret = audio_pipeline_set_mic_gain(shf);
	int cur = audio_pipeline_get_mic_gain();

	shell_print(sh, "HiFi5 mic gain set to %dx (shift=%d, ret=%d)", 1 << cur, cur, ret);
	return ret;
}

static int cmd_nr(const struct shell *sh, size_t argc, char **argv)
{
	if (argc < 2) {
		struct audio_status st;

		audio_pipeline_get_status(&st);
		shell_print(sh, "HiFi5 NR: %s", st.nr_enabled ? "ON" : "OFF");
		return 0;
	}
	bool en = (atoi(argv[1]) != 0);
	int ret = audio_pipeline_set_nr(en);

	shell_print(sh, "HiFi5 NR set to %s (ret=%d)", en ? "ON" : "OFF", ret);
	return ret;
}

static int cmd_aec(const struct shell *sh, size_t argc, char **argv)
{
	if (argc < 2) {
		struct audio_status st;

		audio_pipeline_get_status(&st);
		shell_print(sh, "HiFi5 AEC: %s", st.aec_enabled ? "ON" : "OFF");
		return 0;
	}
	bool en = (atoi(argv[1]) != 0);
	int ret = audio_pipeline_set_aec(en);

	shell_print(sh, "HiFi5 AEC set to %s (ret=%d)", en ? "ON" : "OFF", ret);
	return ret;
}

static int cmd_status(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	struct audio_status st;

	audio_pipeline_get_status(&st);
	shell_print(sh, "HiFi5 IPC  : %s", st.hifi5_connected ? "CONNECTED" : "WAITING");
	shell_print(sh, "Mode       : %s", audio_mode_str(st.mode));
	shell_print(sh, "Devices    : DMIC=%s I2S0=%s TAS2572=%s",
		    st.dmic_ready ? "OK" : "ERR",
		    st.i2s_ready ? "OK" : "ERR",
		    st.codec_ready ? "OK" : "ERR");
	shell_print(sh, "DSP Hooks  : NR=%s  AEC=%s  frames=%u",
		    st.nr_enabled ? "ON" : "OFF",
		    st.aec_enabled ? "ON" : "OFF",
		    st.dsp_frame_cnt);
	shell_print(sh, "Volume     : %d / %d (half-dB)", st.volume, AUDIO_VOL_MAX);
	shell_print(sh, "Mic Gain   : %dx (shift=%d)", 1 << st.mic_gain_shift, st.mic_gain_shift);
	shell_print(sh, "Mic Level  : L=%d dBFS (%u%%)  R=%d dBFS (%u%%)",
		    st.dbfs_l, st.level_pct_l, st.dbfs_r, st.level_pct_r);
	shell_print(sh, "Recording  : %u / %u ms  (play=%u ms)",
		    st.rec_ms, st.rec_max_ms, st.play_ms);
	shell_print(sh, "Blocks     : RX=%u  TX=%u  last_err=%d",
		    st.rx_blocks, st.tx_blocks, st.last_error);
	return 0;
}

SHELL_STATIC_SUBCMD_SET_CREATE(sub_audio,
	SHELL_CMD(tone, NULL, "Play 1 kHz sine tone via HiFi5 -> TAS2572", cmd_tone),
	SHELL_CMD(monitor, NULL, "Monitor DMIC input level on HiFi5", cmd_monitor),
	SHELL_CMD(rec, NULL, "Record up to 5s on HiFi5 into APSRAM", cmd_rec),
	SHELL_CMD(play, NULL, "Play back recorded audio via HiFi5 -> TAS2572", cmd_play),
	SHELL_CMD(pass, NULL, "Live passthrough DMIC -> HiFi5 DSP -> TAS2572", cmd_pass),
	SHELL_CMD(stop, NULL, "Stop current HiFi5 audio operation", cmd_stop),
	SHELL_CMD(vol, NULL, "Get/set speaker volume (0..42 half-dB)", cmd_vol),
	SHELL_CMD(gain, NULL, "Get/set HiFi5 mic digital gain shift (0..6)", cmd_gain),
	SHELL_CMD(nr, NULL, "Enable/disable HiFi5 Noise Reduction hook (0|1)", cmd_nr),
	SHELL_CMD(aec, NULL, "Enable/disable HiFi5 AEC hook (0|1)", cmd_aec),
	SHELL_CMD(status, NULL, "Print HiFi5 audio pipeline status", cmd_status),
	SHELL_SUBCMD_SET_END
);

SHELL_CMD_REGISTER(audio, &sub_audio, "SR257 HiFi5 Audio Pipeline commands", NULL);
