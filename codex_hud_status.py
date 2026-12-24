#!/usr/bin/env python3
"""Render a Naruto-themed tmux HUD from local Codex session counters."""

from __future__ import annotations

import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11 fallback
    tomllib = None


BASE = Path(__file__).resolve().parent
QUOTES = [item["text"] for item in json.loads((BASE / "naruto-quotes.json").read_text())["quotes"]]
SPRITES = json.loads((BASE / "naruto-sprites.json").read_text())
PALETTE = {
    "background": "#101320",
    "orange": "#ff9d55",
    "cyan": "#65d6e8",
    "green": "#76dfaa",
    "amber": "#ffd166",
    "red": "#ff668c",
    "violet": "#c6a0ff",
    "muted": "#9aa7bf",
}


def when(value: str | None) -> float:
    if not value:
        return 0.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Modern task lifecycle fields use Unix milliseconds; JSONL timestamps
        # remain ISO strings. Accept Unix seconds for older event producers.
        return value/1000 if value >= 100_000_000_000 else float(value)
    if not isinstance(value, str): return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def tail_rows(path: Path, max_bytes: int = 1_500_000) -> list[dict]:
    try:
        with path.open("rb") as file:
            size = file.seek(0, os.SEEK_END)
            start = max(0, size - max_bytes)
            file.seek(start)
            if start:
                file.readline()
            data = file.read()
    except OSError:
        return []
    rows = []
    for line in data.splitlines():
        try:
            rows.append(json.loads(line))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
    return rows


def session_meta(path: Path) -> dict:
    try:
        with path.open("rb") as file:
            row = json.loads(file.readline())
        return row.get("payload", {}) if row.get("type") == "session_meta" else {}
    except (OSError, json.JSONDecodeError):
        return {}


def recent_paths(home: Path, since: float) -> list[Path]:
    root = home / "sessions"
    if not root.exists():
        return []
    paths = []
    for path in root.rglob("rollout-*.jsonl"):
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if modified >= since - 30:
            paths.append((modified, path))
    return [path for _, path in sorted(paths, reverse=True)[:40]]


def session_by_id(home: Path, session_id: str) -> Path | None:
    if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", session_id):
        return None
    return next((home / "sessions").rglob(f"rollout-*-{session_id}.jsonl"), None)


def choose_session(paths: list[Path], cwd: str, since: float, *, cli_only: bool = False) -> Path | None:
    for path in paths:
        meta = session_meta(path)
        source = meta.get("source")
        if isinstance(source, str) and ("cli" in source.lower() or "tui" in source.lower()):
            if not cwd or meta.get("cwd") == cwd:
                return path
    if cli_only:
        return None
    for path in paths:
        meta = session_meta(path)
        if meta.get("cwd") == cwd and not isinstance(meta.get("source"), dict):
            return path
    return None


_CONFIG_MODEL_CACHE: dict[Path, tuple[tuple[int, int], tuple[str, str]]] = {}


def config_model(home: Path) -> tuple[str, str]:
    if tomllib is None:
        return "Codex", ""
    path = home / "config.toml"
    try:
        info = path.stat()
        signature = info.st_mtime_ns, info.st_size
        cached = _CONFIG_MODEL_CACHE.get(path)
        if cached and cached[0] == signature:
            return cached[1]
        config = tomllib.loads(path.read_text())
        result = str(config.get("model", "Codex")), str(config.get("model_reasoning_effort", ""))
        _CONFIG_MODEL_CACHE[path] = signature, result
        return result
    except (OSError, tomllib.TOMLDecodeError):
        return "Codex", ""


def _has_rate_limit_values(limits: object) -> bool:
    """Reject empty/all-null rate_limits placeholders emitted by newer Codex CLI builds."""
    if not isinstance(limits, dict):
        return False
    for key in ("primary", "secondary"):
        window = limits.get(key)
        if isinstance(window, dict) and isinstance(window.get("used_percent"), (int, float)) and window.get("window_minutes"):
            return True
    return False


def _has_unexpired_limit(limits: tuple[float, dict] | None, now: float) -> bool:
    if not limits or not _has_rate_limit_values(limits[1]):
        return False
    _, data = limits
    for key in ("primary", "secondary"):
        window = data.get(key)
        if not isinstance(window, dict) or not isinstance(window.get("used_percent"), (int, float)):
            continue
        reset = window.get("resets_at")
        if not isinstance(reset, (int, float)) or reset > now:
            return True
    return False


