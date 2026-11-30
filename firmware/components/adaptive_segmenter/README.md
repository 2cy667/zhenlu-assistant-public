# ESP32-S3 自适应语音分段模块

## 1. 项目简介

本模块用于 ESP32-S3 端的自适应音频分段。模块接收 ESP-SR AFE 输出的 PCM 音频帧和 VAD 状态，根据语音活动及连续静音时长管理音频缓冲区；片段完成后，通过回调交付 PCM 数据和片段元信息。

**当前已完成第一阶段：基于 VAD 语音活动检测和停顿时长的自适应音频切分。** 当前策略以说话停顿作为切分依据，不进行语音转写或语义理解，也不保证每个片段一定对应完整的自然语言句子。

后续计划接入 ASR（自动语音识别）模型，并结合识别文本、上下文和音频时间信息进一步优化切分边界，使音频片段尽可能对应完整的语句或表达。该能力属于后续开发计划，**不属于当前版本已经实现的功能**。

## 2. 当前实现与后续开发规划

### 第一阶段：基于 VAD 的停顿自适应切分（已完成）

当前版本已在 ESP32-S3 开发板上完成基于 VAD（Voice Activity Detection，语音活动检测）的自适应音频切分，并通过实际音频测试。

系统使用 ESP-SR VADNet 检测语音活动状态，根据连续静音时长判断候选切分位置，并结合最大音频片段长度限制，完成音频片段的自适应划分。与固定时长切分相比，该方案能够根据说话过程中的停顿动态调整音频片段边界，减少在连续语音中间进行切分的情况。

当前版本的切分依据是语音活动状态和停顿时长。**尚未接入 ASR 模型，不具备语音转文字、语义理解或语义完整性判断能力。** 如果说话人在一句话中间停顿时间达到设定阈值，当前方案仍可能在该处结束片段。

### 第二阶段：接入 ASR 的精细化语音切分（后续计划）

后续计划在现有 VAD 切分方案的基础上接入 ASR（Automatic Speech Recognition，自动语音识别）模型，将录音转换为文本，并结合识别结果、上下文信息、文字对应的音频时间信息以及 VAD 提供的候选边界，进一步优化音频片段的切分位置，尽可能使每个音频片段对应完整的语句或表达。

规划中的处理方式是：ESP32-S3 继续负责硬件音频采集、VAD 检测和音频数据传输；语音识别及进一步的文本/语义分析由电脑或后端服务承担。具体 ASR 模型、通信接口和语义边界判断策略将在后续系统集成阶段确定。

ASR 接入和语义切分尚未在当前组件中实现，也不是当前组件的运行依赖。

## 3. 模块职责

**本模块负责：**
- 处理 AFE 返回的 PCM 数据和 VAD 状态。
- 管理片段缓冲区、静音暂存缓冲区。
- 新片段开始时添加有效的 VAD 前置缓存。
- 短暂停顿先暂存；讲话恢复时，将暂存静音并回当前片段。
- 连续静音达到阈值时结束片段，并排除达到阈值的尾部静音。
- 片段完成时通过回调交付数据和元信息。
- 达到片段最大容量时结束当前片段，避免缓冲区写越界。

**本模块不负责：**
- 麦克风驱动、I2S/ADC 采集和硬件初始化。
- ESP-SR 模型加载、AFE 实例创建与销毁。
- Wi-Fi、网络上传、服务器通信及上传队列。
- 当前版本中的语音转写、语义分析或按句意切分。

**重要：当前接口接收 `afe_fetch_result_t`，不是麦克风原始 PCM。** 集成方需先完成采集和 AFE 处理，再将 AFE fetch 结果交给本模块。

## 4. 文件说明

当前独立 ESP-IDF 组件包含以下文件：

