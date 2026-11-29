# 医生工作空间前端

React 19 + TypeScript + Vite，沿用项目原生 CSS。正式页面包含首页、新建问诊、双栏审核、病历记录、机构模板、设置和可选服务端登录页。没有嵌入本地演示账号、模拟认证、示例病例、合成音频、独立 HTML 演示包或测试数据。

## 启动与构建

```powershell
npm ci
npm run dev
npm run build
```

前端默认在 5173 端口运行；Vite 将 `/api` 代理到 `http://127.0.0.1:8000`。构建产物在 `dist/`，不提交到 Git。生产服务应同源提供页面与 `/api`；设备连接程序继续使用原构建路径。

## 页面与数据流

| 模块 | 行为 |
| --- | --- |
| `#home` | 文字 / 音频并列入口、后端实际待办和确认记录、继续会话 |
| `#new` | 新建或选择患者后可输入问诊文字、上传录音或接收外部最终转录 |
| `#workbench` | 宽幅原文与提醒、右侧 AI 问答、按钮打开病历审核与来源；实时会话在同页同步片段进度、转写与草稿；小屏页签；编辑、建议比较、逐项核对、确认只读 |
| `#records` | 按状态筛选、按患者 / 编号 / 会话 ID 搜索、打开会话 |
| `#templates` | 字段映射、标题、顺序、启用开关、空值和换行、身份信息、另存模板 |
| `#settings` | 当前用户 / 单机运行状态、信息密度和模板入口 |

历史整段音频回听只在 `has_reliable_timestamps=true` 且来源起止时间有效时开放；时间值为 null 时不虚构 00:00。实时会话还要求来源为最终文本且 `source_ranges` 对应片段可播放。跨段来源按顺序播放各文件内区间，到来源终点自动暂停，支持速度选择。服务器需提供同源、带鉴权且支持 Range 的音频地址。

草稿修改提交 `expected_revision`。409 冲突会显示服务器错误并保留医生尚未提交的文字，不自动覆盖或重试旧版本。确认前要求逐项核对与患者核对；后端确认成功后只读，复制导出仅使用 `latest_record`。浏览器复制失败时展示可选中的文本，TXT 文件在前端生成。

## 复用的已有后端接口

基础病历接口在 `src/api.ts`。患者档案、随访事项和实时快照在 `src/consultation.ts`；可选设备网关适配在 `src/realtime.ts`。

| 操作 | 请求 |
| --- | --- |
| 会话列表 / 详情 | `GET /api/sessions`、`GET /api/sessions/{id}` |
| 查询和新建档案 | `GET /api/patients?query=...`、`POST /api/patients`，新建时提交 `{patient_name, patient_ref}` |
| 创建问诊 | `POST /api/sessions`，工作台提交 `{patient_id}`。建档和创建问诊都支持用 `Idempotency-Key` 重试 |
| 上传录音及识别 | `POST /api/sessions/{id}/audio`、`POST /api/sessions/{id}/transcript` |
| 文字原文 | `POST /api/sessions/{id}/transcript/manual`，`{text}` |
| 生成草稿 | `POST /api/sessions/{id}/draft` |
| 保存医生修改 | `PATCH /api/sessions/{id}/draft`，`{expected_revision, fields:[{field_key,value,accept_suggestion?}]}` |
| 重新生成 | `POST /api/sessions/{id}/draft/regenerate`，`{expected_revision}` |
| 确认 | `POST /api/sessions/{id}/confirm`，`{expected_revision}` |
| 设备 | `GET /api/device/status`，两秒轮询；断连暂停新建、生成与确认，保留保存能力 |

`src/types.ts` 保留后端既有字段，增加可选 `realtime`、句子修订及片段来源。五个病历字段仍使用 `chief_complaint`、`present_illness`、`past_history`、`medication_history`、`allergy_history`。

## 默认会诊与可选设备网关