def merge_limits(
    session_limits: tuple[float, dict] | None,
    account_limits: tuple[float, dict] | None,
    now: float,
) -> tuple[float, dict] | None:
    """Prefer the newest valid unexpired account-wide rate limit snapshot."""
    s_ok = _has_unexpired_limit(session_limits, now)
    a_ok = _has_unexpired_limit(account_limits, now)
    if s_ok and a_ok:
        return account_limits if account_limits[0] >= session_limits[0] else session_limits
    if a_ok:
        return account_limits
    if s_ok:
        return session_limits
    return session_limits or account_limits


_ACCOUNT_LIMITS_CACHE: dict[Path, tuple[float, tuple[float, dict] | None]] = {}


def latest_account_limits(home: Path, now: float, ttl: float = 30.0) -> tuple[float, dict] | None:
    """Read the freshest unexpired Codex account quota from recent rollout tails."""
    cached = _ACCOUNT_LIMITS_CACHE.get(home)
    if cached is not None and now - cached[0] < ttl:
        return cached[1]
    root = home / "sessions"
    if not root.exists():
        _ACCOUNT_LIMITS_CACHE[home] = (now, None)
        return None
    recent = []
    for path in root.rglob("rollout-*.jsonl"):
        try:
            recent.append((path.stat().st_mtime, path))
        except OSError:
            continue
    recent.sort(reverse=True)
    best: tuple[float, dict] | None = None
    for _, path in recent[:6]:
        for row in reversed(tail_rows(path, max_bytes=262_144)):
            if row.get("type") != "event_msg":
                continue
            payload = row.get("payload") or {}
            if payload.get("type") != "token_count":
                continue
            rl = payload.get("rate_limits")
            if not _has_rate_limit_values(rl):
                continue
            ts = when(row.get("timestamp"))
            candidate = (ts, rl)
            if _has_unexpired_limit(candidate, now):
                if best is None or ts > best[0]:
                    best = candidate
                break
    _ACCOUNT_LIMITS_CACHE[home] = (now, best)
    return best


def discover_new_session(
    home: Path,
    cwd: str,
    since: float,
    exclude_ids: set[str] | None = None,
) -> tuple[str, Path] | None:
    """Bind a newly launched Codex CLI session when app-server owns the rollout FD."""
    excluded = exclude_ids or set()
    candidates: list[tuple[float, str, Path]] = []
    for path in recent_paths(home, since):
        meta = session_meta(path)
        sid = meta.get("id") or meta.get("session_id") or ""
        if not sid or sid in excluded:
            continue
        source = meta.get("source")
        originator = str(meta.get("originator") or "").lower()
        is_cli = (
            (isinstance(source, str) and ("cli" in source.lower() or "tui" in source.lower()))
            or "tui" in originator
            or "cli" in originator
        )
        if not is_cli:
            continue
        if cwd and meta.get("cwd") != cwd:
            continue
        created = when(meta.get("timestamp"))
        if created and created < since - 5:
            continue
        candidates.append((abs((created or since) - since), sid, path))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    _, sid, path = candidates[0]
    return sid, path


