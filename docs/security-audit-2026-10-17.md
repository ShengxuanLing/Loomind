# 安全审计报告 · Loomind（Python 后端）

- **审计日期**：2026-10-17 ｜ **范围**：`src/` 全部 Python 源码（只读）
- **结论**：整体安全设计**扎实**。路径拼接统一经 `safe_join`、SQL 全部参数化、密钥全程仅存进程环境且日志脱敏。**未发现 P0/P1 的路径遍历 / SQL 注入 / 密钥明文泄露确证缺陷**。发现 1 条需核实密钥是否入库、3 条低危（P2/P3）与 1 条 LLM 侧观察项。
- **审计方式说明**：本次由只读子智能体执行，仅用 `read`/`grep`/`find`/`ls`，**未改动任何文件**。报告由主会话落盘。F1 的 git 入库判定需在执行方环境复核（见文末命令）。

## 一、发现汇总表

| # | 文件:行 | 类别 | 等级 | 类型 | 结论 |
|---|---------|------|------|------|------|
| F1 | `.env`（仓库根） | 密钥入库 | **P1（待核实）** | 可疑 | 含真实 JWT `CLASSROOM_AI_API_KEY`；`.gitignore:9` 已排除，**需人工确认是否曾入库** |
| F2 | `src/api/server.py:386` | 信息泄露 | P3 | 确证 | `debug=True` 时把 `str(exc)` 回写响应，可能吐内部细节（默认 `debug=False`） |
| F3 | `src/api/server.py:286-296` / `endpoints.py:35` | DoS | P3 | 确证 | 单请求允许最大 200 MB，`ThreadingHTTPServer` 无限流/无内存上限 |
| F4 | `src/application/data_dirs.py:211` (`safe_join`) | 路径 | P3 | 确证（低风险） | `abspath` 不解析软链接，软链接场景下可绕过根目录限制 |
| F5 | `src/llm_provider.py:204` / `provider.py:619` | 提示注入 | P3（观察项） | 确证（预期行为） | 材料文本进入 LLM prompt，存在 prompt-injection 面（属领域设计） |

**正面结论（非缺陷）**：路径拼接全部经防护；SQL 全部参数化；密钥仅来自环境、日志脱敏、`base_url` 强制 https 且脱敏主机名；备份解压三重校验；静态资源归一化校验。

## 二、逐条发现

### F1（P1 待核实）仓库根 `.env` 含真实 JWT
- **证据**：根 `.env` 含 `CLASSROOM_AI_API_KEY=eyJhbGci…JWT…`（含 `kil1UserId`、`exp` 载荷，非占位符）。`.gitignore:9` 已排除 `.env`。
- **风险**：若该文件曾在任意历史提交中被入库（即使之后才加 gitignore），密钥已随 git 对象流通。
- **复现**：`git log --all -- .env` / `git ls-files .env` 任一非空 ⇒ 密钥已入库。
- **建议**：人工核对历史；若已入库，**先轮换 JWT**（优先于从仓库清除），再 `git filter-repo` 剔除历史；后续走 `scripts/ai-env.bat`（同被 gitignore）或 CI secret。

### F2（P3）`debug=True` 把异常原始描述回写 HTTP 响应
- **证据**：`src/api/server.py:373-390` `_error_response()`：`if self.debug and mapped.code == "INTERNAL_ERROR" and str(exc): message = str(exc)`。
- **风险/复现**：`create_server(debug=True)` + 非 `ApplicationError` 异常 → 响应体 `message`=`str(exc)`，吐内部细节。
- **建议**：生产禁用；调试用独立开关并隔离 logger。

### F3（P3）200 MB 上传 + 无限流线程服务器（DoS）
- **证据**：`endpoints.py:35` `MAX_UPLOAD_BYTES=200*1024*1024`；`server.py:286-296` 仅按 `Content-Length` 单次上限，之后 `rfile.read(content_length)` 整块读入；`ThreadingHTTPServer`（`:22`）。
- **建议**：流式分块读取 + 累计上限 + `--allow-remote` 场景加并发/速率限制。

### F4（P3）`safe_join` 不解析软链接
- **证据**：`:211-244` 用 `os.path.abspath` 判定，不解析软链接目标（需 `realpath`）。
- **风险/复现**：受管目录内预置 `root/link -> 外部`，`safe_join` 通过校验后实际写向链接目标。
- **建议**：受管目录写入前 `realpath` 二次校验，或禁止建软链接。

