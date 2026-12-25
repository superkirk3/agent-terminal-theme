#!/usr/bin/env python3
"""Portable AI CLI status line for Claude Code, Codex, Copilot, and Antigravity (agy)."""

try:
    import fcntl
except ImportError:
    fcntl = None
import json
import os
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
import unicodedata
import zlib

from lazy_modules import LazyModule
from theme_config import FLAGSHIP_STYLES, STYLES, effective_preferences, session_key
import theme_sessions

subprocess = LazyModule("subprocess")


RESET = "\x1b[0m"
BOLD = "\x1b[1m"
ITALIC = "\x1b[3m"
# Refined dark editorial palette: crisp off-white ink, airy slate neutrals, soft luminous accents.
PALETTE = {
    "text": (238, 241, 248),
    "subtext": (172, 182, 204),
    "muted": (114, 126, 152),
    "dim": (82, 92, 114),
    "label": (124, 146, 184),
    "frame": (64, 73, 94),
    "dark": (52, 60, 78),
    "surface": (26, 30, 41),
    "surface_hi": (36, 42, 56),
    "ink": (14, 17, 25),
    "cyan": (104, 212, 248),
    "blue": (138, 180, 248),
    "green": (102, 224, 168),
    "amber": (248, 200, 112),
    "orange": (245, 160, 96),
    "red": (246, 122, 144),
    "accent": (245, 160, 96),       # harmonized per cast character
    "accent2": (255, 206, 84),      # second stop of the character gradient
    "accent_dim": (108, 98, 108),   # delicate accent-tinted hairline border
    "accent_tint": (40, 34, 38),    # soft tonal container for accent badges
}
_SPINNER = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧")
QUOTE_PAIRS = (
    ("Believe it!", "说到做到，这就是我的忍道！"),
    ("I'll become Hokage!", "总有一天，我要成为火影！"),
    ("Never give up!", "别想让我放弃！"),
    ("I won't leave you alone!", "我不会让你独自一人！"),
)
TALK_FRAMES = {
    "happy": tuple(f"happy-talk-{frame:02d}" for frame in range(17)),
    "calm": tuple(f"calm-talk-{frame:02d}" for frame in range(16)),
    "urgent": tuple(f"urgent-talk-{frame:02d}" for frame in range(8)),
    "frenzy": tuple(f"frenzy-{frame:02d}" for frame in range(8)),
    "rage": tuple(f"rage-talk-{frame:02d}" for frame in range(9)),
}
THOUGHT_STORY = (
    [("HAPPY", f"thought-natural-{frame:02d}") for frame in (0, 1, 4, 7)]
    + [("LAUGH", f"thought-joy-{frame:02d}") for frame in range(0, 9)]
    + [("RASENGAN", f"rasengan-{frame:02d}") for frame in range(7)]
    + [("HAPPY", f"thought-natural-{frame:02d}") for frame in (9, 10, 12, 15, 20)]
    + [("LAUGH", f"thought-joy-{frame:02d}") for frame in range(9)]
    + [("HAPPY", f"thought-natural-{frame:02d}") for frame in (23, 24)]
)
# Frame stems per animation. Kitty-protocol terminals loop them natively;
# the iTerm/ANSI paths step one frame per refresh.
ANIMATIONS = {
    "happy-talk": TALK_FRAMES["happy"],
    "frenzy": TALK_FRAMES["frenzy"],
    "rage-talk": TALK_FRAMES["rage"],
    "thinking": tuple(source for _, source in THOUGHT_STORY),
    **{f"{mood}-idle": (f"{mood}-idle",) for mood in ("happy", "calm", "frenzy", "rage")},
}
ESCAPE = re.compile(r"\x1b\[[0-9;]*m")
_ESCAPE_SPLIT = re.compile(r"(\x1b\[[0-9;]*m)")
HEAT = ("cyan", "cyan", "green", "amber", "red")
SCAN = (0, 1, 2, 3, 4, 3, 2, 1)
MARKER = "UZUMAKI·NARUTO"
# Portrait size in terminal cells (columns, rows).
AVATAR = (10, 5)
PENDING_IMAGE = []
PENDING_UPLOADS = []
PENDING_ANIMATION = []
PORTRAIT = []
# Kitty graphics via Unicode placeholders (Ghostty, kitty, Rex, iTerm2 >= 3.7.3):
# upload once, then print placeholder text; tmux moves it like any other text.
KITTY_PLACEHOLDER = "\U0010EEEE"
KITTY_DIACRITICS = (0x0305, 0x030D, 0x030E, 0x0310, 0x0312)  # values 0-4
# Claude Code drops to 256 colours inside tmux, so an image id is a 256-colour
# index plus a most-significant byte carried by a third diacritic.
KITTY_MSB, KITTY_MSB_DIACRITIC = 7, 0x033F
KITTY_GAP_MS = 120
KITTY_TTL = 600  # re-upload now and then in case the terminal dropped the image

# Cast: one anime character per Claude session (cast.json + tools/build_cast.py).
CAST_DIR = Path(__file__).parent / "assets" / "cast"
CAST_STATES = ("done", "idle", "sleep", "think", "talk", "tool", "wait", "error", "power")
# Missing animation -> try these in order.
CAST_FALLBACK = {"done": ("idle",), "sleep": ("idle",), "wait": ("talk", "idle"),
                 "error": ("think", "idle"), "power": ("tool", "idle"),
                 "think": ("idle",), "talk": ("idle",), "tool": ("idle",)}
CAST_LABELS = {"done": "DONE", "idle": "CHILL", "sleep": "ZZZ", "think": "THINKING",
               "talk": "TALK", "tool": "ACTION", "wait": "NEEDS YOU", "error": "OOPS",
               "power": "LIMIT"}
CAST_TONES = {"done": "green", "idle": "blue", "sleep": "muted", "think": "amber",
              "talk": "cyan", "tool": "accent", "wait": "red", "error": "red", "power": "red"}
CAST_ACTIVE = 300  # sessions seen this recently keep their character to themselves
CAST_TOUCH = 60  # refresh a session's registry entry at most this often
GIT_TTL = 15  # seconds before re-running git status while HEAD and index are unchanged
# Seconds to trust the last `rex block call`. Only a running tool can turn into a
# permission prompt, and a blocked/error state has to clear quickly.
REX_TTL_LIVE, REX_TTL = 3, 15
# Same heuristic as tmux-agents: a permission prompt or question at the bottom.
WAIT_RE = re.compile(r"❯\s*1\.\s*Yes|\bDo you (want|trust)\b|enter to select", re.I)
_CAST, _KEYS = [], []
_GIT_CACHE = {}
_ANIM_CACHE = {}
_PORTRAIT_CACHE = {}
_TRANSCRIPT_CACHE = {}
_TTY_CACHE = []


def _uid():
    return os.getuid() if hasattr(os, "getuid") else 0


def _temp_dir():
    """tempfile.gettempdir() without importing tempfile on every refresh."""
    if os.name == "posix":
        for value in (os.environ.get("TMPDIR"), os.environ.get("TEMP"), os.environ.get("TMP"), "/tmp"):
            if value and os.path.isdir(value) and os.access(value, os.W_OK | os.X_OK):
                return os.path.abspath(value)
    import tempfile
    return tempfile.gettempdir()


def _cache_dir():
    directory = Path(_temp_dir()) / f"agent-theme-cache-{_uid()}"
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        return directory
    except OSError:
        return None


def _read_disk_cache(name, max_age):
    directory = _cache_dir()
    if directory is None:
        return None
    target = directory / name
    try:
        st = target.stat()
        if time.time() - st.st_mtime > max_age:
            return None
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_disk_cache(name, value):
    directory = _cache_dir()
    if directory is None:
        return
    target = directory / name
    try:
        temporary = directory / f".tmp-{os.getpid()}-{name}"
        with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
                  "w", encoding="utf-8") as stream:
            json.dump(value, stream)
        temporary.replace(target)
    except OSError:
        pass


def width(text):
    plain = ESCAPE.sub("", text)
    if plain.isascii():
        return len(plain)
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in plain)


def clip(text, limit):
    if limit < 1:
        return ""
    if width(text) <= limit:
        return text
    out = []
    used = 0
    for part in _ESCAPE_SPLIT.split(text):
        if not part:
            continue
        if ESCAPE.fullmatch(part):
            out.append(part)
            continue
        if part.isascii():
            room = limit - 1 - used
            if len(part) <= room:
                out.append(part)
                used += len(part)
                continue
            if room > 0:
                out.append(part[:room])
            out.append("…" + RESET)
            return "".join(out)
        for c in part:
            cell_width = 0 if unicodedata.combining(c) else (
                2 if unicodedata.east_asian_width(c) in "WF" else 1)
            if used + cell_width > limit - 1:
                out.append("…" + RESET)
                return "".join(out)
            out.append(c)
            used += cell_width
    return "".join(out)


