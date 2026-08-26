# 任务完成提示音

这是一个面向 macOS 的本地 Codex 插件。它根据当前交互场景，通过系统默认音频输出设备播放不同提示音，并提供会话内可视化设置卡片：

- 等待用户选择、确认或授权：内置 `需要操作.mp3`
- 普通回答结束：内置 `回答结束.mp3`
- 执行型任务完成：内置 `任务完成.mp3`

## 使用

安装并信任插件 Hook 后，请新建一个 Codex 任务使插件生效。随后直接对 Codex 说“打开提示音设置”，即可在当前会话中完成以下操作：

- 分别为三类场景选择音频文件
- 查看默认/自定义状态、文件名和时长
- 单独试听或依次试听三种提示音
- 单独恢复或恢复全部内置默认提示音
- 选择是否在终端命令确实需要授权时播放等待提示音（默认关闭）

也可以继续使用自然语言操作：

- “设置等待我操作时的提示音”
- “设置回答结束提示音”
- “设置任务完成提示音”
- “测试三种提示音”
- “查看当前提示音设置”
- “开启终端命令授权提醒”
- “关闭终端命令授权提醒”
- “恢复全部默认提示音”

设置卡片使用系统文件选择控件，音频通过本地 MCP Server 分块传输，不上传到 ChatGPT 文件库，也不发起网络请求。文件必须能被 CoreAudio 识别、不超过 10 秒且不超过 32 MiB；验证成功后，插件会把副本保存在 Codex 的本地应用支持目录中。

设置卡片每次打开或重新展开时都会从本地服务重新读取当前设置；如果读取失败，会保留最近可用内容并提供“重新加载设置”按钮。

如果当前客户端无法显示插件 UI，原有 macOS 文件选择器仍会作为兼容回退；用户无需编辑 JSON、环境变量或内部路径。

## 分类规则

插件优先识别等待用户操作；其余回复如果调用过工具、处理时间达到 30 秒，或包含明确完成信号，则按任务完成处理；其他回复按普通回答处理。普通终端命令不会播放等待提示音，终端授权提醒默认关闭并可在设置卡片中开启；显式请求用户输入和非终端授权仍会提醒。同一轮重复等待事件只播放一次。该规则不会修改助手回复，但边界场景可能出现误分类。

播放失败不会阻断 Codex。自定义音频不可用时会先回退对应的内置默认音频；内置音频仍不可用时，再回退 macOS 系统音效。最近一次错误记录在插件数据目录的 `last-error.log` 中。

## 许可证

本插件由 chao 以 [MIT License](./LICENSE) 发布。

---

## English

Task Complete Notifier is a local macOS plugin for Codex. It identifies the current interaction scenario and plays a different sound through the current system audio output device. It also provides an in-chat visual settings card.

- Waiting for the user to choose, confirm, authorize, or provide information: bundled `需要操作.mp3`
- A regular answer has finished: bundled `回答结束.mp3`
- An execution task has completed: bundled `任务完成.mp3`

### Usage

After installing the plugin and reviewing and trusting its hooks, start a new Codex task so the plugin can be loaded. Say **"Open notification sound settings"** to open the visual settings card, where you can:

- Choose a separate audio file for each of the three scenarios
- See whether each sound is bundled or custom, together with its file name and duration
- Preview one sound or all three sounds in sequence
- Restore one sound or all sounds to their bundled defaults
- Choose whether to play the waiting sound when a terminal command actually requires authorization; this option is off by default

You can also use natural-language commands such as:

- "Set the sound for when you need my input"
- "Set the answer-finished sound"
- "Set the task-completed sound"
- "Test all three notification sounds"
- "Show my current notification sound settings"
- "Enable terminal authorization alerts"
- "Disable terminal authorization alerts"
- "Restore all default notification sounds"

The settings card uses the system file picker. Audio data is transferred in local chunks through the bundled MCP server; it is not uploaded to the ChatGPT file library, and the plugin makes no network requests. Files must be readable by CoreAudio, no longer than 10 seconds, and no larger than 32 MiB. After validation, the plugin stores a local copy in Codex's application support directory.

The settings card reloads the current local configuration whenever it is opened or expanded again. If loading fails, the card keeps the most recent available state and displays a **Reload settings** button.

If the client cannot display plugin UI, the original macOS file picker remains available as a compatibility fallback. Users do not need to edit JSON, environment variables, or internal paths.

### Optional CLI fallback

The visual settings card and natural-language commands are the recommended interfaces. For troubleshooting on a client without plugin UI, the bundled Python script also provides a local CLI:

```bash
python3 skills/task-complete-notifier/scripts/notifier.py choose waiting
python3 skills/task-complete-notifier/scripts/notifier.py test all
python3 skills/task-complete-notifier/scripts/notifier.py status
python3 skills/task-complete-notifier/scripts/notifier.py reset all
```

Run these commands from the plugin root. The available scenario identifiers are `waiting`, `answer`, and `complete`.

### Classification rules

Requests that clearly wait for user input take priority. Other responses are classified as task completion when the turn used tools, lasted at least 30 seconds, or contains a clear completion signal; all remaining responses are treated as regular answers. Ordinary terminal commands do not play the waiting sound. Terminal authorization alerts are off by default and can be enabled in the settings card. Explicit user-input requests and non-terminal authorization requests still play the waiting sound, and duplicate waiting events in the same turn play only once.

The classifier is heuristic and does not modify assistant responses, so edge cases may occasionally be classified incorrectly.

Playback failures never interrupt Codex. If a custom sound is unavailable, the plugin first falls back to the corresponding bundled sound. If the bundled sound is also unavailable, it falls back to the matching macOS system sound. The most recent error is written to `last-error.log` in the plugin data directory.

### License

Released by chao under the [MIT License](./LICENSE).
