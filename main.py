r"""网易云音乐桌面端控制插件（Windows）。

本插件是 ``cloudmusic-cli/`` 的聊天指令封装：
- 查询状态、暂停/继续、上一首/下一首：由 CLI 通过 Windows SMTC 完成；
- 起播、歌单、专辑、跳转、音量、模式、队列：由 CLI 通过 orpheus:// 完成。

插件只负责参数校验、异步调用 CLI、解析 JSON 并整理回复，不直接访问网易云 API。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

PLUGIN_NAME = "astrbot_plugin_cloudmusic"
DEFAULT_TIMEOUT = 60.0

HELP_TEXT = """🎵 网易云音乐桌面端控制
用法：/music <子命令> [参数]（也可用 /音乐）
也可直接 /点歌 <歌名>

播放
  /music play <歌曲ID|歌名>    播放单曲（歌名会搜第一条）
  /music search <关键词>       搜索歌曲并列出候选 ID
  /music playlist <歌单ID>     播放歌单
  /music album <专辑ID>        播放专辑
  /music addnext <ID> [ID...]  添加到下一首播放
  /music clear                 清空播放队列
  /music start                 启动网易云客户端

控制
  /music status                当前播放与进度
  /music pause | resume | toggle
  /music next | prev
  /music seek <秒|+N|-N>       跳转，例如 30、+10、-10
  /music volume <0-100>
  /music mode cycle|single|random|order
  /music help                  本帮助

