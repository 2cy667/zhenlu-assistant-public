#include "segment_manager.h"

#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

#include "esp_log.h"
#include "esp_heap_caps.h"

static const char *TAG = "SEGMENT_MGR";

#define PCM_BYTES_PER_SAMPLE       2U
#define SILENCE_BUFFER_EXTRA_BYTES 4096U

struct segment_manager {
    uint8_t *segment_buffer;
    uint8_t *silence_buffer;

    size_t segment_capacity;
    size_t segment_bytes;

    size_t silence_capacity;
    size_t silence_bytes;

    uint32_t sample_rate_hz;
    uint32_t silence_end_ms;

    uint32_t completed_segments;
    uint32_t current_speech_frames;

    segment_complete_callback_t on_segment_complete;
    void *user_context;

    bool active;
    bool silence_pending;
    bool finished;
};


/* Start a new segment. */
static void start_segment(segment_manager_t *manager)
{
    if (manager->active || manager->finished) {
        return;
    }

    manager->active = true;
    manager->segment_bytes = 0;
    manager->silence_bytes = 0;
    manager->current_speech_frames = 0;
    manager->silence_pending = false;

    ESP_LOGI(TAG, "Segment #%u START",
             (unsigned int)(manager->completed_segments + 1));
}


/* Deliver the completed segment to the application. */
static void complete_active_segment(
    segment_manager_t *manager,
    const char *reason)
{
    if (!manager->active) {
        return;
    }

    if (manager->segment_bytes == 0) {
        manager->active = false;
        manager->silence_pending = false;
        manager->silence_bytes = 0;
        return;
    }

    uint32_t duration_ms = (uint32_t)(
        ((uint64_t)(manager->segment_bytes / PCM_BYTES_PER_SAMPLE)
         * 1000U) / manager->sample_rate_hz
    );

    segment_result_t result = {
        .segment_id = manager->completed_segments + 1U,
        .pcm_data = (const int16_t *)(const void *)manager->segment_buffer,
        .pcm_bytes = manager->segment_bytes,
        .sample_rate_hz = manager->sample_rate_hz,
        .duration_ms = duration_ms,
        .speech_frames = manager->current_speech_frames,
        .end_reason = reason
    };

    ESP_LOGI(TAG,
             "Segment #%u DONE: reason=%s, bytes=%u, duration=%u ms, speech_frames=%u",
             (unsigned int)result.segment_id,
             reason,
             (unsigned int)result.pcm_bytes,
             (unsigned int)result.duration_ms,
             (unsigned int)result.speech_frames);

    /*
     * The PCM pointer is borrowed.
     * The callback must finish using it before returning,
     * or make its own copy.
     */
    if (manager->on_segment_complete != NULL) {
        manager->on_segment_complete(
            &result,
            manager->user_context
        );
    } else {
        ESP_LOGW(TAG,
                 "No completion callback registered; segment data will be discarded");
    }

    manager->completed_segments++;

    // Reuse the buffer only after the callback has returned.
    manager->active = false;
    manager->segment_bytes = 0;
    manager->silence_bytes = 0;
    manager->current_speech_frames = 0;
    manager->silence_pending = false;
}


/* Append audio data to the current segment. */
static bool append_segment_data(
    segment_manager_t *manager,
    const void *data,
    size_t bytes)
{
    if (bytes == 0) {
        return true;
    }

    if (data == NULL || bytes > manager->segment_capacity) {
        ESP_LOGE(TAG, "Invalid or oversized segment input");
        return false;
    }

    if (!manager->active) {
        start_segment(manager);
    }

    // Finish the current segment before the buffer overflows.
    if (manager->segment_bytes >
        manager->segment_capacity - bytes) {

        complete_active_segment(manager, "MAX_SIZE");
        start_segment(manager);
    }

    memcpy(
        manager->segment_buffer + manager->segment_bytes,
        data,
        bytes
    );

    manager->segment_bytes += bytes;

    return true;
}


/* Preserve a short silence if speech resumes. */
static void flush_pending_silence(segment_manager_t *manager)
{
    if (manager->silence_bytes == 0) {
        manager->silence_pending = false;
        return;
    }

    ESP_LOGI(TAG,
             "Preserving short pause: %u bytes",
             (unsigned int)manager->silence_bytes);

    bool ok = append_segment_data(
        manager,
        manager->silence_buffer,
        manager->silence_bytes
    );

    if (!ok) {
        ESP_LOGE(TAG, "Failed to preserve short pause");
    }

    manager->silence_bytes = 0;
    manager->silence_pending = false;
}