| 文件 | 用途 | 交付属性 |
|---|---|---|
| `CMakeLists.txt` | ESP-IDF component 构建配置 | 组件必需文件 |
| `idf_component.yml` | 通过 ESP-IDF 组件管理器引入 ESP-SR 2.6.2 | 组件依赖清单 |
| `include/segment_manager.h` | 对外结构体、配置和函数声明 | 核心文件 |
| `segment_manager.c` | 分段状态机、音频缓冲管理和回调交付 | 核心文件 |
| `README.md` | 模块说明、接口约定、测试记录和集成注意事项 | 文档 |

开发测试工程中还使用过 `vad_segmenter_s3.c`（ESP32-S3 测试程序）和 `test_audio.pcm`（测试音频资源）。它们用于模型/AFE 初始化和原型验证，**不属于本次独立组件提交的文件**。

将本目录放入目标工程的 `components/`，或在 `include($ENV{IDF_PATH}/tools/cmake/project.cmake)` 前将本目录加入 `EXTRA_COMPONENT_DIRS`。使用启用组件管理器与 PSRAM 的 ESP32-S3 工程构建，依赖清单会拉取 ESP-SR 2.6.2，并把 AFE 头文件依赖传递给调用方。

## 5. 输入约定

当前测试使用以下格式：

| 项目 | 当前值 |
|---|---|
| 采样率 | 16,000 Hz |
| 声道 | 单声道 |
| 采样格式 | 有符号 PCM16，每样本 2 字节 |
| AFE 输出帧 | 测试中为 512 个样本，即 1,024 字节，约 32 ms |
| 输入对象 | `afe_fetch_result_t` |
| VAD 状态 | `VAD_SPEECH` / `VAD_SILENCE` |

`sample_rate_hz` 必须与实际 AFE 输出采样率一致。当前实现按 PCM16 单声道计算时长；若更改采样格式或声道数，需要先调整模块实现，不能只修改配置值。

## 6. 对外接口

### 6.1 片段结果

```c
typedef struct {
    uint32_t segment_id;
    const int16_t *pcm_data;
    size_t pcm_bytes;
    uint32_t sample_rate_hz;
    uint32_t duration_ms;
    uint32_t speech_frames;
    const char *end_reason;
} segment_result_t;
```

| 字段 | 含义 |
|---|---|
| `segment_id` | 已完成片段的递增编号，从 1 开始 |
| `pcm_data` | PCM16 单声道片段数据指针 |
| `pcm_bytes` | PCM 数据字节数 |
| `sample_rate_hz` | 采样率 |
| `duration_ms` | 根据 PCM 字节数和采样率计算的时长 |
| `speech_frames` | 对此片段贡献 PCM 的 `VAD_SPEECH` 输入帧数，前置缓存和静音不计入。同一帧跨容量边界时，在两段中各计一次 |
| `end_reason` | 片段结束原因 |

当前结束原因：
- `SILENCE_TIMEOUT`：连续静音达到配置阈值。
- `MAX_SIZE`：继续追加会超过片段缓冲区容量。
- `END_OF_INPUT`：调用 `segment_manager_finish()` 时结束当前片段。

### 6.2 完成回调

```c
typedef void (*segment_complete_callback_t)(
    const segment_result_t *result,
    void *user_context
);
```

回调是**同步调用**。`result` 结构体以及 `result->pcm_data` 指向的内部缓冲区，只在回调执行期间有效。需要长期保存片段时，接收方必须在回调返回前自行复制 PCM 数据。

回调应尽快返回，并在返回后再调用本管理器的接口。若需要异步处理，应先复制数据，再交由应用层自己的任务处理；本模块不提供网络上传队列。

### 6.3 配置结构

```c
typedef struct {
    uint32_t sample_rate_hz;
    uint32_t silence_end_ms;
    size_t max_segment_bytes;
    segment_complete_callback_t on_segment_complete;
    void *user_context;
} segment_manager_config_t;
```