中文子命令同样可用：状态、播放、搜索、歌单、专辑、暂停、继续、
下一首、上一首、跳转、音量、模式、清空、启动。
⚠️ play 会替换当前播放队列；只想加歌请用 addnext。"""


class CloudMusicError(Exception):
    """可以直接展示给用户的错误。"""


@dataclass(slots=True)
class CliResult:
    returncode: int
    stdout: str
    stderr: str
    data: dict[str, Any] | None


_SUBCOMMAND_ALIASES = {
    # 状态
    "status": "status",
    "状态": "status",
    "现在": "status",
    "当前": "status",
    "np": "status",
    "nowplaying": "status",
    # 播放
    "play": "play",
    "播放": "play",
    "放歌": "play",
    "点歌": "play",
    "search": "search",
    "搜索": "search",
    "搜歌": "search",
    "找歌": "search",
    "playlist": "playlist",
    "歌单": "playlist",
    "album": "album",
    "专辑": "album",
    # 传输控制
    "pause": "pause",
    "暂停": "pause",
    "resume": "resume",
    "继续": "resume",
    "恢复": "resume",
    "toggle": "toggle",
    "切换": "toggle",
    "next": "next",
    "下一首": "next",
    "切歌": "next",
    "prev": "prev",
    "上一首": "prev",
    # 其他
    "seek": "seek",
    "跳转": "seek",
    "进度": "seek",
    "volume": "volume",
    "音量": "volume",
    "mode": "mode",
    "模式": "mode",
    "addnext": "addnext",
    "下一首播放": "addnext",
    "插队": "addnext",
    "clear": "clear",
    "清空": "clear",
    "清空队列": "clear",
    "start": "start",
    "启动": "start",
    "help": "help",
    "帮助": "help",
    "h": "help",
    "?": "help",
}

_ALL_SUBCOMMANDS = {
    "status",
    "play",
    "search",
    "playlist",
    "album",
    "pause",
    "resume",
    "toggle",
    "next",
    "prev",
    "seek",
    "volume",
    "mode",
    "addnext",
    "clear",
    "start",
    "help",
}

_TRANSPORT_OK = {
    "pause": "⏸️ 已暂停。",
    "resume": "▶️ 已继续播放。",
    "toggle": "⏯️ 已切换播放/暂停。",
    "next": "⏭️ 已切到下一首。",
    "prev": "⏮️ 已切到上一首。",
}

_TRANSPORT_LABEL = {
    "pause": "暂停",
    "resume": "继续播放",
    "toggle": "切换播放状态",
    "next": "下一首",
    "prev": "上一首",
}

_PLAYBACK_LABELS = {
    "playing": "播放中",
    "paused": "已暂停",
    "stopped": "已停止",
    "closed": "已关闭",
    "opened": "已打开",
    "changing": "切换中",
}

_MODE_LABELS = {
    "cycle": "列表循环",
    "single": "单曲循环",
    "random": "随机播放",
    "order": "顺序播放",
}

_MODE_ALIASES = {
    "cycle": "cycle",
    "single": "single",
    "random": "random",
    "order": "order",
    "循环": "cycle",
    "列表循环": "cycle",
    "单曲循环": "single",
    "随机": "random",
    "随机播放": "random",
    "顺序": "order",
    "顺序播放": "order",
}


def _decode_bytes(data: bytes) -> str:
    """Windows PowerShell 5.1 的输出优先按 UTF-8 解码，失败再回退 GB18030。"""
    if not data:
        return ""
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _extract_json(text: str) -> dict[str, Any] | None:
    """从可能混有搜索列表的 stdout 中取出最后一个 JSON 对象。

    - status 的 JSON 由 ConvertTo-Json 生成，可能是多行缩进格式；
    - 其他命令的 JSON 通常是单行压缩格式，前面可能夹杂放歌轮输出的搜索列表。
    """
    if not text:
        return None

    stripped = text.strip()
    try:
        whole = json.loads(stripped)
    except json.JSONDecodeError:
        whole = None
    if isinstance(whole, dict):
        return whole

    for line in reversed(stripped.splitlines()):
        candidate = line.strip()
        if not candidate.startswith("{"):
            continue
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj

    # 兜底：从后往前找最后一个可解析的 JSON 对象。
    decoder = json.JSONDecoder()
    for index in range(len(stripped) - 1, -1, -1):
        if stripped[index] != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(stripped[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _format_seconds(value: Any) -> str:
    try:
        total = int(round(float(value)))
    except (TypeError, ValueError):
        total = 0
    if total < 0:
        total = 0
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _shorten(text: str, limit: int = 900) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


_SEARCH_ID_RE = re.compile(r"\bid\s*=\s*(\d+)\s*$")


def _extract_search_candidates(text: str) -> list[tuple[str, str]]:
    """从放歌轮搜索输出中提取 (歌曲ID, 展示文本) 列表。"""
    candidates: list[tuple[str, str]] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        match = _SEARCH_ID_RE.search(line)
        if not match:
            continue
        label = line[: match.start()].strip()
        candidates.append((match.group(1), label))
    return candidates


class CloudMusicPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        # 同一时间只执行一条音乐指令，避免连续发送 orpheus 指令互相打断。
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ config
    def _cfg_str(self, key: str) -> str:
        value = self.config.get(key, "")
        return str(value).strip() if value is not None else ""

    def _cfg_bool(self, key: str, default: bool) -> bool:
        value = self.config.get(key, default)
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    def _timeout(self) -> float:
        try:
            timeout = float(self.config.get("timeout_seconds", DEFAULT_TIMEOUT))
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT
        if timeout <= 0:
            timeout = DEFAULT_TIMEOUT
        return timeout

    def _expand_path(self, raw: str) -> Path:
        return Path(os.path.expandvars(raw)).expanduser()

    def _resolve_cli_script(self) -> Path:
        raw = self._cfg_str("cli_path") or os.environ.get(
            "CLOUDMUSIC_CLI_PATH", ""
        ).strip()
        if not raw:
            # 如果把 cloudmusic-cli 一并放进了插件目录，也可以直接识别。
            for candidate in (
                Path(__file__).resolve().parent / "cloudmusic-cli" / "main.ps1",
            ):
                if candidate.is_file():
                    return candidate.resolve()
            raise CloudMusicError(
                "还没有配置 cloudmusic CLI 的路径。请打开 AstrBot 插件管理 → "
                "网易云桌面音乐控制 → 配置，把 cli_path 设为 cloudmusic-cli/main.ps1 "
                "的绝对路径。仓库自带的后端位于插件目录下的 "
                "cloudmusic-cli\\main.ps1，保持 cli_path 留空即可自动识别。"
            )

        path = self._expand_path(raw)
        if path.is_dir():
            path = path / "main.ps1"
        if not path.is_file():
            raise CloudMusicError(
                f"找不到 cloudmusic CLI 脚本：{path}。请检查插件配置里的 cli_path。"
            )
        return path.resolve()

    def _build_environment(self) -> dict[str, str]:
        env = os.environ.copy()

        wheel = self._cfg_str("wheel_script")
        if wheel:
            env["CLOUDMUSIC_WHEEL"] = str(self._expand_path(wheel).resolve())
        elif not env.get("CLOUDMUSIC_WHEEL", "").strip():
            # 留空时自动使用随插件内置的搜索脚本，不依赖任何外部放歌轮或本机绝对路径。
            bundled_search = (
                Path(__file__).resolve().parent
                / "cloudmusic-cli"
                / "search-netease.ps1"
            )
            if bundled_search.is_file():
                env["CLOUDMUSIC_WHEEL"] = str(bundled_search)

        client = self._cfg_str("client_path")
        if client:
            env["CLOUDMUSIC_EXE"] = str(self._expand_path(client).resolve())

        return env

    @staticmethod
    def _find_powershell() -> str:
        # SMTC 的 WinRT 接口需要 Windows PowerShell 5.1（powershell.exe），不是 pwsh。
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        bundled = (
            Path(system_root)
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
        if bundled.is_file():
            return str(bundled)
        found = shutil.which("powershell.exe")
        if found:
            return found
        raise CloudMusicError(
            "找不到 Windows PowerShell 5.1（powershell.exe）。"
            "SMTC 控制必须由 Windows PowerShell 5.1 执行。"
        )

    # ---------------------------------------------------------------- CLI call
    def _run_cli_sync(self, args: list[str], timeout: float) -> CliResult:
        if os.name != "nt":
            raise CloudMusicError(
                "这个插件只能在 Windows 上运行：它依赖 Windows 的 SMTC 媒体会话和 "
                "orpheus:// 协议来控制桌面端网易云音乐。"
            )

        script = self._resolve_cli_script()
        command = [
            self._find_powershell(),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            *[str(arg) for arg in args],
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        logger.debug(f"[CloudMusic] 执行 CLI: {args}")
        try:
            completed = subprocess.run(
                command,
                cwd=str(script.parent),
                env=self._build_environment(),
                capture_output=True,
                timeout=timeout,
                creationflags=creationflags,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CloudMusicError(
                f"CLI 执行超时（{timeout:g} 秒）：{' '.join(str(a) for a in args)}"
            ) from exc
        except FileNotFoundError as exc:
            raise CloudMusicError(f"无法启动 PowerShell 或脚本：{exc}") from exc
        except OSError as exc:
            raise CloudMusicError(f"调用 cloudmusic CLI 失败：{exc}") from exc

        stdout = _decode_bytes(completed.stdout)
        stderr = _decode_bytes(completed.stderr)
        data = _extract_json(stdout) or _extract_json(stderr)
        return CliResult(
            returncode=completed.returncode,
            stdout=stdout,
            stderr=stderr,
            data=data,
        )

    async def _run_cli(self, args: list[str]) -> CliResult:
        timeout = self._timeout()
        async with self._lock:
            return await asyncio.to_thread(self._run_cli_sync, args, timeout)

    async def _play_target(self, target: str) -> str:
        result = await self._run_cli(["play", target])
        return self._format_orpheus(result, "play", target)

    @staticmethod
    def _build_song_query(song_name: str = "", artist: str = "") -> str:
        song = " ".join(str(song_name or "").split())
        singer = " ".join(str(artist or "").split())
        song = song.strip("\"'“”‘’《》「」『』").strip()
        singer = singer.strip("\"'“”‘’《》「」『』").strip()
        if singer and song:
            if singer.casefold() in song.casefold():
                return song
            return f"{song} {singer}"
        return song or singer

    def _permission_error(self, event: AstrMessageEvent) -> str | None:
        if self._cfg_bool("admin_only", True) and not event.is_admin():
            return (
                "⛔ 这个功能仅 AstrBot 管理员可用。"
                "（可在插件配置里把 admin_only 设为 false 开放给其他人。）"
            )
        return None

    # --------------------------------------------------------------- formatting
    def _with_hint(self, message: str) -> str:
        if any(
            text in message
            for text in (
                "放歌轮",
                "搜索脚本",
                "CLOUDMUSIC_WHEEL",
                "play-netease",
                "search-netease",
            )
        ):
            message += (
                "\n提示：1.0.2 起插件已内置搜索脚本，wheel_script 留空即可；"
                "如果手动填写了 wheel_script，请检查路径是否正确。"
            )
        if "找不到客户端" in message:
            message += (
                "\n提示：请检查网易云客户端安装路径，"
                "必要时在插件配置里设置 client_path。"
            )
        return message

    def _failure_text(self, result: CliResult) -> str:
        if isinstance(result.data, dict):
            message = result.data.get("error") or result.data.get("message")
            if message:
                return f"❌ {self._with_hint(str(message).strip())}"

        detail = (result.stderr or result.stdout or "").strip()
        if detail:
            lines = [line for line in detail.splitlines() if line.strip()]
            snippet = _shorten("\n".join(lines[-6:]))
            return (
                f"❌ CLI 执行失败（退出码 {result.returncode}）：\n{snippet}"
            )
        return f"❌ CLI 执行失败（退出码 {result.returncode}），没有输出。"

    def _format_status(self, result: CliResult) -> str:
        data = result.data
        if not isinstance(data, dict):
            return self._failure_text(result)
        if not data.get("ok"):
            message = data.get("message") or data.get("error")
            if message:
                return f"⚠️ {message}"
            return "⚠️ 读取播放状态失败。"

        title = str(data.get("title") or "").strip()
        artist = str(data.get("artist") or "").strip()
        album = str(data.get("album") or "").strip()
        status = str(data.get("status") or "").strip()
        status_label = _PLAYBACK_LABELS.get(status.lower(), status or "未知")

        lines: list[str] = []
        if title:
            lines.append(f"🎵 《{title}》" + (f" - {artist}" if artist else ""))
        elif artist:
            lines.append(f"🎵 {artist}")
        else:
            lines.append("🎵 当前没有可识别的歌曲信息")
        if album:
            lines.append(f"💿 专辑：{album}")
        lines.append(f"⏯ 状态：{status_label}")
        if data.get("timeline") and data.get("durationSec") is not None:
            position = _format_seconds(data.get("positionSec") or 0)
            duration = _format_seconds(data.get("durationSec"))
            lines.append(f"⏱ 进度：{position} / {duration}")
        return "\n".join(lines)

    def _format_transport(self, result: CliResult, subcommand: str) -> str:
        data = result.data
        if not isinstance(data, dict):
            return self._failure_text(result)
        if data.get("error"):
            return f"❌ {self._with_hint(str(data['error']).strip())}"
        if data.get("ok"):
            return _TRANSPORT_OK[subcommand]
        label = _TRANSPORT_LABEL[subcommand]
        return (
            f"⚠️ {label}没有生效：网易云客户端没有接受这次请求"
            "（可能当前没有可播放的歌曲，或客户端状态不允许）。"
        )

    def _format_search(self, result: CliResult, keyword: str) -> str:
        data = result.data
        if isinstance(data, dict) and data.get("error"):
            return f"❌ {self._with_hint(str(data['error']).strip())}"

        output = (result.stdout or "").strip()
        if result.returncode == 0:
            if not output:
                return f"🔍 没有找到「{keyword}」相关的歌曲。"
            return f"🔍 搜索「{keyword}」：\n{_shorten(output)}"

        if "no result" in output.lower():
            return f"🔍 没有找到「{keyword}」相关的歌曲。"
        return self._failure_text(result)

    def _format_start(self, result: CliResult) -> str:
        data = result.data
        if not isinstance(data, dict):
            return self._failure_text(result)
        if not data.get("ok"):
            message = data.get("error") or data.get("message")
            if message:
                return f"❌ {self._with_hint(str(message).strip())}"
            return "❌ 启动网易云客户端失败。"
        if data.get("started"):
            return "🚀 已启动网易云客户端。"
        return "ℹ️ 网易云客户端已经在运行。"

    @staticmethod
    def _find_search_hit(stdout: str, song_id: Any) -> str | None:
        for candidate_id, label in reversed(_extract_search_candidates(stdout)):
            if candidate_id == str(song_id):
                return label
        return None

    def _format_orpheus(
        self, result: CliResult, action: str, argument: str
    ) -> str:
        data = result.data
        if not isinstance(data, dict):
            return self._failure_text(result)
        if not data.get("ok"):
            message = data.get("error") or data.get("message")
            if message:
                return f"❌ {self._with_hint(str(message).strip())}"
            return f"❌ 网易云没有接受「{action}」指令。"

        sent = data.get("sent")
        payload: dict[str, Any] = sent if isinstance(sent, dict) else {}

        if action == "play":
            song_id = payload.get("id") or argument
            if argument.isdigit():
                return f"🎵 已发送播放指令：歌曲 ID {song_id}。"
            hit = self._find_search_hit(result.stdout, song_id)
            if hit:
                return f"🎵 已点播：{hit}"
            return (
                f"🎵 已按「{argument}」搜索并发送播放指令"
                f"（歌曲 ID {song_id}）。"
            )

        if action == "playlist":
            return f"🎶 已发送播放歌单指令（歌单 ID：{argument}）。"

        if action == "album":
            return f"💿 已发送播放专辑指令（专辑 ID：{argument}）。"

        if action == "seek":
            if argument.startswith("+"):
                return f"⏩ 已发送快进 {argument[1:]} 秒指令。"
            if argument.startswith("-"):
                return f"⏪ 已发送后退 {argument[1:]} 秒指令。"
            return f"⏩ 已发送跳转到 {argument} 秒的指令。"

        if action == "volume":
            value = payload.get("value", argument)
            return f"🔊 已发送音量设置：{value}%。"

        if action == "mode":
            raw_mode = str(payload.get("value", argument)).lower()
            label = _MODE_LABELS.get(raw_mode, raw_mode)
            return f"🔁 已发送播放模式切换：{label}（{raw_mode}）。"

        if action == "addnext":
            ids = payload.get("value") or argument.split()
            ids_text = "、".join(str(item) for item in ids)
            return f"⏭️ 已添加到下一首播放：{ids_text}。"

        if action == "clear":
            return "🧹 已发送清空播放队列指令。"

        return f"✅ 已发送 {action} 指令。"

    # --------------------------------------------------------------- dispatch
    @staticmethod
    def _parse_invocation(message: str) -> tuple[str, str]:
        text = (message or "").strip()
        if not text:
            return "", ""

        parts = text.split(None, 1)
        head = parts[0].lstrip("/!！").lower()
        tail = parts[1].strip() if len(parts) > 1 else ""

        # /点歌 直接当作按歌名播放。
        if head == "点歌":
            return "play", tail

        if not tail:
            return "", ""

        sub_parts = tail.split(None, 1)
        raw_subcommand = sub_parts[0].lower()
        argument = sub_parts[1].strip() if len(sub_parts) > 1 else ""
        return _SUBCOMMAND_ALIASES.get(raw_subcommand, raw_subcommand), argument

    async def _handle(self, event: AstrMessageEvent) -> str:
        subcommand, argument = self._parse_invocation(event.get_message_str() or "")

        if not subcommand or subcommand == "help":
            return HELP_TEXT

        if subcommand not in _ALL_SUBCOMMANDS:
            return f"❓ 未知子命令「{subcommand}」。\n\n{HELP_TEXT}"

        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error

        if subcommand == "status":
            if argument:
                return "⚠️ 用法：/music status"
            result = await self._run_cli(["status"])
            return self._format_status(result)

        if subcommand in _TRANSPORT_OK:
            if argument:
                return f"⚠️ /music {subcommand} 不需要参数。"
            result = await self._run_cli([subcommand])
            return self._format_transport(result, subcommand)

        if subcommand == "start":
            if argument:
                return "⚠️ /music start 不需要参数。"
            result = await self._run_cli(["start"])
            return self._format_start(result)

        if subcommand == "search":
            keyword = " ".join(argument.split())
            if not keyword:
                return "⚠️ 用法：/music search <关键词>"
            result = await self._run_cli(["search", keyword])
            return self._format_search(result, keyword)

        if subcommand == "play":
            target = " ".join(argument.split())
            if not target:
                return "⚠️ 用法：/music play <歌曲ID|歌名>，或 /点歌 <歌名>"
            return await self._play_target(target)

        if subcommand in ("playlist", "album"):
            name = "歌单" if subcommand == "playlist" else "专辑"
            target = argument.strip()
            if not target:
                return f"⚠️ 用法：/music {subcommand} <{name}ID>"
            if not target.isdigit():
                return f"⚠️ {name} ID 必须是纯数字，例如 /music {subcommand} 123456789"
            result = await self._run_cli([subcommand, target])
            return self._format_orpheus(result, subcommand, target)

        if subcommand == "seek":
            if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", argument):
                return "⚠️ 用法：/music seek <秒数>，例如 30、+10、-10"
            result = await self._run_cli(["seek", argument])
            return self._format_orpheus(result, "seek", argument)

        if subcommand == "volume":
            if not re.fullmatch(r"\d+(?:\.\d+)?", argument):
                return "⚠️ 用法：/music volume <0-100>"
            try:
                volume = float(argument)
            except ValueError:
                return "⚠️ 用法：/music volume <0-100>"
            if not 0 <= volume <= 100:
                return "⚠️ 音量必须在 0 到 100 之间。"
            result = await self._run_cli(["volume", argument])
            return self._format_orpheus(result, "volume", argument)

        if subcommand == "mode":
            mode = _MODE_ALIASES.get(argument.strip().lower())
            if mode is None:
                return (
                    "⚠️ 用法：/music mode <cycle|single|random|order>\n"
                    "cycle=列表循环，single=单曲循环，random=随机播放，order=顺序播放"
                )
            result = await self._run_cli(["mode", mode])
            return self._format_orpheus(result, "mode", mode)

        if subcommand == "addnext":
            ids = argument.split()
            if not ids:
                return "⚠️ 用法：/music addnext <歌曲ID> [歌曲ID ...]"
            if not all(re.fullmatch(r"\d+", item) for item in ids):
                return "⚠️ 歌曲 ID 必须是纯数字（可以一次给多个，用空格隔开）。"
            result = await self._run_cli(["addnext", *ids])
            return self._format_orpheus(result, "addnext", " ".join(ids))

        if subcommand == "clear":
            if argument:
                return "⚠️ /music clear 不需要参数。"
            result = await self._run_cli(["clear"])
            return self._format_orpheus(result, "clear", "")

        return HELP_TEXT

    @filter.command("music", alias={"音乐", "点歌"})
    async def music(self, event: AstrMessageEvent):
        """网易云桌面端控制台：/music help 查看用法（需要 Windows 上的网易云客户端）。"""
        try:
            reply = await self._handle(event)
        except CloudMusicError as exc:
            reply = f"❌ {exc}"
        except Exception as exc:  # noqa: BLE001 - 指令处理器不能把异常抛给消息管线
            logger.exception("[CloudMusic] 处理指令时发生未预期错误")
            reply = f"❌ 插件内部错误：{type(exc).__name__}: {exc}"
        yield event.plain_result(reply)

    # ----------------------------------------------------------- LLM function tool
    @filter.llm_tool(name="netease_play_song")
    async def play_song_tool(
        self,
        event: AstrMessageEvent,
        song_name: str = "",
        artist: str = "",
        index: int = 1,
    ) -> str:
        """点歌：用网易云音乐桌面客户端播放用户想听的歌曲。

        当用户用自然语言明确表达想听、播放、放一首、来首、点歌等请求时调用。
        不要用于询问当前播放状态、歌词或歌曲信息。本工具会立即播放歌曲，
        并替换当前播放队列。调用成功后请用简短自然的语言告诉用户正在播放什么；
        失败时如实告知错误原因。

        Args:
            song_name(string): 歌曲名或搜索关键词，例如“晴天”；也可以传纯数字的网易云歌曲 ID。不知道歌名时可留空并填写 artist。
            artist(string): 歌手名（可选），例如“周杰伦”。
            index(int): 选择搜索结果的第几条，从 1 开始，默认 1。用户指定“第二首”等时使用。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error

        query = self._build_song_query(song_name, artist)
        if not query:
            return "点歌失败：缺少歌曲名或歌手名。"

        try:
            choice = int(index)
        except (TypeError, ValueError):
            return "点歌失败：index 必须是大于等于 1 的整数。"
        if choice < 1:
            return "点歌失败：index 必须是大于等于 1 的整数。"

        try:
            if choice == 1:
                return await self._play_target(query)

            search_result = await self._run_cli(["search", query])
            candidates = _extract_search_candidates(search_result.stdout)
            if not candidates:
                formatted = self._format_search(search_result, query)
                return f"点歌失败：没有找到可播放的搜索结果。\n{formatted}"
            if choice > len(candidates):
                return (
                    f"点歌失败：搜索「{query}」只得到 {len(candidates)} 条候选，"
                    f"没有第 {choice} 条。\n{self._format_search(search_result, query)}"
                )

            song_id, label = candidates[choice - 1]
            result = await self._run_cli(["play", song_id])
            data = result.data
            if not isinstance(data, dict) or not data.get("ok"):
                return self._format_orpheus(result, "play", song_id)
            if label:
                return f"🎵 已点播：{label}"
            return self._format_orpheus(result, "play", song_id)
        except CloudMusicError as exc:
            return f"点歌失败：{exc}"
        except Exception as exc:  # noqa: BLE001 - 工具错误返回给模型，避免整轮执行失败
            logger.exception("[CloudMusic] LLM 点歌工具执行失败")
            return f"点歌失败：插件内部错误（{type(exc).__name__}: {exc}）"