def summarize(rows: list[dict], now: float, fallback_model: tuple[str, str], previous: dict | None = None) -> dict:
    model, effort = fallback_model
    previous = previous or {}
    model, effort = previous.get('model', model), previous.get('effort', effort)
    started, ended = previous.get('_started', 0.0), previous.get('ended', 0.0)
    last_turn_speed = previous.get('speed')
    latest_limits: tuple[float, dict] | None = previous.get('limits')
    context_used = previous.get('context_used')
    total_tokens = previous.get('total_tokens')
    context_window = previous.get('context_window')
    approval = previous.get('approval', 'on-request')
    turn_output = previous.get('_turn_output', 0)
    structured = previous.get('_structured_usage', False)
    signature = previous.get('_usage_signature')
    last_total_output = previous.get('_last_total_output')
    service_tier = previous.get('service_tier')
    tier_known = previous.get('tier_known', False)
    cache_ratio = previous.get('cache_ratio')
    for row in rows:
        timestamp = when(row.get("timestamp"))
        payload = row.get("payload") or {}
        kind = payload.get("type") if row.get("type") == "event_msg" else None
        if row.get("type") == "turn_context":
            model = payload.get("model") or model
            effort = payload.get("effort") or effort
            approval = payload.get("approval_policy") or approval
            if 'service_tier' in payload:
                service_tier, tier_known = payload['service_tier'], True
        elif kind == 'thread_settings_applied':
            settings = payload.get('thread_settings') or {}
            model = settings.get('model') or model
            effort = settings.get('reasoning_effort') or effort
            if 'service_tier' in settings:
                service_tier, tier_known = settings['service_tier'], True
        elif row.get('type') == 'token_usage_record':
            usage = payload.get('turn_token_usage') or {}
            output = usage.get('output_tokens')
            if isinstance(output, (int, float)) and output >= 0:
                turn_output, structured = output, True
                if started and timestamp > started:
                    last_turn_speed = turn_output/(timestamp-started)
        elif kind == "task_started":
            started = when(payload.get('started_at')) or timestamp
            context_window = payload.get('model_context_window') or context_window
            turn_output, structured, last_turn_speed = 0, False, None
        elif kind in {"task_complete", "turn_aborted", "task_cancelled"}:
            ended = when(payload.get('completed_at')) or timestamp
            duration = payload.get('duration_ms')
            seconds = duration/1000 if isinstance(duration, (int, float)) and duration > 0 else ended-started
            last_turn_speed = turn_output/seconds if started and seconds > 0 and turn_output > 0 else None
        elif kind == "token_count":
            info = payload.get("info") or {}
            usage = info.get("total_token_usage") or {}
            last = info.get("last_token_usage") or {}
            output = last.get("output_tokens")
            cumulative = usage.get('output_tokens')
            current_signature = (usage.get('total_tokens'), usage.get('output_tokens'))
            if current_signature != signature and isinstance(output, (int, float)) and output > 0:
                delta = (max(0, cumulative-last_total_output) if isinstance(cumulative, (int, float))
                         and isinstance(last_total_output, (int, float)) else output)
                if not structured: turn_output += delta
                signature = current_signature
                if started and timestamp > started:
                    last_turn_speed = turn_output/(timestamp-started)
            if isinstance(cumulative, (int, float)): last_total_output = cumulative
            total = usage.get("total_tokens")
            if isinstance(total, (int, float)):
                total_tokens = int(total)
            window = info.get("model_context_window")
            if isinstance(window, (int, float)) and window > 0:
                context_window = int(window)
            inputs = last.get("input_tokens")
            outputs = last.get("output_tokens")
            cached_in = last.get("cached_input_tokens")
            if isinstance(inputs, (int, float)) and inputs > 0 and isinstance(cached_in, (int, float)):
                cache_ratio = max(0.0, min(1.0, float(cached_in) / float(inputs)))
            elif isinstance(usage.get("input_tokens"), (int, float)) and usage["input_tokens"] > 0 and isinstance(usage.get("cached_input_tokens"), (int, float)):
                cache_ratio = max(0.0, min(1.0, float(usage["cached_input_tokens"]) / float(usage["input_tokens"])))
            if isinstance(window, (int, float)) and window > 0 and isinstance(inputs, (int, float)):
                context_used = max(0, min(100, round(100 * (inputs + (outputs or 0)) / window)))
            if _has_rate_limit_values(payload.get("rate_limits")):
                latest_limits = (timestamp, payload["rate_limits"])

    busy = bool(started and started > ended)
    return {
        "busy": busy,
        "model": str(model),
        "effort": str(effort),
        "speed": last_turn_speed,
        "limits": latest_limits,
        "context_used": context_used,
        "total_tokens": total_tokens,
        "context_window": context_window,
        "approval": approval,
        "ended": ended,
        "_started": started,
        '_turn_output': turn_output,
        '_structured_usage': structured,
        '_usage_signature': signature,
        '_last_total_output': last_total_output,
        'service_tier': service_tier,
        'tier_known': tier_known,
        'cache_ratio': cache_ratio,
        'speed_label': 'AVG',
    }


_SESSION_COUNTERS: dict[Path, dict] = {}


def session_counters(path: Path | None, now: float, fallback_model: tuple[str, str]) -> dict:
    """Retain turn metadata across large tool outputs without rereading the log."""
    if path is None:
        return summarize([], now, fallback_model)
    try:
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        cached = _SESSION_COUNTERS.get(path)
        if cached is None or cached['identity'] != identity or stat.st_size < cached['offset']:
            cached = {'identity': identity, 'offset': 0,
                      'state': summarize([], now, fallback_model)}
        state = cached['state']
        with path.open('rb') as file:
            file.seek(cached['offset'])
            while True:
                offset = file.tell()
                line = file.readline()
                if not line or not line.endswith(b'\n'):
                    # A writer may still be appending this JSON record.
                    cached['offset'] = offset
                    break
                try:
                    row = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if row.get('type') in ('turn_context', 'event_msg', 'token_usage_record'):
                    state = summarize([row], now, fallback_model, state)
        cached['state'] = state
        _SESSION_COUNTERS[path] = cached
        return dict(state)
    except OSError:
        return summarize([], now, fallback_model)


