#!/usr/bin/env python3
"""Scenario-aware macOS completion sounds for Codex plugin hooks and settings."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


PLUGIN_NAME = "task-complete-notifier"
PLUGIN_ROOT = Path(__file__).resolve().parents[3]
MAX_AUDIO_SECONDS = 10.0
MAX_AUDIO_BYTES = 32 * 1024 * 1024
LONG_TURN_SECONDS = 30.0
SETTINGS_VERSION = 3

CATEGORIES = ("waiting", "answer", "complete")
CATEGORY_LABELS = {
    "waiting": "等待用户操作",
    "answer": "普通回答结束",
    "complete": "任务处理完成",
}
DEFAULT_SOUNDS = {
    "waiting": PLUGIN_ROOT / "assets" / "sounds" / "需要操作.mp3",
    "answer": PLUGIN_ROOT / "assets" / "sounds" / "回答结束.mp3",
    "complete": PLUGIN_ROOT / "assets" / "sounds" / "任务完成.mp3",
}
SYSTEM_FALLBACK_SOUNDS = {
    "waiting": Path("/System/Library/Sounds/Ping.aiff"),
    "answer": Path("/System/Library/Sounds/Pop.aiff"),
    "complete": Path("/System/Library/Sounds/Glass.aiff"),
}
DEFAULT_PREFERENCES = {
    "notify_terminal_permissions": False,
}
TERMINAL_PERMISSION_TOOLS = {"Bash", "bash", "exec_command", "shell"}

WAITING_RE = re.compile(
    r"(?:请选择|请确认|请提供|请回复|请决定|请授权|请告诉我|"
    r"需要你(?:选择|确认|提供|回复|决定|授权)|"
    r"是否需要|你希望|你想要|方便提供|能否提供)",
    re.IGNORECASE,
)
COMPLETE_RE = re.compile(
    r"(?:已完成|已创建|已修复|已更新|已安装|已部署|已生成|"
    r"测试通过|验证通过|处理完成|配置完成|构建完成|实现完成|"
    r"修改完成|修复完成)",
    re.IGNORECASE,
)


class NotifierError(RuntimeError):
    """A user-facing notifier configuration error."""


def config_dir() -> Path:
    override = os.environ.get("TASK_COMPLETE_NOTIFIER_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Application Support" / "Codex" / PLUGIN_NAME


def data_dir() -> Path:
    override = os.environ.get("TASK_COMPLETE_NOTIFIER_DATA_DIR")
    if override:
        return Path(override).expanduser()
    plugin_data = os.environ.get("PLUGIN_DATA")
    if plugin_data:
        return Path(plugin_data).expanduser()
    return config_dir() / "runtime"


def player_path() -> str:
    return os.environ.get("TASK_COMPLETE_NOTIFIER_PLAYER", "/usr/bin/afplay")


def afinfo_path() -> str:
    return os.environ.get("TASK_COMPLETE_NOTIFIER_AFINFO", "/usr/bin/afinfo")


def osascript_path() -> str:
    return os.environ.get("TASK_COMPLETE_NOTIFIER_OSASCRIPT", "/usr/bin/osascript")


def current_time() -> float:
    override = os.environ.get("TASK_COMPLETE_NOTIFIER_NOW")
    if override is not None:
        return float(override)
    return time.time()


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary_path, path)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


def log_error(message: str) -> None:
    try:
        directory = data_dir()
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).isoformat()
        (directory / "last-error.log").write_text(
            f"{stamp} {message.strip()}\n", encoding="utf-8"
        )
    except OSError:
        pass


def read_hook_input() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Hook input must be a JSON object")
    return payload


def turn_key(event: dict[str, Any]) -> str:
    raw = event.get("turn_id") or event.get("session_id") or "unknown-turn"
    return str(raw)


def state_path(event: dict[str, Any]) -> Path:
    digest = hashlib.sha256(turn_key(event).encode("utf-8")).hexdigest()
    return data_dir() / "turns" / f"{digest}.json"


def load_state(event: dict[str, Any]) -> dict[str, Any]:
    path = state_path(event)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    payload.setdefault("turn_id", turn_key(event))
    payload.setdefault("started_at", current_time())
    payload.setdefault("used_tool", False)
    payload.setdefault("tools", [])
    return payload


def save_state(event: dict[str, Any], state: dict[str, Any]) -> None:
    atomic_write_json(state_path(event), state)


def remove_state(event: dict[str, Any]) -> None:
    try:
        state_path(event).unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        log_error(f"Unable to remove turn state: {error}")


def settings_path() -> Path:
    return config_dir() / "settings.json"


def empty_settings() -> dict[str, Any]:
    return {
        "version": SETTINGS_VERSION,
        "custom_audio": {},
        "preferences": DEFAULT_PREFERENCES.copy(),
    }


def normalize_preferences(raw: Any) -> dict[str, bool]:
    preferences = DEFAULT_PREFERENCES.copy()
    if isinstance(raw, dict):
        value = raw.get("notify_terminal_permissions")
        if isinstance(value, bool):
            preferences["notify_terminal_permissions"] = value
    return preferences


def normalize_audio_entry(raw: Any) -> Optional[dict[str, Any]]:
    if isinstance(raw, str) and raw:
        return {
            "path": raw,
            "file_name": Path(raw).name,
            "duration_seconds": None,
        }
    if not isinstance(raw, dict):
        return None
    raw_path = raw.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        return None
    raw_name = raw.get("file_name")
    file_name = Path(raw_name).name if isinstance(raw_name, str) and raw_name else Path(raw_path).name
    raw_duration = raw.get("duration_seconds")
    duration = float(raw_duration) if isinstance(raw_duration, (int, float)) else None
    return {
        "path": raw_path,
        "file_name": file_name,
        "duration_seconds": duration,
    }


def load_settings() -> dict[str, Any]:
    try:
        payload = json.loads(settings_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return empty_settings()
    if not isinstance(payload, dict):
        return empty_settings()
    custom_audio = payload.get("custom_audio")
    if not isinstance(custom_audio, dict):
        custom_audio = {}
    normalized = {}
    for category, raw_entry in custom_audio.items():
        if category not in CATEGORIES:
            continue
        entry = normalize_audio_entry(raw_entry)
        if entry is not None:
            normalized[category] = entry
    return {
        "version": SETTINGS_VERSION,
        "custom_audio": normalized,
        "preferences": normalize_preferences(payload.get("preferences")),
    }


def save_settings(settings: dict[str, Any]) -> None:
    atomic_write_json(settings_path(), settings)


def require_category(category: str) -> str:
    if category not in CATEGORIES:
        raise NotifierError("未知提示音场景。可用场景：waiting、answer、complete。")
    return category


def configured_audio(category: str) -> Optional[Path]:
    settings = load_settings()
    entry = normalize_audio_entry(settings["custom_audio"].get(category))
    if entry is None:
        return None
    raw_path = entry["path"]
    root = config_dir().resolve()
    candidate = (config_dir() / raw_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        log_error(f"Ignored unsafe custom audio path for {category}: {raw_path}")
        return None
    if not candidate.is_file() or not os.access(candidate, os.R_OK):
        return None
    return candidate


def selected_audio(category: str) -> tuple[Path, bool]:
    custom = configured_audio(category)
    if custom is not None:
        return custom, True
    return DEFAULT_SOUNDS[category], False


def parse_duration(output: str) -> Optional[float]:
    patterns = (
        r"estimated\s+duration\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*sec",
        r"duration\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*sec",
        r"^\s*([0-9]+(?:\.[0-9]+)?)\s*$",
    )
    for pattern in patterns:
        match = re.search(pattern, output, re.IGNORECASE | re.MULTILINE)
        if match:
            return float(match.group(1))
    return None


def validate_audio(source: Path) -> float:
    source = source.expanduser().resolve()
    if not source.is_file() or not os.access(source, os.R_OK):
        raise NotifierError("所选音频文件不存在或不可读取，现有设置未改变。")
    try:
        size = source.stat().st_size
    except OSError as error:
        raise NotifierError(f"无法读取音频文件：{error}。现有设置未改变。") from error
    if size > MAX_AUDIO_BYTES:
        raise NotifierError(
            f"音频文件不能超过 {MAX_AUDIO_BYTES // (1024 * 1024)} MiB；现有设置未改变。"
        )
    try:
        result = subprocess.run(
            [afinfo_path(), "-r", str(source)],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NotifierError(f"无法检查音频文件：{error}。现有设置未改变。") from error
    combined = f"{result.stdout}\n{result.stderr}"
    if result.returncode != 0:
        raise NotifierError("所选文件不是 macOS 可识别的音频，现有设置未改变。")
    duration = parse_duration(combined)
    if duration is None or duration <= 0:
        raise NotifierError("无法读取音频时长，现有设置未改变。")
    if duration > MAX_AUDIO_SECONDS:
        raise NotifierError(
            f"提示音时长为 {duration:.1f} 秒，不能超过 {MAX_AUDIO_SECONDS:.0f} 秒；现有设置未改变。"
        )
    return duration


def safe_suffix(source: Path) -> str:
    suffix = source.suffix.lower()
    if re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
        return suffix
    return ".audio"


def clean_file_name(value: Optional[str], fallback: str) -> str:
    candidate = Path(value).name if isinstance(value, str) and value else fallback
    candidate = "".join(character for character in candidate if character >= " " and character != "\x7f")
    candidate = candidate.strip()
    return candidate[:255] or fallback


def audio_duration_or_none(path: Path) -> Optional[float]:
    try:
        return validate_audio(path)
    except NotifierError:
        return None


def settings_snapshot() -> dict[str, Any]:
    settings = load_settings()
    rows = []
    for category in CATEGORIES:
        audio_path, is_custom = selected_audio(category)
        entry = normalize_audio_entry(settings["custom_audio"].get(category))
        duration = entry.get("duration_seconds") if is_custom and entry else None
        if duration is None:
            duration = audio_duration_or_none(audio_path)
        file_name = (
            entry.get("file_name")
            if is_custom and entry
            else DEFAULT_SOUNDS[category].name
        )
        rows.append(
            {
                "category": category,
                "label": CATEGORY_LABELS[category],
                "source": "custom" if is_custom else "default",
                "file_name": file_name,
                "duration_seconds": round(duration, 3) if duration is not None else None,
                "default_file_name": DEFAULT_SOUNDS[category].name,
            }
        )
    return {
        "ok": True,
        "settings": rows,
        "preferences": normalize_preferences(settings.get("preferences")),
        "limits": {
            "max_duration_seconds": MAX_AUDIO_SECONDS,
            "max_file_bytes": MAX_AUDIO_BYTES,
        },
    }


def set_preference(name: str, value: str) -> dict[str, Any]:
    if name != "notify_terminal_permissions":
        raise NotifierError("未知提醒选项，现有设置未改变。")
    normalized_value = value.strip().lower()
    if normalized_value not in ("true", "false"):
        raise NotifierError("提醒选项值无效，现有设置未改变。")
    settings = load_settings()
    preferences = normalize_preferences(settings.get("preferences"))
    preferences[name] = normalized_value == "true"
    settings["preferences"] = preferences
    save_settings(settings)
    payload = settings_snapshot()
    payload["message"] = (
        "已开启终端命令授权提醒。"
        if preferences[name]
        else "已关闭终端命令授权提醒。"
    )
    return payload


def run_player(audio_path: Path) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            [player_path(), str(audio_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)
    error_text = (result.stderr or result.stdout).strip()
    return result.returncode == 0, error_text or f"播放器退出码 {result.returncode}"


def play_sound(category: str) -> bool:
    category = require_category(category)
    audio_path, is_custom = selected_audio(category)
    candidates = [audio_path]
    if is_custom:
        candidates.append(DEFAULT_SOUNDS[category])
    candidates.append(SYSTEM_FALLBACK_SOUNDS[category])

    attempted: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved in attempted:
            continue
        attempted.add(resolved)
        success, error = run_player(candidate)
        if success:
            return True
        log_error(f"Failed to play {category} sound {candidate}: {error}")
    return False


def launch_sound(category: str) -> None:
    category = require_category(category)
    if os.environ.get("TASK_COMPLETE_NOTIFIER_SYNC_PLAYBACK") == "1":
        play_sound(category)
        return
    try:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "_play", category],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=os.environ.copy(),
        )
    except OSError as error:
        log_error(f"Unable to launch {category} sound: {error}")


def set_audio(
    category: str,
    source: Path,
    original_file_name: Optional[str] = None,
    emit_text: bool = True,
) -> dict[str, Any]:
    category = require_category(category)
    source = source.expanduser().resolve()
    duration = validate_audio(source)
    display_name = clean_file_name(original_file_name, source.name)
    destination_dir = config_dir() / "custom"
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / f"{category}{safe_suffix(Path(display_name))}"

    if source != destination.resolve():
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{category}.", suffix=safe_suffix(source), dir=destination_dir
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, destination)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    settings = load_settings()
    previous_entry = normalize_audio_entry(settings["custom_audio"].get(category))
    settings["custom_audio"][category] = {
        "path": str(destination.relative_to(config_dir())),
        "file_name": display_name,
        "duration_seconds": round(duration, 3),
    }
    save_settings(settings)

    if previous_entry is not None:
        previous = (config_dir() / previous_entry["path"]).resolve()
        if previous != destination.resolve():
            try:
                previous.relative_to((config_dir() / "custom").resolve())
                previous.unlink(missing_ok=True)
            except (ValueError, OSError):
                pass

    message = f"已设置“{CATEGORY_LABELS[category]}”提示音（{duration:.1f} 秒）。"
    preview_succeeded = play_sound(category)
    if emit_text:
        print(f"{message}现在试听。")
        if not preview_succeeded:
            print("试听失败；设置已保存，运行时会先回退内置默认音频，必要时再使用系统音效。")
    payload = settings_snapshot()
    payload.update(
        {
            "message": message,
            "preview_succeeded": preview_succeeded,
        }
    )
    return payload


def choose_audio(category: str) -> None:
    category = require_category(category)
    prompt = f"选择“{CATEGORY_LABELS[category]}”提示音（最长 10 秒）"
    script = f'POSIX path of (choose file with prompt "{prompt}")'
    try:
        result = subprocess.run(
            [osascript_path(), "-e", script],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NotifierError(f"无法打开音频文件选择器：{error}") from error
    if result.returncode != 0:
        detail = f"{result.stdout}\n{result.stderr}".lower()
        if "cancel" in detail or "取消" in detail or result.returncode == 1:
            print("已取消选择，现有提示音设置未改变。")
            return
        raise NotifierError("音频文件选择器未能返回文件，现有设置未改变。")
    selected = result.stdout.strip()
    if not selected:
        print("未选择文件，现有提示音设置未改变。")
        return
    set_audio(category, Path(selected))


def reset_audio(target: str, emit_text: bool = True) -> dict[str, Any]:
    categories = CATEGORIES if target == "all" else (require_category(target),)
    settings = load_settings()
    removed_paths: list[Path] = []
    for category in categories:
        entry = normalize_audio_entry(settings["custom_audio"].pop(category, None))
        if entry is not None:
            removed_paths.append((config_dir() / entry["path"]).resolve())
    save_settings(settings)
    custom_root = (config_dir() / "custom").resolve()
    for path in removed_paths:
        try:
            path.relative_to(custom_root)
            path.unlink(missing_ok=True)
        except (ValueError, OSError):
            pass
    if target == "all":
        message = "已恢复三类内置默认提示音。"
    else:
        message = f"已恢复“{CATEGORY_LABELS[target]}”的内置默认提示音。"
    if emit_text:
        print(message)
    payload = settings_snapshot()
    payload["message"] = message
    return payload


def show_status() -> None:
    print("当前提示音设置：")
    for category in CATEGORIES:
        audio_path, is_custom = selected_audio(category)
        source_label = "自定义" if is_custom else "内置默认"
        print(f"- {CATEGORY_LABELS[category]}：{source_label}（{audio_path}）")
    preferences = normalize_preferences(load_settings().get("preferences"))
    terminal_status = "开启" if preferences["notify_terminal_permissions"] else "关闭"
    print(f"- 终端命令授权提醒：{terminal_status}")


def test_audio(target: str, emit_text: bool = True) -> dict[str, Any]:
    categories = CATEGORIES if target == "all" else (require_category(target),)
    for category in categories:
        if emit_text:
            print(f"试听“{CATEGORY_LABELS[category]}”提示音。")
        if not play_sound(category):
            raise NotifierError(f"“{CATEGORY_LABELS[category]}”提示音播放失败。")
    payload = settings_snapshot()
    payload["message"] = "三类提示音试听完成。" if target == "all" else f"“{CATEGORY_LABELS[target]}”提示音试听完成。"
    return payload


def hook_user_prompt(event: dict[str, Any]) -> None:
    state = {
        "turn_id": turn_key(event),
        "started_at": current_time(),
        "used_tool": False,
        "tools": [],
        "permission_requested": False,
    }
    save_state(event, state)


def hook_tool_use(event: dict[str, Any]) -> None:
    state = load_state(event)
    tool_name = str(event.get("tool_name") or "unknown")
    state["used_tool"] = True
    tools = state.get("tools")
    if not isinstance(tools, list):
        tools = []
    if tool_name not in tools and len(tools) < 32:
        tools.append(tool_name)
    state["tools"] = tools
    if tool_name.endswith("request_user_input"):
        state["requested_user_input"] = True
        should_play = state.get("attention_played_at") is None
        if should_play:
            state["attention_played_at"] = current_time()
        save_state(event, state)
        if should_play:
            launch_sound("waiting")
        return
    save_state(event, state)


def hook_permission(event: dict[str, Any]) -> None:
    state = load_state(event)
    tool_name = str(event.get("tool_name") or "unknown")
    state["used_tool"] = True
    state["permission_requested"] = True
    permission_tools = state.get("permission_tools")
    if not isinstance(permission_tools, list):
        permission_tools = []
    if tool_name not in permission_tools and len(permission_tools) < 32:
        permission_tools.append(tool_name)
    state["permission_tools"] = permission_tools

    preferences = normalize_preferences(load_settings().get("preferences"))
    terminal_permission = tool_name in TERMINAL_PERMISSION_TOOLS
    should_play = (
        (not terminal_permission or preferences["notify_terminal_permissions"])
        and state.get("attention_played_at") is None
    )
    if should_play:
        state["attention_played_at"] = current_time()
    save_state(event, state)
    if should_play:
        launch_sound("waiting")


def asks_for_user_input(message: str) -> bool:
    stripped = message.rstrip()
    if stripped.endswith(("?", "？")):
        return True
    return WAITING_RE.search(stripped[-500:]) is not None


def classify_stop(event: dict[str, Any], state: dict[str, Any]) -> str:
    message = str(event.get("last_assistant_message") or "")
    if asks_for_user_input(message):
        return "waiting"
    elapsed = max(0.0, current_time() - float(state.get("started_at", current_time())))
    used_tool = bool(state.get("used_tool"))
    if used_tool or elapsed >= LONG_TURN_SECONDS or COMPLETE_RE.search(message):
        return "complete"
    return "answer"


def hook_stop(event: dict[str, Any]) -> None:
    state = load_state(event)
    category = classify_stop(event, state)
    waiting_already_played = (
        category == "waiting" and state.get("attention_played_at") is not None
    )
    remove_state(event)
    if not waiting_already_played:
        launch_sound(category)
    print(json.dumps({"continue": True}))


def usage() -> str:
    return (
        "用法：notifier.py choose <waiting|answer|complete> | "
        "set <场景> <音频路径> | test <场景|all> | status | reset <场景|all>"
    )


def run_command(arguments: list[str]) -> int:
    if not arguments:
        raise NotifierError(usage())
    command = arguments[0]

    if command.startswith("hook-"):
        event = read_hook_input()
        if command == "hook-user-prompt":
            hook_user_prompt(event)
        elif command == "hook-tool-use":
            hook_tool_use(event)
        elif command == "hook-permission":
            hook_permission(event)
        elif command == "hook-stop":
            hook_stop(event)
        else:
            raise NotifierError(f"未知 Hook 命令：{command}")
        return 0

    if command == "_play" and len(arguments) == 2:
        play_sound(arguments[1])
        return 0
    if command == "choose" and len(arguments) == 2:
        choose_audio(arguments[1])
        return 0
    if command == "set" and len(arguments) == 3:
        set_audio(arguments[1], Path(arguments[2]))
        return 0
    if command == "test" and len(arguments) == 2:
        test_audio(arguments[1])
        return 0
    if command == "status" and len(arguments) == 1:
        show_status()
        return 0
    if command == "reset" and len(arguments) == 2:
        reset_audio(arguments[1])
        return 0
    if command == "status-json" and len(arguments) == 1:
        print(json.dumps(settings_snapshot(), ensure_ascii=False))
        return 0
    if command == "set-json" and len(arguments) in (3, 4):
        original_name = arguments[3] if len(arguments) == 4 else None
        payload = set_audio(arguments[1], Path(arguments[2]), original_name, emit_text=False)
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    if command == "test-json" and len(arguments) == 2:
        print(json.dumps(test_audio(arguments[1], emit_text=False), ensure_ascii=False))
        return 0
    if command == "reset-json" and len(arguments) == 2:
        print(json.dumps(reset_audio(arguments[1], emit_text=False), ensure_ascii=False))
        return 0
    if command == "set-preference-json" and len(arguments) == 3:
        print(json.dumps(set_preference(arguments[1], arguments[2]), ensure_ascii=False))
        return 0
    raise NotifierError(usage())


def main() -> int:
    arguments = sys.argv[1:]
    command = arguments[0] if arguments else ""
    try:
        return run_command(arguments)
    except Exception as error:  # Hooks must never interrupt Codex.
        log_error(f"{command or 'unknown'} failed: {error}")
        if command == "hook-stop":
            print(json.dumps({"continue": True}))
            return 0
        if command.startswith("hook-"):
            return 0
        if command.endswith("-json"):
            message = str(error) if isinstance(error, NotifierError) else f"提示音操作失败：{error}"
            print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
        elif isinstance(error, NotifierError):
            print(str(error), file=sys.stderr)
        else:
            print(f"提示音操作失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
