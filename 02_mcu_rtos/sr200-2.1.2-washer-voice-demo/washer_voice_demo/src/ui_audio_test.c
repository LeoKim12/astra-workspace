/*
 * SPDX-License-Identifier: Apache-2.0
 * WS 7" 800x480 LVGL Touch UI for SR257 Audio Pipeline Verification
 */
#include "ui_audio_test.h"
#include "ui_washer.h"
#include "audio_pipeline.h"
#include "syna_lvgl_hal.h"

#include <stdio.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>

LOG_MODULE_REGISTER(ui_audio_test, CONFIG_LOG_DEFAULT_LEVEL);

enum ui_cmd_type {
	UI_CMD_START_MODE = 0,
	UI_CMD_STOP,
	UI_CMD_SET_VOL,
	UI_CMD_SET_GAIN,
	UI_CMD_TOGGLE_NR,
	UI_CMD_TOGGLE_AEC,
};

struct ui_cmd {
	enum ui_cmd_type type;
	int value;
};

K_MSGQ_DEFINE(ui_cmd_q, sizeof(struct ui_cmd), 16, 4);
static K_THREAD_STACK_DEFINE(ui_cmd_stack, 4096);
static struct k_thread ui_cmd_thread;

/* Widgets updated periodically on the LVGL render thread */
static lv_obj_t *audio_root;
static lv_obj_t *mode_badge;
static lv_obj_t *mode_badge_label;
static lv_obj_t *bar_l;
static lv_obj_t *bar_r;
static lv_obj_t *lbl_dbfs_l;
static lv_obj_t *lbl_dbfs_r;
static lv_obj_t *lbl_hw_info;
static lv_obj_t *lbl_rec_info;
static lv_obj_t *lbl_vol_val;
static lv_obj_t *slider_vol;
static lv_obj_t *btn_gain[4];
static lv_obj_t *btn_nr;
static lv_obj_t *btn_aec;

static void enqueue_cmd(enum ui_cmd_type type, int value)
{
	struct ui_cmd cmd = {
		.type = type,
		.value = value,
	};

	if (k_msgq_put(&ui_cmd_q, &cmd, K_NO_WAIT) != 0) {
		LOG_WRN("UI command queue full");
	}
}

static void ui_cmd_worker(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1);
	ARG_UNUSED(p2);
	ARG_UNUSED(p3);

	struct ui_cmd cmd;

	while (true) {
		if (k_msgq_get(&ui_cmd_q, &cmd, K_FOREVER) != 0) {
			continue;
		}
		switch (cmd.type) {
		case UI_CMD_START_MODE:
			(void)audio_pipeline_start((enum audio_mode)cmd.value);
			break;
		case UI_CMD_STOP:
			(void)audio_pipeline_stop();
			break;
		case UI_CMD_SET_VOL:
			(void)audio_pipeline_set_volume(cmd.value);
			break;
		case UI_CMD_SET_GAIN:
			(void)audio_pipeline_set_mic_gain(cmd.value);
			break;
		case UI_CMD_TOGGLE_NR: {
			struct audio_status st;

			audio_pipeline_get_status(&st);
			(void)audio_pipeline_set_nr(!st.nr_enabled);
			break;
		}
		case UI_CMD_TOGGLE_AEC: {
			struct audio_status st;

			audio_pipeline_get_status(&st);
			(void)audio_pipeline_set_aec(!st.aec_enabled);
			break;
		}
		default:
			break;
		}
	}
}

static void on_mode_btn_clicked(lv_event_t *e)
{
	int mode = (int)(intptr_t)lv_event_get_user_data(e);

	if (mode == AUDIO_MODE_IDLE) {
		enqueue_cmd(UI_CMD_STOP, 0);
	} else {
		enqueue_cmd(UI_CMD_START_MODE, mode);
	}
}

static void on_vol_slider_changed(lv_event_t *e)
{
	lv_obj_t *s = lv_event_get_target(e);
	int vol = (int)lv_slider_get_value(s);

	enqueue_cmd(UI_CMD_SET_VOL, vol);
}

