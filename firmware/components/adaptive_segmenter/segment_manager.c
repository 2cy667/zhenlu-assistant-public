#include "segment_manager.h"

#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"

static const char *TAG = "SEGMENT_MGR";

#define PCM_BYTES_PER_SAMPLE 2U

struct segment_manager {
    uint8_t *segment_buffer;
    uint8_t *silence_buffer;
    size_t segment_capacity;
    size_t segment_bytes;
    size_t silence_limit;
    size_t silence_bytes;
    uint32_t sample_rate_hz;
    uint32_t completed_segments;
    uint32_t current_speech_frames;
    segment_complete_callback_t on_segment_complete;
    void *user_context;
    bool finished;
};

static void complete_segment(segment_manager_t *manager, const char *reason)
{
    if (manager->segment_bytes == 0) {
        return;
    }

    segment_result_t result = {
        .segment_id = ++manager->completed_segments,
        .pcm_data = (const int16_t *)(const void *)manager->segment_buffer,
        .pcm_bytes = manager->segment_bytes,
        .sample_rate_hz = manager->sample_rate_hz,
        .duration_ms = (uint32_t)((uint64_t)(manager->segment_bytes / PCM_BYTES_PER_SAMPLE)
                                  * 1000U / manager->sample_rate_hz),
        .speech_frames = manager->current_speech_frames,
        .end_reason = reason
    };

    ESP_LOGI(TAG, "Segment #%u DONE: reason=%s, bytes=%u, duration=%u ms, speech_frames=%u",
             (unsigned int)result.segment_id, reason, (unsigned int)result.pcm_bytes,
             (unsigned int)result.duration_ms, (unsigned int)result.speech_frames);

    if (manager->on_segment_complete != NULL) {
        manager->on_segment_complete(&result, manager->user_context);
    } else {
        ESP_LOGW(TAG, "No completion callback registered; segment data will be discarded");
    }

    manager->segment_bytes = 0;
    manager->current_speech_frames = 0;
}

static void append_pcm(segment_manager_t *manager, const void *data, size_t bytes, bool speech)
{
    const uint8_t *input = data;
    while (bytes > 0) {
        if (manager->segment_bytes == manager->segment_capacity) {
            complete_segment(manager, "MAX_SIZE");
        }

        size_t copied = manager->segment_capacity - manager->segment_bytes;
        if (copied > bytes) {
            copied = bytes;
        }
        memcpy(manager->segment_buffer + manager->segment_bytes, input, copied);
        manager->segment_bytes += copied;
        manager->current_speech_frames += speech;
        input += copied;
        bytes -= copied;
    }
}

static bool valid_pcm(const void *data, int bytes)
{
    return data != NULL && bytes > 0 && bytes % PCM_BYTES_PER_SAMPLE == 0;
}

esp_err_t segment_manager_create(
    segment_manager_t **out_manager,
    const segment_manager_config_t *config)
{
    if (out_manager == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    *out_manager = NULL;
    if (config == NULL || config->sample_rate_hz == 0 || config->silence_end_ms == 0 ||
        config->max_segment_bytes == 0 || config->max_segment_bytes % PCM_BYTES_PER_SAMPLE != 0) {
        return ESP_ERR_INVALID_ARG;
    }

    // Round up to a whole sample, then check the size before converting to bytes.
    uint64_t scaled = (uint64_t)config->sample_rate_hz * config->silence_end_ms;
    uint64_t silence_samples = scaled / 1000U + (scaled % 1000U != 0);
    uint64_t max_samples = (((uint64_t)UINT32_MAX + 1U) * config->sample_rate_hz - 1U) / 1000U;
    if (silence_samples > SIZE_MAX / PCM_BYTES_PER_SAMPLE ||
        config->max_segment_bytes / PCM_BYTES_PER_SAMPLE > max_samples) {
        return ESP_ERR_INVALID_SIZE;
    }

    segment_manager_t *manager = calloc(1, sizeof(*manager));
    if (manager == NULL) {
        return ESP_ERR_NO_MEM;
    }

    manager->sample_rate_hz = config->sample_rate_hz;
    manager->segment_capacity = config->max_segment_bytes;
    manager->silence_limit = (size_t)silence_samples * PCM_BYTES_PER_SAMPLE;
    manager->on_segment_complete = config->on_segment_complete;
    manager->user_context = config->user_context;

    // The frame that reaches the silence limit is discarded with the staged tail.
    manager->segment_buffer = heap_caps_malloc(manager->segment_capacity, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    manager->silence_buffer = heap_caps_malloc(manager->silence_limit, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (manager->segment_buffer == NULL || manager->silence_buffer == NULL) {
        segment_manager_destroy(manager);
        ESP_LOGE(TAG, "PSRAM allocation failed");
        return ESP_ERR_NO_MEM;
    }

    *out_manager = manager;
    return ESP_OK;
}

void segment_manager_process(
    segment_manager_t *manager,
    const afe_fetch_result_t *result)
{
    if (manager == NULL || result == NULL || manager->finished) {
        return;
    }
    if (result->ret_value != ESP_OK) {
        ESP_LOGW(TAG, "AFE fetch failed: %d", result->ret_value);
        return;
    }
    if (!valid_pcm(result->data, result->data_size)) {
        ESP_LOGW(TAG, "Ignoring empty or invalid AFE PCM");
        return;
    }

    size_t bytes = (size_t)result->data_size;
    if (result->vad_state == VAD_SPEECH) {
        if (manager->silence_bytes > 0) {
            // The pending PCM already includes the pause preceding this frame.
            append_pcm(manager, manager->silence_buffer, manager->silence_bytes, false);
            manager->silence_bytes = 0;
        } else if (manager->segment_bytes == 0 && result->vad_cache_size != 0) {
            if (valid_pcm(result->vad_cache, result->vad_cache_size)) {
                append_pcm(manager, result->vad_cache, (size_t)result->vad_cache_size, false);
            } else {
                ESP_LOGW(TAG, "Ignoring invalid VAD prefix cache");
            }
        }
        append_pcm(manager, result->data, bytes, true);
    } else if (result->vad_state == VAD_SILENCE && manager->segment_bytes > 0) {
        if (bytes >= manager->silence_limit - manager->silence_bytes) {
            manager->silence_bytes = 0;
            complete_segment(manager, "SILENCE_TIMEOUT");
        } else {
            memcpy(manager->silence_buffer + manager->silence_bytes, result->data, bytes);
            manager->silence_bytes += bytes;
        }
    }
}

void segment_manager_finish(segment_manager_t *manager)
{
    if (manager == NULL || manager->finished) {
        return;
    }

    manager->finished = true;
    manager->silence_bytes = 0;
    complete_segment(manager, "END_OF_INPUT");
}

void segment_manager_destroy(segment_manager_t *manager)
{
    if (manager == NULL) {
        return;
    }

    segment_manager_finish(manager);
    heap_caps_free(manager->segment_buffer);
    heap_caps_free(manager->silence_buffer);
    free(manager);
}
