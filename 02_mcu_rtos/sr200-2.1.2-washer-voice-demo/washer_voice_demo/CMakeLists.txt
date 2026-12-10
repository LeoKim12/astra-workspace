# Copyright 2026 Synaptics Incorporated
# SPDX-License-Identifier: Apache-2.0

cmake_minimum_required(VERSION 3.20.0)

set(_ws7_overlay
	"${CMAKE_CURRENT_LIST_DIR}/../../boards/syna/astra_sr/sr257_rdk/sr257_rdk_sr257_cm85_ws_7inch_800x480.overlay"
)
set(_audio_overlay
	"${CMAKE_CURRENT_LIST_DIR}/boards/sr257_rdk_sr257_cm85_audio.overlay"
)

set(_overlay_list "")
if(EXISTS "${_ws7_overlay}")
	list(APPEND _overlay_list "${_ws7_overlay}")
endif()
if(EXISTS "${_audio_overlay}")
	list(APPEND _overlay_list "${_audio_overlay}")
endif()

if(_overlay_list)
	if(EXTRA_DTC_OVERLAY_FILE)
		set(EXTRA_DTC_OVERLAY_FILE
			"${EXTRA_DTC_OVERLAY_FILE};${_overlay_list}"
			CACHE STRING "Washer voice demo overlays" FORCE
		)
	else()
		set(EXTRA_DTC_OVERLAY_FILE
			"${_overlay_list}"
			CACHE STRING "Washer voice demo overlays" FORCE
		)
	endif()
endif()

set(LV_CONF_PATH "${CMAKE_CURRENT_LIST_DIR}/include/lv_conf.h")

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(washer_voice_demo)

add_subdirectory(
	${CMAKE_CURRENT_LIST_DIR}/../../modules/lvgl/syna
	${CMAKE_CURRENT_BINARY_DIR}/syna_lvgl_hal_build
)

target_sources(app PRIVATE
	src/main.c
	src/audio_pipeline.c
	src/audio_shell.c
	src/ui_audio_test.c
	src/ui_washer.c
)

target_include_directories(app PRIVATE
	${CMAKE_CURRENT_LIST_DIR}/include
)

target_link_libraries(app PRIVATE syna_lvgl_hal)
zephyr_ld_options(-Wl,--no-warn-mismatch)