def number(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def token_count(value):
    n = number(value)
    if n is None:
        return "—"
    if n >= 1_000_000:
        return f"{n / 1_000_000:g}M"
    if n >= 1000:
        return f"{n / 1000:.0f}k"
    return str(int(n))


def countdown(reset_at, now):
    seconds = number(reset_at)
    if seconds is None:
        return ""
    left = max(0, int(seconds - now))
    if left >= 86400:
        days = left // 86400
        hours = (left % 86400) // 3600
        return f"{days}d {hours:02d}h"
    hours = left // 3600
    mins = (left % 3600) // 60
    return f"{hours}h {mins:02d}m" if hours else f"{mins}m"


def _mix(a, b, ratio):
    return tuple(round(a[i] * ratio + b[i] * (1 - ratio)) for i in range(3))


def _harmonize_accent(raw):
    """Keep every character accent luminous yet balanced on dark terminals."""
    r, g, b = raw
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if lum < 138:
        raw = _mix((238, 243, 252), raw, (138 - lum) / 215)
    elif lum > 224:
        raw = _mix((218, 226, 242), raw, 0.14)
    return raw


def _tonal_bg(color, strength=0.17):
    """Whisper-soft tonal container tint over deep slate."""
    return _mix(color, (20, 24, 34), strength)


def rgb(text, value, enabled, bg=None, bold=False):
    if not enabled:
        return text
    code = "\x1b[38;2;%d;%d;%dm" % value
    if bg:
        code += "\x1b[48;2;%d;%d;%dm" % bg
    return (BOLD if bold else "") + code + text + RESET


def chip(text, tone, enabled, icon="", bold=True):
    """Clean tonal badge: delicate tinted dark surface with crisp luminous text."""
    label = f"{icon}{text}"
    if not enabled:
        return f"[{label}]"
    fg = PALETTE[tone]
    bg = PALETTE["accent_tint"] if tone == "accent" else _tonal_bg(fg, 0.18)
    return rgb(f" {label} ", fg, enabled, bg, bold)


def level_color(pct):
    if pct is None:
        return "muted"
    return "text" if pct < 50 else "amber" if pct < 80 else "red"


def heat(position):
    # Subtle luminance lift across HEAT without harsh rainbow bands.
    scaled = min(1, max(0, position)) * (len(HEAT) - 1)
    low = int(scaled)
    high = min(low + 1, len(HEAT) - 1)
    a, b = PALETTE[HEAT[low]], PALETTE[HEAT[high]]
    return tuple(round(a[j] + (b[j] - a[j]) * (scaled - low)) for j in range(3))


def segment_glyph():
    """Optional user override for segmented gauges via CLAUDE_STATUSLINE_SEGMENT."""
    return os.environ.get("CLAUDE_STATUSLINE_SEGMENT", "")


def _pace_cell(pace, cells):
    """Cell marking how much of the window has elapsed, or None."""
    if pace is None or pace < 2 or pace > 98 or cells < 4:
        return None
    return min(cells - 2, max(1, int(pace * cells / 100)))


def _signature_ramp(pct, tone, filled):
    """Per-cell colours: the character's gradient, or a flat tone near a limit."""
    if tone is None and pct is not None and pct < 80:
        start, end = PALETTE["accent"], PALETTE["accent2"]
    else:
        end = PALETTE[tone or level_color(pct)]
        start = _mix(end, PALETTE["surface"], 0.72)
    return [_mix(end, start, i / max(1, filled - 1)) for i in range(filled)]


def gauge(pct, enabled, cells=16, pace=None, tone=None):
    """Low-profile block bar; stacked rows stay visually separate."""
    if not enabled:
        filled = 0 if pct is None else min(cells, max(1 if pct > 0 else 0, round(pct * cells / 100)))
        return "[" + "#" * filled + "-" * (cells - filled) + "]"
    custom = segment_glyph()
    if custom:
        filled = 0 if pct is None else min(cells, max(1 if pct > 0 else 0, round(pct * cells / 100)))
        fill_col = PALETTE[tone or level_color(pct)]
        return "".join(rgb(custom, fill_col if i < filled else PALETTE["dark"], enabled)
                       for i in range(cells))
    if pct is None:
        return rgb("▅" * cells, PALETTE["surface_hi"], enabled)
    filled = min(cells, max(1 if pct > 0 else 0, round(pct * cells / 100)))
    ramp = _signature_ramp(pct, tone, filled)
    pace_cell = _pace_cell(pace, cells)
    return "".join(
        rgb("▅", _mix(PALETTE["text"], ramp[i] if i < filled else PALETTE["dark"], 0.7) if i == pace_cell
            else ramp[i] if i < filled else PALETTE["surface_hi"], enabled)
        for i in range(cells))


def hairline_bar(pct, enabled, cells=18, pace=None, tone=None):
    """Sleek 2x-resolution hairline track (━ / ╸ / ─) for minimal, card, and glass layouts."""
    if not enabled:
        filled = 0 if pct is None else min(cells, max(1 if pct > 0 else 0, round(pct * cells / 100)))
        return "[" + "#" * filled + "-" * (cells - filled) + "]"
    if pct is None:
        return rgb("─" * cells, PALETTE["dark"], enabled)
    halves = min(cells * 2, max(1 if pct > 0 else 0, round(pct * cells * 2 / 100)))
    full, half = divmod(halves, 2)
    ramp = _signature_ramp(pct, tone, full + half)
    pace_cell = _pace_cell(pace, cells)
    parts = []
    for i in range(cells):
        if i < full:
            parts.append(rgb("━", _mix(PALETTE["text"], ramp[i], 0.7) if i == pace_cell else ramp[i], enabled))
        elif i == full and half:
            parts.append(rgb("╸", ramp[i], enabled))
        else:
            parts.append(rgb("━" if i == pace_cell else "─",
                             PALETTE["muted"] if i == pace_cell else PALETTE["dark"], enabled))
    return "".join(parts)


def pill_bar(pct, enabled, cells=16, pace=None, tone=None):
    """Crisp geometric segment bar for pill, scoreboard, and cyber layouts."""
    if not enabled:
        filled = 0 if pct is None else min(cells, max(1 if pct > 0 else 0, round(pct * cells / 100)))
        return "[" + "#" * filled + "-" * (cells - filled) + "]"
    if pct is None:
        return rgb("■" * cells, PALETTE["surface_hi"], enabled)
    filled = min(cells, max(1 if pct > 0 else 0, round(pct * cells / 100)))
    ramp = _signature_ramp(pct, tone, filled)
    pace_cell = _pace_cell(pace, cells)
    return "".join(
        rgb("■", _mix(PALETTE["text"], ramp[i] if i < filled else PALETTE["dark"], 0.7) if i == pace_cell
            else ramp[i] if i < filled else PALETTE["surface_hi"], enabled)
        for i in range(cells))


def _reset_tag(duration):
    return f"\uf017  {duration}" if duration else ""


def quota_data(data, window, now):
    """Return (percent, reset countdown, pace percent, ahead of pace)."""
    if not isinstance(data, dict):
        data = {}
    pct = number(data.get("used_percentage"))
    if pct is None:
        return None, "", None, False
    pct = min(100, max(0, pct))
    reset_at = number(data.get("resets_at"))
    if reset_at is None:
        return pct, "", None, False
    pace = min(100, max(0, 100 * (1 - (reset_at - now) / window)))
    return pct, _reset_tag(countdown(reset_at, now)), pace, pct > pace + 10


def mood_from_usage(*percentages):
    valid = [value for value in percentages if value is not None]
    if valid and max(valid) >= 100:
        return "rage"
    if valid and max(valid) >= 80:
        return "urgent"
    if valid and max(valid) >= 50:
        return "calm"
    return "happy"


def portrait_selection(mood, state, now, native=False):
    """Return (animation key, frame stem for this second, label).

    native: the terminal plays the animation itself, so the thought story's
    per-frame labels cannot stay in sync and collapse to THINKING.
    """
    tick = int(now)
    if state == "IDLE":
        key = f"{'frenzy' if mood == 'urgent' else mood}-idle"
        return key, f"naruto-{key}", "FRENZY" if mood == "urgent" else ""
    if mood == "rage":
        key, label = "rage-talk", "RAGE"
    elif mood == "urgent":
        key, label = "frenzy", "FRENZY"
    elif state == "SPEAKING":
        key, label = "happy-talk", "TALK"
    else:
        expression, source = THOUGHT_STORY[tick % len(THOUGHT_STORY)]
        return "thinking", f"naruto-{source}", "THINKING" if native else expression
    frames = ANIMATIONS[key]
    return key, f"naruto-{frames[tick % len(frames)]}", label


def quote(now, pairs=QUOTE_PAIRS):
    slot = int(now // 12)
    pair = pairs[(slot // 2) % len(pairs)]
    return pair[slot % 2]


def load_cast():
    if not _CAST:
        try:
            cast = json.loads((Path(__file__).parent / "cast.json").read_text(encoding="utf-8"))
            cast = {name: spec for name, spec in cast.items() if (CAST_DIR / name).is_dir()}
        except (OSError, ValueError):
            cast = {}
        _CAST.append(cast)
    return _CAST[0]


def choose_character(cast, session, cwd, now, pinned=None):
    """Stable character per session, avoiding ones other open sessions show."""
    pinned = os.environ.get("CLAUDE_STATUSLINE_CAST", "").lower() if pinned is None else pinned
    if pinned in cast:
        return pinned
    names = list(cast)
    key = session or cwd or "default"
    registry = Path(_temp_dir()) / f"claude-cast-{_uid()}.json"
    try:
        entry = json.loads(registry.read_text(encoding="utf-8")).get(key)
        if entry[0] in cast and 0 <= now - entry[1] < CAST_TOUCH:
            return entry[0]
    except (OSError, ValueError, AttributeError, TypeError, IndexError, KeyError):
        pass
    try:
        with open(registry, "a+", encoding="utf-8") as stream:
            if fcntl is not None:
                fcntl.flock(stream, fcntl.LOCK_EX)
            stream.seek(0)
            try:
                seen = json.loads(stream.read() or "{}")
            except ValueError:
                seen = {}
            seen = {k: v for k, v in seen.items()
                    if isinstance(v, list) and v[0] in cast and now - v[1] < 86400}
            if key in seen:
                name = seen[key][0]
            else:
                import random
                busy = {v[0] for k, v in seen.items() if now - v[1] < CAST_ACTIVE}
                name = random.choice([n for n in names if n not in busy] or names)
            seen[key] = [name, now]
            stream.seek(0)
            stream.truncate()
            stream.write(json.dumps(seen))
        return name
    except OSError:
        return names[zlib.crc32(key.encode()) % len(names)]


def rex_status(max_age=REX_TTL_LIVE):
    """Root OSC 7501 record of this Rex terminal; None outside Rex or on failure.

    Claude Code reports its own state (blocked on a permission, error, ...)
    when the terminal answers the 7501 probe, and Rex stores it per block.
    """
    block = os.environ.get("REX_BLOCK")
    if not block:
        return None
    cache_name = f"rex-{zlib.crc32(block.encode()):08x}.json"
    cached = _read_disk_cache(cache_name, REX_TTL_LIVE)
    if cached is None and max_age > REX_TTL_LIVE:
        cached = _read_disk_cache(cache_name, max_age)
        if isinstance(cached, dict) and (cached.get("record") or {}).get("state") in ("blocked", "error"):
            cached = None
    if isinstance(cached, dict) and "record" in cached:
        return cached["record"]
    try:
        out = subprocess.run(["rex", "block", "call", "program_status"], capture_output=True,
                             text=True, timeout=0.15, check=True).stdout
        records = json.loads(out).get("records") or []
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        _write_disk_cache(cache_name, {"record": None})
        return None
    root = [r for r in records if isinstance(r, dict) and not r.get("id")]
    result = root[0] if root else None
    _write_disk_cache(cache_name, {"record": result})
    return result


def waiting_for_user():
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return False
    lines = [line for line in tmux("capture-pane", "-p", "-t", pane).split("\n") if line.strip()]
    return bool(WAIT_RE.search("\n".join(lines[-20:])))


def errored(records, age):
    """Last message is a failed tool result or an interrupt, and it is recent."""
    messages = [r for r in records if r.get("type") in ("user", "assistant")]
    if age > 30 or not messages or messages[-1]["type"] != "user":
        return False
    content = (messages[-1].get("message") or {}).get("content") or ""
    if isinstance(content, str):
        return content.startswith("[Request interrupted")
    return any(isinstance(part, dict) and (
        (part.get("type") == "tool_result" and part.get("is_error")) or
        (part.get("type") == "text" and str(part.get("text", "")).startswith("[Request interrupted")))
        for part in content)


def cast_state(state, records, age, levels):
    reported = rex_status()
    if reported:
        # Exact state from the agent itself; no screen scraping needed.
        if reported.get("state") == "blocked":
            return "wait"
        if reported.get("state") == "error":
            return "error"
    elif state in ("USING TOOL", "IDLE") and waiting_for_user():
        return "wait"
    if errored(records, age):
        return "error"
    if state != "IDLE" and max([v for v in levels if v is not None] or [0]) >= 80:
        return "power"
    if state != "IDLE":
        return {"THINKING": "think", "SPEAKING": "talk", "USING TOOL": "tool"}.get(state, "think")
    messages = [r for r in records if r.get("type") in ("user", "assistant")]
    if messages and messages[-1]["type"] == "assistant" and age < 60:
        return "done"
    return "sleep" if age > 600 else "idle"


_CAST_STATES_CACHE = {}


def cast_animation(character, wanted):
    """First state with built frames, following CAST_FALLBACK."""
    available = _CAST_STATES_CACHE.get(character)
    if available is None:
        base = CAST_DIR / character
        available = {state for state in CAST_STATES
                     if any(not p.name.startswith(".") for p in (base / state).glob("*.png"))}
        _CAST_STATES_CACHE[character] = available
    for state in (wanted, *CAST_FALLBACK.get(wanted, ())):
        if state in available:
            return state
    return None


def _transcript_output_tokens(path, st):
    """Session output tokens, parsing only what was appended since the last call."""
    name = f"out-{zlib.crc32(str(path).encode()):08x}.json"
    state = _read_disk_cache(name, 30 * 86400)
    identity = [st.st_dev, st.st_ino]
    try:
        if state["id"] != identity or not 0 <= state["offset"] <= st.st_size:
            state = None
    except (KeyError, TypeError):
        state = None
    state = state or {"id": identity, "offset": 0, "total": 0, "recent": {}}
    start, recent = state["offset"], state["recent"]
    with open(path, "rb") as stream:
        stream.seek(start)
        for raw_line in stream:
            if not raw_line.endswith(b"\n"):
                break  # still being written; read it again next time
            state["offset"] += len(raw_line)
            if b'"output_tokens"' not in raw_line or b'"assistant"' not in raw_line:
                continue
            try:
                item = json.loads(raw_line)
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(item, dict) or item.get("type") != "assistant" or item.get("isSidechain"):
                continue
            msg = item.get("message") or {}
            mid = msg.get("id")
            out = number((msg.get("usage") or {}).get("output_tokens"))
            if mid and out is not None and out > recent.get(mid, 0):
                state["total"] += out - recent.get(mid, 0)
                recent[mid] = out
    if state["offset"] != start:
        # Streamed records of one reply are close together; keep only recent ids.
        state["recent"] = dict(list(recent.items())[-200:])
        _write_disk_cache(name, state)
    return int(state["total"])


def _transcript_summary(path):
    """Cached tail analysis keyed by file identity, mtime_ns and size."""
    if not path:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    sig = [st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size]
    age = max(0.0, time.time() - st.st_mtime)
    mem = _TRANSCRIPT_CACHE.get(path)
    if mem and mem[0] == sig:
        return mem[1], age
    cache_name = f"tr-{zlib.crc32(str(path).encode()):08x}.json"
    disk = _read_disk_cache(cache_name, 300)
    if (isinstance(disk, dict) and disk.get("sig") == sig
            and isinstance(disk.get("summary"), dict)
            and "total_output_tokens" in disk["summary"]):
        _TRANSCRIPT_CACHE[path] = (sig, disk["summary"])
        return disk["summary"], age
    try:
        total_out = _transcript_output_tokens(path, st)
        with open(path, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            end = stream.tell()
            tail_start = max(0, end - 128 * 1024)
            stream.seek(tail_start)
            raw_tail = stream.read()
            lines = raw_tail.splitlines()
            if tail_start > 0:
                lines = lines[1:]
            records = []
            for line in lines[-40:]:
                try:
                    item = json.loads(line)
                    if isinstance(item, dict) and not item.get("isSidechain"):
                        records.append(item)
                except (ValueError, UnicodeDecodeError):
                    pass
            perm_text = raw_tail.decode("utf-8", "replace")
            found = re.findall(r'"permissionMode":\s*"([A-Za-z]+)"', perm_text)
            if not found and tail_start > 0:
                stream.seek(max(0, end - 1024 * 1024))
                bigger = stream.read(tail_start - max(0, end - 1024 * 1024)).decode("utf-8", "replace")
                found = re.findall(r'"permissionMode":\s*"([A-Za-z]+)"', bigger)
            perm = found[-1] if found else ""
    except OSError:
        return None
    messages = [r for r in records if r.get("type") in ("user", "assistant")]
    last_type = messages[-1]["type"] if messages else ""
    last_interrupted = False
    last_tool_use = False
    last_has_text = False
    last_is_error = False
    if messages:
        last = messages[-1]
        msg = last.get("message") or {}
        content = msg.get("content") or ""
        if last_type == "user":
            if isinstance(content, str):
                last_interrupted = content.startswith("[Request interrupted")
                last_is_error = last_interrupted
            elif isinstance(content, list):
                last_is_error = any(
                    isinstance(part, dict) and (
                        (part.get("type") == "tool_result" and part.get("is_error")) or
                        (part.get("type") == "text" and str(part.get("text", "")).startswith("[Request interrupted"))
                    ) for part in content)
        else:
            parts = content if isinstance(content, list) else []
            last_tool_use = (msg.get("stop_reason") == "tool_use" or
                             any(isinstance(part, dict) and part.get("type") == "tool_use" for part in parts))
            last_has_text = any(isinstance(part, dict) and part.get("type") == "text" for part in parts)
    tr_model = ""
    for rec in reversed(records):
        if rec.get("type") == "assistant":
            m = (rec.get("message") or {}).get("model")
            if isinstance(m, str) and m:
                tr_model = m
                break
    summary = {
        "last_type": last_type,
        "last_interrupted": last_interrupted,
        "last_tool_use": last_tool_use,
        "last_has_text": last_has_text,
        "last_is_error": last_is_error,
        "speed": tokens_per_second(records),
        "total_output_tokens": total_out,
        "model": tr_model,
        "permission": perm,
    }
    _TRANSCRIPT_CACHE[path] = (sig, summary)
    _write_disk_cache(cache_name, {"sig": sig, "summary": summary})
    return summary, age


def _activity_from_summary(summary, age):
    if not summary or not summary.get("last_type") or age > 600:
        return "IDLE"
    if summary["last_type"] == "user":
        return "IDLE" if summary.get("last_interrupted") else "THINKING"
    if summary.get("last_tool_use"):
        return "USING TOOL"
    if age <= 3 and summary.get("last_has_text"):
        return "SPEAKING"
    return "IDLE"


def _cast_state_from_summary(state, summary, age, levels):
    reported = rex_status(REX_TTL_LIVE if state == "USING TOOL" else REX_TTL)
    if reported:
        if reported.get("state") == "blocked":
            return "wait"
        if reported.get("state") == "error":
            return "error"
    elif state in ("USING TOOL", "IDLE") and waiting_for_user():
        return "wait"
    if summary and age <= 30 and summary.get("last_type") == "user" and summary.get("last_is_error"):
        return "error"
    if state != "IDLE" and max([v for v in levels if v is not None] or [0]) >= 80:
        return "power"
    if state != "IDLE":
        return {"THINKING": "think", "SPEAKING": "talk", "USING TOOL": "tool"}.get(state, "think")
    if summary and summary.get("last_type") == "assistant" and age < 60:
        return "done"
    return "sleep" if age > 600 else "idle"


def tail_records(path, count=40):
    if not path:
        return [], 0
    try:
        p = Path(path)
        age = time.time() - p.stat().st_mtime
        with p.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            end = stream.tell()
            stream.seek(max(0, end - 128 * 1024))
            lines = stream.read().splitlines()
        if end > 128 * 1024:
            lines = lines[1:]
        records = []
        for line in lines[-count:]:
            try:
                item = json.loads(line)
                if isinstance(item, dict) and not item.get("isSidechain"):
                    records.append(item)
            except (ValueError, UnicodeDecodeError):
                pass
        return records, age
    except (OSError, ValueError):
        return [], 0


MODES = {"default": "STANDARD", "acceptEdits": "ACCEPT EDITS", "accept-edits": "ACCEPT EDITS",
         "plan": "PLAN", "bypassPermissions": "BYPASS", "auto": "AUTO", "dontAsk": "DONT ASK"}


def permission_label(value):
    """Describe approval policy without dumping structured settings into a row."""
    if isinstance(value, dict):
        granular = value.get('granular')
        if not isinstance(granular, dict): return 'CUSTOM'
        categories = {'sandbox_approval', 'rules', 'skill_approval',
                      'request_permissions', 'mcp_elicitations'}
        if set(granular) == categories and all(isinstance(v, bool) for v in granular.values()):
            return f'GRANULAR {sum(granular.values())}/{len(categories)}'
        return 'GRANULAR'
    if not isinstance(value, str): return 'UNKNOWN'
    return MODES.get(value, clip(value.replace('_', ' ').upper(), 24))


def permission_mode(path):
    """Latest permission mode recorded in the transcript.

    The status line JSON has no permission mode, but Claude Code writes it on
    each user turn and on every Shift+Tab change.
    """
    if not path:
        return ""
    try:
        with open(path, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - 1024 * 1024))
            tail = stream.read().decode("utf-8", "replace")
    except OSError:
        return ""
    found = re.findall(r'"permissionMode":\s*"([A-Za-z]+)"', tail)
    return found[-1] if found else ""


def activity(records, age):
    messages = [r for r in records if r.get("type") in ("user", "assistant")]
    if not messages or age > 600:
        return "IDLE"
    last = messages[-1]
    if last["type"] == "user":
        content = (last.get("message") or {}).get("content") or ""
        if isinstance(content, str) and content.startswith("[Request interrupted"):
            return "IDLE"
        return "THINKING"
    message = last.get("message") or {}
    content = message.get("content") or []
    if not isinstance(content, list):
        content = []
    if message.get("stop_reason") == "tool_use" or any(
        isinstance(part, dict) and part.get("type") == "tool_use" for part in content
    ):
        return "USING TOOL"
    if age <= 3 and any(
        isinstance(part, dict) and part.get("type") == "text" for part in content
    ):
        return "SPEAKING"
    return "IDLE"


def tokens_per_second(records):
    messages = [r for r in records if r.get("type") == "assistant"]
    if not messages:
        return None
    last = messages[-1]
    message = last.get("message") or {}
    msg_id = message.get("id")
    if not msg_id:
        return None
    group = [r for r in messages if (r.get("message") or {}).get("id") == msg_id]
    output = max(number(((r.get("message") or {}).get("usage") or {}).get("output_tokens")) or 0
                 for r in group)
    if output <= 0:
        return None
    # Streamed chunks land milliseconds apart, so time the reply from the
    # preceding conversation message rather than internal progress records.
    first = records.index(group[0])
    trigger = next(
        (r for r in reversed(records[:first])
         if r.get("timestamp") and r.get("type") in ("user", "assistant")),
        next((r for r in reversed(records[:first]) if r.get("timestamp")), group[0]),
    )
    try:
        from datetime import datetime
        start = datetime.fromisoformat(trigger["timestamp"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(group[-1]["timestamp"].replace("Z", "+00:00"))
        seconds = (end - start).total_seconds()
        return output / seconds if 0.5 < seconds < 600 else None
    except (KeyError, TypeError, ValueError):
        return None


def _find_git_dir(cwd):
    try:
        current = Path(cwd).resolve()
    except OSError:
        return None
    for parent in (current, *current.parents):
        dot = parent / ".git"
        if dot.is_dir() and (dot / "HEAD").is_file():
            return dot
        if dot.is_file():
            try:
                line = dot.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
                if line.startswith("gitdir:"):
                    raw = line.split(":", 1)[1].strip()
                    target = Path(raw)
                    return target if target.is_absolute() else (parent / target).resolve()
            except (OSError, IndexError):
                return None
    return None


def _read_git_head(git_dir):
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if head.startswith("ref:"):
        ref = head.split(":", 1)[1].strip()
        if ref.startswith("refs/heads/"):
            return ref[len("refs/heads/"):]
        return ref.rsplit("/", 1)[-1]
    return head[:7] if len(head) >= 7 else head


def _git_sig(git_dir):
    vals = []
    for name in ("HEAD", "index"):
        try:
            st = (git_dir / name).stat()
            vals.extend((st.st_mtime_ns, st.st_size))
        except OSError:
            vals.extend((0, 0))
    return vals


def git_info(cwd):
    if not cwd or not Path(cwd).is_dir():
        return None
    now_mono = time.monotonic()
    cached = _GIT_CACHE.get(cwd)
    if cached and now_mono - cached[0] < GIT_TTL:
        return cached[1]
    git_dir = _find_git_dir(cwd)
    if git_dir is None:
        _GIT_CACHE[cwd] = (now_mono, None)
        return None
    sig = _git_sig(git_dir)
    cache_name = f"git-{zlib.crc32(str(git_dir).encode()):08x}.json"
    disk = _read_disk_cache(cache_name, GIT_TTL)
    if isinstance(disk, dict) and disk.get("sig") == sig and "result" in disk:
        val = tuple(disk["result"]) if isinstance(disk["result"], list) else None
        _GIT_CACHE[cwd] = (now_mono, val)
        return val
    branch = _read_git_head(git_dir) or "?"
    dirty = False
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "--no-optional-locks", "status", "--porcelain=v1", "--branch"],
            capture_output=True, text=True, timeout=0.25, check=True,
        ).stdout
        lines = out.splitlines()
        dirty = len(lines) > 1
    except (OSError, subprocess.SubprocessError):
        pass
    result = (branch, dirty)
    _GIT_CACHE[cwd] = (now_mono, result)
    _write_disk_cache(cache_name, {"sig": sig, "result": list(result)})
    return result


def portrait(path):
    key = str(path)
    cached = _PORTRAIT_CACHE.get(key)
    if cached is not None:
        return cached
    rows = Path(path).read_text(encoding="utf-8").splitlines()
    if not rows:
        raise ValueError(f"Empty portrait: {path}")
    _PORTRAIT_CACHE[key] = rows
    return rows


def tmux(*args):
    try:
        return subprocess.run(["tmux", *args], capture_output=True, text=True,
                              timeout=0.5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


_OUTER = []


def outer_terminal():
    """Lower-case name of the terminal emulator, looking through tmux."""
    if not _OUTER:
        program = os.environ.get("TERM_PROGRAM", "").lower()
        client = ""
        if program == "tmux" and os.environ.get("TMUX"):
            # The attached client's XTVERSION ("ghostty 1.4.0", "iTerm2 3.7.6").
            # Pane env and the global env only remember the terminal that
            # started the tmux server, so they are checked after this.
            client = tmux("display-message", "-p", "-t", os.environ.get("TMUX_PANE", ""),
                          "#{client_termtype}").strip().lower()
        if client:
            name = re.match(r"[a-z0-9]*", client).group()
            program = "iterm.app" if name == "iterm2" else name
        elif os.environ.get("WEZTERM_PANE"):
            program = "wezterm"
        elif os.environ.get("LC_TERMINAL") == "iTerm2":
            program = "iterm.app"
        elif program == "tmux" and os.environ.get("TMUX"):
            program = tmux("show-environment", "-g", "TERM_PROGRAM").strip().partition("=")[2].lower()
        _OUTER.append(program)
    return _OUTER[0]


def image_protocol():
    """"kitty", "iterm" or "" for how the portrait can be drawn as a real image."""
    mode = os.environ.get("CLAUDE_STATUSLINE_IMAGE", "auto").lower()
    if mode == "off":
        return ""
    from portable_images import attached_clients, supports_kitty_cells, terminal_kind, terminal_version
    kind = terminal_kind()
    if kind == "windowsterminal":
        return ""  # SIXEL passthrough disabled after live viewport corruption.
    if os.environ.get("TMUX"):
        clients = attached_clients(os.environ.get("TMUX_PANE", ""))
        if clients and all(supports_kitty_cells(client[2]) for client in clients):
            return "kitty"
        return "iterm" if mode == "on" else ""
    if kind in ("ghostty", "kitty", "rex") or supports_kitty_cells(
            "iterm2 " + terminal_version() if kind == "iterm.app" else ""):
        return "kitty"
    return ""


def draw_image_later(png, offset, size, marker=MARKER):
    """Fork a detached child that draws png over the blank portrait area.

    Claude Code redraws the status line after this script exits, so the child
    waits, finds the header row with capture-pane and writes an iTerm2 inline
    image through tmux passthrough at that screen position.
    """
    pane = os.environ["TMUX_PANE"]
    sys.stdout.flush()
    if os.fork():
        return
    try:
        os.setsid()
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
        time.sleep(0.3)
        info = tmux("display-message", "-p", "-t", pane,
                    "#{pane_tty} #{pane_top} #{pane_left} #{pane_height}").split()
        lines = tmux("capture-pane", "-p", "-t", pane).split("\n")
        row = next(i for i in range(len(lines) - 1, -1, -1)
                   if marker in lines[i] and lines[i].index(marker) >= offset)
        column = lines[row].index(marker) - offset
        if row + size[1] > int(info[3]):
            raise ValueError("Portrait area is off screen")
        status = 0
        if tmux("show-options", "-gv", "status-position").strip() == "top":
            setting = tmux("show-options", "-gv", "status").strip()
            status = 1 if setting == "on" else int(setting) if setting.isdigit() else 0
        import base64
        data = Path(png).read_bytes()
        osc = (f"\x1b]1337;File=inline=1;width={size[0]};height={size[1]};"
               f"preserveAspectRatio=1;doNotMoveCursor=1;size={len(data)}:").encode()
        osc += base64.b64encode(data) + b"\x07"
        y, x = status + int(info[1]) + row + 1, int(info[2]) + column + 1
        move = f"\x1b[{y};{x}H"
        if x > 1:
            # Windows ConPTY consumes cursor moves and forwards the image at its
            # last rendered cursor. Changing the blank cell left of the portrait
            # makes it render the cursor there first. Alternate two blank glyphs
            # so the cell differs on every refresh.
            flip = Path(_temp_dir()) / f"naruto-anchor-{os.getuid()}-{pane[1:]}"
            blank = " " if flip.exists() else "⠀"
            flip.unlink() if flip.exists() else flip.touch()
            move = f"\x1b[{y};{x - 1}H{blank}" + move
        payload = b"\x1b7" + move.encode() + osc + b"\x1b8"
        payload = b"\x1bPtmux;" + payload.replace(b"\x1b", b"\x1b\x1b") + b"\x1b\\"
        with open(info[0], "wb") as tty:
            tty.write(payload)
    except (OSError, ValueError, StopIteration, IndexError):
        pass
    finally:
        os._exit(0)


def animation(key):
    """(frame paths, gaps in ms) for a legacy key or a "character/state" cast key."""
    cached = _ANIM_CACHE.get(key)
    if cached is not None:
        return cached
    if "/" in key:
        folder = CAST_DIR / key
        frames = [p for p in sorted(folder.glob("*.png")) if not p.name.startswith(".")]
        try:
            gaps = json.loads((folder / "meta.json").read_text())["gaps"]
        except (OSError, ValueError, KeyError):
            gaps = []
        result = (frames, gaps if len(gaps) == len(frames) else [KITTY_GAP_MS] * len(frames))
    else:
        frames = [Path(__file__).parent / "assets" / "png" / f"naruto-{stem}.png"
                  for stem in ANIMATIONS[key]]
        result = (frames, [KITTY_GAP_MS] * len(frames))
    _ANIM_CACHE[key] = result
    return result


def cast_frame_at(key, now):
    """Select the current frame using cached metadata without re-globbing disk."""
    frames, gaps = animation(key)
    if not frames:
        return None
    total = sum(gaps)
    if total <= 0:
        return frames[0]
    tick = (now * 1000) % total
    for frame, gap in zip(frames, gaps):
        if tick < gap:
            return frame
        tick -= gap
    return frames[-1]


def kitty_id(key):
    if not _KEYS:
        _KEYS.extend(sorted(ANIMATIONS))
        _KEYS.extend(f"{name}/{state}" for name in sorted(load_cast()) for state in CAST_STATES)
    return (KITTY_MSB << 24) | (16 + _KEYS.index(key))


def kitty_rows(key):
    image_id = kitty_id(key)
    colour = "\x1b[38;5;%dm" % (image_id & 255)
    # First cell carries row, column 0 and the id MSB; the rest of the row is inferred.
    return [colour + KITTY_PLACEHOLDER + chr(KITTY_DIACRITICS[y]) + chr(KITTY_DIACRITICS[0]) +
            chr(KITTY_MSB_DIACRITIC) + KITTY_PLACEHOLDER * (AVATAR[0] - 1) + "\x1b[39m"
            for y in range(AVATAR[1])]


def kitty_slot_rows(image_id):
    """A 24-bit image ID encoded as foreground RGB with an explicit MSB=0 diacritic.

    Including the third diacritic (U+0305 = 0) satisfies both the Kitty spec and
    iTerm2 3.7.x builds that treat an omitted third diacritic as -1.
    """
    red, green, blue = image_id.to_bytes(3, 'big')
    colour = f"\x1b[38;2;{red};{green};{blue}m"
    return [colour + KITTY_PLACEHOLDER + chr(KITTY_DIACRITICS[y]) +
            chr(KITTY_DIACRITICS[0]) + chr(KITTY_DIACRITICS[0]) +
            KITTY_PLACEHOLDER * (AVATAR[0] - 1) + "\x1b[39m"
            for y in range(AVATAR[1])]


def _normalize_tty(raw):
    if not raw or raw in ("?", "??", "-"):
        return None
    if raw.startswith("/dev/"):
        return raw if raw != "/dev/tty" and Path(raw).exists() else None
    for candidate in (f"/dev/{raw}", f"/dev/tty{raw}"):
        if candidate != "/dev/tty" and Path(candidate).exists():
            return candidate
    return None


def _linux_ancestor_tty():
    """Resolve an ancestor PTY via /proc on Linux/WSL without spawning ps."""
    if not Path("/proc/self/stat").is_file():
        return None
    pid = os.getpid()
    for _ in range(10):
        for fd in ("0", "1", "2"):
            try:
                link = os.readlink(f"/proc/{pid}/fd/{fd}")
                if link.startswith("/dev/pts/") or (link.startswith("/dev/tty") and link != "/dev/tty"):
                    return link
            except OSError:
                pass
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            ppid = int(fields[1])
        except (OSError, IndexError, ValueError):
            break
        if ppid <= 1 or ppid == pid:
            break
        pid = ppid
    return None


def terminal_path():
    """Real PTY device of the terminal (e.g. /dev/ttys012), never '/dev/tty'.

    On macOS os.ttyname(open('/dev/tty')) returns literally '/dev/tty', which
    breaks with ENXIO after setsid() or in detached helpers. Resolve the actual
    /dev/ttys* device from stdio fds, Linux /proc, or a single ps walk.
    """
    if _TTY_CACHE:
        return _TTY_CACHE[0]
    result = None
    for fd in (0, 1, 2):
        try:
            name = os.ttyname(fd)
            if name and name.startswith("/dev/") and name != "/dev/tty":
                result = name
                break
        except OSError:
            pass
    if result is None:
        result = _linux_ancestor_tty()
    if result is None:
        try:
            table = subprocess.run(["ps", "-axo", "pid=,ppid=,tty="], capture_output=True,
                                   text=True, timeout=0.5).stdout
            procs = {}
            for line in table.splitlines():
                parts = line.split(None, 2)
                if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                    procs[int(parts[0])] = (int(parts[1]), parts[2].strip())
            pid = os.getpid()
            for _ in range(10):
                entry = procs.get(pid)
                if not entry:
                    break
                ppid, tty = entry
                resolved = _normalize_tty(tty)
                if resolved:
                    result = resolved
                    break
                if ppid <= 1 or ppid == pid:
                    break
                pid = ppid
        except (OSError, subprocess.SubprocessError, ValueError):
            result = None
    _TTY_CACHE.append(result)
    return result


def kitty_target(session):
    """(client key, tty path, wrap for tmux), or None without a terminal."""
    pane = os.environ.get("TMUX_PANE")
    if pane:
        info = tmux("display-message", "-p", "-t", pane,
                    "#{client_pid}-#{client_created} #{pane_tty} #{window_active} #{allow-passthrough}").split()
        if len(info) >= 2 and info[0] != "-":
            if len(info) >= 4 and info[3] == "on" and info[2] != "1":
                return None
            return (info[0], info[1], True)
        return None
    name = terminal_path()
    return (f"{name.replace('/', '_')}-{session or os.getppid()}", name, False) if name else None


def _write_tty_bounded(tty, payload, timeout=0.35):
    """Write payload to a real PTY with a strict deadline so stalled PTYs never hang."""
    if not tty or tty == "/dev/tty":
        return False
    import select
    fd = None
    try:
        fd = os.open(tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
        view = memoryview(payload)
        sent = 0
        total = len(view)
        deadline = time.monotonic() + timeout
        while sent < total:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _, ready, _ = select.select([], [fd], [], remaining)
            if not ready:
                return False
            try:
                wrote = os.write(fd, view[sent:sent + 16384])
            except BlockingIOError:
                continue
            if wrote <= 0:
                return False
            sent += wrote
        return True
    except OSError:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _is_rex_env():
    return bool(os.environ.get("REX_BLOCK") or os.environ.get("REX_SESSION")
                or (os.environ.get("TERM_PROGRAM") or "").lower() == "rex"
                or outer_terminal() == "rex")


def kitty_rgb_id(key):
    """24-bit image ID for direct Rex sessions where 24-bit foreground colors are preserved."""
    return (zlib.crc32(f"agent-theme:rgb:{key}".encode()) & 0xffffff) or 1


def kitty_256_id(key):
    """256-color palette ID (16..231, MSB=0) surviving Claude Code's tmux 256-color downgrade."""
    return 16 + (zlib.crc32(f"agent-theme:256:{key}".encode()) % 216)


def kitty_256_rows(image_id):
    """256-color Kitty placeholder rows with 2 diacritics (row, col=0; MSB=0)."""
    colour = "\x1b[38;5;%dm" % (image_id & 255)
    return [colour + KITTY_PLACEHOLDER + chr(KITTY_DIACRITICS[y]) + chr(KITTY_DIACRITICS[0]) +
            KITTY_PLACEHOLDER * (AVATAR[0] - 1) + "\x1b[39m"
            for y in range(AVATAR[1])]


def kitty_ready(key, session):
    """Ensure the animation is uploaded to this client before emitting placeholders."""
    target = kitty_target(session)
    if not target:
        return False
    client, tty, wrap = target
    frames, gaps = animation(key)
    if not frames:
        return False
    rex = _is_rex_env()
    if rex and wrap:
        image_id, tag = kitty_256_id(key), "s256"
    elif rex:
        image_id, tag = kitty_rgb_id(key), "s"
    else:
        image_id, tag = kitty_id(key), "a"
    try:
        newest = int(max(frame.stat().st_mtime for frame in frames))
    except (OSError, ValueError):
        return False
    stamp = Path(_temp_dir()) / (
        f"naruto-kgp-{_uid()}-{client}-{image_id}-{tag}-{newest}")
    try:
        if time.time() - stamp.stat().st_mtime < KITTY_TTL:
            return True
        stamp.unlink()
    except FileNotFoundError:
        pass
    try:
        os.close(os.open(stamp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return True  # another pane is uploading it
    if not wrap:
        # Direct non-tmux TTY: upload synchronously (bounded) before stdout is
        # printed so the image exists before placeholders render and cannot
        # interleave with the TUI redraw.
        try:
            payload = (kitty_static_payload(image_id, frames[0], False) if rex
                       else kitty_payload(image_id, frames, gaps, False))
            if _write_tty_bounded(tty, payload):
                return True
        except OSError:
            pass
        stamp.unlink(missing_ok=True)
        return False
    PENDING_UPLOADS.append((tty, wrap, image_id, frames, gaps, stamp, rex))
    return True


REX_MAX_FRAMES = 8


def sample_animation(frames, gaps, limit=REX_MAX_FRAMES):
    """Sample up to `limit` evenly spaced frames with an adjusted per-frame interval."""
    if not frames:
        return [], 0.3
    if len(frames) <= limit:
        chosen = list(frames)
    else:
        chosen = [frames[int(i * len(frames) / limit)] for i in range(limit)]
    total_ms = sum(gaps[:len(frames)]) if gaps else len(frames) * 100
    interval = max(0.18, min(0.45, (total_ms / max(len(chosen), 1)) / 1000.0))
    return chosen, interval


def kitty_static_payload(image_id, frame, wrap):
    """Upload one static PNG frame + virtual placement (U=1), without a=f/a=a commands."""
    from avatar_animator import frame_payload
    return frame_payload(image_id, frame.read_bytes(), wrap, *AVATAR)


def _terminal_owner(tty):
    """Closest ancestor using the terminal: the agent CLI, not this short-lived process."""
    pid = os.getppid()
    for _ in range(10):
        for fd in ("0", "1"):
            try:
                if os.readlink(f"/proc/{pid}/fd/{fd}") == tty:
                    return pid
            except OSError:
                pass
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            break
        if pid <= 1:
            break
    return 0


def animate_later(key, image_id, session, busy):
    """Hand the visible avatar to the shared animator, starting it only for active work."""
    if os.environ.get("CLAUDE_STATUSLINE_ANIMATE", "on").lower() in ("0", "off", "false", "no"):
        return
    target, directory = kitty_target(session), _cache_dir()
    if not target or directory is None:
        return
    import avatar_animator
    client, tty, wrap = target
    if wrap:
        client = f"{client}-{os.environ['TMUX_PANE'].lstrip('%')}"
    frames, interval = sample_animation(*animation(key))
    _write_disk_cache(f"{avatar_animator.PREFIX}{re.sub(r'[^A-Za-z0-9_.-]', '_', client)}.json", {
        "tty": tty, "layers": int(wrap), "image_id": image_id, "cells": list(AVATAR),
        "frames": [str(frame) for frame in frames], "interval": interval,
        "owner": _terminal_owner(tty), "busy": bool(busy)})
    if busy and len(frames) > 1 and not avatar_animator.running(directory):
        avatar_animator.spawn(directory)


def kitty_payload(image_id, frames, gaps, wrap):
    import base64
    from portable_images import wrap as tmux_wrap

    def apc(ctrl, data=b""):
        seq = b"\x1b_G" + ctrl.encode() + (b";" + data if data else b"") + b"\x1b\\"
        return tmux_wrap(seq, int(wrap))

    def send(action, png, extra=""):
        # q=2 on every chunk: no terminal reply may reach the pane as input.
        data = base64.standard_b64encode(png)
        chunks = [data[i:i + 4096] for i in range(0, len(data), 4096)]
        out = b""
        for n, chunk in enumerate(chunks):
            more = int(n < len(chunks) - 1)
            out += apc(f"a={action},f=100,i={image_id},q=2{extra},m={more}" if n == 0
                       else f"m={more},q=2", chunk)
        return out

    out = send("t", frames[0].read_bytes())
    for frame, gap in zip(frames[1:], gaps[1:]):
        out += send("f", frame.read_bytes(), f",z={gap}")
    if len(frames) > 1:
        out += apc(f"a=a,i={image_id},r=1,z={gaps[0]},q=2")  # root frame gap
        out += apc(f"a=a,i={image_id},s=3,v=1,q=2")          # loop forever
    return out + apc(f"a=p,U=1,i={image_id},c={AVATAR[0]},r={AVATAR[1]},q=2")


def upload_later():
    """Fork a detached child that writes the queued uploads to the terminal."""
    sys.stdout.flush()
    if not hasattr(os, "fork"):
        return
    if os.fork():
        return
    try:
        os.setsid()
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
        for item in PENDING_UPLOADS:
            tty, wrap, image_id, frames, gaps, stamp = item[:6]
            static_only = item[6] if len(item) > 6 else False
            try:
                if not tty or tty == "/dev/tty":
                    raise OSError("Cannot write to /dev/tty after setsid")
                payload = (kitty_static_payload(image_id, frames[0], wrap) if static_only
                           else kitty_payload(image_id, frames, gaps, wrap))
                # O_NOCTTY: this child is a session leader and must not adopt the tty.
                with open(os.open(tty, os.O_WRONLY | os.O_NOCTTY), "wb") as out:
                    out.write(payload)
            except OSError:
                stamp.unlink(missing_ok=True)
    finally:
        os._exit(0)


def terminal_dimensions():
    def env_dim(name):
        try:
            value = int(os.environ.get(name, ""))
            return value if value > 0 else None
        except ValueError:
            return None

    cols, rows = env_dim("COLUMNS"), env_dim("LINES")
    if cols is not None and rows is not None:
        return cols, rows
    terminal = None
    try:
        with open("/dev/tty", "rb", buffering=0) as tty:
            terminal = os.get_terminal_size(tty.fileno())
    except OSError:
        pass
    if terminal is None:
        path = terminal_path()
        if path:
            fd = None
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOCTTY)
                terminal = os.get_terminal_size(fd)
            except OSError:
                pass
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
    if terminal is None:
        terminal = os.terminal_size((100, 30))
    return cols or terminal.columns, rows or terminal.lines


def visual_state(name, spec, wanted, identity, now, selection):
    """Cycle artwork only; labels and telemetry continue to describe real work."""
    if selection.get('rotation') != 'cycle' or wanted in ('error', 'wait'):
        return cast_animation(name, wanted)
    try: interval = max(10, min(3600, int(selection.get('interval', 30))))
    except (ValueError, TypeError): interval = 30
    states = [key for key in spec.get('states', {}) if (CAST_DIR/name/key).is_dir()]
    if not states: return cast_animation(name, wanted)
    groups = {}
    for key in states:
        who = spec['states'][key].get('who') or name
        groups.setdefault(who, []).append(key)
    tick = int(now//interval) + zlib.crc32(identity.encode())
    choices = list(groups.values())[tick % len(groups)]
    return choices[(tick//len(groups)) % len(choices)]


def fast_mode(data):
    """Only explicit client telemetry can establish the configured speed mode."""
    if isinstance(data.get('fast_mode'), bool): return 'ON' if data['fast_mode'] else 'OFF'
    if 'service_tier' in data:
        tier = str(data['service_tier'] or '').lower()
        if tier in ('priority', 'fast'): return 'ON'
        if tier == 'ultrafast': return 'ULTRA'
        if tier in ('', 'default', 'standard', 'auto'): return 'OFF'
    return '?'


def _detect_agent(data):
    """Identify the host CLI from explicit marker or payload schema."""
    explicit = data.get("_agent")
    if explicit in ("codex", "copilot", "agy", "claude"):
        return explicit
    if (str(data.get("product") or "").lower() == "antigravity"
            or "agent_state" in data
            or "conversation_id" in data):
        return "agy"
    return "claude"


def _agy_activity(data):
    """Map Antigravity CLI agent_state + confirmation flag to (state, cast_state)."""
    if data.get("tool_confirmation_pending"):
        return "WAITING", "wait"
    raw = str(data.get("agent_state") or "").lower()
    mapping = {
        "idle": ("IDLE", "idle"),
        "working": ("WORKING", "think"),
        "tool_use": ("USING TOOL", "tool"),
        "reviewing": ("REVIEWING", "talk"),
        "initializing": ("STARTING", "think"),
        "authenticating": ("AUTH", "wait"),
        "error": ("ERROR", "error"),
    }
    return mapping.get(raw, ("IDLE", "idle"))


def _agy_quota_gauges(quota_map, now):
    """Convert agy quota buckets into up to two (label, used_pct, reset_note, None, False) gauges."""
    if not isinstance(quota_map, dict):
        return []
    aliases = {
        "gemini_pro": "PRO", "pro": "PRO",
        "gemini_flash": "FLS", "flash": "FLS",
        "claude": "CLD", "default": "QTA", "quota": "QTA",
    }
    parsed = []
    for raw_name, bucket in quota_map.items():
        if not isinstance(bucket, dict) or bucket.get("disabled"):
            continue
        rem = number(bucket.get("remaining_fraction"))
        if rem is None:
            continue
        used_pct = min(100.0, max(0.0, (1.0 - rem) * 100.0))
        reset_secs = number(bucket.get("reset_in_seconds"))
        note = _reset_tag(countdown(now + reset_secs, now)) if reset_secs is not None and reset_secs > 0 else ""
        key = str(raw_name or "").strip().lower()
        label = aliases.get(key)
        if not label:
            cleaned = re.sub(r"[^A-Za-z0-9]+", "", str(raw_name or "")).upper()
            label = (cleaned[:3] or "QTA")
        parsed.append((rem, label, used_pct, note))
    # Prioritize the most constrained quota buckets first.
    parsed.sort(key=lambda item: (item[0], item[1]))
    return [(label, used_pct, note, None, False) for _, label, used_pct, note in parsed[:2]]


def _resolve_context(context, model_data, agent):
    """Return (used_tokens, window_size, effective_limit, used_pct).

    Reconciles Claude Code's current_usage against effective auto-compact
    ceilings (e.g., 400k usable budget inside a 1M model window) so percentage
    and used/limit always agree mathematically.
    """
    size = number(context.get("context_window_size")) or (
        1_000_000 if "[1m]" in (model_data.get("id") or "").lower() else 200_000
    )
    cu = context.get("current_usage") or {}
    cu_in = number(cu.get("input_tokens"))
    cu_cc = number(cu.get("cache_creation_input_tokens")) or 0
    cu_cr = number(cu.get("cache_read_input_tokens")) or 0
    cu_used = (cu_in + cu_cc + cu_cr) if cu_in is not None else None
    used = cu_used if (agent == "claude" and cu_used is not None and cu_used > 0) else number(context.get("total_input_tokens"))
    pct = number(context.get("used_percentage"))
    if pct is None and used is not None:
        pct = 100 * used / size
    if pct is not None:
        pct = min(100, max(0, pct))
    if pct is not None and (used is None or agent == "agy" or used > size):
        used = pct * size / 100
    ctx_limit = size
    if agent == "claude" and pct is not None and pct >= 2 and used is not None and used > 0:
        # Exact floor-rounding interval for the ceiling L where pct = floor(used / L * 100).
        lo = used * 100.0 / (pct + 1.0)
        hi = used * 100.0 / pct
        if not (lo * 0.94 <= size <= hi * 1.06) and hi < size * 0.9:
            chosen = None
            for step in (100_000, 50_000, 10_000):
                first = int((lo * 0.97 + step - 1) // step) * step
                cands = []
                val = first
                while val <= hi * 1.03:
                    if val > 0:
                        cands.append(val)
                    val += step
                if cands:
                    mid = (lo + hi) / 2.0
                    chosen = min(cands, key=lambda c: abs(c - mid))
                    break
            ctx_limit = chosen or round(((lo + hi) / 2.0) / 10_000) * 10_000
    return used, size, ctx_limit, pct


def render(data, now=None, forced=None):
    now = time.time() if now is None else now
    agent = _detect_agent(data)
    raw_session_id = data.get("session_id") or data.get("conversation_id") or ""
    try:
        identity = session_key(agent, raw_session_id)
        aliases = [session_key(agent, value) for value in data.get("_theme_session_aliases", [])]
    except (ValueError, TypeError):
        identity, aliases = "", []
    selection = effective_preferences(agent, session_id=identity, session_aliases=aliases, include_visuals=True)
    columns, lines = terminal_dimensions()
    tw = number(data.get("terminal_width"))
    if tw is not None and tw >= 40:
        columns = int(tw)
    enabled = not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
    workspace = data.get("workspace") or {}
    cwd = workspace.get("current_dir") or data.get("cwd") or ""
    if identity and data.get("_theme_register", True):
        theme_sessions.register(agent, identity, cwd, selection, aliases,
                                observer=data.get("_theme_observer"))
    raw_model = data.get("model")
    model_data = raw_model if isinstance(raw_model, dict) else {}
    model = (model_data.get("display_name") or model_data.get("id")
             or (raw_model if isinstance(raw_model, str) else "") or "")
    effort_data = data.get("effort")
    if not effort_data and isinstance(model_data, dict):
        effort_data = model_data.get("effort")
    effort = (effort_data.get("level") if isinstance(effort_data, dict) else effort_data)
    effort = effort or data.get("effort_level") or ""
    context = data.get("context_window") or {}
    used, size, ctx_limit, pct = _resolve_context(context, model_data, agent)
    transcript = _transcript_summary(data.get("transcript_path"))
    summary, age = transcript if transcript else (None, 0.0)
    if not model:
        model = (summary.get("model") if summary else "") or "Unknown"
    agy_cast_state = None
    if agent == "agy" and ("agent_state" in data or data.get("tool_confirmation_pending")):
        agy_state, agy_cast_state = _agy_activity(data)
        state = forced or data.get("_activity_state") or agy_state
    else:
        state = forced or data.get("_activity_state") or _activity_from_summary(summary, age)
    animated = state != "IDLE"
    speed = (data.get("_tokens_per_second") if "_tokens_per_second" in data
             else (summary.get("speed") if summary else None))
    speed_label = data.get("_speed_label") or "EST"
    cost_data = data.get("cost") or {}
    api_ms = number(cost_data.get("total_api_duration_ms"))
    output_total = number(context.get("total_output_tokens"))
    if agent == "claude" and api_ms and api_ms > 0:
        cu_out = number((context.get("current_usage") or {}).get("output_tokens"))
        req_count = number((data.get("prompt_cache") or {}).get("requests")) or 0
        tr_out = number(summary.get("total_output_tokens")) if summary else None
        single_turn_only = (
            output_total is not None and cu_out is not None
            and output_total == cu_out and req_count > 1
        )
        if tr_out is not None and tr_out > (output_total or 0):
            session_out = tr_out
        elif output_total is not None and not single_turn_only and output_total > 0:
            session_out = output_total
        else:
            session_out = None
        if session_out is not None and session_out > 0:
            speed, speed_label = session_out / (api_ms / 1000), "API"
    rate = data.get("rate_limits") or {}
    home = str(Path.home())
    path = "~" + cwd[len(home):] if cwd == home or cwd.startswith(home + os.sep) else cwd
    git = git_info(cwd)
    permission = (data.get("cycle_mode") if agent == "agy" and data.get("cycle_mode") else
                  data.get("permission_mode") or data.get("permissionMode") or
                  (summary.get("permission") if summary else "") or "default")
    access = permission_label(permission)
    if agent == "agy" and isinstance(data.get("sandbox"), dict) and data["sandbox"].get("enabled"):
        access = "SANDBOX" if access == "STANDARD" else f"{access} · SANDBOX"
    q5, q5_reset, q5_pace, q5_ahead = quota_data(rate.get("five_hour"), 18000, now)
    q7, q7_reset, q7_pace, q7_ahead = quota_data(rate.get("seven_day"), 604800, now)
    agy_quotas = _agy_quota_gauges(data.get("quota"), now) if agent == "agy" else []
    mood = mood_from_usage(q5 if q5 is not None else (agy_quotas[0][1] if agy_quotas else None),
                           q7 if q7 is not None else (agy_quotas[1][1] if len(agy_quotas) > 1 else None))
    protocol = (data.get("_image_protocol") if "_image_protocol" in data else image_protocol()) if enabled else ""
    portrait_key, portrait_stem, expression = portrait_selection(
        mood, state, now, native=protocol == "kitty")
    display = expression or mood.upper()
    display_tone = {"HAPPY": "green", "LAUGH": "amber", "TALK": "cyan", "RASENGAN": "blue",
                    "FRENZY": "red", "RAGE": "red", "CALM": "blue",
                    "THINKING": "amber"}.get(display, "green")
    marker, marker_tone, quotes, cast_png = MARKER, "orange", QUOTE_PAIRS, None
    person = "漩涡鸣人"
    cast_who, accent_two = "naruto", (255, 206, 84)
    cast = {} if selection["cast"] == "legacy" else load_cast()
    if cast and not forced:
        name = choose_character(cast, raw_session_id, cwd, now, pinned=selection["cast"])
        spec = cast[name]
        wanted = (data.get("_cast_state") or agy_cast_state or
                  _cast_state_from_summary(state, summary, age, (q5, q7, pct)))
        shown = visual_state(name, spec, wanted, identity or cwd, now, selection)
        if shown:
            raw_accent = tuple(spec.get("accent") or PALETTE["orange"])
            PALETTE["accent"] = _harmonize_accent(raw_accent)
            PALETTE["accent_dim"] = _mix(PALETTE["accent"], PALETTE["frame"], 0.34)
            PALETTE["accent_tint"] = _tonal_bg(PALETTE["accent"], 0.17)
            portrait_key = f"{name}/{shown}"
            cast_png = cast_frame_at(portrait_key, now)
            display = (spec.get("labels") or {}).get(wanted) or CAST_LABELS[wanted]
            display_tone = CAST_TONES[wanted]
            # Ensemble packs: each state names who plays it.
            who = ((spec.get("states") or {}).get(shown) or {}).get("who")
            member = (spec.get("members") or {}).get(who) or {}
            cast_who = who or name
            accent_two = tuple(member.get("accent2") or spec.get("accent2") or _mix((255, 255, 255), raw_accent, 0.35))
            PALETTE["accent2"] = accent_two
            marker = member.get("marker") or spec.get("marker") or name.upper()
            person = member.get("name") or spec.get("name") or ""
            marker_tone = "accent"
            quotes = [tuple(pair) for pair in member.get("quotes") or spec.get("quotes") or []
                      ] or QUOTE_PAIRS
    PORTRAIT[:] = [portrait_key, cast_png]
    display = data.get("_display_label") or display
    state_tone = {
        "IDLE": "green", "THINKING": "amber", "WORKING": "amber",
        "USING TOOL": "cyan", "SPEAKING": "orange", "REVIEWING": "cyan",
        "WAITING": "red", "STARTING": "blue", "AUTH": "amber", "ERROR": "red",
    }.get(state, "amber")
    model_name = re.sub(r"\s*\([^)]*context\)", "", model, flags=re.I).strip()
    ctx_cap = "CTX N/A" if data.get("_context_unknown") else token_count(size)
    effort_text = str(effort).lower() if effort else ""
    if effort_text and re.search(rf"\(\s*{re.escape(effort_text)}\s*\)", model_name, re.I):
        effort_text = ""
    core_parts = [model_name, ctx_cap] + ([effort_text] if effort_text else [])
    core = " · ".join(core_parts)
    ctx_note = f"{token_count(used)}/{token_count(ctx_limit)}" if pct is not None else ""
    if agy_quotas:
        gauges = (("CTX", pct, ctx_note, None, False),) + tuple(agy_quotas)
    else:
        gauges = (("CTX", pct, ctx_note, None, False),
                  ("5H", q5, q5_reset, q5_pace, q5_ahead),
                  ("7D", q7, q7_reset, q7_pace, q7_ahead))
    # API-key and gateway sessions get no rate_limits; show prompt cache and cost.
    quota_known = (data.get("_agent") == "codex"
                   or bool(agy_quotas)
                   or (bool(rate) and (q5 is not None or q7 is not None)))
    cache = data.get("prompt_cache") or {}
    hit = number(cache.get("hit_ratio"))
    hit = None if hit is None else min(100, max(0, hit * 100))
    expires = number(cache.get("expires_at"))
    if expires is not None and cache.get("warm") and expires > now:
        cache_note = f"warm {int(expires - now) // 60}:{int(expires - now) % 60:02d}"
    elif "warm" in cache and hit is not None:
        cache_note = "warm" if cache.get("warm") else "cold"
    else:
        cache_note = ""
    if hit is None:
        cu = context.get("current_usage") or {}
        c_read = number(cu.get("cache_read_input_tokens"))
        c_in = number(cu.get("input_tokens")) or 0
        c_create = number(cu.get("cache_creation_input_tokens")) or 0
        if c_read is not None and (c_in + c_read + c_create) > 0:
            hit = min(100.0, max(0.0, 100.0 * c_read / (c_in + c_read + c_create)))
            cache_note = "warm" if c_read > 0 else "cold"
    cost = number(cost_data.get("total_cost_usd"))
    if cost is None:
        cost = number(cost_data.get("total_usd"))
    elapsed = int((number(cost_data.get("total_duration_ms")) or 0) // 60000)

    agy_bits = []
    if agent == "agy":
        subs = data.get("subagents") or []
        running_subs = sum(1 for s in subs if isinstance(s, dict) and s.get("status") == "running")
        if running_subs:
            agy_bits.append(f"{running_subs} sub")
        tasks = int(number(data.get("task_count")) or 0)
        if tasks:
            agy_bits.append(f"{tasks} task" + ("s" if tasks != 1 else ""))
        arts = int(number(data.get("artifact_count")) or 0)
        if arts:
            agy_bits.append(f"{arts} art")
    agy_extras = " · ".join(agy_bits)

    def paint(text, tone, bold=False):
        return rgb(text, PALETTE[tone], enabled, bold=bold)

    # Only surface FAST badge when explicitly enabled (hide noisy OFF/? clutter).
    fast = fast_mode(data)
    if fast in ("ON", "ULTRA"):
        fast_label = "\uf0e7 FAST" if fast == "ON" else f"\uf0e7 {fast}"
        fast_badge = chip(fast_label, "green", enabled)
    else:
        fast_badge = ""

    def fit(text, limit):
        # Keep the end of long values; cut paths at a "/" ("…/project/dir").
        if width(text) <= limit:
            return text
        while text and width(text) > limit - 1:
            text = text[1:]
        cut = text.find("/")
        return "…" + (text[cut:] if 0 <= cut < len(text) - 1 else text)

    def styled_path(raw, limit):
        """Highlight the active project basename while calming the parent path."""
        shown_path = fit(raw or "?", max(6, limit))
        if not enabled:
            return shown_path
        clean = shown_path.rstrip("/")
        if "/" in clean:
            head, tail = clean.rsplit("/", 1)
            return paint(head + "/", "muted") + paint(tail, "text", True)
        return paint(shown_path, "text", True)

    def styled_core(limit):
        shown_core = fit(core, max(10, limit))
        if not enabled:
            return shown_core
        parts = shown_core.split(" · ")
        if len(parts) == 1:
            return paint(parts[0], "text", True)
        return paint(parts[0], "text", True) + paint(" · ", "frame") + paint(" · ".join(parts[1:]), "subtext")

    def readout(value, note, ahead, good_high=False):
        if value is None:
            return paint("   —", "dim")
        tone = (("green" if value >= 80 else "amber" if value >= 50 else "red") if good_high
                else level_color(value))
        out = paint(f"{value:3.0f}%", tone, True)
        if note:
            out += paint("  ", "frame") + paint(note, "muted")
        if ahead:
            out += paint(" ▲", "amber", True)
        return out

    def spread(left, right, total):
        if not right:
            return left
        gap = total - width(left) - width(right)
        return left + " " * gap + right if gap >= 2 else left

    # Shared formatted fragments used across the classic layouts.
    name_text = marker.replace("·", " ")
    quote_raw = quote(now, quotes)
    quote_text = (ITALIC if enabled else "") + paint(quote_raw, "muted")
    dot = _SPINNER[int(now) % len(_SPINNER)] if animated else "●"
    live_status = paint(f"{dot} {state}", state_tone, True)
    distinct_mood = (display.upper() != state.upper()
                     and {display.upper(), state.upper()} != {"THINKING", "WORKING"})
    has_speed = speed is not None
    speed_num = f"{speed:.1f}" if has_speed else "—"
    speed_styled = ((paint(speed_label, "muted") + " " +
                     paint(speed_num, "text", True) + paint(" t/s", "muted"))
                    if has_speed else "")
    speed_plain = f"{speed_label} {speed_num} t/s" if has_speed else ""
    spent = (f"{elapsed // 60}h{elapsed % 60:02d}m" if elapsed >= 60 else f"{elapsed}m") if elapsed else ""
    cost_text = " · ".join(t for t in ((f"${cost:.2f}" if cost is not None else ""), spent) if t)
    git_tone = ("amber" if git[1] else "green") if git else "dim"
    git_label = ("\ue0a0 " + git[0] + (" •" if git[1] else "")) if git else ""
    git_styled = paint(git_label, git_tone, bool(git and git[1])) if git_label else ""
    mode_tone = "red" if access == "BYPASS" else "muted"
    mode_styled = paint(access, mode_tone, access == "BYPASS")
    fast_sp = ("  " + fast_badge) if fast_badge else ""
    fast_sm = (" " + fast_badge) if fast_badge else ""
    person_sp = ("  " + paint(person, "muted")) if person else ""
    person_sm = (" " + paint(person, "muted")) if person else ""

    def panel(total, wide):
        # Precision Telemetry HUD: refined tonal header + aligned 2-column cockpit grid.
        cells = 18 if wide else 11
        right_width = 5 + cells + 2 + 4 + 2 + 11
        left_width = max(18, min(42, total - right_width - 10))
        git_str = ("\ue0a0 " + fit(git[0], max(8, left_width - 4)) + (" •" if git[1] else "")) if git else "—"
        left_rows = [
            ("PATH", styled_path(path, left_width)),
            ("GIT", paint(git_str, git_tone if git else "dim", bool(git and git[1]))),
            ("CORE", styled_core(left_width)),
            ("MODE", mode_styled),
        ]
        col_w = min(left_width, max(width(val) for _, val in left_rows))
        speed_metric = (paint(f"{speed:5.1f}", "text", True) if has_speed
                        else paint("    —", "dim")) + paint(" t/s", "muted")
        metrics = [(label, gauge(value, enabled, cells, pace) + "  " + readout(value, note, ahead))
                   for label, value, note, pace, ahead in gauges]
        if not quota_known:
            cost_val = (paint(f"${cost:.2f}", "text", True) if cost is not None
                        else paint("—", "dim"))
            if elapsed:
                cost_val += paint("  ", "frame") + paint(spent, "muted")
            if agy_extras:
                cost_val = (cost_val + paint("  ·  ", "frame") + paint(agy_extras, "cyan")) if cost is not None else paint(agy_extras, "cyan")
            metrics[1:] = [
                ("CACHE", gauge(hit, enabled, cells, tone="green") + "  " +
                 readout(hit, cache_note, False, good_high=True)),
                ("TOKS", paint(token_count(data.get("_total_tokens")), "text", True))
                if agent == "copilot" else ("COST", cost_val),
            ]
        elif not agy_quotas and q5 is None and q7 is not None and hit is not None:
            # Replace empty 5H row with live prompt cache on 7D-only plans (e.g. Claude / Codex prolite).
            metrics[1] = ("CACHE", gauge(hit, enabled, cells, tone="green") + "  " +
                          readout(hit, cache_note, False, good_high=True))
        elif len(metrics) == 2:
            extra_val = paint(agy_extras, "cyan") if agy_extras else (
                paint(f"${cost:.2f}", "text", True) if cost is not None else paint("—", "dim"))
            metrics.append(("INFO" if agy_extras else "COST", extra_val))
        metrics.append((speed_label, speed_metric))
        rows = [""]
        for (label, value), (right_label, metric) in zip(left_rows, metrics):
            pad = " " * max(0, col_w - width(value))
            rows.append(
                paint("│", "accent_dim") + " " +
                paint(label.ljust(5), "label") +
                value + pad + "  " +
                paint("│", "frame") + " " +
                paint(right_label.ljust(6), "label") +
                metric
            )
        span = min(total, max(width(row) for row in rows[1:]))
        title = paint("▎", marker_tone) + chip(marker, marker_tone, enabled)
        if distinct_mood:
            title += " " + chip(display, display_tone, enabled, icon="● ")
        title += fast_sm
        quote_seg = paint("  ·  ", "frame") + quote_text
        span = max(span, min(total, width(title) + width(quote_seg) + width(live_status) + 6))
        if width(title) + width(quote_seg) + width(live_status) + 5 <= span:
            title += quote_seg
        fill_len = max(1, span - width(title) - width(live_status) - 2)
        rows[0] = title + " " + paint("─" * fill_len, "dark") + " " + live_status
        return rows

    def usage():
        """(label, percent, note, pace, tone override) for secondary layouts."""
        rows = [("CTX", pct, ctx_note, None, None)]
        cache_tone = None if hit is None else "green" if hit >= 80 else "amber" if hit >= 50 else "red"
        if agy_quotas:
            for lbl, val, note, pace, _ in agy_quotas:
                rows.append((lbl, val, note, pace, None))
        elif quota_known:
            if q5 is None and q7 is not None:
                rows.append(("7D", q7, q7_reset, q7_pace, None))
                if hit is not None:
                    rows.append(("CACHE", hit, cache_note, None, cache_tone))
            else:
                rows += [("5H", q5, q5_reset, q5_pace, None),
                         ("7D", q7, q7_reset, q7_pace, None)]
        else:
            rows.append(("CACHE", hit, cache_note, None, cache_tone))
        return rows

    def hmeter(label, value, note, pace, tone, cells, label_width=0):
        c = tone or level_color(value)
        val_txt = paint(f"{value:3.0f}%", c, True) if value is not None else paint("  —", "dim")
        out = paint(label.ljust(label_width), "label") + " " + hairline_bar(value, enabled, cells, pace, tone) + " " + val_txt
        return out + (paint(f"  {note}", "muted") if note else "")

    def pmeter(label, value, note, pace, tone, cells, label_width=0):
        c = tone or level_color(value)
        val_txt = paint(f"{value:3.0f}%", c, True) if value is not None else paint("  —", "dim")
        out = paint(label.ljust(label_width), "label") + " " + pill_bar(value, enabled, cells, pace, tone) + " " + val_txt
        return out + (paint(f"  {note}", "muted") if note else "")

    def meta_extras():
        bits = []
        if not quota_known and cost_text:
            bits.append(paint(cost_text, "subtext"))
        elif quota_known and cost_text and agent == "agy":
            bits.append(paint(cost_text, "subtext"))
        if agy_extras:
            bits.append(paint(agy_extras, "cyan"))
        return bits

    def minimal(total):
        # Linear / Swiss Editorial: pure typography, serene hierarchy, zero clutter.
        w = max(56, min(total, 92))
        head = paint(name_text, marker_tone, True) + person_sp + fast_sp
        q_room = max(12, w - width(head) - 3)
        row0 = spread(head, clip(quote_text, q_room), w)
        path_room = w - (width(git_styled) + 3 if git_styled else 0)
        row1 = spread(styled_path(path, path_room), git_styled, w)
        right_model = live_status + paint("  ·  ", "frame") + mode_styled
        row2 = spread(styled_core(w - width(right_model) - 3), right_model, w)
        meters = usage()
        ctx_cells = max(14, min(26, w - width(speed_styled) - 28))
        ctx_left = hmeter(*meters[0], cells=ctx_cells, label_width=5)
        row3 = spread(ctx_left, speed_styled, w)
        sec_cells = 10 if w >= 78 else 6
        tail_parts = [hmeter(*m, cells=sec_cells, label_width=5 if i == 0 else 0)
                      for i, m in enumerate(meters[1:])] + meta_extras()
        row4 = paint("  ·  ", "frame").join(tail_parts) if tail_parts else paint("ready", "dim")
        return [row0, row1, row2, row3, row4]

    def card(total):
        # Dark Mode Outlined Card: whisper-quiet accent-tinted rounded frame.
        w = max(52, min(total, 92))
        inner = w - 6  # │  <content>  │

        def edge(text):
            return paint(text, "accent_dim")

        def line(content):
            content = clip(content, inner)
            return edge("│") + "  " + content + " " * max(0, inner - width(content)) + "  " + edge("│")

        title_l = " " + paint(name_text, marker_tone, True) + person_sm + fast_sm + " "
        title_r = " " + live_status + " "
        top_fill = max(1, w - 4 - width(title_l) - width(title_r))
        top = edge("╭─") + title_l + edge("─" * top_fill) + title_r + edge("─╮")
        meters = usage()
        m_cells = 14 if inner >= 72 else 9
        s_cells = 8 if inner >= 72 else 5
        meter_str = paint("  ·  ", "frame").join(
            hmeter(*m, cells=s_cells if i else m_cells) for i, m in enumerate(meters))
        if width(meter_str) > inner:
            meter_str = paint("  ·  ", "frame").join(
                hmeter(*m, cells=4 if i else 8) for i, m in enumerate(meters))
        if width(meter_str) > inner:
            # Compact text fallback for secondary gauges so reset countdowns stay visible.
            compact_parts = [hmeter(*meters[0], cells=7)]
            for m in meters[1:]:
                mtone = m[4] or level_color(m[1])
                mval = paint(f"{m[1]:.0f}%", mtone, True) if m[1] is not None else paint("—", "dim")
                part = paint(m[0], "label") + " " + mval
                if m[2] and m[1] is not None:
                    part += paint(f" {m[2]}", "muted")
                compact_parts.append(part)
            meter_str = paint("  ·  ", "frame").join(compact_parts)
        extras = paint(" · ", "frame").join(meta_extras())
        tail = (" " + speed_styled + " ") if speed_styled else ""
        q_room = max(6, w - width(tail) - (7 if tail else 5))
        quote_part = " " + clip(quote_text, q_room) + " "
        bot_fill = max(1, w - (4 if tail else 3) - width(quote_part) - width(tail))
        bottom = edge("╰─") + quote_part + edge("─" * bot_fill) + tail + (edge("─╯") if tail else edge("╯"))
        path_room = inner - (width(git_styled) + 3 if git_styled else 0)
        return [top,
                line(spread(styled_path(path, path_room), git_styled, inner)),
                line(spread(styled_core(inner - width(mode_styled) - 3), mode_styled, inner)),
                line(spread(meter_str, extras, inner) if extras and width(meter_str) + width(extras) + 2 <= inner
                     else meter_str),
                bottom]

    def badge(text, tone, fg=None, bold=True):
        """Seamless tonal micro-badge without broken Powerline half-circles."""
        if not enabled:
            return f"[{text}]"
        if tone == "surface":
            bg_rgb = PALETTE["surface"]
            fg_rgb = PALETTE[fg or "text"]
        else:
            fg_rgb = PALETTE[fg or tone]
            bg_rgb = PALETTE["accent_tint"] if tone == "accent" else _tonal_bg(PALETTE[tone], 0.17)
        return rgb(f" {text} ", fg_rgb, enabled, bg_rgb, bold)

    def pills(total):
        # Soft Tonal Micro-Badges: flat dark-mode chips + crisp geometric bar.
        w = max(56, min(total, 96))
        meters = usage()
        ctx = meters[0]
        ctx_tone = level_color(ctx[1])
        ctx_label = f"CTX {ctx[1]:.0f}%" if ctx[1] is not None else "CTX —"
        status_chips = []
        for m in meters[1:]:
            mtone = m[4] or level_color(m[1])
            mlabel = f"{m[0]} {m[1]:.0f}%" if m[1] is not None else f"{m[0]} —"
            if m[2] and m[1] is not None:
                mlabel += f" · {m[2]}"
            status_chips.append(badge(mlabel, mtone if m[1] is not None else "surface",
                                      fg=mtone if m[1] is not None else "dim",
                                      bold=m[1] is not None))
        if cost_text and (not quota_known or agent == "agy"):
            status_chips.append(badge(cost_text, "surface", fg="subtext", bold=False))
        if agy_extras:
            status_chips.append(badge(agy_extras, "cyan", fg="cyan", bold=False))
        if speed_plain:
            status_chips.append(badge(speed_plain, "surface", fg="subtext", bold=False))
        git_chip = badge(git_label, git_tone, fg=git_tone, bold=bool(git and git[1])) if git_label else ""
        mode_chip = badge(access, "red" if access == "BYPASS" else "surface",
                          fg="red" if access == "BYPASS" else "subtext",
                          bold=access == "BYPASS")
        head = badge(name_text, marker_tone) + " " + badge(f"{dot} {state}", state_tone) + fast_sm
        row0 = spread(head, clip(quote_text, max(10, w - width(head) - 3)), w)
        path_room = max(18, w - (width(git_chip) + 3 if git_chip else 0))
        row1 = spread(styled_path(path, path_room), git_chip, w)
        row2 = badge(core, "surface", fg="text", bold=False) + " " + mode_chip
        ctx_cells = max(12, min(22, w - 28))
        row3 = (badge(ctx_label, ctx_tone if ctx[1] is not None else "surface",
                      fg=ctx_tone if ctx[1] is not None else "dim") + "  " +
                pill_bar(ctx[1], enabled, ctx_cells) +
                (paint(f"  {ctx[2]}", "muted") if ctx[2] else ""))
        row4 = " ".join(status_chips)
        return [row0, row1, row2, row3, row4]

    def surface_box(text, box_w, bg_key="surface", align="left"):
        """Fill a tonal container strip with consistent background elevation."""
        clipped = clip(text, max(1, box_w - 2))
        if not enabled:
            return f" {clipped} "
        bg = PALETTE[bg_key]
        pad = " " * max(0, box_w - 2 - width(clipped))
        bg_code = "\x1b[48;2;%d;%d;%dm" % bg
        inner = clipped.replace(RESET, RESET + bg_code)
        body = (pad + inner) if align == "right" else (inner + pad)
        return bg_code + " " + body + " " + RESET

    def dot_bar(pct, dots=10, tone=None):
        """Swiss micro-dot progress matrix (● / ◦) for the zen editorial layout."""
        if pct is None:
            return paint("◦" * dots, "dark")
        filled = min(dots, max(1 if pct > 0 else 0, round(pct * dots / 100)))
        ramp = _signature_ramp(pct, tone, filled)
        if not enabled:
            return "●" * filled + "◦" * (dots - filled)
        return "".join(rgb("●", color, enabled) for color in ramp) + paint("◦" * (dots - filled), "dark")

    def scoreboard(total):
        # Modern Telemetry Broadcast Strip: crisp accent header + geometric bars, zero bloat.
        w = max(56, min(total, 96))
        header_left = paint("▌ ", marker_tone, True) + paint(name_text, marker_tone, True) + person_sm + fast_sp
        banner = surface_box(spread(header_left, live_status, w - 2), w, "accent_tint")
        path_room = w - 6 - (width(git_styled) + 3 if git_styled else 0)
        place = spread(paint("DIR  ", "label") + styled_path(path, path_room), git_styled, w)
        spec_right = mode_styled + (paint("  ·  ", "frame") + speed_styled if speed_styled else "")
        spec_row = spread(paint("MDL  ", "label") + styled_core(max(12, w - width(spec_right) - 8)),
                          spec_right, w)
        meters = usage()
        ctx = meters[0]
        ctx_cells = max(14, min(24, w - 34))
        ctx_badge = chip("CTX", level_color(ctx[1]) if ctx[1] is not None else "muted", enabled)
        ctx_row = (ctx_badge + "  " + pill_bar(ctx[1], enabled, ctx_cells) + "  " +
                   readout(ctx[1], ctx[2], False))
        tiles = []
        for m in meters[1:]:
            mtone = m[4] or level_color(m[1])
            mval = paint(f"{m[1]:3.0f}%", mtone, True) if m[1] is not None else paint("  —", "dim")
            tile = paint(m[0], "label") + " " + mval
            if m[2] and m[1] is not None:
                tile += paint(f" {m[2]}", "muted")
            tiles.append(tile)
        tiles.extend(meta_extras())
        stat_strip = paint("  │  ", "frame").join(tiles)
        q_room = w - width(stat_strip) - 4
        bottom = spread(stat_strip, clip(quote_text, q_room), w) if q_room >= 12 else stat_strip
        return [banner, place, spec_row, ctx_row, bottom]

    def cyber(total):
        # Neo-Tokyo Precision Telemetry: sleek diamond markers, diagonal hairlines, pill bars.
        w = max(56, min(total, 96))
        sep = paint("  ╱  ", "dark")
        status_box = paint("⟨ ", "accent_dim") + live_status + paint(" ⟩", "accent_dim")
        head_left = paint("◆ ", marker_tone, True) + paint(name_text, marker_tone, True) + person_sm + fast_sm
        row0 = spread(head_left, status_box, w)
        path_room = max(16, w - (width(git_styled) + 5 if git_styled else 0) - width(mode_styled) - 8)
        row1_left = paint("◇ ", "cyan") + styled_path(path, path_room) + (sep + git_styled if git_styled else "")
        row1 = spread(row1_left, mode_styled, w)
        row2 = spread(paint("◇ ", marker_tone) + styled_core(max(14, w - width(speed_styled) - 6)), speed_styled, w)
        meters = usage()
        ctx = meters[0]
        ctx_cells = max(10, min(18, w - 48)) if len(meters) > 1 else max(14, min(24, w - 26))
        row3_parts = [pmeter(*ctx, cells=ctx_cells)]
        if len(meters) > 1:
            row3_parts.append(pmeter(*meters[1], cells=8 if w >= 78 else 5))
        row3 = sep.join(row3_parts)
        tail_items = [pmeter(*m, cells=8 if w >= 78 else 5) for m in meters[2:]] + meta_extras()
        tail_left = sep.join(tail_items)
        q_room = w - width(tail_left) - 6
        row4 = (tail_left + sep + clip(quote_text, max(10, q_room))) if (tail_left and q_room >= 12) else (
            tail_left or clip(quote_text, w))
        return [row0, row1, row2, row3, row4]

    def glass(total):
        # Translucent Layered Bento: alternating elevated dark strips and airy open rows.
        w = max(56, min(total, 94))
        head_l = paint("▎ ", marker_tone, True) + paint(name_text, marker_tone, True) + person_sm + fast_sm
        row0 = surface_box(spread(head_l, live_status, w - 2), w, "surface")
        path_room = max(18, w - (width(git_styled) + 4 if git_styled else 2))
        row1 = " " + spread(styled_path(path, path_room), git_styled, w - 2)
        right_meta = mode_styled + (paint("  ·  ", "frame") + speed_styled if speed_styled else "")
        row2 = " " + spread(styled_core(max(16, w - width(right_meta) - 4)), right_meta, w - 2)
        meters = usage()
        ctx = meters[0]
        ctx_cells = max(10, min(20, w - 48)) if len(meters) > 1 else max(14, min(26, w - 30))
        strip_l = hmeter(*ctx, cells=ctx_cells)
        strip_r = hmeter(*meters[1], cells=7 if w >= 80 else 4) if len(meters) > 1 else ""
        if strip_r and width(strip_l) + width(strip_r) + 3 > w - 2:
            strip_l = hmeter(*ctx, cells=8)
            strip_r = hmeter(*meters[1], cells=4)
        placed_m1 = bool(strip_r and width(strip_l) + width(strip_r) + 3 <= w - 2)
        row3 = surface_box(spread(strip_l, strip_r, w - 2) if placed_m1 else strip_l, w, "surface")
        rem_meters = meters[2:] if placed_m1 else meters[1:]
        bot_items = [hmeter(*m, cells=7 if w >= 78 else 4) for m in rem_meters] + meta_extras()
        bot_left = paint("  ·  ", "frame").join(bot_items)
        q_room = w - 2 - width(bot_left) - 4
        row4 = " " + (spread(bot_left, clip(quote_text, q_room), w - 2) if (bot_left and q_room >= 12)
                      else (bot_left or clip(quote_text, w - 2)))
        return [row0, row1, row2, row3, row4]

    def zen(total):
        # Japanese Editorial / Teenage Engineering Micro-Dot: serene whitespace & ●/◦ gauges.
        w = max(56, min(total, 92))
        head = paint(name_text, marker_tone, True) + person_sp + fast_sp
        row0 = spread(head, live_status, w)
        path_room = w - (width(git_styled) + 4 if git_styled else 0)
        row1 = spread(styled_path(path, path_room), git_styled, w)
        row2 = spread(styled_core(w - width(mode_styled) - 4), mode_styled, w)
        meters = usage()
        ctx = meters[0]
        ctx_val = paint(f"{ctx[1]:3.0f}%", level_color(ctx[1]), True) if ctx[1] is not None else paint("  —", "dim")
        row3_parts = [paint("CTX", "label") + " " + dot_bar(ctx[1], 12) + " " + ctx_val +
                      (paint(f"  {ctx[2]}", "muted") if ctx[2] else "")]
        if len(meters) > 1:
            m1 = meters[1]
            m1_tone = m1[4] or level_color(m1[1])
            m1_val = paint(f"{m1[1]:3.0f}%", m1_tone, True) if m1[1] is not None else paint("  —", "dim")
            row3_parts.append(paint(m1[0], "label") + " " + dot_bar(m1[1], 8, m1[4]) + " " + m1_val +
                              (paint(f"  {m1[2]}", "muted") if m1[2] and m1[1] is not None else ""))
        row3 = paint("   ·   ", "frame").join(row3_parts)
        bot_parts = []
        for m in meters[2:]:
            mtone = m[4] or level_color(m[1])
            mval = paint(f"{m[1]:3.0f}%", mtone, True) if m[1] is not None else paint("  —", "dim")
            bot_parts.append(paint(m[0], "label") + " " + dot_bar(m[1], 8, m[4]) + " " + mval +
                             (paint(f" {m[2]}", "muted") if m[2] and m[1] is not None else ""))
        bot_parts.extend(meta_extras())
        if speed_styled:
            bot_parts.append(speed_styled)
        bot_left = paint("  ·  ", "frame").join(bot_parts)
        q_room = w - width(bot_left) - 4
        row4 = spread(bot_left, clip(quote_text, q_room), w) if q_room >= 12 else bot_left
        return [row0, row1, row2, row3, row4]

    style = selection["style"]
    if style == "random":
        # Like the cast: stable per session, different across sessions.
        style = FLAGSHIP_STYLES[zlib.crc32((raw_session_id or cwd or "x").encode()) % len(FLAGSHIP_STYLES)]
    def flagship(name):
        def draw(total):
            import signature_layouts
            info = SimpleNamespace(
                enabled=enabled, colors=(PALETTE["accent"], accent_two), title=cast_who, name=name_text,
                person=person, state=state, state_tone=state_tone, quote=quote_raw, path=path, git=git,
                core=core_parts, access=access, speed=speed, meters=usage(),
                fast={"ON": "FAST", "ULTRA": "ULTRA"}.get(fast, ""),
                extras=" · ".join(t for t in (cost_text if not quota_known or agent == "agy" else "", agy_extras) if t))
            return signature_layouts.render(name, info, total)
        return draw

    layouts = {**{name: flagship(name) for name in FLAGSHIP_STYLES}, "minimal": minimal, "card": card, "pill": pills,
               "scoreboard": scoreboard, "cyber": cyber, "glass": glass, "zen": zen,
               "mecha": lambda total: panel(total, avatar_mode != "small" and columns >= 110)}

    avatar_mode = os.environ.get("CLAUDE_STATUSLINE_AVATAR", "auto").lower()
    png = cast_png or Path(__file__).parent / "assets" / "png" / f"{portrait_stem}.png"
    if enabled and avatar_mode != "compact" and columns >= 60 and lines >= 12:
        avatar_width = AVATAR[0]
        rows = layouts.get(style, layouts["mecha"])(max(44, min(columns - avatar_width - 3, 120)))
        marker_prefix = rows[0].partition(marker)[0] if marker in rows[0] else ""
        image_offset = avatar_width + 2 + width(ESCAPE.sub("", marker_prefix))
        avatar = None
        if data.get("_text_panel_only"):
            return "\n".join(clip(row, columns) for row in rows)
        if protocol == "kitty" and kitty_ready(portrait_key, raw_session_id):
            if _is_rex_env():
                in_tmux = bool(os.environ.get("TMUX_PANE"))
                image_id = kitty_256_id(portrait_key) if in_tmux else kitty_rgb_id(portrait_key)
                avatar = kitty_256_rows(image_id) if in_tmux else kitty_slot_rows(image_id)
                PENDING_ANIMATION[:] = [(portrait_key, image_id, raw_session_id, animated)]
            else:
                avatar = kitty_rows(portrait_key)
        elif png.is_file() and protocol == "iterm":
            # Braille blanks survive Claude Code trimming leading spaces;
            # draw_image_later fills the area with the PNG.
            avatar = ["\u2800" * avatar_width] * len(rows)
            PENDING_IMAGE[:] = [(png, image_offset, AVATAR, marker)]
        elif cast_png is not None:
            try:
                avatar = portrait(cast_png.with_suffix(".ans"))
            except (OSError, ValueError):
                avatar = None
            if protocol == "sixel" and avatar:
                from portable_images import draw_sixel_later
                draw_sixel_later(cast_png, image_offset, AVATAR, marker)
        elif cast_png is None:
            try:
                avatar = portrait(Path(__file__).parent / "assets" / "ansi" / f"{portrait_stem}.ans")
            except (OSError, ValueError):
                avatar = None
        if avatar and len(avatar) >= len(rows):
            return "\n".join(f"{avatar[i]}  {clip(row, columns - avatar_width - 2)}"
                             for i, row in enumerate(rows))
        if cast_png is not None:
            # Cast characters have no ANSI art: keep the panel, drop the portrait.
            return "\n".join(clip(row, columns) for row in rows)

    face = "(≡>o<≡)" if animated and int(now) % 2 else {
        "happy": "(≡^‿^≡)", "calm": "(≡•_•≡)", "urgent": "(≡>_<≡)", "rage": "(╬ಠ益ಠ)",
    }[mood]

    def plain(label, value, note=""):
        return f"{label} " + gauge(value, False, 10) + " " + (
            f"{value:3.0f}%" if value is not None else "—") + (f" {note}" if note else "")

    git_text = (git[0] + (" •" if git[1] else "")) if git else ""
    first_bits = [paint(marker, marker_tone, True), display, state]
    if fast_badge:
        first_bits.append(fast_badge)
    first_bits.append(quote_raw)
    first = " · ".join(first_bits)
    second = " · ".join(part for part in (git_text, core, plain("CTX", pct, ctx_note)) if part)
    third_bits = [plain("5H", q5, q5_reset), plain("7D", q7, q7_reset)]
    if speed_plain:
        third_bits.append(speed_plain)
    third = " · ".join(third_bits)
    return "\n".join(clip(row, columns) for row in (first, second, third))


def main():
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            data = {}
    except ValueError:
        data = {}
    forced = os.environ.get("CLAUDE_STATUSLINE_DEMO_STATE")
    print(render(data, forced=forced if forced in {"IDLE", "THINKING", "SPEAKING", "USING TOOL"} else None))
    if PENDING_IMAGE:
        draw_image_later(*PENDING_IMAGE[0])
    if PENDING_ANIMATION:
        try:
            animate_later(*PENDING_ANIMATION[0])
        except OSError:
            pass
    if PENDING_UPLOADS:
        upload_later()


if __name__ == "__main__":
    main()
