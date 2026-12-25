# 网易云桌面音乐控制 - AstrBot 插件版

在聊天里控制电脑上的 **网易云音乐 Windows 桌面客户端**。仓库根目录就是 AstrBot 插件本体，
`cloudmusic-cli/` 是它调用的 PowerShell 命令行实现：起播、切歌、跳转、音量通过客户端注册的
`orpheus://` 协议完成；状态查询、暂停/继续、上一首/下一首通过 Windows SMTC 媒体会话完成。

> 仅支持 **Windows 原生环境**。SMTC 的 WinRT 接口需要 Windows PowerShell 5.1，
> 必须能访问运行着网易云桌面客户端的 Windows 用户会话；
> Linux、macOS、Docker、WSL 里都无法使用。

## 项目初衷
ncm-cli官方项目版权过少，让agent控制网易云音乐需要前台Computer Use或根本无法使用
努力半天，最终选择直接解析。
调用正在开着的网易云音乐前端，自己切也行，ta切也行，岂不美哉？

## 功能

- 用 `/music`（别名 `/音乐`）一条指令控制播放：状态、播放、搜索、歌单、专辑、暂停/继续、
  上一首/下一首、进度、音量、播放模式、下一首播放、清空队列、启动客户端。
- `/点歌 <歌名>` 快捷方式。
- 自带 PowerShell 搜索脚本 `cloudmusic-cli/search-netease.ps1`，按歌名点歌无需额外的放歌轮或本机绝对路径。
- 支持大模型函数调用（LLM 工具）自然语言控制：点歌、搜索、查询状态、暂停/继续/切歌、跳转进度、音量、播放模式、歌单/专辑、下一首播放、清空队列、启动客户端，共 13 个 `netease_*` 工具。
- 查询当前歌曲、歌手、专辑、播放状态；客户端提供时间轴时还会显示进度。
- 仅管理员可用（默认），避免群友随意控制你的电脑。
- 指令执行放在后台线程，不阻塞 AstrBot 事件循环；音乐指令串行执行。
- 零第三方 Python 依赖，只使用 AstrBot 公开 API 与标准库。

## 环境要求

- Windows 10/11，已安装并登录网易云音乐 Windows 桌面端。
- AstrBot `>= 4.0, < 5`（在 4.30.5 上适配并测试），且 AstrBot 直接运行在 Windows 上。
- Windows PowerShell 5.1（`powershell.exe`；**不是** `pwsh.exe` 7）。
- 能执行 `cloudmusic-cli/main.ps1 status` 并得到 JSON。

## 配置

在 AstrBot WebUI 的插件管理 →「网易云桌面音乐控制」→ 配置中调整：

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `admin_only` | `true` | 仅 AstrBot 管理员（`admins_id` 里的账号）可用；群聊里建议保持开启。 |
| `cli_path` | 空 | **一般留空**：自动使用插件内置的 `cloudmusic-cli/main.ps1`，无需配置绝对路径。仅当你要换用自定义 CLI 时才填写 `main.ps1` 的绝对路径，或用环境变量 `CLOUDMUSIC_CLI_PATH` 指定。 |
| `wheel_script` | 空 | **一般留空**：自动使用插件内置的 `cloudmusic-cli/search-netease.ps1`，无需外部放歌轮。仅当你想换用自己的搜索脚本时才填写绝对路径；脚本须支持 `-Query <关键词> -List`，并输出形如 `id=186016` 的候选歌曲 ID 行。也可用环境变量 `CLOUDMUSIC_WHEEL` 指定。**旧版遗留的失效路径请清空。** |
| `client_path` | 空 | 可选，`cloudmusic.exe` 的路径，仅 `/music start` 使用；作为 `CLOUDMUSIC_EXE` 传给 CLI。留空时 CLI 使用 `C:\Program Files\NetEase\CloudMusic\cloudmusic.exe`。 |
| `timeout_seconds` | `60` | 单次 CLI 调用超时（秒）。网络较慢或按歌名搜索时可加大。 |

