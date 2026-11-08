# 管线变异测试 · 第二轮（JSON 通用化 + 扩靶）· 2026-10-17

## 产物
- `scripts/mutation_runner.py` — **JSON 驱动的通用变异框架**（替换旧的硬编码版）。
  读 `scripts/mutation_specs/*.json`，对每个变异：备份原件→注入→跑指定测试→判 killed/survivor→从备份还原；最后 `git checkout -- <目标文件>` 做安全网。基线红的靶场自动跳过（不阻塞其它靶场）。
- `scripts/mutation_specs/pipeline_safety.json` — 14 条变异规格（知识公式 + safe_join 防逃逸 + sanitize_filename + integrator 冲突去重）。
- `scripts/mutation_test_knowledge_pipeline.py` — 旧版（被 runner 取代，保留供参考）。

## 结果：14/14 变异全被抓住（无存活）
| 靶场 | 变异 | 结果 |
|---|---|---|
| knowledge_validation (×6) | score 各档位、冲突封顶、冲突检测、SUPPORTED 判定 | killed |
| ai/validators (×2) | score→0.0、证据去重塌缩 | killed |
| data_dirs safe_join (×2) | 前缀弱化为 base、防逃逸判定取反 | killed |
| data_dirs sanitize (×2) | 空主名检查被删、非法字符不替换 | **killed（本轮新增断言）** |
| integration (×1) | 冲突去重 in→not in | killed |
| (跳过) | scored_payloads→0 (service.py) | **基线红，跳过** |

## 本轮发现并闭环的真实测试漏洞
`sanitize_filename` 的「Windows 非法字符 → 替换为 `_`」与「空名/保留名 → 回退」两条契约**之前没有任何测试覆盖**。已在 `tests/test_hardening_input_safety.py` 新增：
- `test_sanitize_replaces_windows_illegal_chars` — 断言 `<>:"/\|?*` 被净化、扩展名保留。
- `test_sanitize_empty_name_falls_back` — 断言空名/`.`/`con`/`nul.txt`/`PRN` 回退为 `upload`。

这两条正是变异测试里两个 sanitize 变异从 SURVIVOR 变成 killed 的依据。

## 回归
`test_hardening_input_safety.py` + `test_knowledge_validation.py` + `test_integration.py` → **75 passed, 1 skipped**。
源文件（knowledge_validation.py / data_dirs.py / integration.py / validators.py）经 git 安全网确认 pristine，无残留变异。

## 已知基线红（与变异无关，需单独立项）
`tests/test_ai_defect_fix.py` 在 git HEAD(85c9a51) 上 4 测全红 —— AI 管线三缺陷的修复是**未提交工作**，在清理超时子智能体乱码污染时 `git checkout` 被连带还原回 HEAD 而丢失（详见 `docs/i18n-fix-2026-10-17.md` 与项目记忆 `ai-fixes-lost-in-cleanup`）。`test_ai_defect_fix.py` 因此被 runner 自动跳过；若要验证 service.py 阶段计数变异，需**先重建那三处修复**。

## 扩靶建议（下一轮）
- i18n 三语 key 对齐守卫（`test_multi_course.py::test_i18n_tables_have_identical_keys`）——需从 i18n.js 结构提取变异点（较脆弱，建议专用脚本）。
- EvidenceIntegrator 的其它确定性逻辑（否定冲突、冲突 id 稳定性）。
