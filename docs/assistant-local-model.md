# Loomind 助手：接入本地 / 自建对话模型

> 目标：在界面右下角的浮动面板里直接问课程与知识点问题，并让模型帮忙改数据。
> **所有写入都先出确认卡片，用户点「确认执行」才真正落库。**

## 1. 它和材料 AI 管线不是一回事

| | 材料 AI 管线（`LOOMIND_AI_*`） | 对话助手（`LOOMIND_ASSISTANT_*`） |
|---|---|---|
| 输入 | 一条材料抽取 prompt | system + 多轮历史 + 用户问题 |
| 输出 | 知识点候选 JSON | 自然语言答复 + 可选动作 JSON |
| 触发 | 处理材料时自动跑 | 用户打开面板提问 |
| 写入 | 直接注册知识点（有证据 grounding） | **只生成待确认令牌**，确认后才执行 |
| 开关 | `LOOMIND_AI_ENABLED` | `LOOMIND_ASSISTANT_ENABLED` |

两套配置互不干扰；但地址 / key / 模型名未单独配置时会回落
`LOOMIND_AI_*` → `LOOMIND_LLM_*`，所以只需要配一次服务地址。

## 2. 配置（设置页，推荐）

打开 **设置 → 助手**，填完点「保存」即可，**不需要重启、不需要环境变量**：

| 字段 | 说明 |
|---|---|
| 启用助手 | 保存后立即重建 provider |
| 接口地址（Base URL） | 例如 `https://你的网关/v1` 或以 `/v1` 结尾的服务地址 |
| 模型 ID | 例如 `qwen-local` |
| API Key | 只写不读；保存后输入框永远不回填 |
| 超时（秒） | 默认 60 |

页面下方有「测试连接」（一次极小请求，显示耗时或错误）和「清除密钥」。
保存后的配置落在 `<data_dir>/assistant.json`：

- **Windows**：API Key 用系统 DPAPI 按当前用户加密后落盘，只有同一 Windows
  用户能解；
- 其它平台：回落到 base64 明文封装，并在设置页明确显示「明文封装（当前平台
  无系统加密）」，不冒充加密。

**地址规则**：`https://` 允许任意 host；`http://` 只允许 `localhost` /
`127.0.0.1`（本机小模型常见形态）。远程 host 没有 key 时助手不启用，绝不
静默降级成假模型。

### 环境变量仍然可用（可选）

设置页保存的值优先；没有保存过时才回落环境变量：

```bat
set "LOOMIND_ASSISTANT_ENABLED=true"
set "LOOMIND_ASSISTANT_BASE_URL=https://你的网关地址/v1"
set "LOOMIND_ASSISTANT_API_KEY=你的key"
set "LOOMIND_ASSISTANT_MODEL=你的模型名"
```

可选项：`LOOMIND_ASSISTANT_TIMEOUT_SECONDS`（默认 60）、
`LOOMIND_ASSISTANT_MAX_RETRIES`（默认 1）、
`LOOMIND_ASSISTANT_JSON_MODE`（默认 true）、
`LOOMIND_ASSISTANT_MAX_HISTORY`（默认 20）、
`LOOMIND_ASSISTANT_MAX_READ_ACTIONS`（默认 3）、
`LOOMIND_ASSISTANT_PENDING_TTL_SECONDS`（默认 900）。

key 无论来自设置页还是环境，都不进 git、数据库、日志或 HTTP 响应；
`--check` / health / 助手状态接口只显示「有 / 无」两种形状。

确认生效：

```bash
python -m src.application.cli --check
curl http://127.0.0.1:8000/api/assistant/status
```

## 2.5 连接方式：本机 DeepSeek Harness（`dsh`）

不想自己申请 API Key、希望对话直接走 **DeepSeek Harness 账号的额度**时，
在 **设置 → 助手** 把「连接方式」切到「本机 DeepSeek Harness」即可。
这一档**不需要** Base URL 和 API Key：登录态和额度全部留在 `dsh` 那边。