> `/music play <歌曲ID>`、`/music playlist <歌单ID>`、`/music album <专辑ID>` 以及所有传输控制
> 不依赖搜索脚本。`/music search`、`/music play <歌名>`、`/点歌 <歌名>` 默认使用插件自带的
> `search-netease.ps1`，开箱可用。网易云公开搜索接口的排序不一定理想，稳妥用法是先 `/music search <关键词>` 看候选 ID，
> 再 `/music play <ID>`。

## 聊天指令

默认唤醒前缀是 `/`，所有指令从 `/music` 进入，`/点歌 <歌名>` 为快捷方式。

| 指令 | 作用 |
| --- | --- |
| `/music status` | 当前歌曲、歌手、专辑、播放状态、进度（客户端提供时间轴时）。 |
| `/music play <歌曲ID>` | 播放指定歌曲（`orpheus://`）。 |
| `/music play <歌名>` | 用内置搜索脚本取第一条的 ID 播放。 |
| `/music search <关键词>` | 搜索并列出候选歌曲和 ID。 |
| `/music playlist <歌单ID>` | 播放歌单。 |
| `/music album <专辑ID>` | 播放专辑。 |
| `/music addnext <ID> [ID...]` | 添加到“下一首播放”。 |
| `/music clear` | 清空播放队列。 |
| `/music start` | 启动网易云客户端。 |
| `/music pause` / `resume` / `toggle` | 暂停 / 继续 / 切换播放暂停。 |
| `/music next` / `prev` | 下一首 / 上一首。 |
| `/music seek <秒>` | 跳到指定秒数；也支持 `+10`、`-10`。 |
| `/music volume <0-100>` | 设置桌面端应用内音量。 |
| `/music mode cycle\|single\|random\|order` | 列表循环 / 单曲循环 / 随机 / 顺序播放。 |
| `/music help` | 帮助。 |
| `/点歌 <歌名>` | 等同 `/music play <歌名>`。 |

中文子命令同样可用：`状态、播放、搜索、歌单、专辑、暂停、继续、下一首、上一首、跳转、音量、模式、清空、启动、帮助`。

> ⚠️ `play` 会**替换当前播放队列**；只想往队列加歌请用 `addnext`。
> 执行 `orpheus://` 指令时桌面客户端窗口可能被唤到前台，这是客户端自身的行为。

## 自然语言控制（LLM 工具）

1.0.1 起点歌有 `netease_play_song` 工具；1.0.3 起 `/music` 的每一项能力都有对应的 LLM 工具。
在支持工具调用（function calling）的模型 / Agent 中，直接说“来首周杰伦的晴天”“把音量调到 50%”
“下一首”“跳到 1 分 30 秒”之类的自然语言，模型就会调用相应工具。
在 AstrBot 的函数工具列表（或 astrbot_tools 桥接目录）里可以看到全部 `netease_*` 工具：

| 工具 | 作用 | 参数 |
| --- | --- | --- |
| `netease_play_song` | 点歌并立即播放（会替换当前播放队列） | `song_name` string：歌名/关键词/数字 ID；`artist` string 可选：歌手；`index` number 可选：候选序号，默认 1 |
| `netease_search_songs` | 搜索候选歌曲，只返回编号、歌名、歌手和 ID，不播放 | `keyword` string |
| `netease_get_status` | 查询当前歌曲、歌手、专辑、播放状态、进度 | 无 |
| `netease_control_playback` | 暂停 / 继续播放 / 切换播放暂停 / 下一首 / 上一首 | `action`：`pause`、`resume`、`toggle`、`next`、`prev` |
| `netease_seek` | 跳转播放进度 | `seconds`：绝对秒数如 `"90"`；相对秒数如 `"+10"`（快进）、`"-10"`（后退） |
| `netease_set_volume` | 设置桌面客户端应用内音量（0-100） | `volume` number |
| `netease_set_play_mode` | 切换播放模式 | `mode`：`cycle`（列表循环）、`single`（单曲循环）、`random`（随机播放）、`order`（顺序播放） |
| `netease_play_playlist` | 播放歌单（会替换当前播放队列） | `playlist_id` string：纯数字歌单 ID |
| `netease_play_album` | 播放专辑（会替换当前播放队列） | `album_id` string：纯数字专辑 ID |
| `netease_add_to_queue` | 添加到“下一首播放”（不会立即切歌） | `song_ids` array[string]：一个或多个纯数字歌曲 ID |
| `netease_clear_queue` | 清空当前播放队列（破坏性操作，默认只返回确认提示） | `confirm` boolean 可选，默认 false：只有 `confirm=true` 才会执行；模型应先向用户确认再传 true |
| `netease_start_client` | 启动网易云音乐 Windows 桌面客户端 | 无 |
| `netease_music_help` | 返回插件支持的完整操作说明 | 无 |

