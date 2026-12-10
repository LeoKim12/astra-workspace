/*
 * SPDX-License-Identifier: Apache-2.0
 * SR257 Washer Voice Demo - Phase 1: Audio Pipeline Verification
 */
#include "audio_pipeline.h"
#include "ui_audio_test.h"

#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>

LOG_MODULE_REGISTER(washer_main, CONFIG_LOG_DEFAULT_LEVEL);

int main(void)
{
	int ret;

	LOG_INF("=== SR200 Washer Voice Demo: Phase 1 Audio Pipeline Verification ===");

	ret = audio_pipeline_init();
	if (ret < 0) {
		LOG_ERR("audio_pipeline_init failed: %d", ret);
	}

	ret = ui_audio_test_init();
	if (ret < 0) {
		LOG_ERR("ui_audio_test_init failed: %d (UART shell still active)", ret);
	}

	LOG_INF("Ready. Use WS 7\" touch UI or UART shell ('audio help').");

	while (true) {
		k_sleep(K_SECONDS(1));
	}

	return 0;
}
