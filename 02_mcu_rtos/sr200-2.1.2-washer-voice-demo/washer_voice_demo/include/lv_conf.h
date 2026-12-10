/*
 * SPDX-License-Identifier: Apache-2.0
 * Copyright 2026 Synaptics Incorporated
 */
#ifndef LV_CONF_H
#define LV_CONF_H

#if !defined(__ASSEMBLY__)
#include <stdint.h>
#include <string.h>
#endif

#define LV_COLOR_DEPTH 16
#define LV_USE_STDLIB_MALLOC LV_STDLIB_CLIB
#define LV_USE_STDLIB_STRING LV_STDLIB_CLIB
#define LV_USE_STDLIB_SPRINTF LV_STDLIB_CLIB
#define LV_USE_OS LV_OS_NONE
#define LV_DEF_REFR_PERIOD 16
#define LV_DRAW_BUF_STRIDE_ALIGN 64
#define LV_DRAW_BUF_ALIGN 64
#define LV_ATTRIBUTE_MEM_ALIGN __aligned(64)
#define LV_FONT_MONTSERRAT_14 1
#define LV_FONT_MONTSERRAT_16 1
#define LV_FONT_MONTSERRAT_20 1
#define LV_FONT_MONTSERRAT_24 1
#define LV_FONT_MONTSERRAT_28 1
#define LV_FONT_MONTSERRAT_48 1
#define LV_USE_DRAW_VG_LITE 1
#define LV_VG_LITE_USE_GPU_INIT 0
#define LV_USE_VECTOR_GRAPHIC 1
#define LV_USE_MATRIX 1
#define LV_USE_FLOAT 1
#define LV_USE_LOG 1
#define LV_USE_ARC 1
#define LV_USE_BAR 1
#define LV_USE_MSGBOX 1
#define LV_USE_SLIDER 1
#define LV_LOG_LEVEL LV_LOG_LEVEL_WARN
#define LV_LOG_PRINTF 0

#endif