| 参数 | 含义 | 当前测试值 |
|---|---|---:|
| `sample_rate_hz` | 输入 PCM 采样率 | `16000` |
| `silence_end_ms` | 结束片段所需的连续静音时长 | `500` ms |
| `max_segment_bytes` | 单个片段最大字节数，须为 2 的正整数倍 | `512 * 1024` |
| `on_segment_complete` | 片段完成回调 | `on_segment_completed` |
| `user_context` | 传给回调的应用层上下文 | `NULL` |

在 16 kHz、PCM16 单声道下，500 ms 对应 16,000 字节。由于 AFE 按帧返回数据，实际触发点会落在帧边界；当前测试观测到 512 ms 时触发。

### 6.4 函数

```c
esp_err_t segment_manager_create(
    segment_manager_t **out_manager,
    const segment_manager_config_t *config
);

void segment_manager_process(
    segment_manager_t *manager,
    const afe_fetch_result_t *result
);

void segment_manager_finish(segment_manager_t *manager);
void segment_manager_destroy(segment_manager_t *manager);
```

- `segment_manager_create()`：创建管理器并分配缓冲区，失败时返回 ESP 错误码。
- `segment_manager_process()`：每取得一个有效 AFE fetch 结果后调用一次。
- `segment_manager_finish()`：输入流结束时调用，交付尚未结束的最后一个片段。
- `segment_manager_destroy()`：释放管理器及其缓冲区；内部也会调用 `finish()`。

## 7. 集成调用流程

集成方先完成 ESP-SR 模型及 AFE 初始化，再创建分段管理器。典型调用方式如下：

```c
segment_manager_config_t config = {
    .sample_rate_hz = 16000,
    .silence_end_ms = 500,
    .max_segment_bytes = 512U * 1024U,
    .on_segment_complete = on_segment_completed,
    .user_context = NULL
};

segment_manager_t *manager = NULL;
esp_err_t err = segment_manager_create(&manager, &config);
if (err != ESP_OK) {
    // 处理初始化失败
}

// 在采集并向 AFE feed 音频的处理循环中：
afe_fetch_result_t *result = afe_handle->fetch_with_delay(
    afe_data,
    pdMS_TO_TICKS(1000)
);

if (result != NULL && result->ret_value == ESP_OK) {
    segment_manager_process(manager, result);
}

// 音频输入结束时：
segment_manager_finish(manager);
segment_manager_destroy(manager);
```

以上为接口调用示意。`afe_handle`、`afe_data`、采集循环及错误处理由集成方按自身工程实现，不属于分段管理器内部功能。同一个管理器实例应由单一任务按顺序调用，不要多任务并发调用。

## 8. 分段行为

1. **等待讲话**：未处于活动片段时，静音帧不会创建片段。
2. **检测到讲话**：创建新片段；如果 AFE 提供有效的 `vad_cache`，先追加前置缓存，再追加当前 AFE 音频帧。
3. **持续讲话**：继续追加 AFE 音频帧。
4. **出现静音**：静音音频先进入独立暂存缓冲区，不立即结束片段。
5. **短暂停顿后恢复讲话**：将暂存静音追加回当前片段；不再次追加恢复讲话时的 VAD cache，避免与已暂存的音频重复。
6. **长时间静音**：静音时长达到 `silence_end_ms` 后，丢弃本次长静音尾部并完成当前片段。
7. **达到最大容量**：继续追加时，已满片段以 `MAX_SIZE` 结束，剩余 PCM 按整采样写入后续片段。语音、前置缓存和已恢复的静音都遵循这一规则。
8. **输入结束**：调用 `segment_manager_finish()` 交付剩余活动片段；尚未达到结束阈值的尾部静音不并入已完成片段。

短暂停顿恢复时跳过 VAD cache 的依据，是当前测试样本中观察到缓存与暂存静音完全匹配（3,072 字节）。这只验证了本次测试场景，不构成对所有音频、AFE 配置或停顿情况的普遍保证。更换 ESP-SR 版本、AFE 配置或输入条件后，应重新验证缓存行为。