static void on_vol_step_clicked(lv_event_t *e)
{
	int delta = (int)(intptr_t)lv_event_get_user_data(e);
	int next = CLAMP(audio_pipeline_get_volume() + delta, AUDIO_VOL_MIN, AUDIO_VOL_MAX);

	lv_slider_set_value(slider_vol, next, LV_ANIM_OFF);
	enqueue_cmd(UI_CMD_SET_VOL, next);
}

static void on_gain_btn_clicked(lv_event_t *e)
{
	int shift = (int)(intptr_t)lv_event_get_user_data(e);

	enqueue_cmd(UI_CMD_SET_GAIN, shift);
}

static void on_nr_btn_clicked(lv_event_t *e)
{
	LV_UNUSED(e);
	enqueue_cmd(UI_CMD_TOGGLE_NR, 0);
}

static void on_aec_btn_clicked(lv_event_t *e)
{
	LV_UNUSED(e);
	enqueue_cmd(UI_CMD_TOGGLE_AEC, 0);
}

static uint32_t mode_color(enum audio_mode mode)
{
	switch (mode) {
	case AUDIO_MODE_TONE:
		return 0x2563eb;
	case AUDIO_MODE_MIC_MONITOR:
		return 0x0d9488;
	case AUDIO_MODE_RECORD:
		return 0xdc2626;
	case AUDIO_MODE_PLAYBACK:
		return 0x16a34a;
	case AUDIO_MODE_PASSTHROUGH:
		return 0xd97706;
	default:
		return 0x475569;
	}
}

static void ui_refresh_timer_cb(lv_timer_t *timer)
{
	ARG_UNUSED(timer);

	struct audio_status st;
	char buf[96];

	audio_pipeline_get_status(&st);

	lv_obj_set_style_bg_color(mode_badge, lv_color_hex(mode_color(st.mode)), 0);
	lv_label_set_text(mode_badge_label, audio_mode_str(st.mode));

	lv_bar_set_value(bar_l, st.level_pct_l, LV_ANIM_OFF);
	lv_bar_set_value(bar_r, st.level_pct_r, LV_ANIM_OFF);

	snprintf(buf, sizeof(buf), "%4d dBFS", (int)st.dbfs_l);
	lv_label_set_text(lbl_dbfs_l, buf);
	snprintf(buf, sizeof(buf), "%4d dBFS", (int)st.dbfs_r);
	lv_label_set_text(lbl_dbfs_r, buf);

	snprintf(buf, sizeof(buf),
		 "HiFi5:%s  DMIC:%s  I2S0:%s  TAS:%s  |  RX:%u TX:%u Err:%d",
		 st.hifi5_connected ? "OK" : "WAIT",
		 st.dmic_ready ? "OK" : "--",
		 st.i2s_ready ? "OK" : "--",
		 st.codec_ready ? "OK" : "--",
		 st.rx_blocks, st.tx_blocks, st.last_error);
	lv_label_set_text(lbl_hw_info, buf);

	snprintf(buf, sizeof(buf), "Rec: %u.%u / %u.%u s   Play: %u.%u s   DSP: %u fr",
		 st.rec_ms / 1000U, (st.rec_ms % 1000U) / 100U,
		 st.rec_max_ms / 1000U, (st.rec_max_ms % 1000U) / 100U,
		 st.play_ms / 1000U, (st.play_ms % 1000U) / 100U,
		 st.dsp_frame_cnt);
	lv_label_set_text(lbl_rec_info, buf);

	snprintf(buf, sizeof(buf), "Vol: %d / %d", st.volume, AUDIO_VOL_MAX);
	lv_label_set_text(lbl_vol_val, buf);
	if (!lv_obj_has_state(slider_vol, LV_STATE_PRESSED)) {
		lv_slider_set_value(slider_vol, st.volume, LV_ANIM_OFF);
	}

	static const int gain_shifts[4] = { 0, 2, 4, 5 };

	for (int i = 0; i < 4; i++) {
		uint32_t col = (st.mic_gain_shift == gain_shifts[i]) ? 0x0284c7 : 0x334155;

		lv_obj_set_style_bg_color(btn_gain[i], lv_color_hex(col), 0);
	}
	if (btn_nr != NULL) {
		lv_obj_set_style_bg_color(btn_nr,
					  lv_color_hex(st.nr_enabled ? 0x16a34a : 0x334155), 0);
	}
	if (btn_aec != NULL) {
		lv_obj_set_style_bg_color(btn_aec,
					  lv_color_hex(st.aec_enabled ? 0x16a34a : 0x334155), 0);
	}
}

