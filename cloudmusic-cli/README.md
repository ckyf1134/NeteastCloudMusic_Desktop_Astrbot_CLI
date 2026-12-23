# cloudmusic-cli

在 Windows 上控制网易云音乐桌面客户端的 PowerShell 命令行工具：

- **起播、切歌、跳转、音量、播放模式、队列**：调用网易云客户端注册的 `orpheus://` 协议；
- **查询状态、暂停/继续、上一首/下一首**：读取和操作 Windows 系统媒体会话（SMTC）。

AstrBot 插件默认调用本目录的 `main.ps1`，也可以单独当 CLI 使用。

## 要求

- Windows 10/11，已安装并登录网易云音乐 Windows 桌面端。
- **Windows PowerShell 5.1**。SMTC 的 WinRT 接口在 PowerShell 7（`pwsh`）里不可用，
  所以请通过 `cloudmusic.cmd` 调用，它内部用 `powershell` 启动 `main.ps1`。
- 不需要额外的 Python 包或其他模块。

## 用法

```powershell
cd cloudmusic-cli

.\cloudmusic.cmd status
.\cloudmusic.cmd play 438462713       # 歌曲数字 ID
.\cloudmusic.cmd playlist 123456789   # 歌单 ID
.\cloudmusic.cmd album 123456789      # 专辑 ID
.\cloudmusic.cmd addnext 185726       # 添加到“下一首播放”
.\cloudmusic.cmd pause
.\cloudmusic.cmd resume
.\cloudmusic.cmd toggle
.\cloudmusic.cmd next
.\cloudmusic.cmd prev
.\cloudmusic.cmd seek 30              # 也可 +10 / -10
.\cloudmusic.cmd volume 60            # 桌面端应用内音量 0-100
.\cloudmusic.cmd mode random          # cycle / single / random / order
.\cloudmusic.cmd start                # 启动网易云客户端
.\cloudmusic.cmd clear                # 清空当前播放队列
.\cloudmusic.cmd help                 # 显示完整用法
```

也可以不经过 `.cmd`，直接用 Windows PowerShell 运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\main.ps1 status
```

脚本把结果以 UTF-8 JSON 输出到 stdout；失败时同样返回带 `ok: false` 的 JSON 并以非零退出码结束。

## 命令

| 命令 | 说明 |
| --- | --- |
| `status` | 当前歌曲、歌手、专辑、播放状态、进度（SMTC 提供时间轴时）。 |
| `start` | 启动 `cloudmusic.exe`（已在运行时不会重复启动）。 |
| `play <歌曲ID\|歌名>` | 按数字 ID 播放单曲；非数字时用内置搜索脚本取第一条。**会替换当前播放队列。** |
| `search <关键词>` | 用内置搜索脚本搜索，列出候选编号、歌曲名和数字 ID。 |
| `playlist <歌单ID>` | 播放歌单。 |
| `album <专辑ID>` | 播放专辑。 |
| `pause` / `resume` / `toggle` | 暂停 / 继续 / 切换播放暂停。 |
| `next` / `prev` | 下一首 / 上一首。 |
| `seek <秒>` | 跳到秒数；带 `+` / `-` 表示相对跳转。 |
| `volume <0-100>` | 设置桌面端应用内音量。 |
| `mode cycle\|single\|random\|order` | 列表循环 / 单曲循环 / 随机 / 顺序播放。 |
| `addnext <歌曲ID> [歌曲ID...]` | 添加到“下一首播放”。 |
| `clear` | 清空当前播放队列。 |

歌曲 ID 就是 `https://music.163.com/#/song?id=...` 链接里的数字；歌单/专辑同理。

## 按歌名搜索：内置搜索脚本

`orpheus://` 的 `play` 只接受已知 ID，不能搜索。`play <歌名>` 和 `search` 会调用
本目录自带的 `search-netease.ps1` 来搜索候选 ID：

- 未设置 `CLOUDMUSIC_WHEEL` 时，默认使用本目录下的 `search-netease.ps1`，无需任何配置。
- 想换用自己的搜索脚本时，用环境变量 `CLOUDMUSIC_WHEEL` 指向它（脚本需支持
  `-Query <关键词> -List` 参数）。
- 输出每行一个候选，行尾带 `id=<纯数字>`，例如：

  ```
  [1] 晴天  -  周杰伦  (4:29)  id=186016
  ```

  取第一条 `id=` 作为歌曲 ID。

内置搜索脚本已随仓库提供，开箱即可按歌名搜索和点歌。AstrBot 插件在 `wheel_script` 留空时，
也会自动把此内置脚本通过 `CLOUDMUSIC_WHEEL` 传给 CLI。

```powershell
.\cloudmusic.cmd search 周杰伦 晴天

# 可选：改用自定义搜索脚本
$env:CLOUDMUSIC_WHEEL = 'D:\Tools\play-netease.ps1'
.\cloudmusic.cmd search 林俊杰 江南
```

> 公开搜索接口的排序不一定理想，例如搜“周杰伦 晴天”第一条可能不是原唱。
> 稳妥用法是先 `search` 查候选 ID，再用 `play <ID>`。

## 其他环境变量

| 变量 | 用途 |
| --- | --- |
| `CLOUDMUSIC_WHEEL` | 自定义搜索脚本路径（可选）；不设置时使用内置 `search-netease.ps1`。 |
| `CLOUDMUSIC_EXE` | `start` 使用的 `cloudmusic.exe` 路径；默认 `C:\Program Files\NetEase\CloudMusic\cloudmusic.exe`。 |

AstrBot 插件会在配置里提供 `wheel_script`、`client_path`，分别对应这两个环境变量；
`wheel_script` 留空时插件会自动使用内置搜索脚本。

## 注意事项

- Windows 11、桌面客户端 3.1.45.205680 实测：`status` 能读到歌曲/歌手/播放状态，`pause`/`resume`
  等 SMTC 控制有效，`orpheus://` 的 `play`、`seek` 等能生效。
- 部分客户端版本的 SMTC 会话不提供时间轴，此时 `status` 返回的 `timeline` 为 `false`、
  `positionSec` / `durationSec` 为 `null`，属正常现象。
- `play` 会替换当前播放队列，只想加歌请用 `addnext`。
- 执行 `orpheus://` 指令时客户端窗口可能会被唤到前台，这是客户端自身的行为。
