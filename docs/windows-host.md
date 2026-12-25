# Windows 客户端技术选型与开发交接

**状态为建议，待 Windows 真机验证。** 本文以 `0b6122f` 为代码基线。该版本只有 macOS 桌面客户端。[任务窗口](windows.md)讲的是 Mac 如何选择和共享窗口。Windows 客户端建议新建在仓库根目录的 `windows/` 下，与 `mac/` 平级。

## 先做什么

先读 [AGENTS.md](../AGENTS.md)、[架构](architecture.md)、[通信协议](protocol.md)和[权限与隐私](safety.md)。优先保证目标窗口正确、随时可停止、语音能打断、中文输入自然。开发速度和跨平台 UI 复用排在这些体验之后。

**第一次提交建议只做离线、只读的 Windows 客户端。** 在 Windows 11 x64 上用 C# 启动 Python 子进程，显示真实会话状态，跑通合成首帧、暂停和停止。并行验证悬浮栏焦点与中文输入法。第一轮不需要模型密钥、真实屏幕、麦克风或桌面写入。随后用授权的测试窗口验证采集，再接入文字问答。保留 macOS 行为和现有协议，先用实测决定是否需要调整框架。

## 技术选择及复议条件

建议使用 **C#、[.NET 10 LTS](https://dotnet.microsoft.com/en-us/platform/support/policy/dotnet-core)、WPF 和 Windows 原生 API**。Python 继续负责模型、规划、任务取消与语音服务。Windows 进程独立管理授权、采集、输入、播放、本地停止和操作回执。切换 UI 框架不应影响这些权限检查。

