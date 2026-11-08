# 平均知识分数 `average_knowledge_score` 前端消费者

**日期**：2026-10-17
**状态**：已实现 + 已验证
**接续**：`docs/i18n-fix-2026-10-17.md` / `docs/security-audit-2026-10-17.md` 之后的
高 token 密度、高收益工作（用户选中「平均知识分数前端消费者」）。

---

## 背景（文档记录的真实缺口）

后端 `KnowledgeOrganizationService.get_validation_summary()` 算出了
`average_knowledge_score`（证据对知识点的支持程度在课程内 KPs 上的平均值，钳进
`[0,1]`，零 KPs 时返回 `0.0`），并通过 `Workspace.validation_summary()` 与只读
HTTP 端点 `GET /api/knowledge/validation-summary` 暴露 —— 但**前端没有任何
消费者**（`src/web/` 全目录曾零引用），`/api/dashboard` 的 `knowledge.summary`
也一度不带这个字段。这是任务记录里写明的"后端算了却无消费者"的同一类缺口。

本次填的是**前端消费者**（后端入口在缺陷 3 修复中已补）。

---

## 数据链路

```
Workspace.knowledge_summary(cid)
  → processing.get_knowledge_summary()
      → validation_summary = get_validation_summary()   # 含 average_knowledge_score
  → /api/dashboard 的 data.knowledge.summary.validation_summary

前端 renderOverview / pageDashboardCourseBody 取：
  const validation = summary.validation_summary || {}
  validation.average_knowledge_score
```

`/api/dashboard` 现在把 `validation_summary.average_knowledge_score` 一起返回
（`test_dashboard_validation_summary_carries_average_score` 断言可达且 ∈ [0,1]）。

---

## 改动明细

### 1. `src/web/views/dashboard.js`
- 新增模块级辅助 `kvMeterRow(valid, rounded)`（接在 `ovStat` 之前）：
  - 有效（`valid=true`）时输出 `<span class="kv-meter" role="meter"
    aria-valuemin=0 aria-valuemax=1 aria-valuenow=...>…<span class="kv-meter-fill"
    style="width:X%"></span></span> <span class="kv-meter-val">…</span>`；
  - 无效时输出 `<dd>—</dd>`（不画 meter）。
- `pageDashboardCourseBody` 新增计算：
  ```js
  const haveKp = (summary.knowledge_point_count || 0) > 0;
  const avgScore = validation.average_knowledge_score;
  const avgValid = haveKp && typeof avgScore === "number" && Number.isFinite(avgScore);
  const avgRounded = avgValid ? Number(avgScore).toFixed(2) : "—";
  ```
- 证据支持度组（`dashboard.health.validation`）的 `<dl>` 末尾接一行
  `<dt>平均支持分</dt>kvMeterRow(...)`（label 用 `t("val.average")`）。

**门控 `knowledge_point_count` 的原因**：后端在**零 KPs 时也返回 0.0**，与
"所有 KP 都零支持"语义不同。若不加门控，"有课程但无知识点"会被渲染成「0.00」
（读起来像「完全没支持」，其实是「没数据」）。有 KP 才有意义，故用
`knowledge_point_count > 0` 门控。

### 2. `src/web/i18n.js`
三语各加一个 `val.average`（沿用 `val.*` 前缀，译文独立）：
- zh：`平均支持分`
- es：`Soporte medio`
- ca：`Suport mig`

### 3. `src/web/styles.css`
在 `.kv-group .kv dd` 之后追加 meter 三规则（复用项目 token，无需深浅色分开写）：
- `.kv-meter`：`64px×8px` 轨道，软底 `--surface-2` + 中性细线 `--border` +
  `--radius-pill`；
- `.kv-meter-fill`：`--accent` 填充，`width` 由 dashboard.js 内联控制，
  `--radius-pill`，180ms `transition`；
- `.kv-meter-val`：`--text` 文字 + `tabular-nums`（与同组 dd 对齐）。

---

## 守卫 / 测试

### `scripts/ui_audit.js`（+11 条，721 → 732 全过）
- `val.average` 在 zh/es/ca **均非空**；
- 三语译文**互不相同**；
- CSS 的 `.kv-meter` / `.kv-meter-fill` / `.kv-meter-val` 三规则在位；
- 默认夹具（`knowledge_point_count=12` 但无平均分）的 meter 值行渲染 `—`
  （不含 `kv-meter-val`，标签仍渲染「平均支持分」）；