| 字段 | 说明 |
|---|---|
| 账号登录 | 在 DeepSeek Harness 里完成；Loomind 只显示「已登录 / 未登录」，不读凭证内容 |
| 模型别名 | 默认 `deepseek-flash` |
| 可执行文件路径 | 可选；留空则自动发现 |

**自动发现顺序**（因此不绑定某台机器）：显式配置 / `LOOMIND_DSH_BIN`
→ `PATH` 上的 `dsh` → Windows 卸载登记里的真实安装目录（可装在 D 盘）
→ macOS/Linux 标准位置 → `$DSH_HOME/dsh-runtimes` 里的随附运行时。
找不到时设置页明说「未检测到」，不会回退成假模型，也不会偷偷用 API Key。

实测过的 CLI 契约（`dsh 0.2.2-rc.5`）：任务文本走 stdin，最终答复走 stdout，
诊断走 stderr。Loomind 每次调用会生成一份临时 profile patch，把默认的
`deepseek-official`（API Key 路由）切到 `deepseek-account`（账号额度路由），
并把 `authorization` / `credentials` 两个服务打开 —— 缺任一项 dsh 会直接报
`ACCOUNT_SIGN_IN_REQUIRED` 或 `MISSING_CREDENTIAL`。子进程在独立临时目录里
运行，Windows 下不弹控制台窗口。

**额度怎么显示**：DeepSeek Harness 没有公开的"查询余额"CLI 命令，余额属于
它的内部账号接口。因此 Loomind **不编造余额数字**：设置页显示本机检测状态、
登录状态、启动程序、本次会话实际发出的请求数与最近耗时，并给出 DeepSeek
Platform 的用量页链接（后端下发 URL，前端不写死）。点「重新检测」可刷新，
不会把请求计数清零。

失败会映射成稳定状态码（`dsh_not_installed` / `dsh_not_logged_in` /
`dsh_quota_exceeded`），前端按三语本地化显示，不把 dsh 的英文原文直接甩给用户。

可用环境变量（优先级低于设置页）：

```bat
set "LOOMIND_ASSISTANT_MODE=dsh"
set "LOOMIND_ASSISTANT_DSH_MODEL=deepseek-flash"
set "LOOMIND_DSH_BIN=D:\Program Files\DeepseekHarness\resources\runtime\cli\bin\dsh.cmd"
```

新增只读端点 `GET /api/assistant/dsh` 用于重新探测本机 dsh（不发模型请求）。

## 3. 界面怎么用

右下角星形按钮打开面板（再点一次或右上角 × 关闭）。顶部齿轮给出配置说明；
右上第二个按钮切换宽面板。输入框上方有四个快捷提问，以及「写入方式」：

- **需要确认**（默认）：写操作生成确认卡片，用户点确认才执行。
- **只读问答**：即使模型提出写动作也全部丢弃。

模型答复里如果出现写操作，会在气泡下方多出一张警示色卡片，列出动作名、
参数摘要与模型给出的理由，底部是「确认执行 / 取消」。确认一次后卡片变成
「已执行 / 已取消 / 执行失败」，令牌立即失效，重复使用会返回 404。

## 4. 结构化动作协议（不用原生 tool calling）

小模型对 function calling 的遵循度不稳定，因此协议只要求**输出一个 JSON 对象**：

```json
{
  "reply": "查到了两门课。",
  "actions": [
    { "action": "list_courses", "args": {}, "why": "先查课程列表" },
    { "action": "create_course", "args": { "name": "新课", "code": "NEW" }, "why": "用户要求" }
  ]
}
```

处理流程（每轮最多两次模型调用）：

1. 后端注入课程列表、当前课程与知识点摘要，以及完整工具清单；
2. 模型返回 JSON；`read` 动作立即执行，真实结果回灌给模型；
3. 模型据结果给出最终 `reply`；`write` 动作**不执行**，只签一个单次令牌；
4. 用户点确认 → `POST /api/assistant/confirm` → 才调用既有 Workspace 方法落库。

容错：模型包了 ```json``` 围栏会自动剥掉；JSON 前后有寒暄会截取最外层对象；
完全解析失败时把原文展示给用户且**不执行任何动作**；编造的工具名不会被执行，
只在界面上留一条警告。

