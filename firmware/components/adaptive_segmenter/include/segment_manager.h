#ifndef SEGMENT_MANAGER_H
#define SEGMENT_MANAGER_H

#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "esp_afe_sr_iface.h"

typedef struct segment_manager segment_manager_t;

/*
 * A completed audio segment.
 *
 * pcm_data is a borrowed pointer:
 * it is valid only during the completion callback.
 * The receiver must copy the data if it needs to retain it.
 */
typedef struct {
    uint32_t segment_id;

    const int16_t *pcm_data;
    size_t pcm_bytes;

    uint32_t sample_rate_hz;
    uint32_t duration_ms;
    uint32_t speech_frames; /* Input speech frames contributing PCM to this segment. */

    const char *end_reason;
} segment_result_t;

/* Called synchronously. The callback must not call this manager. */
typedef void (*segment_complete_callback_t)(
    const segment_result_t *result,
    void *user_context
);

/* Configuration of the adaptive segment manager. */
typedef struct {
    uint32_t sample_rate_hz;
    uint32_t silence_end_ms;
    size_t max_segment_bytes; /* Positive multiple of the two-byte PCM sample size. */
    segment_complete_callback_t on_segment_complete;
    void *user_context;
} segment_manager_config_t;

/* Create the segment manager and allocate its PSRAM buffers. */
esp_err_t segment_manager_create(
    segment_manager_t **out_manager,
    const segment_manager_config_t *config
);

/* Process one AFE result and update the segmentation state. */
void segment_manager_process(
    segment_manager_t *manager,
    const afe_fetch_result_t *result
);

/* Finish the current segment at the end of the input stream. */
void segment_manager_finish(segment_manager_t *manager);

/* Release all resources owned by the manager. */
void segment_manager_destroy(segment_manager_t *manager);

#endif