static lv_obj_t *make_card(lv_obj_t *parent, int x, int y, int w, int h)
{
	lv_obj_t *card = lv_obj_create(parent);

	lv_obj_set_pos(card, x, y);
	lv_obj_set_size(card, w, h);
	lv_obj_set_style_bg_color(card, lv_color_hex(0x1e293b), 0);
	lv_obj_set_style_border_color(card, lv_color_hex(0x334155), 0);
	lv_obj_set_style_border_width(card, 1, 0);
	lv_obj_set_style_radius(card, 12, 0);
	lv_obj_set_style_pad_all(card, 12, 0);
	lv_obj_remove_flag(card, LV_OBJ_FLAG_SCROLLABLE);
	return card;
}

static lv_obj_t *make_action_btn(lv_obj_t *parent, const char *text,
				 int x, int y, int w, int h,
				 uint32_t bg_hex, enum audio_mode mode)
{
	lv_obj_t *btn = lv_button_create(parent);

	lv_obj_set_pos(btn, x, y);
	lv_obj_set_size(btn, w, h);
	lv_obj_set_style_bg_color(btn, lv_color_hex(bg_hex), 0);
	lv_obj_set_style_radius(btn, 10, 0);
	lv_obj_add_event_cb(btn, on_mode_btn_clicked, LV_EVENT_CLICKED,
			    (void *)(intptr_t)mode);

	lv_obj_t *lbl = lv_label_create(btn);

	lv_label_set_text(lbl, text);
	lv_obj_set_style_text_font(lbl, &lv_font_montserrat_20, 0);
	lv_obj_set_style_text_color(lbl, lv_color_white(), 0);
	lv_obj_center(lbl);
	return btn;
}

static void show_audio_test_page(void)
{
	ui_washer_hide();
	if (audio_root != NULL) {
		lv_obj_remove_flag(audio_root, LV_OBJ_FLAG_HIDDEN);
	}
}

static void on_back_to_washer_clicked(lv_event_t *e)
{
	LV_UNUSED(e);
	if (audio_root != NULL) {
		lv_obj_add_flag(audio_root, LV_OBJ_FLAG_HIDDEN);
	}
	ui_washer_show();
}

