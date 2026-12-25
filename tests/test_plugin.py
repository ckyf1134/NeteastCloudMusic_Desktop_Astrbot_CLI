"""CloudMusic AstrBot 插件的单元测试（使用 AstrBot 自带 Python 运行）。

    cd astrbot_plugin_cloudmusic
    python -m unittest discover -s tests -v

设置环境变量 CLOUDMUSIC_LIVE_TEST=1 后会额外执行只读的 status 集成测试
（默认使用仓库自带的 cloudmusic-cli/main.ps1，可用 CLOUDMUSIC_TEST_CLI 覆盖）；
不会执行播放/暂停等会改变音乐状态的命令。
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN_DIR = Path(__file__).resolve().parent.parent
MAIN_PATH = PLUGIN_DIR / "main.py"

# 导入 AstrBot 会按其默认数据目录在当前工作目录下生成 data/。
# 测试时切到一个临时目录，避免污染源码目录或被安装的插件目录。
os.chdir(tempfile.mkdtemp(prefix="cloudmusic-plugin-tests-"))


def load_plugin_module():
    """按 AstrBot 的模块名载入插件，并放进 sys.modules 供 dataclass 使用。"""
    module_name = "astrbot_plugin_cloudmusic.main"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, MAIN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


m = load_plugin_module()


class FakeEvent:
    def __init__(self, text: str, admin: bool = True):
        self.message_str = text
        self.admin = admin
        self.replies: list[str] = []

    def get_message_str(self) -> str:
        return self.message_str

    def is_admin(self) -> bool:
        return self.admin

    def plain_result(self, text: str) -> str:
        self.replies.append(text)
        return text


async def run_handler(plugin, text: str, admin: bool = True):
    event = FakeEvent(text, admin)
    results = []
    async for item in plugin.music(event):
        results.append(item)
    return results, event


def make_plugin(config: dict | None = None):
    cfg = {
        "admin_only": False,
        "cli_path": "",
        "wheel_script": "",
        "client_path": "",
        "timeout_seconds": 60,
    }
    if config:
        cfg.update(config)
    return m.CloudMusicPlugin(None, cfg)


class HelperTests(unittest.TestCase):
    def test_extract_pretty_status_json(self):
        text = """{
    "ok":  true,
    "title":  "晴天",
    "positionSec":  65.2
}
"""
        data = m._extract_json(text)
        self.assertEqual(data["title"], "晴天")
        self.assertTrue(data["ok"])

    def test_extract_json_after_search_lines(self):
        text = (
            "[1] 晴天  -  周杰伦  (4:29)  id=186016\n"
            '{"ok":true,"sent":{"type":"song","id":186016,"cmd":"play"}}\n'
        )
        data = m._extract_json(text)
        self.assertEqual(data["sent"]["id"], 186016)

    def test_extract_json_without_json(self):
        self.assertIsNone(m._extract_json("[1] 晴天  id=186016\n"))
        self.assertIsNone(m._extract_json(""))
        self.assertIsNone(m._extract_json("[]"))

    def test_decode_gbk_fallback(self):
        self.assertEqual(m._decode_bytes("没有会话".encode("gbk")), "没有会话")
        self.assertEqual(m._decode_bytes("没有会话".encode("utf-8")), "没有会话")

    def test_format_seconds(self):
        self.assertEqual(m._format_seconds(0), "0:00")
        self.assertEqual(m._format_seconds(65.2), "1:05")
        self.assertEqual(m._format_seconds(3661), "1:01:01")
        self.assertEqual(m._format_seconds(None), "0:00")

    def test_parse_invocations(self):
        self.assertEqual(m.CloudMusicPlugin._parse_invocation("music status"), ("status", ""))
        self.assertEqual(
            m.CloudMusicPlugin._parse_invocation("music play 周杰伦 晴天"),
            ("play", "周杰伦 晴天"),
        )
        self.assertEqual(
            m.CloudMusicPlugin._parse_invocation("音乐 搜索 林俊杰 江南"),
            ("search", "林俊杰 江南"),
        )
        self.assertEqual(
            m.CloudMusicPlugin._parse_invocation("点歌 周杰伦 晴天"), ("play", "周杰伦 晴天")
        )
        self.assertEqual(
            m.CloudMusicPlugin._parse_invocation("music 音量 60"), ("volume", "60")
        )
        self.assertEqual(m.CloudMusicPlugin._parse_invocation("music help"), ("help", ""))
        self.assertEqual(m.CloudMusicPlugin._parse_invocation("music"), ("", ""))
        self.assertEqual(m.CloudMusicPlugin._parse_invocation("/music pause"), ("pause", ""))

    def test_find_search_hit(self):
        stdout = (
            "[1] 晴天  -  周杰伦  (4:29)  id=186016\n"
            "[2] 晴天  -  其他  (3:00)  id=999\n"
            '{"ok":true,"sent":{"id":186016}}\n'
        )
        self.assertEqual(
            m.CloudMusicPlugin._find_search_hit(stdout, 186016),
            "[1] 晴天  -  周杰伦  (4:29)",
        )
        self.assertIsNone(m.CloudMusicPlugin._find_search_hit(stdout, 123))

    def test_extract_search_candidates(self):
        stdout = (
            "[1] 晴天  -  周杰伦  (4:29)  id=186016\n"
            "[2] 江南  -  林俊杰  (4:27)  id=108914\n"
            "[3] 没有 ID 的噪声行\n"
        )
        self.assertEqual(
            m._extract_search_candidates(stdout),
            [
                ("186016", "[1] 晴天  -  周杰伦  (4:29)"),
                ("108914", "[2] 江南  -  林俊杰  (4:27)"),
            ],
        )

    def test_build_song_query(self):
        build = m.CloudMusicPlugin._build_song_query
        self.assertEqual(build("《晴天》", "周杰伦"), "晴天 周杰伦")
        self.assertEqual(build("周杰伦 晴天", "周杰伦"), "周杰伦 晴天")
        self.assertEqual(build("", "周杰伦"), "周杰伦")
        self.assertEqual(build("  晴天  ", ""), "晴天")
        self.assertEqual(build("", ""), "")


class FormattingTests(unittest.TestCase):
    def format_status(self, data):
        plugin = make_plugin()
        result = m.CliResult(returncode=0, stdout="{}", stderr="", data=data)
        return plugin._format_status(result)

    def test_status_playing_with_timeline(self):
        text = self.format_status(
            {
                "ok": True,
                "title": "晴天",
                "artist": "周杰伦",
                "album": "叶惠美",
                "status": "Playing",
                "timeline": True,
                "positionSec": 65.2,
                "durationSec": 269.0,
            }
        )
        self.assertIn("《晴天》 - 周杰伦", text)
        self.assertIn("专辑：叶惠美", text)
        self.assertIn("状态：播放中", text)
        self.assertIn("进度：1:05 / 4:29", text)

    def test_status_without_timeline(self):
        text = self.format_status(
            {
                "ok": True,
                "title": "晴天",
                "artist": "周杰伦",
                "album": "",
                "status": "Paused",
                "timeline": False,
                "positionSec": None,
                "durationSec": None,
            }
        )
        self.assertIn("状态：已暂停", text)
        self.assertNotIn("进度", text)
        self.assertNotIn("专辑", text)

    def test_status_no_session(self):
        text = self.format_status(
            {"ok": False, "session": False, "message": "没有发现网易云桌面端的 Windows 媒体会话"}
        )
        self.assertIn("没有发现网易云桌面端", text)

    def test_transport(self):
        plugin = make_plugin()
        ok = m.CliResult(0, "", "", {"ok": True, "action": "pause"})
        self.assertEqual(plugin._format_transport(ok, "pause"), "⏸️ 已暂停。")
        failed = m.CliResult(1, "", "", {"ok": False, "action": "pause"})
        self.assertIn("没有生效", plugin._format_transport(failed, "pause"))
        error = m.CliResult(
            1, "", "", {"ok": False, "error": "没有发现网易云桌面端的媒体会话。"}
        )
        self.assertIn("没有发现", plugin._format_transport(error, "pause"))

    def test_start_format_variants(self):
        plugin = make_plugin()
        started = m.CliResult(0, "", "", {"ok": True, "started": True})
        running = m.CliResult(0, "", "", {"ok": True, "started": False})
        missing = m.CliResult(
            1, "", "", {"ok": False, "error": "找不到客户端: C:\\missing\\cloudmusic.exe"}
        )
        self.assertIn("已启动", plugin._format_start(started))
        self.assertIn("已经在运行", plugin._format_start(running))
        self.assertIn("client_path", plugin._format_start(missing))

    def test_orpheus_play_by_name_shows_hit(self):
        plugin = make_plugin()
        stdout = (
            "[1] 晴天  -  周杰伦  (4:29)  id=186016\n"
            '{"ok":true,"sent":{"type":"song","id":186016,"cmd":"play"}}\n'
        )
        result = m.CliResult(
            0, stdout, "", m._extract_json(stdout)
        )
        text = plugin._format_orpheus(result, "play", "晴天")
        self.assertIn("已点播", text)
        self.assertIn("晴天", text)
        self.assertIn("周杰伦", text)

    def test_orpheus_error(self):
        plugin = make_plugin()
        result = m.CliResult(
            1, "", "", {"ok": False, "error": "找不到放歌轮的搜索脚本: X"}
        )
        text = plugin._format_orpheus(result, "play", "晴天")
        self.assertIn("放歌轮", text)
        self.assertIn("wheel_script", text)

    def test_orpheus_success_variants(self):
        plugin = make_plugin()
        result = m.CliResult(0, "", "", {"ok": True, "sent": {"cmd": "volume", "value": 60}})
        self.assertIn("60%", plugin._format_orpheus(result, "volume", "60"))
        result = m.CliResult(0, "", "", {"ok": True, "sent": {"cmd": "mode", "value": "random"}})
        self.assertIn("随机播放", plugin._format_orpheus(result, "mode", "random"))
        result = m.CliResult(0, "", "", {"ok": True, "sent": {"cmd": "playingList", "type": "addToNext", "value": [1, 2]}})
        self.assertIn("1、2", plugin._format_orpheus(result, "addnext", "1 2"))

    def test_failure_text_nonzero_without_json(self):
        plugin = make_plugin()
        result = m.CliResult(1, "", "something failed\ndetails", None)
        text = plugin._failure_text(result)
        self.assertIn("退出码 1", text)
        self.assertIn("something failed", text)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_help_does_not_touch_cli(self):
        plugin = make_plugin()
        results, event = await run_handler(plugin, "music help")
        self.assertEqual(results, [m.HELP_TEXT])

    async def test_bare_music_shows_help(self):
        plugin = make_plugin()
        results, _ = await run_handler(plugin, "music")
        self.assertEqual(results, [m.HELP_TEXT])

    async def test_unknown_subcommand(self):
        plugin = make_plugin()
        results, _ = await run_handler(plugin, "music whatever")
        self.assertIn("未知子命令", results[0])

    async def test_admin_only_blocks_non_admin(self):
        plugin = make_plugin({"admin_only": True})
        results, _ = await run_handler(plugin, "music pause", admin=False)
        self.assertIn("仅 AstrBot 管理员", results[0])

    async def test_help_is_visible_to_non_admin(self):
        plugin = make_plugin({"admin_only": True})
        results, _ = await run_handler(plugin, "music help", admin=False)
        self.assertEqual(results, [m.HELP_TEXT])

    async def test_arg_validation_without_spawning_cli(self):
        plugin = make_plugin()
        cases = {
            "music play": "用法",
            "music playlist abc": "纯数字",
            "music album": "用法",
            "music seek abc": "用法",
            "music volume 101": "0 到 100",
            "music volume abc": "用法",
            "music mode nope": "用法",
            "music addnext": "用法",
            "music addnext 1 abc": "纯数字",
            "music search": "用法",
            "music status extra": "用法",
            "music pause extra": "不需要参数",
        }
        for text, expected in cases.items():
            results, _ = await run_handler(plugin, text)
            self.assertIn(expected, results[0], msg=text)

    async def test_diansong_alias_routes_to_play(self):
        plugin = make_plugin()
        called = {}

        async def fake_run_cli(args):
            called["args"] = args
            return m.CliResult(
                0,
                "[1] 晴天  -  周杰伦  (4:29)  id=186016\n"
                '{"ok":true,"sent":{"type":"song","id":186016,"cmd":"play"}}',
                "",
                {"ok": True, "sent": {"type": "song", "id": 186016, "cmd": "play"}},
            )

        plugin._run_cli = fake_run_cli
        results, _ = await run_handler(plugin, "点歌 周杰伦 晴天")
        self.assertEqual(called["args"], ["play", "周杰伦 晴天"])
        self.assertIn("已点播", results[0])

    async def test_mode_alias_is_canonicalized_for_cli(self):
        plugin = make_plugin()
        called = {}

        async def fake_run_cli(args):
            called["args"] = args
            return m.CliResult(
                0, "", "", {"ok": True, "sent": {"cmd": "mode", "value": "random"}}
            )

        plugin._run_cli = fake_run_cli
        results, _ = await run_handler(plugin, "music 模式 随机")
        self.assertEqual(called["args"], ["mode", "random"])
        self.assertIn("随机播放", results[0])

    async def test_volume_command_still_uses_shared_set_volume_path(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(
                0, "", "", {"ok": True, "sent": {"cmd": "volume", "value": 60.5}}
            )

        plugin._run_cli = fake_run_cli
        results, _ = await run_handler(plugin, "music volume 60.5")
        self.assertEqual(calls, [["volume", "60.5"]])
        self.assertIn("60.5%", results[0])

    async def test_bundled_cli_is_auto_detected(self):
        plugin = make_plugin({"cli_path": ""})
        expected = (PLUGIN_DIR / "cloudmusic-cli" / "main.ps1").resolve()
        self.assertEqual(plugin._resolve_cli_script(), expected)

    async def test_missing_cli_path_is_reported_nicely(self):
        plugin = make_plugin({"cli_path": r"C:\definitely-missing-cloudmusic-cli\main.ps1"})
        results, _ = await run_handler(plugin, "music status")
        self.assertIn("找不到 cloudmusic CLI 脚本", results[0])

    async def test_bundled_search_script_is_used_by_default(self):
        plugin = make_plugin({"wheel_script": ""})
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLOUDMUSIC_WHEEL", None)
            env = plugin._build_environment()

        expected = (PLUGIN_DIR / "cloudmusic-cli" / "search-netease.ps1").resolve()
        self.assertTrue(expected.is_file())
        self.assertEqual(Path(env["CLOUDMUSIC_WHEEL"]), expected)

    async def test_explicit_wheel_script_overrides_bundled_search(self):
        custom = r"C:\custom\my-search.ps1"
        plugin = make_plugin({"wheel_script": custom})
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLOUDMUSIC_WHEEL", None)
            env = plugin._build_environment()
        self.assertEqual(Path(env["CLOUDMUSIC_WHEEL"]), Path(custom).resolve())

    async def test_cloudmusic_wheel_env_is_respected(self):
        plugin = make_plugin({"wheel_script": ""})
        with patch.dict(os.environ, {"CLOUDMUSIC_WHEEL": r"C:\env\wheel.ps1"}):
            env = plugin._build_environment()
        self.assertEqual(env["CLOUDMUSIC_WHEEL"], r"C:\env\wheel.ps1")

    async def test_cli_has_no_external_user_path_fallback(self):
        cli = (PLUGIN_DIR / "cloudmusic-cli" / "main.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("search-netease.ps1", cli)
        self.assertNotIn("myslevon", cli)

    async def test_all_music_commands_route_after_refactor(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            command = args[0]
            if command == "status":
                return m.CliResult(
                    0,
                    "",
                    "",
                    {
                        "ok": True,
                        "title": "晴天",
                        "artist": "周杰伦",
                        "status": "Playing",
                        "timeline": False,
                    },
                )
            if command in ("pause", "resume", "toggle", "next", "prev"):
                return m.CliResult(0, "", "", {"ok": True, "action": command})
            if command == "start":
                return m.CliResult(0, "", "", {"ok": True, "started": True})
            if command == "search":
                return m.CliResult(0, "[1] 晴天 - 周杰伦 (4:29) id=186016\n", "", None)
            return m.CliResult(0, "", "", {"ok": True, "sent": {"cmd": command}})

        plugin._run_cli = fake_run_cli
        cases = {
            "music status": ["status"],
            "music pause": ["pause"],
            "music resume": ["resume"],
            "music toggle": ["toggle"],
            "music next": ["next"],
            "music prev": ["prev"],
            "music start": ["start"],
            "music search 周杰伦 晴天": ["search", "周杰伦 晴天"],
            "music playlist 123456": ["playlist", "123456"],
            "music album 654321": ["album", "654321"],
            "music seek +10": ["seek", "+10"],
            "music mode random": ["mode", "random"],
            "music addnext 186016 108914": ["addnext", "186016", "108914"],
            "music clear": ["clear"],
            "music volume 60.5": ["volume", "60.5"],
        }
        for text, expected_args in cases.items():
            calls.clear()
            results, _ = await run_handler(plugin, text)
            self.assertEqual(calls, [expected_args], msg=text)
            self.assertTrue(results and "❌" not in results[0], msg=text)


class LlmToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_registered_in_tool_manager(self):
        from astrbot.core.provider.register import llm_tools

        tool = llm_tools.get_func("netease_play_song")
        self.assertIsNotNone(tool)
        self.assertIsNotNone(tool.handler)
        props = tool.parameters["properties"]
        self.assertEqual(set(props), {"song_name", "artist", "index"})
        self.assertEqual(props["song_name"]["type"], "string")
        self.assertEqual(props["artist"]["type"], "string")
        self.assertEqual(props["index"]["type"], "number")
        self.assertIn("点歌", tool.description)
        self.assertIn("替换当前播放队列", tool.description)

    async def test_all_music_capabilities_exposed_as_llm_tools(self):
        from astrbot.core.provider.register import llm_tools

        names = {
            item["function"]["name"]
            for item in llm_tools.get_func_desc_openai_style()
        }
        expected = {
            "netease_play_song",
            "netease_search_songs",
            "netease_get_status",
            "netease_control_playback",
            "netease_seek",
            "netease_set_volume",
            "netease_set_play_mode",
            "netease_play_playlist",
            "netease_play_album",
            "netease_add_to_queue",
            "netease_clear_queue",
            "netease_start_client",
            "netease_music_help",
        }
        self.assertTrue(expected.issubset(names), expected - names)
        add_tool = llm_tools.get_func("netease_add_to_queue")
        song_ids_schema = add_tool.parameters["properties"]["song_ids"]
        self.assertEqual(song_ids_schema["type"], "array")
        self.assertEqual(song_ids_schema["items"]["type"], "string")
        clear_schema = llm_tools.get_func("netease_clear_queue").parameters["properties"]
        self.assertEqual(set(clear_schema), {"confirm"})
        self.assertEqual(clear_schema["confirm"]["type"], "boolean")
        self.assertEqual(
            llm_tools.get_func("netease_control_playback")
            .parameters["properties"]["action"]["type"],
            "string",
        )

    async def test_tool_plays_song_by_name_and_artist(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(
                0,
                "[1] 晴天  -  周杰伦  (4:29)  id=186016\n"
                '{"ok":true,"sent":{"type":"song","id":186016,"cmd":"play"}}',
                "",
                {"ok": True, "sent": {"type": "song", "id": 186016, "cmd": "play"}},
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.play_song_tool(
            FakeEvent("来首周杰伦的晴天"), song_name="《晴天》", artist="周杰伦"
        )
        self.assertEqual(calls, [["play", "晴天 周杰伦"]])
        self.assertIn("已点播", result)
        self.assertIn("周杰伦", result)

    async def test_tool_accepts_numeric_song_id(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(
                0, "", "", {"ok": True, "sent": {"type": "song", "id": 186016, "cmd": "play"}}
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.play_song_tool(FakeEvent("点歌"), song_name="186016")
        self.assertEqual(calls, [["play", "186016"]])
        self.assertIn("歌曲 ID 186016", result)

    async def test_tool_index_selects_search_candidate(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            if args[0] == "search":
                return m.CliResult(
                    0,
                    "[1] 晴天  -  翻唱  (4:00)  id=111\n"
                    "[2] 晴天  -  周杰伦  (4:29)  id=186016\n",
                    "",
                    None,
                )
            return m.CliResult(
                0, "", "", {"ok": True, "sent": {"type": "song", "id": "186016", "cmd": "play"}}
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.play_song_tool(
            FakeEvent("要第二首"), song_name="晴天", artist="周杰伦", index=2
        )
        self.assertEqual(
            calls,
            [["search", "晴天 周杰伦"], ["play", "186016"]],
        )
        self.assertIn("已点播", result)
        self.assertIn("[2] 晴天  -  周杰伦  (4:29)", result)

    async def test_tool_rejects_out_of_range_index(self):
        plugin = make_plugin()

        async def fake_run_cli(args):
            return m.CliResult(
                0, "[1] 晴天  -  周杰伦  (4:29)  id=186016\n", "", None
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.play_song_tool(
            FakeEvent("要第三首"), song_name="晴天", index=3
        )
        self.assertIn("只得到 1 条候选", result)
        self.assertIn("没有第 3 条", result)

    async def test_tool_rejects_non_integer_index(self):
        plugin = make_plugin()

        async def fake_run_cli(args):
            raise AssertionError(f"CLI should not be called: {args}")

        plugin._run_cli = fake_run_cli
        for bad_index in (1.5, True, None, "abc", float("inf"), 0, -1):
            result = await plugin.play_song_tool(
                FakeEvent("点歌"), song_name="晴天", index=bad_index
            )
            self.assertIn("index 必须是大于等于 1 的整数", result, msg=repr(bad_index))

    async def test_tool_reports_search_cli_failure_for_later_index(self):
        plugin = make_plugin()

        async def fake_run_cli(args):
            return m.CliResult(
                1, "search failed: network down\n", "", None
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.play_song_tool(
            FakeEvent("要第二首"), song_name="晴天", index=2
        )
        self.assertIn("点歌失败", result)
        self.assertIn("search failed", result)
        self.assertNotIn("没有找到可播放的搜索结果", result)

    async def test_tool_respects_admin_only_and_validates_args(self):
        plugin = make_plugin({"admin_only": True})
        denied = await plugin.play_song_tool(
            FakeEvent("点歌", admin=False), song_name="晴天"
        )
        self.assertIn("仅 AstrBot 管理员", denied)

        plugin = make_plugin()
        self.assertIn("缺少歌曲名或歌手名", await plugin.play_song_tool(FakeEvent("点歌")))
        self.assertIn(
            "index 必须是大于等于 1 的整数",
            await plugin.play_song_tool(FakeEvent("点歌"), song_name="晴天", index=0),
        )

    async def test_tool_contains_cli_errors(self):
        plugin = make_plugin()

        async def fake_run_cli(args):
            raise m.CloudMusicError("测试用 CLI 失败")

        plugin._run_cli = fake_run_cli
        result = await plugin.play_song_tool(FakeEvent("点歌"), song_name="晴天")
        self.assertIn("点歌失败", result)
        self.assertIn("测试用 CLI 失败", result)

    async def test_volume_tool_registered_in_tool_manager(self):
        from astrbot.core.provider.register import llm_tools

        tool = llm_tools.get_func("netease_set_volume")
        self.assertIsNotNone(tool)
        self.assertIsNotNone(tool.handler)
        props = tool.parameters["properties"]
        self.assertEqual(set(props), {"volume"})
        self.assertEqual(props["volume"]["type"], "number")
        self.assertIn("音量", tool.description)
        self.assertIn("0 到 100", tool.description)

    async def test_volume_tool_sets_volume(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(
                0, "", "", {"ok": True, "sent": {"cmd": "volume", "value": 60}}
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.set_volume_tool(
            FakeEvent("把音量调到 60"), volume=60
        )
        self.assertEqual(calls, [["volume", "60"]])
        self.assertIn("60%", result)

    async def test_volume_tool_accepts_percent_string_and_decimal(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(
                0, "", "", {"ok": True, "sent": {"cmd": "volume", "value": 35}}
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.set_volume_tool(
            FakeEvent("音量调到 35%"), volume="35%"
        )
        self.assertEqual(calls, [["volume", "35"]])
        self.assertIn("35%", result)

        await plugin.set_volume_tool(FakeEvent("音量 42.5"), volume=42.5)
        self.assertEqual(calls[-1], ["volume", "42.5"])

    async def test_volume_tool_validates_range_and_admin_only(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(0, "", "", {"ok": True, "sent": {"cmd": "volume"}})

        plugin._run_cli = fake_run_cli
        for bad_value in (None, "abc", 101, -1):
            result = await plugin.set_volume_tool(
                FakeEvent("调音量"), volume=bad_value
            )
            self.assertIn("设置音量失败", result, msg=repr(bad_value))
        self.assertEqual(calls, [])

        protected = make_plugin({"admin_only": True})
        denied = await protected.set_volume_tool(
            FakeEvent("调音量", admin=False), volume=50
        )
        self.assertIn("仅 AstrBot 管理员", denied)

    async def test_volume_tool_contains_cli_errors(self):
        plugin = make_plugin()

        async def fake_run_cli(args):
            raise m.CloudMusicError("测试用音量失败")

        plugin._run_cli = fake_run_cli
        result = await plugin.set_volume_tool(FakeEvent("调音量"), volume=50)
        self.assertIn("设置音量失败", result)
        self.assertIn("测试用音量失败", result)

    async def test_status_tool(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(
                0,
                "",
                "",
                {
                    "ok": True,
                    "title": "晴天",
                    "artist": "周杰伦",
                    "status": "Playing",
                    "timeline": False,
                },
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.get_status_tool(FakeEvent("现在放什么歌"))
        self.assertEqual(calls, [["status"]])
        self.assertIn("《晴天》", result)
        self.assertIn("播放中", result)

    async def test_search_tool(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(
                0, "[1] 晴天 - 周杰伦 (4:29) id=186016\n", "", None
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.search_songs_tool(
            FakeEvent("帮我找歌"), keyword=" 周杰伦   晴天 "
        )
        self.assertEqual(calls, [["search", "周杰伦 晴天"]])
        self.assertIn("[1]", result)
        self.assertIn("id=186016", result)

        calls.clear()
        result = await plugin.search_songs_tool(FakeEvent("找歌"), keyword="")
        self.assertEqual(calls, [])
        self.assertIn("用法", result)

    async def test_play_playlist_and_album_tools(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(0, "", "", {"ok": True, "sent": {"cmd": args[0]}})

        plugin._run_cli = fake_run_cli
        playlist_result = await plugin.play_playlist_tool(
            FakeEvent("放歌单"), playlist_id="123456"
        )
        self.assertEqual(calls[-1], ["playlist", "123456"])
        self.assertIn("123456", playlist_result)

        album_result = await plugin.play_album_tool(
            FakeEvent("放专辑"), album_id=654321
        )
        self.assertEqual(calls[-1], ["album", "654321"])
        self.assertIn("654321", album_result)

        calls.clear()
        invalid = await plugin.play_playlist_tool(
            FakeEvent("放歌单"), playlist_id="not-a-number"
        )
        self.assertIn("纯数字", invalid)
        self.assertEqual(calls, [])

    async def test_control_playback_tool_actions(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(0, "", "", {"ok": True, "action": args[0]})

        plugin._run_cli = fake_run_cli
        cases = [
            ("pause", "pause"),
            ("resume", "resume"),
            ("toggle", "toggle"),
            ("next", "next"),
            ("prev", "prev"),
            ("暂停", "pause"),
            ("下一首", "next"),
            ("继续播放", "resume"),
            ("切换播放/暂停", "toggle"),
            ("切换播放暂停", "toggle"),
        ]
        for raw_action, expected_action in cases:
            calls.clear()
            result = await plugin.control_playback_tool(
                FakeEvent("控制音乐"), action=raw_action
            )
            self.assertEqual(calls, [[expected_action]], msg=raw_action)
            self.assertNotIn("失败", result, msg=raw_action)

        calls.clear()
        invalid = await plugin.control_playback_tool(
            FakeEvent("控制音乐"), action="play"
        )
        self.assertIn("控制播放失败", invalid)
        self.assertEqual(calls, [])

    async def test_seek_tool(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(0, "", "", {"ok": True, "sent": {"cmd": "seek"}})

        plugin._run_cli = fake_run_cli
        for value, expected in [("30", "30"), ("+10", "+10"), ("-10", "-10"), (30.5, "30.5")]:
            result = await plugin.seek_tool(FakeEvent("跳转"), seconds=value)
            self.assertEqual(calls[-1], ["seek", expected], msg=repr(value))
            self.assertNotIn("失败", result, msg=repr(value))

        calls.clear()
        invalid = await plugin.seek_tool(FakeEvent("跳转"), seconds="abc")
        self.assertIn("用法", invalid)
        self.assertEqual(calls, [])

    async def test_set_play_mode_tool(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(
                0, "", "", {"ok": True, "sent": {"cmd": "mode", "value": args[1]}}
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.set_play_mode_tool(
            FakeEvent("随机播放"), mode="random"
        )
        self.assertEqual(calls[-1], ["mode", "random"])
        self.assertIn("随机播放", result)

        result = await plugin.set_play_mode_tool(FakeEvent("单曲循环"), mode="单曲循环")
        self.assertEqual(calls[-1], ["mode", "single"])
        self.assertIn("单曲循环", result)

        calls.clear()
        invalid = await plugin.set_play_mode_tool(FakeEvent("乱说"), mode="shuffle")
        self.assertIn("用法", invalid)
        self.assertEqual(calls, [])

    async def test_add_to_queue_tool(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            return m.CliResult(
                0,
                "",
                "",
                {
                    "ok": True,
                    "sent": {
                        "cmd": "playingList",
                        "type": "addToNext",
                        "value": args[1:],
                    },
                },
            )

        plugin._run_cli = fake_run_cli
        result = await plugin.add_to_queue_tool(
            FakeEvent("下一首播放"), song_ids=["186016", "108914"]
        )
        self.assertEqual(calls[-1], ["addnext", "186016", "108914"])
        self.assertIn("186016", result)
        self.assertIn("108914", result)

        await plugin.add_to_queue_tool(FakeEvent("下一首播放"), song_ids="186016, 108914")
        self.assertEqual(calls[-1], ["addnext", "186016", "108914"])

        await plugin.add_to_queue_tool(FakeEvent("下一首播放"), song_ids=186016)
        self.assertEqual(calls[-1], ["addnext", "186016"])

        calls.clear()
        for invalid_ids in (["abc"], 10**400, [10**400], 1e308):
            invalid = await plugin.add_to_queue_tool(
                FakeEvent("下一首播放"), song_ids=invalid_ids
            )
            self.assertIn("失败", invalid, msg=repr(invalid_ids)[:80])
            self.assertEqual(calls, [], msg=repr(invalid_ids)[:80])

    async def test_clear_queue_start_client_and_help_tools(self):
        plugin = make_plugin()
        calls = []

        async def fake_run_cli(args):
            calls.append(args)
            if args[0] == "clear":
                return m.CliResult(0, "", "", {"ok": True, "sent": {"cmd": "clear"}})
            if args[0] == "start":
                return m.CliResult(0, "", "", {"ok": True, "started": True})
            raise AssertionError(args)

        plugin._run_cli = fake_run_cli
        for confirm in (False, None, "false", "0", "no"):
            pending = await plugin.clear_queue_tool(
                FakeEvent("清空队列"), confirm=confirm
            )
            self.assertIn("尚未清空播放队列", pending, msg=repr(confirm))
            self.assertEqual(calls, [], msg=repr(confirm))

        for confirm in (True, "true", "1", "yes", "是", "确认"):
            calls.clear()
            clear_result = await plugin.clear_queue_tool(
                FakeEvent("确认清空队列"), confirm=confirm
            )
            self.assertEqual(calls, [["clear"]], msg=repr(confirm))
            self.assertIn("已发送清空播放队列指令", clear_result)

        start_result = await plugin.start_client_tool(FakeEvent("打开网易云"))
        self.assertEqual(calls[-1], ["start"])
        self.assertIn("已启动", start_result)

        before = list(calls)
        help_result = await plugin.music_help_tool(FakeEvent("音乐插件怎么用"))
        self.assertEqual(help_result, m.HELP_TEXT)
        self.assertEqual(calls, before)

    async def test_new_tools_respect_admin_only(self):
        plugin = make_plugin({"admin_only": True})

        async def forbidden_run_cli(args):
            raise AssertionError(f"CLI should not be called: {args}")

        plugin._run_cli = forbidden_run_cli
        event = FakeEvent("调音乐", admin=False)
        cases = [
            lambda: plugin.get_status_tool(event),
            lambda: plugin.search_songs_tool(event, keyword="晴天"),
            lambda: plugin.play_playlist_tool(event, playlist_id="123"),
            lambda: plugin.play_album_tool(event, album_id="123"),
            lambda: plugin.control_playback_tool(event, action="pause"),
            lambda: plugin.seek_tool(event, seconds="30"),
            lambda: plugin.set_play_mode_tool(event, mode="random"),
            lambda: plugin.add_to_queue_tool(event, song_ids=["186016"]),
            lambda: plugin.clear_queue_tool(event),
            lambda: plugin.clear_queue_tool(event, confirm=True),
            lambda: plugin.start_client_tool(event),
            lambda: plugin.play_song_tool(event, song_name="晴天"),
            lambda: plugin.set_volume_tool(event, volume=50),
        ]
        for index, call in enumerate(cases):
            result = await call()
            self.assertIn("仅 AstrBot 管理员", result, msg=f"case {index}")

        help_result = await plugin.music_help_tool(event)
        self.assertEqual(help_result, m.HELP_TEXT)

    async def test_new_tools_contain_cli_errors(self):
        def build_cases(plugin, event):
            return [
                lambda: plugin.get_status_tool(event),
                lambda: plugin.search_songs_tool(event, keyword="晴天"),
                lambda: plugin.play_playlist_tool(event, playlist_id="123"),
                lambda: plugin.play_album_tool(event, album_id="123"),
                lambda: plugin.control_playback_tool(event, action="pause"),
                lambda: plugin.seek_tool(event, seconds="30"),
                lambda: plugin.set_play_mode_tool(event, mode="random"),
                lambda: plugin.add_to_queue_tool(event, song_ids=["186016"]),
                lambda: plugin.clear_queue_tool(event, confirm=True),
                lambda: plugin.start_client_tool(event),
                lambda: plugin.play_song_tool(event, song_name="晴天"),
                lambda: plugin.set_volume_tool(event, volume=50),
            ]

        for error in (m.CloudMusicError("CLI boom"), RuntimeError("runtime boom")):
            plugin = make_plugin()

            async def fake_run_cli(args, error=error):
                raise error

            plugin._run_cli = fake_run_cli
            event = FakeEvent("触发音乐工具")
            for index, call in enumerate(build_cases(plugin, event)):
                result = await call()
                self.assertIn("失败", result, msg=f"{type(error).__name__} case {index}")
                if isinstance(error, m.CloudMusicError):
                    self.assertIn("CLI boom", result)
                else:
                    self.assertIn("RuntimeError: runtime boom", result)


@unittest.skipUnless(
    os.environ.get("CLOUDMUSIC_LIVE_TEST") == "1",
    "设置 CLOUDMUSIC_LIVE_TEST=1 后才运行实际的 Windows CLI 测试",
)
class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_status(self):
        plugin = make_plugin(
            {
                "cli_path": os.environ.get(
                    "CLOUDMUSIC_TEST_CLI",
                    str(PLUGIN_DIR / "cloudmusic-cli" / "main.ps1"),
                ),
                "wheel_script": os.environ.get("CLOUDMUSIC_TEST_WHEEL", ""),
                "timeout_seconds": 60,
            }
        )
        result = await plugin._run_cli(["status"])
        print("\n[LIVE status raw]", result.returncode, result.stdout.strip())
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIsInstance(result.data, dict)
        self.assertIn("ok", result.data)
        print("[LIVE formatted]", plugin._format_status(result))


if __name__ == "__main__":
    unittest.main(verbosity=2)