说明：

- 模型需要开启工具调用（function calling）；AstrBot 日志出现 `Added llm tool: <工具名>` 即表示注册成功。
- 除只返回静态说明的 `netease_music_help` 外，所有工具都受 `admin_only` 约束（默认只有 AstrBot 管理员能用）。
- 按歌名点歌和 `/music play <歌名>` 一样会使用内置搜索脚本，无需配置 `wheel_script`；直接传数字歌曲 ID 则不需要搜索。
- `netease_play_song`、`netease_play_playlist`、`netease_play_album` 会替换当前播放队列。`netease_clear_queue` 会清空播放队列，代码层只有在 `confirm=true` 时才执行，默认调用只返回确认提示、不执行；工具说明要求模型先把提示转告用户、得到明确同意后再传 `confirm=true`（这是对模型的约束，代码层不会核对此前是否真的确认过）。
- `/music` 命令和 LLM 工具共用底层 CLI 调用与核心校验 helper：`netease_control_playback` 对应 `pause/resume/toggle/next/prev`，`netease_set_volume` 对应 `volume` 等；LLM 工具额外容忍一些自然输入（如 `"50%"`、`"186016、108914"` 歌曲 ID 字符串）。
- 点歌工具中 `index=1` 直接复用 CLI 的 `play`（搜索第一条）；`index>1` 会先 `search` 解析候选 ID，再 `play <ID>`。

## 项目结构

```
.
├── main.py                     # AstrBot 插件入口
├── metadata.yaml               # 插件元数据
├── _conf_schema.json           # WebUI 配置表单
├── tests/test_plugin.py        # 单元测试 + 可选只读集成测试
├── cloudmusic-cli/
│   ├── main.ps1                # PowerShell 命令行后端（SMTC + orpheus）
│   ├── search-netease.ps1      # 内置的歌曲搜索脚本
│   ├── cloudmusic.cmd          # 用 Windows PowerShell 5.1 启动的包装
│   └── README.md               # CLI 用法
├── logo.png                    # 插件图标
├── LICENSE                     # AGPL-3.0
└── README.md
```

## 实现说明

- 指令由 `@filter.command("music", alias={"音乐", "点歌"})` 注册，子命令在插件内解析。
- `/music` 的全部能力通过 13 个 `@filter.llm_tool` 工具暴露，和命令入口共用 `_get_status`、`_transport`、`_search_songs`、`_play_collection`、`_seek`、`_set_play_mode`、`_add_next`、`_clear_queue`、`_start_client`、`_set_volume` 等内部 helper，返回文本供模型总结并回复用户。
- `wheel_script` 留空时，插件自动把内置 `cloudmusic-cli/search-netease.ps1` 通过
  `CLOUDMUSIC_WHEEL` 传给 CLI；即使使用了旧版外部 CLI，也不会再去找外部放歌轮的绝对路径。