int ui_audio_test_init(void)
{
	lv_display_t *display = NULL;
	int err = syna_lvgl_hal_init(&display);

	if (err != 0) {
		LOG_ERR("syna_lvgl_hal_init failed: %d", err);
		return err;
	}

	k_thread_create(&ui_cmd_thread, ui_cmd_stack, K_THREAD_STACK_SIZEOF(ui_cmd_stack),
			ui_cmd_worker, NULL, NULL, NULL, 5, 0, K_NO_WAIT);
	k_thread_name_set(&ui_cmd_thread, "ui_cmd");

	syna_lvgl_hal_lock();

	lv_obj_t *scr = lv_display_get_screen_active(display);

	lv_obj_set_style_bg_color(scr, lv_color_hex(0x0f172a), 0);
	lv_obj_remove_flag(scr, LV_OBJ_FLAG_SCROLLABLE);

	audio_root = lv_obj_create(scr);
	lv_obj_set_size(audio_root, 800, 480);
	lv_obj_set_pos(audio_root, 0, 0);
	lv_obj_set_style_bg_color(audio_root, lv_color_hex(0x0f172a), 0);
	lv_obj_set_style_border_width(audio_root, 0, 0);
	lv_obj_set_style_radius(audio_root, 0, 0);
	lv_obj_set_style_pad_all(audio_root, 0, 0);
	lv_obj_remove_flag(audio_root, LV_OBJ_FLAG_SCROLLABLE);

	/* Header */
	lv_obj_t *btn_back = lv_button_create(audio_root);

	lv_obj_set_pos(btn_back, 16, 14);
	lv_obj_set_size(btn_back, 120, 42);
	lv_obj_set_style_bg_color(btn_back, lv_color_hex(0x334155), 0);
	lv_obj_set_style_radius(btn_back, 10, 0);
	lv_obj_add_event_cb(btn_back, on_back_to_washer_clicked, LV_EVENT_CLICKED, NULL);
	lv_obj_t *lbl_back = lv_label_create(btn_back);

	lv_label_set_text(lbl_back, LV_SYMBOL_LEFT " Washer");
	lv_obj_set_style_text_font(lbl_back, &lv_font_montserrat_16, 0);
	lv_obj_set_style_text_color(lbl_back, lv_color_white(), 0);
	lv_obj_center(lbl_back);

	lv_obj_t *title = lv_label_create(audio_root);

	lv_label_set_text(title, "SR200 Audio Pipeline Test");
	lv_obj_set_style_text_font(title, &lv_font_montserrat_24, 0);
	lv_obj_set_style_text_color(title, lv_color_hex(0xf8fafc), 0);
	lv_obj_set_pos(title, 150, 12);

	lv_obj_t *sub = lv_label_create(audio_root);

	lv_label_set_text(sub, "16 kHz / 32-bit  |  DMIC -> HiFi5 DSP (Gain/NR/AEC) -> I2S0 -> TAS2572");
	lv_obj_set_style_text_font(sub, &lv_font_montserrat_14, 0);
	lv_obj_set_style_text_color(sub, lv_color_hex(0x94a3b8), 0);
	lv_obj_set_pos(sub, 150, 44);

	mode_badge = lv_obj_create(audio_root);
	lv_obj_set_size(mode_badge, 180, 42);
	lv_obj_set_pos(mode_badge, 600, 14);
	lv_obj_set_style_radius(mode_badge, 21, 0);
	lv_obj_set_style_border_width(mode_badge, 0, 0);
	lv_obj_set_style_bg_color(mode_badge, lv_color_hex(0x475569), 0);
	lv_obj_remove_flag(mode_badge, LV_OBJ_FLAG_SCROLLABLE);
	mode_badge_label = lv_label_create(mode_badge);
	lv_label_set_text(mode_badge_label, "IDLE");
	lv_obj_set_style_text_font(mode_badge_label, &lv_font_montserrat_16, 0);
	lv_obj_set_style_text_color(mode_badge_label, lv_color_white(), 0);
	lv_obj_center(mode_badge_label);

	/* Card 1: Mic Level Meter & Status */
	lv_obj_t *meter_card = make_card(audio_root, 20, 72, 760, 140);

	lv_obj_t *lbl_l = lv_label_create(meter_card);

	lv_label_set_text(lbl_l, "MIC L");
	lv_obj_set_style_text_font(lbl_l, &lv_font_montserrat_16, 0);
	lv_obj_set_style_text_color(lbl_l, lv_color_hex(0xe2e8f0), 0);
	lv_obj_set_pos(lbl_l, 4, 4);

	bar_l = lv_bar_create(meter_card);
	lv_obj_set_size(bar_l, 550, 22);
	lv_obj_set_pos(bar_l, 70, 4);
	lv_bar_set_range(bar_l, 0, 100);
	lv_obj_set_style_bg_color(bar_l, lv_color_hex(0x0f172a), LV_PART_MAIN);
	lv_obj_set_style_bg_color(bar_l, lv_color_hex(0x22c55e), LV_PART_INDICATOR);

	lbl_dbfs_l = lv_label_create(meter_card);
	lv_label_set_text(lbl_dbfs_l, " -96 dBFS");
	lv_obj_set_style_text_font(lbl_dbfs_l, &lv_font_montserrat_16, 0);
	lv_obj_set_style_text_color(lbl_dbfs_l, lv_color_hex(0x94a3b8), 0);
	lv_obj_set_pos(lbl_dbfs_l, 632, 4);

	lv_obj_t *lbl_r = lv_label_create(meter_card);

	lv_label_set_text(lbl_r, "MIC R");
	lv_obj_set_style_text_font(lbl_r, &lv_font_montserrat_16, 0);
	lv_obj_set_style_text_color(lbl_r, lv_color_hex(0xe2e8f0), 0);
	lv_obj_set_pos(lbl_r, 4, 38);

	bar_r = lv_bar_create(meter_card);
	lv_obj_set_size(bar_r, 550, 22);
	lv_obj_set_pos(bar_r, 70, 38);
	lv_bar_set_range(bar_r, 0, 100);
	lv_obj_set_style_bg_color(bar_r, lv_color_hex(0x0f172a), LV_PART_MAIN);
	lv_obj_set_style_bg_color(bar_r, lv_color_hex(0x38bdf8), LV_PART_INDICATOR);

	lbl_dbfs_r = lv_label_create(meter_card);
	lv_label_set_text(lbl_dbfs_r, " -96 dBFS");
	lv_obj_set_style_text_font(lbl_dbfs_r, &lv_font_montserrat_16, 0);
	lv_obj_set_style_text_color(lbl_dbfs_r, lv_color_hex(0x94a3b8), 0);
	lv_obj_set_pos(lbl_dbfs_r, 632, 38);

	lbl_hw_info = lv_label_create(meter_card);
	lv_label_set_text(lbl_hw_info, "DMIC:--  I2S0:--  TAS2572:--");
	lv_obj_set_style_text_font(lbl_hw_info, &lv_font_montserrat_14, 0);
	lv_obj_set_style_text_color(lbl_hw_info, lv_color_hex(0xcbd5e1), 0);
	lv_obj_set_pos(lbl_hw_info, 4, 74);

	lbl_rec_info = lv_label_create(meter_card);
	lv_label_set_text(lbl_rec_info, "Rec: 0.0 / 5.0 s   Play: 0.0 s");
	lv_obj_set_style_text_font(lbl_rec_info, &lv_font_montserrat_14, 0);
	lv_obj_set_style_text_color(lbl_rec_info, lv_color_hex(0x38bdf8), 0);
	lv_obj_set_pos(lbl_rec_info, 4, 96);

	/* Card 2: Test Mode Buttons (3x2 grid) */
	lv_obj_t *ctrl_card = make_card(audio_root, 20, 224, 760, 144);

	make_action_btn(ctrl_card, "1kHz Tone",   4,   4, 236, 54, 0x2563eb, AUDIO_MODE_TONE);
	make_action_btn(ctrl_card, "Mic Monitor", 250, 4, 236, 54, 0x0d9488, AUDIO_MODE_MIC_MONITOR);
	make_action_btn(ctrl_card, "Record (5s)", 496, 4, 236, 54, 0xdc2626, AUDIO_MODE_RECORD);

	make_action_btn(ctrl_card, "Play Rec",    4,   66, 236, 54, 0x16a34a, AUDIO_MODE_PLAYBACK);
	make_action_btn(ctrl_card, "Passthrough", 250, 66, 236, 54, 0xd97706, AUDIO_MODE_PASSTHROUGH);
	make_action_btn(ctrl_card, "STOP",        496, 66, 236, 54, 0x475569, AUDIO_MODE_IDLE);

	/* Card 3: Speaker Volume & HiFi5 DSP (Gain / NR / AEC) */
	lv_obj_t *vol_card = make_card(audio_root, 20, 380, 340, 86);

	lbl_vol_val = lv_label_create(vol_card);
	lv_label_set_text(lbl_vol_val, "Vol: 24 / 42");
	lv_obj_set_style_text_font(lbl_vol_val, &lv_font_montserrat_16, 0);
	lv_obj_set_style_text_color(lbl_vol_val, lv_color_hex(0xf8fafc), 0);
	lv_obj_set_pos(lbl_vol_val, 4, 0);

	lv_obj_t *btn_vdown = lv_button_create(vol_card);

	lv_obj_set_pos(btn_vdown, 4, 26);
	lv_obj_set_size(btn_vdown, 46, 36);
	lv_obj_set_style_bg_color(btn_vdown, lv_color_hex(0x334155), 0);
	lv_obj_add_event_cb(btn_vdown, on_vol_step_clicked, LV_EVENT_CLICKED, (void *)(intptr_t)-2);
	lv_obj_t *lbl_vd = lv_label_create(btn_vdown);

	lv_label_set_text(lbl_vd, "-");
	lv_obj_set_style_text_font(lbl_vd, &lv_font_montserrat_20, 0);
	lv_obj_center(lbl_vd);

	slider_vol = lv_slider_create(vol_card);
	lv_obj_set_pos(slider_vol, 62, 36);
	lv_obj_set_size(slider_vol, 190, 16);
	lv_slider_set_range(slider_vol, AUDIO_VOL_MIN, AUDIO_VOL_MAX);
	lv_slider_set_value(slider_vol, audio_pipeline_get_volume(), LV_ANIM_OFF);
	lv_obj_add_event_cb(slider_vol, on_vol_slider_changed, LV_EVENT_VALUE_CHANGED, NULL);

	lv_obj_t *btn_vup = lv_button_create(vol_card);

	lv_obj_set_pos(btn_vup, 264, 26);
	lv_obj_set_size(btn_vup, 46, 36);
	lv_obj_set_style_bg_color(btn_vup, lv_color_hex(0x334155), 0);
	lv_obj_add_event_cb(btn_vup, on_vol_step_clicked, LV_EVENT_CLICKED, (void *)(intptr_t)2);
	lv_obj_t *lbl_vu = lv_label_create(btn_vup);

	lv_label_set_text(lbl_vu, "+");
	lv_obj_set_style_text_font(lbl_vu, &lv_font_montserrat_20, 0);
	lv_obj_center(lbl_vu);

	lv_obj_t *gain_card = make_card(audio_root, 372, 380, 408, 86);
	lv_obj_t *lbl_gain = lv_label_create(gain_card);

	lv_label_set_text(lbl_gain, "HiFi5 DSP: Gain / NR / AEC");
	lv_obj_set_style_text_font(lbl_gain, &lv_font_montserrat_16, 0);
	lv_obj_set_style_text_color(lbl_gain, lv_color_hex(0xf8fafc), 0);
	lv_obj_set_pos(lbl_gain, 4, 0);

	static const char *const gain_labels[4] = { "1x", "4x", "16x", "32x" };
	static const int gain_shifts[4] = { 0, 2, 4, 5 };

	for (int i = 0; i < 4; i++) {
		btn_gain[i] = lv_button_create(gain_card);
		lv_obj_set_pos(btn_gain[i], 4 + i * 62, 26);
		lv_obj_set_size(btn_gain[i], 56, 36);
		lv_obj_set_style_bg_color(btn_gain[i], lv_color_hex(0x334155), 0);
		lv_obj_add_event_cb(btn_gain[i], on_gain_btn_clicked,
				    LV_EVENT_CLICKED, (void *)(intptr_t)gain_shifts[i]);

		lv_obj_t *gl = lv_label_create(btn_gain[i]);

		lv_label_set_text(gl, gain_labels[i]);
		lv_obj_set_style_text_font(gl, &lv_font_montserrat_14, 0);
		lv_obj_center(gl);
	}

	btn_nr = lv_button_create(gain_card);
	lv_obj_set_pos(btn_nr, 258, 26);
	lv_obj_set_size(btn_nr, 58, 36);
	lv_obj_set_style_bg_color(btn_nr, lv_color_hex(0x334155), 0);
	lv_obj_add_event_cb(btn_nr, on_nr_btn_clicked, LV_EVENT_CLICKED, NULL);
	lv_obj_t *lbl_nr = lv_label_create(btn_nr);

	lv_label_set_text(lbl_nr, "NR");
	lv_obj_set_style_text_font(lbl_nr, &lv_font_montserrat_14, 0);
	lv_obj_center(lbl_nr);

	btn_aec = lv_button_create(gain_card);
	lv_obj_set_pos(btn_aec, 322, 26);
	lv_obj_set_size(btn_aec, 60, 36);
	lv_obj_set_style_bg_color(btn_aec, lv_color_hex(0x334155), 0);
	lv_obj_add_event_cb(btn_aec, on_aec_btn_clicked, LV_EVENT_CLICKED, NULL);
	lv_obj_t *lbl_aec = lv_label_create(btn_aec);

	lv_label_set_text(lbl_aec, "AEC");
	lv_obj_set_style_text_font(lbl_aec, &lv_font_montserrat_14, 0);
	lv_obj_center(lbl_aec);

	/* Default to Claude Washer UI; Audio Test page opens via button */
	lv_obj_add_flag(audio_root, LV_OBJ_FLAG_HIDDEN);
	ui_washer_create(scr, show_audio_test_page);

	lv_timer_create(ui_refresh_timer_cb, 50, NULL);
	syna_lvgl_hal_unlock();

	LOG_INF("WS 7\" Washer UI + Audio Pipeline Test UI initialized");
	return 0;
}
