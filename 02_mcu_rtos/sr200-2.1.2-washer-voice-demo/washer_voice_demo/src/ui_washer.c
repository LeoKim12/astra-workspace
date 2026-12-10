/*
 * SPDX-License-Identifier: Apache-2.0
 * Washer Full-Touch LCD UI (adapted from Washer_Claude.zip for SR257 WS 7" 800x480)
 */
#include "ui_washer.h"

#include <stdbool.h>
#include <stdint.h>

#define C_BG     lv_color_hex(0x18222F)
#define C_CARD   lv_color_hex(0x263445)
#define C_ACCENT lv_color_hex(0x2F9FD0)
#define C_MUTED  lv_color_hex(0x334155)
#define C_TEXT   lv_color_hex(0xF2F6F8)

struct course {
	const char *name;
	int min;
};

static const struct course courses[] = {
	{ "Normal", 53 },
	{ "AI Wash+Dry", 150 },
	{ "Quick", 30 },
	{ "Bedding", 90 },
};

#define N_COURSE (sizeof(courses) / sizeof(courses[0]))

static lv_obj_t *root, *home, *run, *cards[N_COURSE];
static lv_obj_t *arc, *time_lbl, *pause_lbl, *title_lbl, *dialog;
static lv_timer_t *tick;
static ui_switch_cb_t open_audio_cb;
static int selected, remain;
static bool paused;

static lv_obj_t *label(lv_obj_t *p, const char *txt, const lv_font_t *font)
{
	lv_obj_t *l = lv_label_create(p);

	lv_label_set_text(l, txt);
	lv_obj_set_style_text_font(l, font, 0);
	lv_obj_set_style_text_color(l, C_TEXT, 0);
	return l;
}

static lv_obj_t *button(lv_obj_t *p, const char *txt, int w, int h, lv_event_cb_t cb)
{
	lv_obj_t *b = lv_button_create(p);

	lv_obj_set_size(b, w, h);
	lv_obj_set_style_bg_color(b, C_ACCENT, 0);
	if (cb) {
		lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, NULL);
	}
	lv_obj_center(label(b, txt, &lv_font_montserrat_20));
	return b;
}

static lv_obj_t *page(lv_obj_t *parent)
{
	lv_obj_t *o = lv_obj_create(parent);

	lv_obj_set_size(o, 800, 480);
	lv_obj_set_pos(o, 0, 0);
	lv_obj_set_style_bg_color(o, C_BG, 0);
	lv_obj_set_style_text_color(o, C_TEXT, 0);
	lv_obj_set_style_border_width(o, 0, 0);
	lv_obj_set_style_radius(o, 0, 0);
	lv_obj_remove_flag(o, LV_OBJ_FLAG_SCROLLABLE);
	return o;
}

static void show_home(void)
{
	lv_timer_pause(tick);
	if (dialog) {
		lv_msgbox_close(dialog);
		dialog = NULL;
	}
	lv_obj_add_flag(run, LV_OBJ_FLAG_HIDDEN);
	lv_obj_remove_flag(home, LV_OBJ_FLAG_HIDDEN);
}

static void refresh_run(void)
{
	lv_label_set_text_fmt(time_lbl, "%d:%02d", remain / 60, remain % 60);
	lv_arc_set_value(arc, courses[selected].min - remain);
}

/* Demo speed: 1 second = 1 minute */
static void on_tick(lv_timer_t *t)
{
	LV_UNUSED(t);
	if (--remain <= 0) {
		show_home();
		return;
	}
	refresh_run();
}

static void on_card(lv_event_t *e)
{
	selected = (int)(intptr_t)lv_event_get_user_data(e);
	for (int i = 0; i < (int)N_COURSE; i++) {
		lv_obj_set_style_bg_color(cards[i], i == selected ? C_ACCENT : C_CARD, 0);
	}
}

static void on_start(lv_event_t *e)
{
	LV_UNUSED(e);
	remain = courses[selected].min;
	paused = false;
	lv_label_set_text(title_lbl, courses[selected].name);
	lv_label_set_text(pause_lbl, "Pause");
	lv_arc_set_range(arc, 0, remain);
	refresh_run();
	lv_obj_add_flag(home, LV_OBJ_FLAG_HIDDEN);
	lv_obj_remove_flag(run, LV_OBJ_FLAG_HIDDEN);
	lv_timer_reset(tick);
	lv_timer_resume(tick);
}

static void on_pause(lv_event_t *e)
{
	LV_UNUSED(e);
	paused = !paused;
	lv_label_set_text(pause_lbl, paused ? "Resume" : "Pause");
	if (paused) {
		lv_timer_pause(tick);
	} else {
		lv_timer_resume(tick);
	}
}

static void on_dialog(lv_event_t *e)
{
	if (lv_event_get_user_data(e)) {
		show_home();
	} else if (dialog) {
		lv_msgbox_close(dialog);
		dialog = NULL;
	}
}

