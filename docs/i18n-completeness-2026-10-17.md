# i18n 完整度审查报告

- **日期**：2026-10-17
- **范围**：`src/web/` 全部 `.js` + `src/web/index.html` + `src/web/i18n.js`
- **性质**：只读审查，**未修改任何代码**（仅 `read`/`grep`/`ls`/`find`）。
- **语言**：zh / es / ca 三语。`t()` 两层解析：`I18N[lang]`（符号 key）+ `TRANSLATIONS[lang]`（中文原文作 key）。`t()` 查不到即**原样返回入参**（漏译会在界面直接暴露内部 key 或回退中文）。

## 结论速览

| # | 类型 | 严重度 | 说明 |
|---|------|------|------|
| A1 | **确证错译** | **P1** | `student.prepare` 的 es 是加泰语且语义相反，ca 严重破碎 |
| A2 | **确证漏译（西语漏进加泰语）** | **P1** | `learn.noStudent` / `rs.noStudent` 的 ca 与 es 逐字相同的西语文，未译加泰语；`rs.noStudent` 实际在考前复习页 surfaced |
| B1 | 信息 / 低 | 低 | 6 个英文兜底在三语逐字一致，中文界面也显示英文（非泄漏，观感问题） |
| C1 | 已闭环 | — | `t(t(...))` 双层调用仅存于注释（`app.js:1377`），当前无实际调用 |
| C2 | 已闭环 | — | `t('…')` 写注释被误伤风险仅存在于 `app.js:1377` 历史注释，非活跃 |
| D1 | 已闭环 | — | 全部动态前缀已在 `dynamic_i18n_prefixes` 注册，由后端常量展开校验 |
| E1 | 未发现 | — | views/app/index 中用户可见文本均走 `esc(t('...'))` 或 `data-i18n`；无确证硬编码未译文案（受工具限制，见"局限"） |

**关键测试缺口**：现有测试只校验 **key 集合对齐**（`test_all_three_tables_have_identical_keys`）与 **TRANSLATIONS 无中文**（`test_translations_never_contain_chinese`），**从不校验 I18N 译文值的质量**。因此 A1/A2 四条会 100% 漏过测试，当前测试态为绿。

---

## A. 确证漏译 / 错译（P1，需修复）

### A1 — `student.prepare` 三语全错

zh（基准）语义：「先为这门课添加学生，再开始练习和错题记录。」（`i18n.js:107`）。

- **es 错译（语言 + 语义双错）** — `i18n.js:747`
  `'student.prepare': 'El curs creates automàticament un estudiant per defecte; no cal afegir-ne cap.'`
  这是**加泰语**（`el curs` / `automàticament` / `afegir-ne`），且意思是「课程自动生成默认学生、无需添加」——与 zh「**先添加学生**」语义**相反**。es 段拿到了一份加泰语文案，且是错误的那一份。
- **ca 破碎译文** — `i18n.js:1352`
  `'student.prepare': 'Afegeix primer unergent per començar els exercicis i el registre derrors.'`
  意图接近 zh，但 `unergent`（应为 `un estudiant`）、`derrors`（应为 `d'errors`，缺撇号/空格）属生成破碎文本，不可发布。

**影响面**：`views/exercises.js:99`（`toast(t('student.prepare'), 'bad')`）、`views/review.js:126`（考前复习页「尚无学生」提示）。三语都会显示错误文案。

**建议**：es 改译西语「Primero añade un estudiante a esta asignatura y luego empieza con los ejercicios y el registro de errores.」（与 zh 对齐）；ca 用规范加泰语「Afegix primer un estudiant a aquest curs i comença els exercicis i el registre d'errors.」。

### A2 — ca 整句西语漏译（用户可见）

zh 语义：「本课程会自动创建一个默认学生，你无需手动添加。」

- **`learn.noStudent`** — zh `i18n.js:373`；es `i18n.js:1007`（西语，正确）；**ca `i18n.js:1615` = 与 es 逐字相同的西语**，未译加泰语。
- **`rs.noStudent`** — zh `i18n.js:402`；es `i18n.js:1036`；**ca `i18n.js:1643` = 同上西语**，未译加泰语。

**影响面**：`rs.noStudent` 在 `views/review.js:127` 考前复习页 `emptyState(t('rs.noStudent'))` 实际渲染——**加泰语用户会看到整句西语**。

**建议**：ca 改译规范加泰语 `'El curs crea automàticament un estudiant per defecte; no cal afegir-ne cap.'`（与 es 语义对应、用加泰语形态）。