- 有平均分时（喂 `0.75`）：`kv-meter-fill` `width:75%` + `kv-meter`
  `aria-valuenow="0.75"` + `kv-meter-val">0.75`。

### `tests/test_web_ui.py`（+1 条）
`TestDashboardEndpoint::test_dashboard_validation_summary_carries_average_score`
断言 `/api/dashboard` 的 `knowledge.summary.validation_summary` 带
`average_knowledge_score` 且 ∈ [0,1]（前端消费者的数据来源契约）。

---

## 验证

- `node scripts/ui_audit.js` → **747 checks 全过**（阈值可视化前 743，本任务 +4）。
- `pytest tests/test_multi_course.py` → **148 passed**（新增 `test_row_carries_average_knowledge_score`）。
- `pytest tests/test_web_ui.py tests/test_web_ui_invariants.py tests/test_persistence_roundtrip.py tests/test_persistence_workspace.py tests/test_knowledge_validation.py tests/test_ai_knowledge_score.py`（含 test_multi_course）→ **383 passed**。
- 完整回归 `-m "not integration"` 在后台运行（约 20 分钟）。

### 既有红（与本次无关，未修复）
`tests/test_exercise_ui.py::TestUiRenderExecution::test_ui_render_harness_passes`
**在 HEAD 上同样失败**（已用 `git stash --include-untracked` 验证）：根因是
`scripts/ui_render_check.js` 的两个**已知既有红**（`#/students` /
`#/courses/.../students/...` 期望"未找到页面"、实际重定向到"我的课程"，见
`AGENTS.md` 变更记录）+ Windows 下 `subprocess(text=True)` 默认 GBK 解码 UTF-8
输出的 `UnicodeDecodeError`。本次**未触碰** `ui_render_check.js`，未改动该红。

---

## 阈值可视化（低分高亮）—— 同轮追补

上一轮只补"平均分可见"一层；本轮按用户要求把**低于阈值的课程高亮**也做了。

### 数据链（后端）

`src/application/multi_course.py::_row` 现在为**每门课一行**补 `average_knowledge_score`
（单课程健康组同款口径）：

```python
try:
    avg_knowledge_score = float(
        self._ws.validation_summary(cid)["average_knowledge_score"]
    )
except Exception:
    avg_knowledge_score = None
```

关键点：`self._ws.validation_summary(cid)` 返回的是 **dict**（不是带 `.average_knowledge_score`
属性的对象），所以必须用键取值。`try/except` 兜住任何 `validation_summary` 抛错 —— 一行
返回 `null` 而不是 500，概览不被单门异常课拖垮。

`/api/my-courses`（`my_courses`）与 `/api/courses/<id>/summary`（`course_summary`）
两处的行现在都带 `average_knowledge_score` —— 前端全局概览与单课程详情读**同一个数**。

### 前端实现

`src/web/views/dashboard.js` 的 `ovCourseRow`（概览页"全部课程"每行）：

- `LOW_SCORE_THRESHOLD = 0.75`：阈值 = 平均 **2 条证据**的"扎实"支持线
  （`knowledge_score_from_counts` 取值：0 条→0.0 / 1 条→0.5 / 2 条→0.75 / 3+ 条→0.9）。
- 有知识点的行画**平均支持分 meter**（`ov-row-score` 容器内，复用 `kv-meter` 三规则，
  品牌蓝，仅表达"支持度多少"，两位小数）；**低分行**（< 0.75）加 `pill pill-warn">`
  `支持度偏低` 徽章 + 行上 `ov-row-low-score` 类。
- 门控：`haveKp = knowledge_points > 0` 且分数为有限数时才画 meter —— 后端零 KP 返回
  `0.0`，语义是"有数据但全 0"，与"没数据"不同，故零 KP 行不画分、留白（`—`）。
- 低分仅由**预警承担**：meter 条只表达支持度高低，不表达"好不好"（不是进度/完成度）；
  `ov-low-score` 用 `warn-line` 描**左边框**且带 `:not(.ov-row-current)` 排除当前行
  （当前行的 accent 左边框保留，不与预警冲突）。

`src/web/i18n.js` 新增 `ov.lowScore` 三语：zh=`支持度偏低` / es=`Soporte bajo` /
ca=`Suport baix`。