| 方案 | 取舍 |
|---|---|
| C# + WPF | 首选。用 [WPF 与 Win32 互操作](https://learn.microsoft.com/en-us/dotnet/desktop/wpf/advanced/wpf-and-win32-interoperation)分别管理可输入的悬浮栏与不接收点击的标注层，设置页采用系统主题。优先实测焦点、输入法、无障碍和跨屏缩放。 |
| C# + WinUI 3 | 主要备选。同样基于 [HWND](https://learn.microsoft.com/en-us/windows/apps/develop/ui/windowing-overview)。若 WPF 的渲染或交互表现不达标，用相同场景对比。先区分框架问题与 Windows 的前台窗口限制。 |
| Swift + WinSDK | [Swift 支持 Windows](https://www.swift.org/blog/swift-everywhere-windows-interop/)。可评估复用纯协议逻辑，但现有 AppKit、SwiftUI、ScreenCaptureKit、AVFoundation 和辅助功能调用仍需替换。共享 Python 控制器已覆盖主要业务逻辑。 |
| Python + Qt 或 Tkinter | 可减少语言种类。[MiniSkydive 客户端](https://github.com/MiG-NJU/MiniSkydive/blob/main/windows/miniskydive_win.py)展示了 Tkinter 与 Win32 的组合。Doppio 需要独立验证窗口、输入和撤权行为，沿用私有管道即可。 |
| C++ | 若测量显示图像复制、编解码或渲染成为瓶颈，再考虑为具体模块增加原生实现并对比收益。 |

## 首轮离线验证

从仓库根目录运行以下 PowerShell 命令。它们对应 [Makefile](../Makefile) 中的环境初始化和 Python 协议检查，使用 Windows 的虚拟环境路径。先确认已安装 uv 和 .NET 10 SDK。以下步骤尚未在 Windows 实测。

```powershell
dotnet --list-sdks
uv sync --frozen --python 3.13
if (!(Test-Path .env)) { Copy-Item .env.example .env }
if (!(Test-Path config/credentials.yaml)) { Copy-Item config/credentials.example.yaml config/credentials.yaml }
.\.venv\Scripts\python.exe -X utf8 -m protocol.contract
.\.venv\Scripts\python.exe -X utf8 -m unittest tests.test_protocol -v
```

1. 参照 [Bridge.swift](../mac/Sources/Doppio/Bridge.swift) 与 [stdio.py](../doppio/adapters/stdio.py)，从仓库根目录启动 `.venv\Scripts\python.exe -X utf8 -m doppio serve`。重定向私有 stdin/stdout，独立排空 stderr。使用无 BOM 的 UTF-8，每条 JSON 以换行结束。服务输入每行含换行最多 4 MiB。不要开控制端口，也不要记录原始消息。
2. 等待 `ready`，区分缺少模型配置和 `fatal`。发送下方只读启动消息，处理 `invalidate` 并等待 `idle`。每条新的 `control` 都要增加 `epoch`。`apps` 省略时会默认采用已注册应用，见 [Settings.start](../doppio/domain/context.py)。
3. 用内存生成的空白 JPEG 发第一条 `frame`，等待匹配的 `frame_ack`。仅允许一帧等待确认，更新时保留最新待发帧。切换窗口或前台状态时重发完整图像。首帧缺图应触发拒绝，见 [桌面适配器](../doppio/adapters/desktop.py)。
4. 依次发送 `pause`、`stop` 模式的 `control`，关闭 stdin 并确认子进程退出。测试服务崩溃、延迟回复及旧会话事件。失联时在本地撤权，重启后禁止自动续做旧任务。

```json
{"event":"control","mode":"start","epoch":1,"apps":[],"control":false,"continuous":false,"mic":false,"voice":false}
```

在 C# 测试中复用[消息样例](../protocol/fixtures/messages.json)和[行为场景](../protocol/fixtures/scenarios.json)，覆盖非法字段、超过 2⁵³ 的整数时间戳、取消和重复回执。测试数据留在测试项目。按[协议维护说明](../protocol/README.md)同步修改两端、schema 和样例，只有需要变更协议时才引入新字段。现有 v2 管道没有版本字段。

## Windows 真机验收

| 体验 | 建议实现与验收 |
|---|---|
| 悬浮栏和输入法 | 参照 [Mac 面板](../mac/Sources/Doppio/main.swift)与[键盘交互](interface.md)。标注和字幕允许点击穿透，点击输入框才接收键盘。用中文输入法按回车选词时不能提交指令。提交后复核原窗口、进程和选区。[前台切换可能失败](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setforegroundwindow)，失败时停止并提示用户。 |
| 单窗口共享 | 经用户选择和授权后，用 [Windows.Graphics.Capture](https://learn.microsoft.com/en-us/windows/apps/develop/media-authoring-processing/screen-capture) 采集指定窗口。持续显示目标标识。覆盖同名双窗口、遮挡、最小化、关闭、负坐标和不同 DPI 跨屏。失去目标时撤销旧画面与动作，不回退到全屏。 |
| 控件与输入 | 在[独立 MTA 线程](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading)使用 UI Automation。先做只读扫描，再逐项开放操作。全局输入前复核前台窗口、控件、权限、遮挡、焦点与新鲜画面。密码框、安全桌面、权限不符或身份不明时拒绝。[SendInput 受 UIPI 限制](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)，不自动提权。 |
| 全双工与停止 | 评估 WASAPI，按协议转换为 16 kHz PCM16 输入和 24 kHz PCM16 播放。显式开启麦克风。验证设备切换、播放中打断、新话语保留和接管。即使模型无响应或 UI Automation 卡住，本地停止也要能撤销待执行动作并清空播放队列。 |
| 结果与安全 | 对照 [Gate.swift](../mac/Sources/Doppio/Gate.swift) 和 [AGENTS.md](../AGENTS.md)。模型输出只能提出操作。确认绑定当前具体效果，切换目标或接管即失效。发送、采集、覆盖、购买和账号变更不得自动批准。回执只证明相应的本地事实，用新画面或控件读回核验结果。外部效果不确定时禁止重试。 |

用一次性测试文档和获准使用的账号。真实麦克风传输须获明确同意并处于私密环境。设备和在线测试独立于默认 CI。记录 OS 版本、缩放组合、尝试数、通过数、跳过原因、首帧耗时、停止到静音耗时、空闲 CPU 和内存。报告中不放原始画面、语音、用户指令、密钥或私人配置。

## Python 侧需要核查的兼容点

- [应用注册与快捷键](../doppio/domain/capabilities.py)、[桌面事件](../doppio/domain/events.py)、[模型提示](../doppio/providers/prompts.py)与[桌面推理](../doppio/providers/desktop.py)包含 Mac 应用标识、Finder 桌面、`cmd`、AX 角色和 `mac` 模式。先用普通应用窗口，按宿主实际能力开放操作。不要伪造 Finder 身份或全局替换快捷键。
- [模型设置编辑器](../doppio/adapters/model_settings.py)使用 `fcntl.flock`。[入口](../doppio/__main__.py)只在 `model-settings` 命令中导入它。先验证 `serve`，启用设置写入前实现 Windows 文件锁、外部编辑冲突检查和安全替换。
- [批量语音](../doppio/batch.py)的可选 `transport=system` 调用 [POSIX 专用传输](../doppio/providers/local_audio.py)。在 Windows 明确禁用该选项或实现等价保护。其他传输逐项验证，避免将这个限制扩大到全部语音服务。