static void on_cancel(lv_event_t *e)
{
	LV_UNUSED(e);
	if (dialog != NULL) {
		return;
	}
	dialog = lv_msgbox_create(NULL);
	lv_msgbox_add_text(dialog, "Cancel this cycle?");
	lv_obj_t *no = lv_msgbox_add_footer_button(dialog, "Keep going");
	lv_obj_t *yes = lv_msgbox_add_footer_button(dialog, "Cancel cycle");

	lv_obj_add_event_cb(no, on_dialog, LV_EVENT_CLICKED, NULL);
	lv_obj_add_event_cb(yes, on_dialog, LV_EVENT_CLICKED, (void *)1);
}

static void on_audio_btn(lv_event_t *e)
{
	LV_UNUSED(e);
	if (open_audio_cb != NULL) {
		open_audio_cb();
	}
}

void ui_washer_create(lv_obj_t *parent, ui_switch_cb_t on_open_audio_test)
{
	open_audio_cb = on_open_audio_test;

	root = lv_obj_create(parent);
	lv_obj_set_size(root, 800, 480);
	lv_obj_set_pos(root, 0, 0);
	lv_obj_set_style_pad_all(root, 0, 0);
	lv_obj_set_style_border_width(root, 0, 0);
	lv_obj_set_style_radius(root, 0, 0);
	lv_obj_remove_flag(root, LV_OBJ_FLAG_SCROLLABLE);

	home = page(root);
	lv_obj_align(label(home, "Select a course", &lv_font_montserrat_20),
		     LV_ALIGN_TOP_LEFT, 8, 8);

	lv_obj_t *row = lv_obj_create(home);

	lv_obj_set_size(row, 768, 248);
	lv_obj_align(row, LV_ALIGN_TOP_MID, 0, 64);
	lv_obj_set_style_bg_opa(row, LV_OPA_TRANSP, 0);
	lv_obj_set_style_border_width(row, 0, 0);
	lv_obj_set_flex_flow(row, LV_FLEX_FLOW_ROW);
	lv_obj_set_scroll_dir(row, LV_DIR_HOR);
	lv_obj_set_scroll_snap_x(row, LV_SCROLL_SNAP_CENTER);

	for (int i = 0; i < (int)N_COURSE; i++) {
		cards[i] = button(row, "", 240, 208, NULL);
		lv_obj_add_event_cb(cards[i], on_card, LV_EVENT_CLICKED, (void *)(intptr_t)i);
		lv_label_set_text_fmt(lv_obj_get_child(cards[i], 0), "%s\n\n%d min",
				      courses[i].name, courses[i].min);
		lv_obj_set_style_bg_color(cards[i], i ? C_CARD : C_ACCENT, 0);
	}

	if (open_audio_cb != NULL) {
		lv_obj_t *abtn = button(home, LV_SYMBOL_AUDIO " Audio Test", 200, 64, on_audio_btn);

		lv_obj_set_style_bg_color(abtn, C_MUTED, 0);
		lv_obj_align(abtn, LV_ALIGN_BOTTOM_LEFT, 8, -16);
	}

	lv_obj_align(button(home, LV_SYMBOL_PLAY " Start", 240, 80, on_start),
		     LV_ALIGN_BOTTOM_RIGHT, -8, -8);

	run = page(root);
	title_lbl = label(run, "", &lv_font_montserrat_20);
	lv_obj_align(title_lbl, LV_ALIGN_TOP_MID, 0, 8);

	arc = lv_arc_create(run);
	lv_obj_set_size(arc, 280, 280);
	lv_obj_align(arc, LV_ALIGN_TOP_MID, 0, 50);
	lv_arc_set_rotation(arc, 270);
	lv_arc_set_bg_angles(arc, 0, 360);
	lv_obj_remove_style(arc, NULL, LV_PART_KNOB);
	lv_obj_remove_flag(arc, LV_OBJ_FLAG_CLICKABLE);
	time_lbl = label(arc, "", &lv_font_montserrat_48);
	lv_obj_center(time_lbl);

	lv_obj_t *p = button(run, "Pause", 240, 80, on_pause);

	lv_obj_align(p, LV_ALIGN_BOTTOM_RIGHT, -8, -8);
	pause_lbl = lv_obj_get_child(p, 0);
	lv_obj_align(button(run, "Cancel", 240, 80, on_cancel),
		     LV_ALIGN_BOTTOM_LEFT, 8, -8);

	tick = lv_timer_create(on_tick, 1000, NULL);
	show_home();
}

void ui_washer_show(void)
{
	if (root != NULL) {
		lv_obj_remove_flag(root, LV_OBJ_FLAG_HIDDEN);
	}
}

void ui_washer_hide(void)
{
	if (root != NULL) {
		lv_obj_add_flag(root, LV_OBJ_FLAG_HIDDEN);
	}
}