- CLI 通过 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File main.ps1 ...` 调用，
  参数以列表方式传递，不经过 shell。
- 兼容 CLI 的混合输出：`play <歌名>` 输出“搜索列表 + 压缩 JSON”，`status` 输出多行缩进 JSON；
  插件会提取 JSON 并整理成可读回复（UTF-8 失败时回退 GB18030 解码）。
- 歌单/专辑/歌曲 ID 校验为纯数字，音量、进度等参数也先校验；搜索词仅作为单个参数传给 PowerShell。
- 同一插件实例用 `asyncio.Lock` 串行执行指令；每个 CLI 调用在 `asyncio.to_thread` 中运行。

## 测试

使用**装有 AstrBot 的 Python 环境**运行：

```powershell
cd astrbot_plugin_cloudmusic
python -m unittest discover -s tests -v
```

默认执行 59 个离线单元测试（另有 1 个真实 CLI 集成测试默认跳过）。额外执行一次只读的真实 CLI `status` 集成测试
（不会播放/暂停或修改当前歌曲）：

```powershell
$env:CLOUDMUSIC_LIVE_TEST = "1"
python -m unittest discover -s tests -v
```

集成测试默认使用仓库里的 `cloudmusic-cli/main.ps1`；可用 `CLOUDMUSIC_TEST_CLI` 覆盖 CLI 路径，
用 `CLOUDMUSIC_TEST_WHEEL` 指定测试用自定义搜索脚本（可选）。

## 常见问题

- **提示“还没有配置 cloudmusic CLI 的路径”或“找不到 cloudmusic CLI 脚本”**：
  确认 `cloudmusic-cli/main.ps1` 在插件目录内，或在 WebUI 插件配置里填写 `cli_path` 绝对路径。
- **提示“这个功能仅 AstrBot 管理员可用”**：把你的账号加到 AstrBot 的 `admins_id`，
  或在插件配置里把 `admin_only` 设为 `false`（群聊里请谨慎）。
- **自然语言不能调音量 / 暂停 / 切歌，但 `/music` 可以**：1.0.2 及以前只有 `netease_play_song` 一个 LLM 工具，没有音量等控制入口。请更新到 1.0.3 并重载 / 重启，确认模型和当前 Agent 已开启工具调用，并检查 `netease_set_volume`、`netease_control_playback` 等工具在函数工具列表中处于启用状态；如果是 antigravity_acp 的 astrbot_tools 桥接，刷新工具列表后需要重新打开对应 ACP 会话或重启。
- **提示找不到搜索脚本，或报 `C:\Users\myslevon\...\play-netease.ps1` 之类的旧路径**：
  1.0.2 起把 `wheel_script` 留空即可使用内置 `search-netease.ps1`；同时建议把 `cli_path` 也清空，
  让插件使用内置 CLI。旧版遗留的 `wheel_script` / `cli_path` 失效绝对路径请在插件配置里删掉。
- **提示“只能在 Windows 上运行”**：AstrBot 当前不在 Windows 原生环境中；请把 AstrBot 跑在
  登录了网易云客户端的那台 Windows 上。
- **某些客户端版本没有进度**：SMTC 不提供时间轴时，`status` 只显示歌曲信息和播放状态，属正常现象。
- **修改了 CLI 文件但未生效**：插件每次调用都执行你指定的 `main.ps1`，不需要重启；
  如果移动了 CLI，记得同步调整 `cli_path`。

## 更新日志

- **1.0.3**：补齐自然语言控制能力。新增 `netease_set_volume` 修复 LLM 无法调音量；把 `/music` 的
  其余能力全部映射为 LLM 工具：`netease_get_status`、`netease_search_songs`、`netease_control_playback`、
  `netease_seek`、`netease_set_play_mode`、`netease_play_playlist`、`netease_play_album`、
  `netease_add_to_queue`、`netease_clear_queue`、`netease_start_client`、`netease_music_help`（共 13 个工具）。
  命令与工具共用同一套 action helpers；`netease_clear_queue` 增加 `confirm` 门（默认调用只返回确认提示），
  收紧 `index`/歌曲 ID 校验，并补充覆盖所有工具与 `/music` 全部子命令的回归测试。
- **1.0.2**：内置 `cloudmusic-cli/search-netease.ps1` 搜索脚本并设为 CLI 与插件的默认搜索实现，
  不再依赖外部放歌轮或任何本机绝对路径；`wheel_script` 留空时自动使用内置脚本。
  修复按歌名点歌 / `search` 报 `play-netease.ps1` 路径不存在的问题。
- **1.0.1**：新增 `@filter.llm_tool` 入口 `netease_play_song`，支持自然语言点歌
  （歌名 / 歌手 / 候选序号 / 纯数字歌曲 ID），并补充对应单元测试。
- **1.0.0**：初始版本，`/music` 指令集与随仓库附带的 `cloudmusic-cli`。

## 许可

本项目使用 [GNU Affero General Public License v3.0](LICENSE)（AGPL-3.0）。