def limit_percent(limits: tuple[float, dict] | None, minutes: int, now: float) -> str:
    if not limits:
        return "--"
    timestamp, data = limits
    for window in (data.get("primary"), data.get("secondary")):
        if not isinstance(window, dict) or window.get("window_minutes") != minutes:
            continue
        value = window.get("used_percent")
        if not isinstance(value, (int, float)):
            return "--"
        reset = window.get("resets_at")
        if isinstance(reset, (int, float)) and now >= reset:
            return "--"
        suffix = "~" if now - timestamp > 900 else ""
        return f"{round(value):d}%{suffix}"
    return "--"


def reset_progress(limits: tuple[float, dict] | None, minutes: int, now: float) -> tuple[str, str]:
    if not limits:
        return "--", ""
    _, data = limits
    for window in (data.get("primary"), data.get("secondary")):
        if not isinstance(window, dict) or window.get("window_minutes") != minutes:
            continue
        reset = window.get("resets_at")
        if not isinstance(reset, (int, float)) or reset <= now:
            return "--", ""
        period = minutes * 60
        progress = max(0, min(99, round(100 * (now - (reset - period)) / period)))
        remaining = max(0, round(reset - now))
        days, remainder = divmod(remaining, 86400)
        hours = (remainder + 3599) // 3600
        if hours >= 24:
            days += 1
            hours = 0
        countdown = f"剩{days}天{hours}时" if days and hours else f"剩{days}天" if days else f"剩{hours}小时"
        return f"{progress}%", countdown
    return "--", ""


def usage_color(value: str) -> str:
    match = re.match(r"^(\d+)%", value)
    if not match:
        return PALETTE["muted"]
    percent = int(match.group(1))
    if percent >= 80:
        return PALETTE["red"]
    if percent >= 50:
        return PALETTE["amber"]
    return PALETTE["green"]


def paint(text: str, color: str, plain: bool, *, bold: bool = False, background: str | None = None) -> str:
    clean = text.replace("#", "＃").replace("\n", " ").replace("\r", " ")
    if plain:
        return clean
    weight = ",bold" if bold else ""
    backdrop = f",bg={background}" if background else ""
    return f"#[fg={color}{backdrop}{weight}]{clean}#[default]"


def usage_bar(value: str) -> str:
    match = re.match(r"^(\d+)%", value)
    if not match:
        return "▱" * 8
    used = max(0, min(8, round(int(match.group(1)) * 8 / 100)))
    return "▰" * used + "▱" * (8 - used)


def usage_background(value: str) -> str:
    color = usage_color(value)
    if color == PALETTE["green"]:
        return "#19392f"
    if color == PALETTE["amber"]:
        return "#40321f"
    if color == PALETTE["red"]:
        return "#402335"
    return "#262b36"


def avatar_cell(pixels: list[str], plain: bool) -> str:
    colors = [tuple(int(color[index : index + 2], 16) for index in (1, 3, 5)) for color in pixels]
    first = colors[0]
    second = max(colors, key=lambda color: sum((a - b) ** 2 for a, b in zip(color, first)))
    for _ in range(3):
        groups = [[], []]
        for color in colors:
            distances = [sum((a - b) ** 2 for a, b in zip(color, center)) for center in (first, second)]
            groups[0 if distances[0] <= distances[1] else 1].append(color)
        if not groups[0] or not groups[1]:
            break
        first, second = (
            tuple(round(sum(color[channel] for color in group) / len(group)) for channel in range(3))
            for group in groups
        )
    foreground, background = (first, second) if len(groups[0]) <= len(groups[1]) else (second, first)
    bits = (1, 2, 3, 7, 4, 5, 6, 8)
    codepoint = 0
    for color, bit in zip(colors, bits):
        distance_foreground = sum((a - b) ** 2 for a, b in zip(color, foreground))
        distance_background = sum((a - b) ** 2 for a, b in zip(color, background))
        if distance_foreground < distance_background:
            codepoint |= 1 << (bit - 1)
    glyph = chr(0x2800 + codepoint)
    if plain:
        return glyph
    fg = "#%02x%02x%02x" % foreground
    bg = "#%02x%02x%02x" % background
    return f"#[fg={fg},bg={bg}]{glyph}"


def render_avatar(state: dict, now: float, row: int, plain: bool) -> str:
    frame = "talking" if state["busy"] and int(now) % 2 else "idle"
    pixels = SPRITES[frame]
    output = []
    for x in range(0, len(pixels[0]), 2):
        cell = [pixels[row * 4 + y][x + dx] for dx in range(2) for y in range(4)]
        output.append(avatar_cell(cell, plain))
    return "".join(output) + ("" if plain else "#[default]")


