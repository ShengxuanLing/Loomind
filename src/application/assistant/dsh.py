# -*- coding: utf-8 -*-
"""本机 DeepSeek Harness (``dsh``) 连接方式。

## 为什么是"调 CLI"而不是"读账号文件"

``dsh`` 是本机桌面应用 (DeepSeek Harness) 携带的 CLI: 它自己持有 DeepSeek
账号的设备登录凭证, 自己决定用哪条模型路由、扣哪个额度池。Loomind 只做**进程
级调用**, 不读、不复制、不落盘任何凭证 —— 账号态与额度都留在 ``dsh`` 那边。

因此本模块的硬边界:

- 只读 ``$DSH_HOME/.credentials.yaml`` 的**记录名**判断"是否登录过", 从不读
  记录内容 (secret / token);
- 子进程只拿 prompt 与一个临时 patch 文件, 环境只透传 ``DSH_HOME``;
- 失败一律映射成稳定 ``reason_code``, 异常 detail 绝不含凭证或用户原文。

## 已核验的 CLI 契约 (dsh 0.2.2-rc.5 / Windows 安装版)

    dsh --version                       -> 0.2.2-rc.5
    dsh --profile headless --patch P -  <- stdin 是任务文本
                                        -> stdout 只有最终答复, stderr 是诊断

``headless`` 默认走 ``deepseek-official`` 路由 (要 ``DEEPSEEK_API_KEY``), 而
账号额度走 ``deepseek-account`` 路由 —— 该路由在 headless profile 里默认
``disabled``, 且依赖 ``authorization`` / ``credentials`` 两个被禁用的服务。
所以在 patch 里把这三项打开、并把默认模型指向 ``deepseek-account``, 才能让
答案走 **dsh 账号的额度**。这三步缺一个就得到 ``ACCOUNT_SIGN_IN_REQUIRED`` 或
``MISSING_CREDENTIAL``, 都是实测过的。

## 跨平台发现顺序

1. 环境变量 ``LOOMIND_DSH_BIN`` / 设置页保存的路径;
2. ``PATH`` 上的 ``dsh`` (桌面应用的"安装命令行"会把它加进用户 PATH);
3. 各平台默认安装目录里的 ``resources/runtime/cli/bin/dsh``;
4. ``$DSH_HOME/dsh-runtimes/*/dependencies/node/node_modules/@deepseek-ai/dsh``
   的 ``lib/bin.js`` (用同一份随附 node 启动)。

找不到就返回 ``None`` —— 调用方据此给"未安装"的可读状态, 而不是抛栈。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from src.application.errors import ProcessingError

__all__ = [
    "DEFAULT_DSH_MODEL",
    "DSH_PROVIDER_NAME",
    "DshLocation",
    "DshProvider",
    "DshError",
    "default_dsh_home",
    "discover_dsh",
    "build_profile_patch",
    "DSH_USAGE_URL",
    "DSH_TOP_UP_URL",
]

DSH_PROVIDER_NAME = "assistant-dsh-account"
DEFAULT_DSH_MODEL = "deepseek-flash"
DSH_USAGE_URL = "https://platform.deepseek.com/usage"
DSH_TOP_UP_URL = "https://platform.deepseek.com/top_up"

#: 账号凭证在 dsh 凭证库里的记录名 (只用于判断"登录过没有", 不读值)。
_ACCOUNT_RECORD = "deepseek-account-platform/device"

_INSTALL_ROOTS = {
    "win32": (
        ("ProgramFiles", "DeepseekHarness"),
        ("ProgramFiles", "QuWork"),
        ("LOCALAPPDATA", "Programs/DeepseekHarness"),
        ("LOCALAPPDATA", "Programs/QuWork"),
    ),
    "darwin": (("/Applications/DeepSeek Harness.app",),),
    "linux": (
        ("/opt/DeepSeek Harness",),
        ("/opt/deepseek-harness",),
    ),
}

_LAUNCHER_SUFFIXES = ("dsh.cmd", "dsh.ps1", "dsh") if sys.platform == "win32" else ("dsh",)


class DshError(ProcessingError):
    """dsh 调用失败 (未安装 / 未登录 / 额度耗尽 / 超时 / 非零退出)。

    ``reason_code`` 是稳定枚举, 前端据此渲染三语文案; ``detail`` 只含形状
    (是否有 launcher / 退出码 / 诊断**码**), 不含提问内容与凭证。
    """

    def __init__(
        self,
        message: str,
        *,
        reason_code: str = "provider_error",
        detail: Optional[Mapping[str, Any]] = None,
    ) -> None:
        super().__init__(message, detail=dict(detail) if detail else None)
        self.reason_code = reason_code


def default_dsh_home(env: Optional[Mapping[str, str]] = None) -> Path:
    source = os.environ if env is None else env
    raw = str(source.get("DSH_HOME") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".dsh"


# ----------------------------------------------------------------------
# 发现
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class DshLocation:
    """一个可启动的 dsh CLI。

    ``argv`` 是**前缀**: 真正调用时追加 ``--profile headless ...``。
    """

    argv: tuple[str, ...]
    source: str
    launcher: str

    def describe(self) -> dict[str, str]:
        return {
            "launcher": self.launcher,
            "source": self.source,
        }


def _wrap(launcher: Path) -> Optional[tuple[str, ...]]:
    """把 launcher 路径变成可直接执行的 argv 前缀 (Windows 的 .cmd 要过 cmd)。"""
    if not launcher.is_file():
        return None
    if sys.platform == "win32":
        if launcher.suffix.lower() in (".cmd", ".bat"):
            return ("cmd", "/c", str(launcher))
        if launcher.suffix.lower() == ".ps1":
            return ("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(launcher))
    if launcher.suffix.lower() == ".js":
        node = _bundled_node(launcher)
        if node is None:
            return None
        return (node, str(launcher))
    return (str(launcher),)


def _bundled_node(script: Path) -> Optional[str]:
    """dsh 随附的 node: ``<app>/resources/runtime/bin/node`` 或 PATH 上的 node。"""
    for parent in script.parents:
        for candidate in ("bin/node", "bin/node.exe", "node", "node.exe"):
            path = parent / candidate
            if path.is_file():
                return str(path)
    return shutil.which("node")


def _install_launchers() -> list[Path]:
    roots = _INSTALL_ROOTS.get(sys.platform, ())
    out: list[Path] = []
    for entry in roots:
        if isinstance(entry, tuple) and len(entry) == 2:
            prefix = os.environ.get(entry[0])
            if not prefix:
                continue
            base = Path(prefix) / entry[1]
        else:
            base = Path(entry[0])
        cli = base / "resources" / "runtime" / "cli" / "bin"
        for name in _LAUNCHER_SUFFIXES:
            out.append(cli / name)
    return out


def _registry_launchers() -> list[Path]:
    """Windows: 从卸载登记里找真实安装目录。

    用户完全可能把 DeepSeek Harness 装在 ``D:\\Program Files`` 这类**非默认**
    位置 —— 只看 ``%ProgramFiles%`` 会漏。注册表是安装器自己写的, 比猜路径可靠。
    """
    if sys.platform != "win32":
        return []
    try:
        import winreg  # noqa: PLC0415 - 仅 Windows 需要
    except Exception:  # pragma: no cover - 非 Windows 解释器
        return []
    roots = (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
    )
    out: list[Path] = []
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as root:
                count = winreg.QueryInfoKey(root)[0]
                for index in range(count):
                    try:
                        name = winreg.EnumKey(root, index)
                        with winreg.OpenKey(root, name) as entry:
                            display = str(
                                winreg.QueryValueEx(entry, "DisplayName")[0] or ""
                            )
                            if not any(
                                token in display
                                for token in ("DeepSeek Harness", "QuWork")
                            ):
                                continue
                            location = str(
                                winreg.QueryValueEx(entry, "InstallLocation")[0] or ""
                            )
                    except OSError:
                        continue
                    if not location:
                        continue
                    cli = Path(location) / "resources" / "runtime" / "cli" / "bin"
                    out.extend(cli / name for name in _LAUNCHER_SUFFIXES)
        except OSError:
            continue
    return out


def _runtime_launchers(home: Path) -> list[Path]:
    """``$DSH_HOME`` 里的随附运行时 (没有装命令行时也能用)。"""
    out: list[Path] = []
    runtimes = home / "dsh-runtimes"
    if not runtimes.is_dir():
        return out
    for child in sorted(runtimes.iterdir()):
        pkg = (
            child
            / "dependencies"
            / "node"
            / "node_modules"
            / "@deepseek-ai"
            / "dsh"
            / "lib"
            / "bin.js"
        )
        out.append(pkg)
    return out


def discover_dsh(
    *,
    explicit: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Optional[DshLocation]:
    """按"显式配置 -> PATH -> 安装目录 -> 随附运行时"的顺序找一个能跑的 dsh。"""
    source = os.environ if env is None else env
    dsh_home = Path(home) if home is not None else default_dsh_home(source)

    candidates: list[tuple[Path, str]] = []
    configured = str(explicit or "").strip() or str(source.get("LOOMIND_DSH_BIN") or "").strip()
    if configured:
        candidates.append((Path(configured).expanduser(), "configured"))
    for name in ("dsh", "dsh.cmd"):
        found = shutil.which(name)
        if found:
            candidates.append((Path(found), "path"))
    for path in _install_launchers():
        candidates.append((path, "install"))
    for path in _registry_launchers():
        candidates.append((path, "registry"))
    for path in _runtime_launchers(dsh_home):
        candidates.append((path, "runtime"))

    for path, origin in candidates:
        argv = _wrap(path)
        if argv:
            return DshLocation(argv=argv, source=origin, launcher=str(path))
    return None


# ----------------------------------------------------------------------
# profile patch
# ----------------------------------------------------------------------


def build_profile_patch(*, model: str, platform: Optional[str] = None) -> str:
    """生成让 headless profile 走 **dsh 账号额度** 的 patch 层。

    三件事缺一不可 (实测): 打开 ``authorization`` / ``credentials`` 服务,
    打开 ``deepseek-account`` 路由, 把默认模型指到该路由。
    """
    platform = platform or sys.platform
    lines = [
        "# Loomind: route the headless profile through the DeepSeek Harness account.",
        "- id: authorization",
        "  disabled: false",
        "- id: deepseek-account",
        "  disabled: false",
    ]
    if platform in ("win32", "darwin"):
        # dsh 用这个值选系统钥匙串后端; 其它平台保持 profile 默认表达式。
        lines += ["  config:", "    desktopPlatform: %s" % platform]
    lines += [
        "- id: credentials",
        "  disabled: false",
        "- id: agent-default-model",
        "  config:",
        "    provider: deepseek-account",
        "    model: %s" % (model or DEFAULT_DSH_MODEL),
        "",
    ]
    return "\n".join(lines)


def _read_account_presence(home: Path) -> Optional[bool]:
    """``True`` 登录过 / ``False`` 没登录 / ``None`` 读不到 (不是错误)。

    只看记录名, 不解析、不返回任何记录内容。
    """
    path = home / ".credentials.yaml"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _ACCOUNT_RECORD in text


# ----------------------------------------------------------------------
# provider
# ----------------------------------------------------------------------


@dataclass
class _Counters:
    requests: int = 0
    failures: int = 0
    last_latency_ms: float = 0.0
    last_at: str = ""
    total_prompt_chars: int = 0


class DshProvider:
    """把 dsh CLI 包装成 provider (接口与 ``ChatCompletionProvider`` 一致)。

    ``chat()`` 每次起一个 headless 会话: prompt 走 stdin (不受 argv 长度限制),
    stdout 只取最终答复, stderr 只用于诊断码判定。
    """

    name = DSH_PROVIDER_NAME

    def __init__(
        self,
        location: DshLocation,
        *,
        model: str = DEFAULT_DSH_MODEL,
        home: Optional[Path] = None,
        timeout_seconds: int = 120,
        runner: Optional[Any] = None,
    ) -> None:
        self._location = location
        self._model = (model or DEFAULT_DSH_MODEL).strip() or DEFAULT_DSH_MODEL
        self._home = Path(home) if home is not None else default_dsh_home()
        self._timeout = max(5, int(timeout_seconds))
        self._runner = runner or _run_cli
        self._counters = _Counters()

    # -- 查询面 ---------------------------------------------------------

    @property
    def model(self) -> str:
        return self._model

    @property
    def location(self) -> DshLocation:
        return self._location

    def describe(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "model": self._model,
            "dsh_home": str(self._home),
            **self._location.describe(),
        }

    def __repr__(self) -> str:
        return "%s(launcher=%r, model=%r)" % (
            type(self).__name__,
            self._location.launcher,
            self._model,
        )

    def status(self) -> dict[str, Any]:
        return {
            "installed": True,
            "launcher": self._location.launcher,
            "source": self._location.source,
            "signed_in": _read_account_presence(self._home),
            "model": self._model,
            "usage_url": DSH_USAGE_URL,
            "top_up_url": DSH_TOP_UP_URL,
            "requests": self._counters.requests,
            "failures": self._counters.failures,
            "last_latency_ms": self._counters.last_latency_ms,
            "last_at": self._counters.last_at,
            "prompt_chars": self._counters.total_prompt_chars,
        }

    # -- 推理 -----------------------------------------------------------

    def chat(self, messages: Sequence[Any], *, timeout_seconds: Optional[int] = None) -> str:
        prompt = _flatten(messages)
        if not prompt.strip():
            raise DshError("dsh prompt is empty", reason_code="provider_error")
        timeout = max(5, int(timeout_seconds or self._timeout))
        started = time.monotonic()
        try:
            reply = self._invoke(prompt, timeout)
        except DshError:
            self._counters.failures += 1
            raise
        self._counters.requests += 1
        self._counters.last_latency_ms = round((time.monotonic() - started) * 1000, 1)
        self._counters.last_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self._counters.total_prompt_chars += len(prompt)
        return reply

    def _invoke(self, prompt: str, timeout: int) -> str:
        workdir = tempfile.mkdtemp(prefix="loomind-dsh-")
        patch_path = os.path.join(workdir, "loomind-account.yml")
        try:
            with open(patch_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(build_profile_patch(model=self._model))
            argv = list(self._location.argv) + [
                "--profile",
                "headless",
                "--patch",
                patch_path,
                "-",
            ]
            result = self._runner(
                argv,
                prompt,
                timeout=timeout,
                cwd=workdir,
                env=_child_env(self._home),
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return _interpret(result, launcher=self._location.launcher)


def _flatten(messages: Sequence[Any]) -> str:
    """把 system + history + user 压成一段文本 (dsh 只有一个任务入口)。"""
    parts: list[str] = []
    for message in messages:
        role = str(getattr(message, "role", "") or "").strip().lower()
        content = str(getattr(message, "content", "") or "")
        if not content.strip():
            continue
        if role == "system":
            parts.append(content.strip())
        elif role == "assistant":
            parts.append("[assistant]\n" + content.strip())
        else:
            parts.append(content.strip())
    return "\n\n".join(parts)


def _child_env(home: Path) -> dict[str, str]:
    env = {
        "DSH_HOME": str(home),
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "TEMP": os.environ.get("TEMP", ""),
        "TMP": os.environ.get("TMP", ""),
        "HOME": os.environ.get("HOME", ""),
        "USERPROFILE": os.environ.get("USERPROFILE", ""),
        "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
        "APPDATA": os.environ.get("APPDATA", ""),
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
    }
    return {k: v for k, v in env.items() if v}


@dataclass(frozen=True)
class _RunResult:
    returncode: int
    stdout: str
    stderr: str = ""


def _run_cli(
    argv: Sequence[str],
    prompt: str,
    *,
    timeout: int,
    cwd: str,
    env: Mapping[str, str],
) -> _RunResult:
    """真正执行 dsh。Windows 下禁止弹控制台窗口 (安装版是窗口程序)。"""
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            list(argv),
            input=prompt.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=dict(env),
            timeout=timeout,
            **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise DshError(
            "dsh did not answer within %d seconds" % timeout,
            reason_code="provider_error",
            detail={"timeout_seconds": timeout},
        ) from exc
    except OSError as exc:
        raise DshError(
            "dsh could not be started",
            reason_code="dsh_not_installed",
            detail={"error": type(exc).__name__},
        ) from exc
    return _RunResult(
        returncode=int(completed.returncode),
        stdout=completed.stdout.decode("utf-8", "replace"),
        stderr=completed.stderr.decode("utf-8", "replace"),
    )


_SIGN_IN_MARKERS = ("ACCOUNT_SIGN_IN_REQUIRED", "SIGN_IN_REQUIRED", "sign in to deepseek")
_CREDIT_MARKERS = ("INSUFFICIENT", "quota", "credit", "CREDITS_EXHAUSTED", "balance")


def _interpret(result: _RunResult, *, launcher: str) -> str:
    """退出码 + 诊断码 -> 答复文本 或 稳定的 reason_code。"""
    answer = _clean_stdout(result.stdout)
    if result.returncode == 0 and answer:
        return answer
    diagnostics = (result.stderr or "") + (result.stdout or "")
    lowered = diagnostics.lower()
    if any(marker.lower() in lowered for marker in _SIGN_IN_MARKERS):
        raise DshError(
            "DeepSeek Harness is not signed in for the account route",
            reason_code="dsh_not_logged_in",
            detail={"launcher": launcher},
        )
    if any(marker.lower() in lowered for marker in _CREDIT_MARKERS):
        raise DshError(
            "DeepSeek Harness account credits are exhausted",
            reason_code="dsh_quota_exceeded",
            detail={"launcher": launcher},
        )
    raise DshError(
        "dsh exited with code %d and no answer" % result.returncode,
        reason_code="provider_error",
        detail={"launcher": launcher, "returncode": result.returncode},
    )


_DIAGNOSTIC_PREFIXES = ("[llm-deepseek", "dsh: warning", "warning:")


def _clean_stdout(raw: str) -> str:
    """只保留答复正文。

    dsh 的诊断走 stderr, 但某些包装 (cmd.exe 转发 / 插件) 会把它混进 stdout;
    这里按已知前缀过滤, 且**不**动正文本身 (不裁剪用户的换行与缩进)。
    """
    lines = []
    for line in str(raw or "").replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if stripped.startswith(_DIAGNOSTIC_PREFIXES):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def dump_status(payload: Mapping[str, Any]) -> str:
    """调试用的稳定 JSON 形状 (不含凭证)。"""
    return json.dumps(dict(payload), ensure_ascii=False, sort_keys=True)
