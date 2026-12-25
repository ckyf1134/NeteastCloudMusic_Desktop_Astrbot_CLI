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
    "继续播放": "resume",
    "恢复播放": "resume",
    "toggle": "toggle",
    "切换": "toggle",
    "切换播放/暂停": "toggle",
    "切换播放暂停": "toggle",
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
_NUMERIC_ID_RE = re.compile(r"[0-9]{1,20}")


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

    async def _set_volume(self, volume: float) -> str:
        if float(volume).is_integer():
            argument = str(int(volume))
        else:
            argument = format(float(volume), "f").rstrip("0").rstrip(".")
        result = await self._run_cli(["volume", argument])
        return self._format_orpheus(result, "volume", argument)

    async def _get_status(self) -> str:
        return self._format_status(await self._run_cli(["status"]))

    async def _transport(self, action: str) -> str:
        return self._format_transport(await self._run_cli([action]), action)

    async def _start_client(self) -> str:
        return self._format_start(await self._run_cli(["start"]))

    async def _search_songs(self, keyword: object) -> str:
        keyword_text = " ".join(str(keyword or "").split())
        if not keyword_text:
            return "⚠️ 用法：/music search <关键词>"
        result = await self._run_cli(["search", keyword_text])
        return self._format_search(result, keyword_text)

    async def _play_collection(self, subcommand: str, target: object) -> str:
        name = "歌单" if subcommand == "playlist" else "专辑"
        target_text = str(target or "").strip()
        if not target_text:
            return f"⚠️ 用法：/music {subcommand} <{name}ID>"
        if not _NUMERIC_ID_RE.fullmatch(target_text):
            return f"⚠️ {name} ID 必须是纯数字，例如 /music {subcommand} 123456789"
        result = await self._run_cli([subcommand, target_text])
        return self._format_orpheus(result, subcommand, target_text)

    async def _seek(self, seconds: object) -> str:
        argument = str(seconds if seconds is not None else "").strip()
        if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", argument):
            return "⚠️ 用法：/music seek <秒数>，例如 30、+10、-10"
        result = await self._run_cli(["seek", argument])
        return self._format_orpheus(result, "seek", argument)

    async def _set_play_mode(self, mode: object) -> str:
        canonical = _MODE_ALIASES.get(str(mode or "").strip().lower())
        if canonical is None:
            return (
                "⚠️ 用法：/music mode <cycle|single|random|order>\n"
                "cycle=列表循环，single=单曲循环，random=随机播放，order=顺序播放"
            )
        result = await self._run_cli(["mode", canonical])
        return self._format_orpheus(result, "mode", canonical)

    async def _add_next(self, ids: list[str]) -> str:
        if not ids:
            return "⚠️ 用法：/music addnext <歌曲ID> [歌曲ID ...]"
        if not all(_NUMERIC_ID_RE.fullmatch(item) for item in ids):
            return "⚠️ 歌曲 ID 必须是纯数字（可以一次给多个，用空格隔开）。"
        result = await self._run_cli(["addnext", *ids])
        return self._format_orpheus(result, "addnext", " ".join(ids))

    async def _clear_queue(self) -> str:
        return self._format_orpheus(await self._run_cli(["clear"]), "clear", "")

    async def _run_tool_safely(self, label: str, operation) -> str:
        try:
            return await operation()
        except CloudMusicError as exc:
            return f"{label}失败：{exc}"
        except Exception as exc:  # noqa: BLE001 - 工具错误返回给模型，避免整轮执行失败
            logger.exception("[CloudMusic] LLM %s 工具执行失败", label)
            return f"{label}失败：插件内部错误（{type(exc).__name__}: {exc}）"

    @staticmethod
    def _coerce_song_ids(value: object) -> list[str]:
        if isinstance(value, str):
            parts = re.split(r"[\s,，、]+", value.strip())
        elif isinstance(value, (list, tuple, set)):
            parts = [str(item).strip() for item in value]
        elif isinstance(value, int) and not isinstance(value, bool):
            parts = [str(value)]
        elif isinstance(value, float):
            parts = [str(int(value)) if value.is_integer() else str(value)]
        else:
            parts = []
        return [part for part in parts if part]

    @staticmethod
    def _confirm_flag(value: object) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"true", "1", "yes", "是", "确认"}
        return False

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
                "若环境变量 CLOUDMUSIC_WHEEL 指向旧路径，也请清除它。"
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
            return await self._get_status()

        if subcommand in _TRANSPORT_OK:
            if argument:
                return f"⚠️ /music {subcommand} 不需要参数。"
            return await self._transport(subcommand)

        if subcommand == "start":
            if argument:
                return "⚠️ /music start 不需要参数。"
            return await self._start_client()

        if subcommand == "search":
            return await self._search_songs(argument)

        if subcommand == "play":
            target = " ".join(argument.split())
            if not target:
                return "⚠️ 用法：/music play <歌曲ID|歌名>，或 /点歌 <歌名>"
            return await self._play_target(target)

        if subcommand in ("playlist", "album"):
            return await self._play_collection(subcommand, argument)

        if subcommand == "seek":
            return await self._seek(argument)

        if subcommand == "volume":
            if not re.fullmatch(r"\d+(?:\.\d+)?", argument):
                return "⚠️ 用法：/music volume <0-100>"
            try:
                volume = float(argument)
            except ValueError:
                return "⚠️ 用法：/music volume <0-100>"
            if not 0 <= volume <= 100:
                return "⚠️ 音量必须在 0 到 100 之间。"
            return await self._set_volume(volume)

        if subcommand == "mode":
            return await self._set_play_mode(argument)

        if subcommand == "addnext":
            return await self._add_next(argument.split())

        if subcommand == "clear":
            if argument:
                return "⚠️ /music clear 不需要参数。"
            return await self._clear_queue()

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
        不要用于询问当前播放状态、歌词或歌曲信息。用户只说“继续播放 / 暂停 /
        上一首 / 下一首 / 切歌”而没有指定歌曲时，不要调用本工具，应使用
        netease_control_playback；只想把歌加到待播队列（“下一首播放 / 插队”）时，
        先用 netease_search_songs 查歌曲 ID 再调用 netease_add_to_queue；
        歌单或专辑请用 netease_play_playlist / netease_play_album。
        本工具会立即播放歌曲并替换当前播放队列。调用成功后请用简短自然的语言
        告诉用户正在播放什么；失败时如实告知错误原因。

        Args:
            song_name(string): 歌曲名或搜索关键词，例如“晴天”；也可以传纯数字的网易云歌曲 ID（仅当用户明确给出 ID；歌名本身是纯数字时请同时传 artist，或先搜索出 ID）。不知道歌名时可留空并填写 artist。
            artist(string): 歌手名（可选），例如“周杰伦”。
            index(int): 选择搜索结果的第几条，从 1 开始，默认 1。用户指定“第二首”等时使用。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error

        query = self._build_song_query(song_name, artist)
        if not query:
            return "点歌失败：缺少歌曲名或歌手名。"

        if isinstance(index, bool):
            return "点歌失败：index 必须是大于等于 1 的整数。"
        try:
            numeric_index = float(index)
        except (TypeError, ValueError, OverflowError):
            return "点歌失败：index 必须是大于等于 1 的整数。"
        if not numeric_index.is_integer() or numeric_index < 1:
            return "点歌失败：index 必须是大于等于 1 的整数。"
        choice = int(numeric_index)

        try:
            if choice == 1:
                return await self._play_target(query)

            search_result = await self._run_cli(["search", query])
            candidates = _extract_search_candidates(search_result.stdout)
            if not candidates:
                formatted = self._format_search(search_result, query)
                if formatted.startswith("🔍"):
                    return f"点歌失败：没有找到可播放的搜索结果。\n{formatted}"
                return f"点歌失败：{formatted}"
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

    @filter.llm_tool(name="netease_set_volume")
    async def set_volume_tool(
        self,
        event: AstrMessageEvent,
        volume: float | None = None,
    ) -> str:
        """调整网易云音乐桌面客户端的应用内音量。

        当用户用自然语言明确要求把音量调成某个数值时调用，例如“音量调到 50%”
        “把网易云声音设为 30”。仅支持 0 到 100 的绝对值；如果用户只说“调大一点 /
        调小一点”而没有给出数值，先询问用户想要的具体百分比，不要猜测。
        调用成功后简短告知用户音量已设置的值；失败时如实说明原因。

        Args:
            volume(number): 目标音量百分比，0 到 100 的数字，例如 50。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error

        raw = str(volume).strip().rstrip("%％").strip() if volume is not None else ""
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return "设置音量失败：请提供 0 到 100 的数字，例如 50。"
        if not 0 <= value <= 100:
            return "设置音量失败：音量必须在 0 到 100 之间。"

        try:
            return await self._set_volume(value)
        except CloudMusicError as exc:
            return f"设置音量失败：{exc}"
        except Exception as exc:  # noqa: BLE001 - 工具错误返回给模型，避免整轮执行失败
            logger.exception("[CloudMusic] LLM 设置音量工具执行失败")
            return f"设置音量失败：插件内部错误（{type(exc).__name__}: {exc}）"

    @filter.llm_tool(name="netease_get_status")
    async def get_status_tool(self, event: AstrMessageEvent) -> str:
        """查询网易云音乐桌面客户端当前播放的歌曲、歌手、专辑、播放状态和进度。

        当用户询问“现在放的是什么歌”“是谁唱的”“音乐暂停了吗”“播放到哪了”等
        当前播放信息时调用。只查询信息，不改变播放状态。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error
        return await self._run_tool_safely("查询播放状态", self._get_status)

    @filter.llm_tool(name="netease_search_songs")
    async def search_songs_tool(
        self, event: AstrMessageEvent, keyword: str = ""
    ) -> str:
        """搜索网易云音乐歌曲候选，返回编号、歌名、歌手和歌曲 ID（只搜索，不播放）。

        当用户让你找歌、想确认某首歌的歌曲 ID，或点歌前想先看候选列表时调用。
        已经确定要听哪首歌时可以直接调用 netease_play_song。
        搜索结果可能包含翻唱或排序不理想，需要时让用户从候选中选择。

        Args:
            keyword(string): 搜索关键词，例如“周杰伦 晴天”。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error
        return await self._run_tool_safely(
            "搜索歌曲", lambda: self._search_songs(keyword)
        )

    @filter.llm_tool(name="netease_play_playlist")
    async def play_playlist_tool(
        self, event: AstrMessageEvent, playlist_id: str = ""
    ) -> str:
        """播放指定数字 ID 的网易云音乐歌单（会替换当前播放队列）。

        当用户明确要求播放某个歌单并提供歌单 ID 时调用。只支持纯数字 ID；
        用户只给出名称或没有提供 ID 时不要猜测或编造 ID，应说明需要数字歌单 ID。
        歌单 ID 与专辑 ID 不通用。

        Args:
            playlist_id(string): 纯数字的网易云歌单 ID。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error
        return await self._run_tool_safely(
            "播放歌单", lambda: self._play_collection("playlist", playlist_id)
        )

    @filter.llm_tool(name="netease_play_album")
    async def play_album_tool(
        self, event: AstrMessageEvent, album_id: str = ""
    ) -> str:
        """播放指定数字 ID 的网易云音乐专辑（会替换当前播放队列）。

        当用户明确要求播放某个专辑并提供专辑 ID 时调用。只支持纯数字 ID；
        用户只给出名称或没有提供 ID 时不要猜测或编造 ID，应说明需要数字专辑 ID。
        专辑 ID 与歌单 ID 不通用。

        Args:
            album_id(string): 纯数字的网易云专辑 ID。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error
        return await self._run_tool_safely(
            "播放专辑", lambda: self._play_collection("album", album_id)
        )

    @filter.llm_tool(name="netease_control_playback")
    async def control_playback_tool(
        self, event: AstrMessageEvent, action: str = ""
    ) -> str:
        """控制网易云音乐的播放状态：暂停、继续播放、切换播放/暂停、下一首、上一首。

        当用户要求暂停音乐、继续播放、切到下一首或上一首、切换播放暂停时调用。
        不要用于播放指定歌曲、调节音量或跳转进度；那些操作有各自的工具。
        resume 只用于继续播放当前暂停的歌曲，不是点新歌；next 是切到下一首，
        不是把某首歌加入“下一首播放”（后者用 netease_add_to_queue）。

        Args:
            action(string): 操作名称，只能是 pause（暂停）、resume（继续播放）、toggle（切换播放/暂停）、next（下一首）或 prev（上一首）。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error

        raw_action = str(action or "").strip().lower()
        canonical = _SUBCOMMAND_ALIASES.get(raw_action, raw_action)
        if canonical not in _TRANSPORT_OK:
            return (
                "控制播放失败：action 必须是 pause、resume、toggle、next、prev 之一；"
                "要播放新歌请用 netease_play_song。"
            )
        return await self._run_tool_safely(
            "控制播放", lambda: self._transport(canonical)
        )

    @filter.llm_tool(name="netease_seek")
    async def seek_tool(
        self, event: AstrMessageEvent, seconds: str = ""
    ) -> str:
        """跳转网易云音乐的播放进度。

        当用户要求跳到某个时间点，或快进、后退若干秒时调用。
        只接受秒数（不支持 mm:ss）；用户没有给出明确秒数时先询问，不要猜测。
        快进/后退必须带 +/- 号；调用成功只代表已发送跳转指令，不能确认客户端一定生效。

        Args:
            seconds(string): 目标位置。绝对秒数如 "90"；相对秒数需带符号，如 "+10" 表示快进 10 秒、"-10" 表示后退 10 秒。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error
        return await self._run_tool_safely(
            "跳转进度", lambda: self._seek(seconds)
        )

    @filter.llm_tool(name="netease_set_play_mode")
    async def set_play_mode_tool(
        self, event: AstrMessageEvent, mode: str = ""
    ) -> str:
        """设置网易云音乐的播放模式。

        当用户要求切换列表循环、单曲循环、随机播放或顺序播放时调用。
        只设置后续播放模式，不会立即点歌或切歌；用户说“随机放一首 / 随便来首歌”
        时应使用 netease_play_song。

        Args:
            mode(string): cycle（列表循环）、single（单曲循环）、random（随机播放）或 order（顺序播放）。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error
        return await self._run_tool_safely(
            "切换播放模式", lambda: self._set_play_mode(mode)
        )

    @filter.llm_tool(name="netease_add_to_queue")
    async def add_to_queue_tool(
        self,
        event: AstrMessageEvent,
        song_ids: list[str] | str | None = None,
    ) -> str:
        """把一首或多首歌曲添加到“下一首播放”队列（不会立即切歌，也不会替换当前播放队列）。

        当用户明确要求把歌曲加到下一首播放时调用。需要先得到数字歌曲 ID；
        如果用户只说了歌名，可以先用 netease_search_songs 搜索出歌曲 ID。
        如果用户只说“下一首 / 切歌 / 跳过”，不要用本工具，用 netease_control_playback(action="next")。
        不要直接把歌名当歌曲 ID 传入。

        Args:
            song_ids(array[string]): 一个或多个纯数字的网易云歌曲 ID，例如 ["186016"]。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error

        ids = self._coerce_song_ids(song_ids)
        if not ids:
            return "添加到下一首失败：请提供至少一个纯数字歌曲 ID。"
        if not all(_NUMERIC_ID_RE.fullmatch(item) for item in ids):
            return "添加到下一首失败：歌曲 ID 必须是纯数字；请先用 netease_search_songs 搜索歌曲 ID，不要传歌名。"
        return await self._run_tool_safely(
            "添加到下一首", lambda: self._add_next(ids)
        )

    @filter.llm_tool(name="netease_clear_queue")
    async def clear_queue_tool(
        self, event: AstrMessageEvent, confirm: bool = False
    ) -> str:
        """清空网易云音乐当前的播放队列（破坏性操作）。

        ⚠️ 会移除当前播放队列中的待播歌曲，不是停止播放、暂停或切歌的替代品，
        也不会删除歌单、收藏或下载。仅当用户明确要求清空“播放队列 / 待播列表”时调用；
        如果用户说“清空歌单 / 清空列表 / 删除歌单”，先确认他指的不是歌单。
        首次调用必须省略 confirm 或传 false：工具只返回确认提示，不会清空队列；
        必须把提示转告用户并在用户明确同意后，才可再次调用并传 confirm=true。
        不确定用户是否已确认时不要传 confirm=true。

        Args:
            confirm(boolean): 用户是否已明确确认要清空播放队列；默认 false，只返回确认提示、不执行清空。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error
        if not self._confirm_flag(confirm):
            return (
                "⚠️ 尚未清空播放队列：这是破坏性操作，会移除当前播放队列中的待播歌曲。"
                "请先向用户说明并询问是否确认清空；只有用户明确同意后，"
                "才可再次调用本工具并传 confirm=true。"
            )
        return await self._run_tool_safely("清空播放队列", self._clear_queue)

    @filter.llm_tool(name="netease_start_client")
    async def start_client_tool(self, event: AstrMessageEvent) -> str:
        """启动网易云音乐 Windows 桌面客户端。

        当用户要求打开或启动网易云音乐、且客户端可能尚未运行时调用；
        如果客户端已经在运行，CLI 会提示正在运行。本工具只负责启动客户端，
        不会开始播放歌曲；启动后用户想听歌，再调用 netease_play_song。
        """
        permission_error = self._permission_error(event)
        if permission_error:
            return permission_error
        return await self._run_tool_safely("启动网易云客户端", self._start_client)

    @filter.llm_tool(name="netease_music_help")
    async def music_help_tool(self, event: AstrMessageEvent) -> str:
        """查看网易云桌面音乐控制插件支持的全部操作的说明。

        当用户询问这个音乐插件有哪些功能或指令怎么用时调用。
        """
        return HELP_TEXT