## 5. 工具白名单

后端是唯一白名单（`src/application/assistant/tools.py`），模型看不到也不
能调用表外动作。

**只读（即时执行）**：`list_courses`、`get_course`、`list_sessions`、
`get_session`、`list_materials`、`get_material`、`list_knowledge_points`、
`get_knowledge_point`、`knowledge_evidence`、`knowledge_trace`、`dashboard`、
`today`、`my_courses`、`course_summary`、`knowledge_map`、`review_candidates`、
`list_students`、`student_state`、`list_exercises`、`study_plan`、`health`、
`list_schedule`（默认今天起 14 天，响应带 `today` 与 `range`）。

**写入（必须确认）**：`create_course`、`update_course`、`create_session`、
`register_knowledge_point`（传 `knowledge_id` 即修改）、`review_confirm`、
`review_reject`、`review_keep_unverified`、`review_resolve_conflict`、
`create_student`、`delete_material`、`create_schedule_entry`、
`update_schedule_entry`、`delete_schedule_entry`。

日程是唯一自带持久化表的写入动作（m006）。助手登记的条目 `source=assistant`，
日程页会显示「助手登记」徽章；用户拒绝确认卡片时什么都不会写。

参数在落库前统一校验：未知字段、缺必填、类型错、超长字符串都会被拒。
手工新建的知识点默认 `unverified` + `needs_verification=True`，没有证据时不
冒充已核验事实；有证据时按 `knowledge_score_from_counts` 算分，与 AI 路径同一
确定性公式。写入同时更新组织层与 `processing.structure`，重启后仍在。

## 6. HTTP 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/assistant/status` | 启用状态 / 模型 / 工具数 / 待确认数 |
| GET | `/api/assistant/tools` | 工具清单（名称 / 参数 / 读写属性） |
| POST | `/api/assistant/chat` | `{message, history?, course_id?, mode?}` |
| POST | `/api/assistant/confirm` | `{token, approve}` |
| PATCH | `/api/assistant/config` | 设置页保存：`{enabled?, mode?, base_url?, model?, dsh_model?, dsh_command?, timeout_seconds?, api_key?, clear_api_key?}` |
| POST | `/api/assistant/test` | 一次极小连接测试，失败以 `ok=false` 返回 |
| GET | `/api/assistant/dsh` | 重新探测本机 dsh（安装 / 登录 / 调用计数，不发模型请求） |

未启用时 `status` 正常返回 `enabled: false`，其余聊天入口 400 `INVALID_INPUT`。

## 7. 安全边界

- 提示词里的上下文只有课程 id / 名称 / 知识点标题，**不把证据正文整门课塞进去**；
- 模型输出在前端一律 `esc()` 后入 DOM，不执行任何 HTML / 脚本；
- 助手只走 `chat` / `confirm` 两个 HTTP 端点，不在前端直接调业务写接口；
- 令牌单次有效、15 分钟过期、最多 50 个；HTTP 服务器是多线程的，这些计数器
  由进程内锁保护；
- 设置页的 key 输入框是 `type=password`，后端从不回填；`/api/settings` 与
  `/api/assistant/config` 只返回 `api_key_present`；
- key 在 Windows 上用 DPAPI 加密落盘，明文只存在于进程内存；
- 异常只把结构化错误给用户，不回 traceback、不回 key。

## 8. 验证

```bash
python -m pytest tests/test_assistant.py tests/test_assistant_api.py tests/test_assistant_settings.py -q
node scripts/ui_audit.js
python scripts/ui_mutation_check.py
```

2026-10-17 实测：59 条 Python 用例全过（含设置持久化 / DPAPI 加密 / 重启后
重建 provider）、`ui_audit.js` 772 项全过、31 个变异全部精准报红；本机
loopback 假网关跑通了完整 `ChatCompletionProvider` 网络路径（含
`response_format: json_object`）。用户提供的 Instabox 隧道当时返回 502
（`The sandbox service disconnected or is unavailable`），属于服务端不可达，
待恢复后在设置页点「测试连接」即可确认。