## 9. 内存与实时性注意事项

- 管理器控制结构通过 `calloc()` 分配。
- 片段缓冲区和静音暂存缓冲区通过 `heap_caps_malloc()` 分配到 PSRAM。
- 当前测试中片段缓冲区上限为 512 KiB。
- 静音缓冲区按阈值向上取整至完整采样。16 kHz、PCM16 单声道、500 ms 阈值下，容量为 16,000 字节。达到阈值的静音帧直接触发收尾。
- 创建管理器前需确保 PSRAM 可用且空间足够；分配失败会返回 `ESP_ERR_NO_MEM`。
- `segment_manager_process()` 和完成回调同步执行；回调耗时会占用调用它的任务时间。
- 当前实现没有内部互斥锁，不支持多个任务并发调用同一个管理器实例。
- 面向实时采集链路集成时，应让回调尽快返回，并在目标设备及实际采集负载下验证实时性。

## 10. 当前原型测试记录

**测试环境**

- 开发板：ESP32-S3-N16R8
- PSRAM：8 MB
- ESP-IDF：v6.1
- ESP-SR：当前工程版本 2.6.2
- VAD 模型：`vadnet1_medium`
- AFE 输入：16 kHz、单声道、PCM16
- AFE 参数：`vad_min_speech_ms = 128`、`vad_min_noise_ms = 128`、`vad_delay_ms = 128`
- 分段静音阈值：500 ms
- 最大片段容量：512 KiB

**测试结果**

使用约 14.314 秒的嵌入式 PCM 测试音频运行，清理诊断代码后的固件记录如下：

| 项目 | 结果 |
|---|---:|
| 输入 PCM 大小 | 458,070 字节 |
| 输入时长 | 14,314 ms |
| AFE 帧数 | 448 |
| 语音帧 / 静音帧 / 其他帧 | 246 / 202 / 0 |
| Fetch failures | 0 |
| 完成片段数 | 2 |
| 第 1 段 | 131,072 字节，4,096 ms，120 个 speech frames |
| 第 2 段 | 140,288 字节，4,384 ms，126 个 speech frames |
| 短暂停顿保留 | 3,072 字节 |
| 最终状态 | `[PASS] VADNet and segmentation test finished!` |

另一次临时完整性诊断中，两段输出都曾在原始测试 PCM 中找到完全一致的连续匹配；该全量搜索诊断因耗时较长并触发任务看门狗，已从最终测试程序中移除。清理后的版本重新运行时没有出现 `task_wdt` 警告。CRC32 和峰值振幅是基本数据检查，不等价于对所有运行场景的完整性证明。

以上结果仅代表当前测试音频、硬件和配置下的原型验证，不代表已经完成多设备、多音频、多说话人或长期实时压力测试。

## 11. 提交范围与后续集成

独立组件包含以下文件。

- `CMakeLists.txt`
- `idf_component.yml`
- `include/segment_manager.h`
- `segment_manager.c`
- `README.md`

`vad_segmenter_s3.c` 和 `test_audio.pcm` 属于开发测试工程中的测试程序和测试资源，不是算法模块对外接口的必要组成部分，因此不包含在本次组件提交中。

后续与录音采集模块集成时，双方需要明确：

1. 采集模块提供的 PCM 格式、采样率、声道数和帧长度。
2. AFE 由哪一侧初始化、运行和销毁。
3. 哪个任务负责按顺序调用 `segment_manager_process()`。
4. 回调接收方如何在回调返回前复制并接管片段数据。
5. 输入结束、采集异常和资源释放时如何调用 `finish()` / `destroy()`。

网络传输、服务器接口、ASR 语音识别、语义分析和上传队列不属于本模块当前版本的提交范围。它们可在后续系统集成阶段逐步实现，其中 ASR 与语义分析计划用于进一步优化当前基于停顿的切分方式。