/* Create the segment manager. */
esp_err_t segment_manager_create(
    segment_manager_t **out_manager,
    const segment_manager_config_t *config)
{
    if (out_manager == NULL || config == NULL ||
        config->sample_rate_hz == 0 ||
        config->silence_end_ms == 0 ||
        config->max_segment_bytes == 0) {

        return ESP_ERR_INVALID_ARG;
    }

    *out_manager = NULL;

    segment_manager_t *manager =
        calloc(1, sizeof(segment_manager_t));

    if (manager == NULL) {
        return ESP_ERR_NO_MEM;
    }

    uint64_t required_silence_bytes =
        ((uint64_t)config->sample_rate_hz *
         PCM_BYTES_PER_SAMPLE *
         config->silence_end_ms) / 1000U;

    if (required_silence_bytes >
        SIZE_MAX - SILENCE_BUFFER_EXTRA_BYTES) {

        free(manager);
        return ESP_ERR_INVALID_SIZE;
    }

    manager->sample_rate_hz = config->sample_rate_hz;
    manager->silence_end_ms = config->silence_end_ms;
    manager->segment_capacity = config->max_segment_bytes;

    manager->silence_capacity =
        (size_t)required_silence_bytes +
        SILENCE_BUFFER_EXTRA_BYTES;

    manager->on_segment_complete =
        config->on_segment_complete;

    manager->user_context =
        config->user_context;

    // Allocate large audio buffers in external PSRAM.
    manager->segment_buffer = heap_caps_malloc(
        manager->segment_capacity,
        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT
    );

    manager->silence_buffer = heap_caps_malloc(
        manager->silence_capacity,
        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT
    );

    if (manager->segment_buffer == NULL ||
        manager->silence_buffer == NULL) {

        ESP_LOGE(TAG, "PSRAM allocation failed");

        heap_caps_free(manager->segment_buffer);
        heap_caps_free(manager->silence_buffer);
        free(manager);

        return ESP_ERR_NO_MEM;
    }

    ESP_LOGI(TAG,
             "Initialized: sample_rate=%u, silence_end=%u ms, max_segment=%u bytes",
             (unsigned int)manager->sample_rate_hz,
             (unsigned int)manager->silence_end_ms,
             (unsigned int)manager->segment_capacity);

    ESP_LOGI(TAG,
             "Completion callback: %s",
             manager->on_segment_complete != NULL
                 ? "registered" : "not registered");

    *out_manager = manager;

    return ESP_OK;
}


/* Process one AFE result. */
void segment_manager_process(
    segment_manager_t *manager,
    const afe_fetch_result_t *result)
{
    if (manager == NULL || result == NULL ||
        manager->finished) {
        return;
    }

    if (result->ret_value == ESP_FAIL) {
        ESP_LOGW(TAG, "AFE returned failure");
        return;
    }

    if (result->data_size < 0 ||
        result->vad_cache_size < 0) {
        ESP_LOGE(TAG, "Invalid negative audio size");
        return;
    }

    bool is_speech = (result->vad_state == VAD_SPEECH);
    bool is_silence = (result->vad_state == VAD_SILENCE);

    /* SPEECH: start a new segment or continue an existing one. */
    if (is_speech) {

        if (!manager->active) {

            start_segment(manager);

            // VAD prefix cache is placed before current audio.
            if (result->vad_cache_size > 0) {

                if (result->vad_cache == NULL ||
                    result->vad_cache_size %
                    PCM_BYTES_PER_SAMPLE != 0) {

                    ESP_LOGE(TAG, "Invalid VAD prefix cache");
                    return;
                }

                ESP_LOGI(TAG,
                         "Appending VAD prefix cache: %d bytes",
                         result->vad_cache_size);

                if (!append_segment_data(
                        manager,
                        result->vad_cache,
                        (size_t)result->vad_cache_size)) {
                    return;
                }
            }

        } else if (manager->silence_pending) {

            /*
             * Speech resumed before the end threshold.
             * The staged silence already contains the intervening
             * audio, so do not append an overlapping VAD cache again.
             */
            flush_pending_silence(manager);
        }

        if (result->data_size > 0) {

            if (result->data == NULL ||
                result->data_size %
                PCM_BYTES_PER_SAMPLE != 0) {

                ESP_LOGE(TAG, "Invalid AFE speech data");
                return;
            }

            if (append_segment_data(
                    manager,
                    result->data,
                    (size_t)result->data_size)) {

                manager->current_speech_frames++;
            }
        }

        return;
    }


    /* SILENCE: temporarily buffer silence while a segment is active. */
    if (is_silence && manager->active) {

        if (result->data_size > 0) {

            if (result->data == NULL ||
                result->data_size %
                PCM_BYTES_PER_SAMPLE != 0) {

                ESP_LOGE(TAG, "Invalid AFE silence data");
                return;
            }

            size_t bytes = (size_t)result->data_size;

            if (manager->silence_bytes > manager->silence_capacity ||
                bytes >
                manager->silence_capacity -
                manager->silence_bytes) {

                ESP_LOGW(TAG, "Silence buffer limit reached");

                complete_active_segment(
                    manager, "SILENCE_BUFFER_LIMIT"
                );

                return;
            }

            memcpy(
                manager->silence_buffer +
                    manager->silence_bytes,
                result->data,
                bytes
            );

            manager->silence_bytes += bytes;
            manager->silence_pending = true;
        }

        uint64_t actual_silence_ms =
            ((uint64_t)manager->silence_bytes * 1000U) /
            ((uint64_t)manager->sample_rate_hz *
             PCM_BYTES_PER_SAMPLE);

        if (actual_silence_ms >= manager->silence_end_ms) {

            ESP_LOGI(TAG,
                     "Silence threshold reached: %u ms",
                     (unsigned int)actual_silence_ms);

            // Long trailing silence is excluded from the segment.
            complete_active_segment(
                manager, "SILENCE_TIMEOUT"
            );
        }
    }
}


/* Finish the last segment when input ends. */
void segment_manager_finish(segment_manager_t *manager)
{
    if (manager == NULL || manager->finished) {
        return;
    }

    if (manager->silence_bytes > 0) {
        ESP_LOGI(TAG,
                 "Dropping trailing silence: %u bytes",
                 (unsigned int)manager->silence_bytes);
    }

    complete_active_segment(manager, "END_OF_INPUT");

    ESP_LOGI(TAG,
             "Total completed segments: %u",
             (unsigned int)manager->completed_segments);

    manager->finished = true;
}


/* Release resources. */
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