`src/web/styles.css` 新增 `.ov-row-score`（右对齐 meter 容器，`margin-left:auto`）、
`.ov-row-score-val`（meter 右侧两位小数）、`.ov-row-low-score`（`warn-line` 左边框，
`:not(.ov-row-current)` 避开当前行）。

### 平均支持分 meter 的入场动效（同轮再追补）

用户要求「平均分随课程变化时的过渡动效」：概览一渲染（或课程列表重排），每门课
的支持分 meter 应**从左向右顺利填满**，而不是瞬间钉死 —— 视觉上逐门课"读"出
支持度。

实现只动 CSS、不改 `dashboard.js`（meter 的 HTML 与内联 `width` 不变）：

- `.kv-meter-fill` 加 `transform-origin: left center` +
  `animation: ov-meter-fill 480ms ease-out forwards`，以及 `@keyframes ov-meter-fill`
  （`from { transform: scaleX(0) }` → `to { transform: scaleX(1) }`）。
- **为什么用 scaleX 而不是改 width**：关键帧只负责"展开"这个动作，不写死目标宽度；
  最终宽度由元素自身内联 `width: X%` 定。所以任何 0%–100% 的行都从左端展开到该
  宽度 —— 不需要为每个宽度单独写关键帧，也不受 `Math.round` 后宽度的限制。
- **reduced motion**：`prefers-reduced-motion: reduce` 已在文件顶部被通用规则
  `animation-duration: 0.001ms !important` 一并关掉，本动画自动静止，不重复处理。

**守卫**：`scripts/ui_audit.js` 在这 4 个断言（743 → 747）—— `@keyframes ov-meter-fill`
的 `from` 含 `scaleX(0)`、`to` 含 `scaleX(1)`、`.kv-meter-fill` 的 `transform-origin: left`
（由左向右）、`.kv-meter-fill` 运行 `ov-meter-fill` 动画。注：VM 桩只验静态存在，真
实填充动效需在浏览器里用 DevTools 动画面板目测（关键帧不绑定目标宽度，按行内联宽度
各自填满）。

### 守卫

`scripts/ui_audit.js`：**+11 断言**（732 → 743，全过）。其中 `ov.lowScore` 三语齐备且
非空、CSS 三规则在位、跑过侧边栏后 `pageDashboard → loadGlobalDashboard`（全局口径）
真实执行 `ovCourseRow`：meter 出现、低分行 meter 填充 `50%`（0.5×100）、恰好 1 个低分
行高亮（夹具 Algebra=0.5 标 / Calculo=0.9 不标）、低分徽章 `pill pill-warn">支持度偏低`
**只出现一次**（注意类是 `pill pill-warn` 不是 `pill-warn`，否则正则不匹配）、
`:not(.ov-row-current)` 选择器在位。

`tests/test_multi_course.py`：**+1**（`TestMyCoursesShape::test_row_carries_average_knowledge_score`）
—— 每行带 `average_knowledge_score`、有 KP 时 ∈ [0,1]。顺带更新
`test_the_row_has_no_combined_score_field`：其禁止正则含 `score`，会把证据支持分
`average_knowledge_score` 误判为"综合掌握度" —— 改为**显式放行该单一指标**（它来自
`ValidationSummary`、是 KP 支持度平均，不是跨 validation/review/counts 的综合预测分）。

### 后端/前端实测

- 复现坑：`multi_course.py::_row` 第一版写 `.average_knowledge_score`（属性访问），
  而 `validation_summary(cid)` 返回 dict → `AttributeError: 'dict' object has no attribute
  'average_knowledge_score'`，被 `try/except` 吞成 `None`（静默失败）。已改为键取值。
- 真实 HTTP / API 端点（`tests/test_multi_course.py::TestApi`）148 全过。

### 与上轮的关系

上轮只补了**单课程**健康组的平均分消费者（`pageDashboardCourseBody`）；本轮补了**全局
概览**的同样能力（`ovCourseRow`），二者读同一个后端字段 `average_knowledge_score`，
概览与详情显示的分数不再对不上。上轮留白的"阈值可视化"本轮闭环；"平均分随课程
变化"的过渡动效（meter 入场从左向右填满）同轮闭环。

---

## 未做 / 留白

- 未在 `scripts/ui_render_check.js` 追加 dashboard 渲染断言 —— 该脚本只覆盖
  exercise/trace 页，且 `ui_audit.js` 已真实执行 `pageDashboardCourseBody` 与全局
  `ovCourseRow` 并各覆盖本特性，渲染错误路径由 `renderPage` 兜住。