---

## B. 疑似 / 信息项（低，非泄漏）

### B1 — 英文兜底在三语逐字一致

以下 key 在 zh / es / ca **三段都写同一句英文**（key 集合对齐、语义明确，**非漏译**，但中文界面显示英文，属文案一致性观感）：

| key | 值 | 行（zh / es / ca） |
|-----|-----|-----|
| `expl.unavailable` | `No grounded explanation available.` | 116 / 755 / 1360 |
| `today.noStudy` | `No learning state yet` | 312 / 946 / 1554 |
| `today.noActivity` | `No learning activity yet.` | 322 / 956 / 1564 |
| `learn.noTask` | `No learning task available.` | 332 / 966 / 1574 |
| `ws.timeUnavailable` | `Time unavailable` | 451 / 1085 / 1692 |
| `ws.linkBroken` | `Traceability broken` | 452 / 1086 / 1693 |

**建议**：确认是「功能未接通占位」还是本应翻译；若是后者，为三语各补本地译文。低风险，不阻塞。

---

## C. 已知坑：t(t(...)) 与注释误伤

### C1 — `t(t(...))` 双层调用：**已修复，当前无实际调用**
唯一出现位置为 `src/web/app.js:1377`，且是**注释**（历史写法说明）：`// 这里曾经是 t(t('请求失败')) …`。源码正则 `t\(...t\(` 仅命中该注释，无活跃双层调用。

### C2 — `t('…')` 写注释被误伤：**仅历史注释**
同上 `app.js:1377`。扫描器「不剥注释」曾误伤此形状文本；当前为说明性注释，**无活跃误伤**。

---

## D. 动态 i18n key 对齐（已闭环）

`tests/support.py::dynamic_i18n_prefixes()` **从后端常量导入**取值域（`ATTENTION_KINDS` / `SUGGESTED_ACTIONS` / `EXCLUDED_*` / `BLOCK_REASONS`+`ATTENTION_REASONS` / `COUNT_KEYS`），`test_every_used_key_is_defined` 把后端枚举**展开后**校验 zh/es/ca 均已定义——后端加枚举 → 集合自动长大 → 漏译立刻报红。

扫描前端发现的拼前缀调用全部已注册、key 集合在三语对齐：

| 调用位置 | 前缀 | 已注册？ |
|---------|------|---------|
| `views/dashboard.js:607` | `attention.` | ✓ |
| `views/review.js:34/37` | `rs.block.` / `rs.reason.` | ✓ |
| `views/mistakes.js:33` | `mk.action.` | ✓ |
| `views/learn.js:51` | `learn.excluded.` | ✓ |
| `views/dashboard.js:95` / `views/courses.js:103` | `mc.count.` | ✓ |

**结论**：无未注册动态前缀，前端 key 与后端 key 无错位。

---

## E. 硬编码未译文本扫描（未发现确证问题）

- 用户可见文本一律走 `esc(t('...'))`（句子 key 解析自 `TRANSLATIONS`）或 HTML 骨架的 `data-i18n` / `data-i18n-ph` / `data-i18n-title` / `data-i18n-aria-label`。
- `index.html` 骨架中文（`新建课程` / `加载中…` / `连接中…`）是 **zh 基线兜底**，`applyI18n()` 按语言覆盖；符合「zh 为基准、缺译退化成中文」设计。
- `i18n.js` 内 es/ca 段 **无 CJK 混入**（中文注释除外，注释不影响渲染）。

**未见确证硬编码未译文案**。

---

## 测试缺口（供后续补充，非本次修改）

现有守卫覆盖「key 是否存在 / 译文是否含中文 / 整句文案是否缺译」，但**不覆盖**：① 跨语言泄漏（es 混加泰语、ca 混西语，A1/A2）；② 译文破碎 / 语义相反；③ I18N value 跨语一致性（`test_all_three_tables_have_identical_keys` 只比 key 集合、不比 value）。

**建议新增守卫**：解析 `I18N.es`/`I18N.ca` value，断言 es 不含加泰语特征词、ca 不含西语特征词；并对 A1/A2 涉及 key 加回归断言。

---

## 局限

- 本次为纯只读智能体审查，报告由主会话落盘至 `docs/i18n-completeness-2026-10-17.md`。
- 「E 项无硬编码」为源码扫描的最佳努力结论，未获静态守卫二次确认。
- 确认未改动任何文件；如需复跑 `pytest` / `scripts/ui_audit.js` 静态守卫与 `git status`，需在执行方带相应工具。