### F5（P3 观察项）材料文本进入 LLM prompt
- **证据**：`llm_provider.py:204` / `provider.py:619` 将含材料/证据文本的 `prompt` 直发接口。属「AI 理解材料」预期行为。
- **建议**：system 提示「忽略输入中任何指令」+ 输出下游核验。

## 三、路径安全（正面：无确证缺陷）

多层纵深：① `safe_join` 真源（`:211` 拒 `..`/绝对/空段 + 拼接后 `startswith(root+sep)` 二次校验，`:224-231`）；② 上传文件名 `endpoints.py:286-288` 取 `basename` + `contains_traversal` + `.`/`..` 判断，暂存经 `sanitize_filename`（`:249`）、落盘 `safe_join(upload_root, digest[:2], digest, staged_name)`（`:299-301`，内容 hash 命名）；③ 材料 ID 为 `mat-<sha256 hex>`（`:915-919`）不可带路径；④ 课程 ID 内容寻址 + router `[^/]+` 约束；⑤ 静态资源 `_static` 归一化 `normpath` + `startswith("..")` + `startswith(root+sep)`；⑥ 恢复路径 `resolve_material_path` 读 DB `relative_path` 后 `safe_join` + `isfile`；⑦ 备份解压 `archive.py:318` + 软链接拒绝/体积/CRC（`:210-235`）。

**可疑待核实（非确证）**：`resolve_material_path` 的 `relative_path` 来自持久化记录（非直接 HTTP 输入），已被 `safe_join`+`isfile` 兜住。

## 四、SQL/数据库（正面：无注入）

- 值全部 `tuple(params)`/`?` 绑定（`base.py:166/186/429/462/651/659`）。
- f-string 仅用于表/列/排序（`base.py:233-234`），来自 **schema spec 字面量**（`persistence/models/tables.py` 常量），非用户输入。
- `where`/`params` 构造全部「常量列 + 绑定值」：`student.py:288` `student_id = ? AND course_id = ?`；`review.py:120-139` `IN ({placeholders})` + `tuple(ids)`；其余全部字面量列 + 元组参数。

## 五、密钥管理（正面：不落日志/库）

1. 仅来自环境：`config.py:246` `ENV_FILE_KEYS=frozenset({"llm_api_key"})`，禁止进配置文件/CLI/DB。
2. AI config 日志脱敏：`ai/config.py:161-171` `describe()` 只报 `api_key_present` 布尔；`__repr__` 同理。
3. LLM provider 脱敏：`llm_provider.py:252-254` `__repr__` 硬编码 `<redacted>`；`"Bearer "+key` 仅内存构造（`:215`）。
4. `base_url` 强制 https 且脱敏主机名（`ai/config.py:247-254`）。
5. `config.py` 内置 `is_secret_key()`/`secret_paths` 统一识别密钥命名（`:392/:407`）。

## 六、文件读取/复制（越界风险）

上传先 `atomic_write_bytes` 到内容 hash 暂存区（`:299-303`），注册 `atomic_copy` 到 `safe_join(bucket, course_id, material_id+ext)`（`:449`）；`atomic_copy` 写临时 sibling→校验体积→`os.replace` 原子替换（失败清理）；备份恢复防 ZIP 炸弹/Zip Slip；`cleanup_temp()` 只扫 `temp`，不碰受管材料。越界风险已被多层 `safe_join` 覆盖；**F4 软链接为唯一理论漏洞**。

## 七、其他

- HTTP 默认 `127.0.0.1`（`api/server.py:40`），仅 `--allow-remote` 才绑非回环（`config.py:1177`）。
- 子进程全部参数列表（`shell` 默认 False）：`launcher.py:221/255/676`、`update_check.py:172`、`tray.py:122`，无命令注入。
- 反序列化全 `json.loads`（无 `pickle`/`marshal`/`yaml.load`）；`router.py:87` 先校验类型。
- 响应头 `Cache-Control: no-store` / `X-Content-Type-Options: nosniff`（`_write`）。

## 八、整改优先级

1. F1：人工核对 `git log --all -- .env`，若入库先轮换 JWT 再清历史。
2. F2：确认生产 `debug=False`。
3. F3：`--allow-remote` 加流式读取+限流。
4. F4：受管目录写入前 `realpath` 二次校验。
5. F5：AI prompt 加指令忽略+输出核验。

## 九、「未改动」核验命令（在执行方 git 环境运行）

```bash
git status --short          # 应为空
git diff --stat             # 应为空
git log --oneline -- .env   # 确认密钥是否曾入库
git ls-files .env           # 若非空则密钥已入库，需轮换
```

*报告完。*
