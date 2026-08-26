---
name: task-complete-notifier
description: Open the visual settings UI, configure, preview, reset, or troubleshoot the macOS sounds played by the Task Complete Notifier plugin. Use when the user asks to set, change, test, inspect, or restore Codex task notification sounds. Do not use for general audio playback or media editing.
---

# 任务完成提示音设置

优先使用插件 MCP 工具 `open_notification_sound_settings` 打开会话内可视化设置卡片。用户可以在卡片中选择、试听或恢复三类提示音，并设置是否在终端命令需要授权时提醒；音频通过本地 MCP 分块传输，不使用 ChatGPT 文件库或网络上传。

如果当前客户端没有加载该工具或无法显示插件 UI，再使用本 Skill 目录下的 `scripts/notifier.py` 作为兼容回退。先相对当前 `SKILL.md` 解析脚本的绝对路径，再以带引号的绝对路径运行；不要依赖会话工作目录、猜测插件安装缓存路径，也不要让用户编辑内部配置文件。

场景映射：

- `waiting`：等待用户选择、确认、授权或补充信息；内置默认 `需要操作.mp3`。
- `answer`：普通回答结束；内置默认 `回答结束.mp3`。
- `complete`：执行型任务处理完成；内置默认 `任务完成.mp3`。

终端命令授权提醒默认关闭。普通终端命令不会播放等待提示音；显式请求用户选择或回答、非终端授权仍会提醒。同一轮重复出现等待事件时只播放一次。

根据用户意图选择一个明确操作：

- 打开、设置、更改或查看提示音且未提供文件路径：调用 `open_notification_sound_settings`，不要先调用脚本。
- 开启或关闭终端命令授权提醒：调用 `open_notification_sound_settings`，让用户操作卡片中的业务开关；不要让模型调用仅 UI 可见的底层偏好工具。
- 当前客户端不支持 UI 时，设置但未提供文件路径：`python3 "<脚本绝对路径>" choose <场景>`，打开 macOS 文件选择器。
- 设置且已提供本地文件路径：`python3 "<脚本绝对路径>" set <场景> "<音频路径>"`。
- 试听单类：`python3 "<脚本绝对路径>" test <场景>`。
- 依次试听三类：`python3 "<脚本绝对路径>" test all`。
- 查看设置：`python3 "<脚本绝对路径>" status`。
- 恢复单类默认值：`python3 "<脚本绝对路径>" reset <场景>`。
- 恢复全部默认值：`python3 "<脚本绝对路径>" reset all`。

设置操作会自行校验、复制并试听音频。文件选择被取消、传输中断或校验失败时，不得改动现有设置。直接向用户转述工具或脚本的中文结果；失败时说明仍保留原设置或已回退默认音效。
