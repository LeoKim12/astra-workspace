/*
 * SPDX-License-Identifier: Apache-2.0
 * Washer Full-Touch LCD UI (adapted from Washer_Claude.zip for SR257 syna_lvgl_hal)
 */
#ifndef WASHER_UI_WASHER_H_
#define WASHER_UI_WASHER_H_

#include <lvgl.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef void (*ui_switch_cb_t)(void);

void ui_washer_create(lv_obj_t *parent, ui_switch_cb_t on_open_audio_test);
void ui_washer_show(void);
void ui_washer_hide(void);

#ifdef __cplusplus
}
#endif

#endif /* WASHER_UI_WASHER_H_ */