默认工作台按会话读取 `follow-up-summary`、处理 `items`、提交 `assistant/questions`，并订阅 `live/events`。SSE 断开时通过 `live/snapshot` 轮询，恢复后切回推送。外部识别端通过 `POST /api/sessions/{id}/transcript/stream/segments` 提交最终句子。请求体、版本冲突处理和返回示例见[后端接口文档](../docs/api.md#follow-up-api)。

配置 VITE_DEVICE_GATEWAY=true 才显示分段设备入口。以下轮询、设备控制和跨段回听约定仅适用于部署了独立设备网关的会话。见[设备协议](../docs/realtime-api.md)。

- 网页每次快照请求完成后等待 2 秒再次请求，超时 10 秒；本实现使用 HTTP 轮询，没有实现 SSE / WebSocket。断线恢复读取完整快照，以 `realtime.version` 拒绝旧响应。
- `control_mode` 决定网页按钮控制或设备本地控制。网页发出停止请求后等待设备确认；离开工作台不等于停止设备。
- 新转写更新未编辑字段，保留医生当前未保存输入；后端仍须保护已保存的医生修改，仅提供建议。保存继续使用草稿 `expected_revision`。
- 确认前要求已收到结束标记、片段连续且全部完成、转写最终定稿、草稿追上原文，并成功同步最新快照；后端必须原子重复校验这些条件。
- `RealtimeStatus.tsx` 负责快照及控制，`RealtimeAudio.tsx` 负责跨片段来源回听；继续复用原审核、记录、模板及导出组件。

## 登录接口：预留契约，后端尚未实现

仓库目前运行在单机单用户模式，没有账号认证服务。默认 `VITE_AUTH_MODE=none` 保持可运行，界面显示“单机模式”，**不伪装成已登录医生，也没有本地密码验证**。

后端提供真实认证后，将 `frontend/.env.example` 复制到 `frontend/.env.local`，设置 `VITE_AUTH_MODE=server` 并重启 / 重建前端。启用后，前端先验证当前用户，未登录不读取会话；失败不会自动回退到单机模式。没有后端认证时启用此配置会显示登录服务不可用。

以下路径可通过对应 `VITE_AUTH_*_PATH` 配置调整，仅接受同源路径。它们是双方待对齐的契约，不是本次新增的后端路由：

| 配置 | 默认路径与请求 | 成功响应 |
| --- | --- | --- |
| `VITE_AUTH_ME_PATH` | `GET /api/auth/me` | 下述会话 JSON |
| `VITE_AUTH_LOGIN_PATH` | `POST /api/auth/login`，`{account,password}` | 下述会话 JSON，并由服务端设置会话 Cookie |
| `VITE_AUTH_LOGOUT_PATH` | `POST /api/auth/logout`，`{}` | `204 No Content`（推荐）或 JSON；服务端撤销会话 Cookie |

```json
{
  "user": {
    "id": "server-user-id",
    "name": "医生姓名",
    "institution": "机构名称",
    "role": "doctor"
  },
  "expires_at": "2030-01-01T00:00:00Z"
}
```

`expires_at` 为可选 ISO 时间；有值时前端按时间锁屏，无值时通过 HTTP 401 和页面恢复可见时的当前用户校验处理失效。密码和会话凭证不存入 localStorage / sessionStorage；用户身份保存在当前 React 内存中，刷新重新请求 `/me`。

推荐使用服务端 HttpOnly、SameSite 会话 Cookie；前端 `credentials: same-origin`。若后端下发可读 `csrftoken` Cookie，前端写请求携带 `X-CSRFToken`；服务端应实现 CSRF 校验，并与团队实际约定对齐。账号权限、机构与患者归属必须在所有会话、修改、确认及音频接口上由后端授权校验，前端模式开关不是权限边界。

401 或过期会隐藏工作空间、暂停音频，保留当前页面未保存的字段 / 表单 / 弹窗；原账号重新登录后恢复。关闭页面或刷新不会持久化未提交病历。退出前提醒未保存内容；服务端注销成功后卸载工作空间。

## 前端扩展与边界

- 模板使用 `localStorage`，存储键 `zhenlu.templates.{user.id}`；单机模式使用 `local-single-user`。只存模板配置，不存患者病历。尚无机构模板服务接口，不声称跨设备同步。
- 逐项“已核对”是当前页面状态，草稿修订后清空；没有新增后端审核字段。
- “保留医生内容”在本次审核中隐藏该建议，确认仍发送当前修订；后端目前没有单独驳回建议接口，该决定不会单独持久化。采用不同的建议值仍走已有 `accept_suggestion` 字段。
- 来源关联由后端返回，前端只读；没有把演示版的手工重绑来源功能伪装为已接通接口。
- API 返回的历史模拟记录仍显示原有来源标记，避免把历史模拟内容当成真实结果；没有新增模拟数据。
- 会话列表、详情、音频、原文、草稿和确认记录以服务端为准；测试登录版与离线演示文件留在开发者本机，不提交。

## 验证

`npm run build` 执行 TypeScript 严格检查与 Vite 打包。本机浏览器验证采用接口契约的受控响应，覆盖文字生成、失败续办、409 保留输入、模板导出、确认只读、认证 401 恢复，以及实时片段排序去重、跨段播放、失败重试、断线恢复、收尾阻断和未保存输入保护。未调用付费 ASR / 大模型，不能代替真实设备、供应商及认证服务联调；验证脚本和素材不属于正式前端交付。

## 问诊审核工作台

工作台左侧为宽幅转写，右侧为 AI 问答，病历与来源按需打开抽屉。问诊提醒直接附在对应原句下方：绿色建议追问、橙色待核实，原句同步高亮；保留事项处理与原文定位。专注转写会收起问答区并放大文字。患者姓名旁的小状态框显示接收状态，点击可开启或结束实时文字接收；SSE 断开后自动回退到快照轮询。模型提醒仅展示后端结果，缺少服务时为空状态。

默认使用 v0.4 助手与事项接口。可选分段网关的提醒契约见[设备提醒协议](../docs/guidance-api.md)。

## AI 问答与病历抽屉（2026-11-29）

右侧 `AssistantChat` 替代常驻草稿，复用 `GET/POST /sessions/{id}/assistant/questions`。每页读取 50 条历史，以对话顺序展示；发送纯文本问题（最多 2000 字符），携带幂等键。网络失败 / 超时保留问题和请求编号，明确失败后允许新请求；409 上下文变化保留输入供医生重试。回答展示来源、历史版本和模拟标识；不渲染模型 HTML，不把问答写入病历。问答按当前记录独立回答，后端没有接收聊天历史作为多轮上下文。

`Modal.open` 仅隐藏病历抽屉，不卸载草稿编辑器，因此收起与重开保留未保存字段。跳转其他会话仍遵循已有未保存确认。问答查询期间阻止并发草稿操作，草稿未保存时明确提示助手依据已保存版本回答。

首页音频入口默认 `stream` 模式，按“注册 / 选择患者 → 创建会话 → POST transcript/stream → 打开工作台”执行。失败可继续同一会话；空白工作台也提供“进入实时转写”按钮。外部最终文字通过 `transcript/stream/segments` 写入后由 `live/events` 推送，断线使用 `live/snapshot` 回退。停止按钮提交最新 `expected_revision`；无文字或连接未同步时禁止结束。此入口不请求麦克风权限，不调用未实现的 `/sessions/realtime` 设备网关。

当前后端已满足本版入口与问答所需路由，本次补齐前端布局、交互及接口说明，无需新增同义后端路由。边录边传原始音频仍属于采集网关工作，必须另行实现，不能靠本前端开启。
