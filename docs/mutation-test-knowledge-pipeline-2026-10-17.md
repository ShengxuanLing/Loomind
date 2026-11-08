# 知识管线变异测试（mutation testing）· 2026-10-17

## 目的
对最核心的确定性逻辑批量注入缺陷，验证**现有测试能抓住每一个**（变异被「杀」= 测试失败 = 回归网有效）；若某个变异**存活**（测试仍绿），说明该缺陷未被覆盖——这是一条真实测试漏洞。

## 脚本
`scripts/mutation_test_knowledge_pipeline.py`
- 备份 `src/knowledge_validation.py` 与 `src/application/ai/validators.py`（**变异前**拷贝原件到 `.bak`）；
- 逐个注入 8 个缺陷（唯一 ASCII 片段替换）→ 跑对应测试文件 → 判 killed/survivor → **还原原件**；
- 循环后用 `git checkout -- <文件>` 做最终安全网，即使某次测试挂死也不污染源。
- 运行：`python scripts/mutation_test_knowledge_pipeline.py`
- 注意：`src/knowledge_validation.py` 是 **GBK** 编码，脚本用 `errors="surrogateescape"` 无损读写（所有 needle 均为 ASCII，不受影响）。

## 结果（全部 killed = 回归网有效）
| 变异 | 被测文件 | 结果 |
|---|---|---|
| score 1 支持 0.5→0.25 | test_knowledge_validation.py | killed |
| score 2 支持 0.75→0.5 | 同上 | killed |
| score 3+ 支持 0.9→0.7 | 同上 | killed |
| 冲突封顶 `min(score,0.5)`→0.0 | 同上 | killed |
| **冲突检测 `n_conflict>0`→`>99`** | 同上 | **killed（修复后）** |
| 支持判定 `n_support>=1`→`>=9` | 同上 | killed |
| AI 分数 `from_counts`→0.0 | test_ai_knowledge_score.py | killed |
| AI 证据去重塌缩为 1 | test_ai_knowledge_score.py | killed |

## 发现并修复的真实测试漏洞
变异「冲突检测 `n_conflict>0 → >99`」（禁用冲突封顶）**最初存活**。根因：现有 `test_supporting_evidence_preserved_with_conflict` 的冲突 KP 只有 1 条支持证据（1 支持 → 0.5，封顶与否结果相同，**无可观测差异**），且该测试只断言状态/证据数、从未断言分数封顶。

修复：在 `tests/test_knowledge_validation.py` 新增 `test_conflict_caps_high_support_score`（37.7c）——构造 **3 条支持证据 + 1 个冲突**，断言 `knowledge_score == 0.5`。此时未封顶 = 0.9，封顶 = 0.5，差异可观测，变异被立刻抓住。测试数 39 → 40。

## 后续可扩（建议）
- 加入 `src/application/ai/service.py` 的 `_validate_registered_kps` 阶段计数变异；
- 加入 `safe_join` 路径守卫变异（安全审计 F4）；
- 把本脚本参数化为通用变异框架（从 JSON 读变异清单），纳入 nightly。