def git_branch(cwd: str) -> str:
    if not cwd:
        return ""
    try:
        result = subprocess.run(
            ["git", "-C", cwd, "symbolic-ref", "--quiet", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=0.5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()[:30] if result.returncode == 0 else ""


def current_state(args: argparse.Namespace, now: float, home: Path) -> dict:
    paths = [args.log] if args.log else recent_paths(home, args.since)
    selected = args.log or choose_session(
        paths, args.cwd, args.since,
        cli_only=os.environ.get("CODEX_HUD_CLI_ONLY") == "1",
    )
    fallback = config_model(home)
    state = session_counters(selected, now, fallback)
    state["session_id"] = session_meta(selected).get("id", "") if selected else ""
    if not state["limits"]:
        for path in paths:
            limits = session_counters(path, now, fallback)["limits"]
            if limits:
                state["limits"] = limits
                break
    return state


def cached_state(args: argparse.Namespace, now: float, home: Path) -> dict:
    if not args.cache:
        return current_state(args, now, home)
    lock_path = args.cache.with_suffix(".lock")
    with lock_path.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            cached = json.loads(args.cache.read_text())
            if 0 <= now - cached["time"] < 0.9:
                return cached["state"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        state = current_state(args, now, home)
        with tempfile.NamedTemporaryFile("w", dir=args.cache.parent, prefix=".codex-hud-", delete=False) as temporary:
            json.dump({"time": now, "state": state}, temporary)
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, args.cache)
        return state


def render_row(state: dict, now: float, row: int, plain: bool, cwd: str) -> str:
    avatar = render_avatar(state, now, row, plain)
    week = limit_percent(state["limits"], 10080, now)
    five_hour = limit_percent(state["limits"], 300, now)
    speed = "--" if state["speed"] is None else f"≈{state['speed']:.1f}"
    context = "--" if state["context_used"] is None else f"{state['context_used']}%"
    context_label = "--" if context == "--" else f"≈{context}"
    if row == 0:
        activity = "待命中" if not state["busy"] else "工作中"
        model = state["model"][:22]
        if state["effort"]:
            model += f"/{state['effort']}"
        details = "  ".join(
            [
                paint(" 漩涡鸣人 ", PALETTE["orange"], plain, bold=True, background="#432719"),
                paint(f" {activity} ", PALETTE["green"] if not state["busy"] else PALETTE["cyan"], plain),
                paint(f" ◆ {model} ", PALETTE["violet"], plain, bold=True, background="#2b2440"),
            ]
        )
    elif row == 1:
        quote = QUOTES[int(now // 9) % len(QUOTES)]
        details = paint(f" 「{quote}」", PALETTE["muted"], plain)
    elif row == 2:
        details = paint(f" 周已用 {usage_bar(week)} {week} ", usage_color(week), plain, bold=True, background=usage_background(week))
    elif row == 3:
        details = "  ".join(
            [
                paint(f" 5h 已用 {usage_bar(five_hour)} {five_hour} ", usage_color(five_hour), plain, background=usage_background(five_hour)),
                paint(f" 上下文已用 {usage_bar(context)} {context_label} ", usage_color(context), plain, background=usage_background(context)),
            ]
        )
    else:
        items = [paint(f" ⚡ 近45秒 {speed} tok/s ", PALETTE["cyan"], plain, bold=True, background="#17333d")]
        if state["total_tokens"] is not None:
            items.append(paint(f" 累计 {state['total_tokens']:,} tok ", PALETTE["muted"], plain))
        branch = git_branch(cwd)
        if branch:
            items.append(paint(f" ⎇ {branch} ", PALETTE["violet"], plain))
        details = "  ".join(items)
    return avatar + "  " + details


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--segment", choices=("all", "mascot", "metrics", *(f"row{i}" for i in range(5))), default="all")
    parser.add_argument("--since", type=float, default=0)
    parser.add_argument("--cwd", default="")
    parser.add_argument("--plain", action="store_true")
    parser.add_argument("--log", type=Path, help="Use one session log for a preview")
    parser.add_argument("--cache", type=Path, help="Share one sampled state across tmux rows")
    args = parser.parse_args()
    now = time.time()
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    state = cached_state(args, now, home)
    if args.segment == "all":
        rows = range(5)
    elif args.segment == "mascot":
        rows = [0]
    elif args.segment == "metrics":
        rows = [2]
    else:
        rows = [int(args.segment[-1])]
    for row in rows:
        print(render_row(state, now, row, args.plain, args.cwd))


if __name__ == "__main__":
    main()
