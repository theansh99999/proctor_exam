"""
core/icons.py
-------------
Inline SVG icons, so the UI never depends on the operating system's emoji font.

The templates used emoji characters (✅ 🎓 ⚙️ …) as interface icons. Every
platform draws those differently and some environments have no emoji font at
all, where they render as empty boxes. These icons are plain SVG with
`currentColor` strokes and a 1em box, so they inherit the surrounding text
colour and size, and look the same on Windows, macOS, Android and Linux.

Usage in a template:  {{ icon('users') }}  or  {{ icon('check', 'fs-5') }}
Unknown names render nothing, so a template can never break on a missing icon.
"""
from markupsafe import Markup

# 24x24 viewBox, stroke-only paths. Keep every icon on the same grid so they
# line up when they sit next to each other in a button or a nav item.
_PATHS = {
    # status
    "check": '<polyline points="20 6 9 17 4 12"/>',
    "check-circle": '<circle cx="12" cy="12" r="9"/><polyline points="8.5 12.5 11 15 16 9.5"/>',
    "x": '<line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/>',
    "x-circle": '<circle cx="12" cy="12" r="9"/><line x1="9" y1="9" x2="15" y2="15"/><line x1="15" y1="9" x2="9" y2="15"/>',
    "alert": '<path d="M12 3.5 2.5 20h19L12 3.5z"/><line x1="12" y1="9.5" x2="12" y2="14"/><circle cx="12" cy="17" r="0.9" fill="currentColor" stroke="none"/>',
    "ban": '<circle cx="12" cy="12" r="9"/><line x1="5.6" y1="5.6" x2="18.4" y2="18.4"/>',
    "info": '<circle cx="12" cy="12" r="9"/><line x1="12" y1="11" x2="12" y2="16.5"/><circle cx="12" cy="7.8" r="0.9" fill="currentColor" stroke="none"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15.5 14"/>',
    # people
    "users": '<circle cx="9" cy="8" r="3.2"/><path d="M2.8 20c0-3.4 2.8-5.6 6.2-5.6s6.2 2.2 6.2 5.6"/><path d="M16 5.2a3.2 3.2 0 0 1 0 6.1"/><path d="M17.4 14.7c2.3.5 3.8 2.3 3.8 5.3"/>',
    "user": '<circle cx="12" cy="8" r="3.6"/><path d="M4.5 20.5c0-3.9 3.4-6.4 7.5-6.4s7.5 2.5 7.5 6.4"/>',
    "cap": '<path d="M2.5 8.5 12 4l9.5 4.5L12 13 2.5 8.5z"/><path d="M6.5 10.6v4.6c0 1.6 2.5 2.9 5.5 2.9s5.5-1.3 5.5-2.9v-4.6"/><line x1="21" y1="9" x2="21" y2="14"/>',
    # actions
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><line x1="15.4" y1="15.4" x2="20.5" y2="20.5"/>',
    "edit": '<path d="M4 20h4L19.2 8.8a2.1 2.1 0 0 0 0-3l-1-1a2.1 2.1 0 0 0-3 0L4 16v4z"/><line x1="14.5" y1="6.5" x2="17.5" y2="9.5"/>',
    "trash": '<polyline points="4 7 20 7"/><path d="M9 7V4.6h6V7"/><path d="M6 7l1 13h10l1-13"/><line x1="10.5" y1="11" x2="10.5" y2="16.5"/><line x1="13.5" y1="11" x2="13.5" y2="16.5"/>',
    "save": '<path d="M4.5 4.5h11L19.5 8.5v11h-15z"/><polyline points="8 4.5 8 9.5 15 9.5"/><rect x="8" y="13" width="8" height="6.5"/>',
    "download": '<path d="M12 3.5v10"/><polyline points="7.5 9.5 12 14 16.5 9.5"/><path d="M4.5 16v3.5h15V16"/>',
    "upload": '<path d="M12 14.5v-10"/><polyline points="7.5 8.5 12 4 16.5 8.5"/><path d="M4.5 16v3.5h15V16"/>',
    "refresh": '<path d="M20 12a8 8 0 1 1-2.4-5.7"/><polyline points="20 4 20 8.5 15.5 8.5"/>',
    "send": '<path d="M21 3 10.5 13.5"/><path d="M21 3l-6.5 18-4-8-8-4L21 3z"/>',
    "plus": '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
    "link": '<path d="M10 14a4.2 4.2 0 0 0 6 0l2.5-2.5a4.2 4.2 0 0 0-6-6L11 7"/><path d="M14 10a4.2 4.2 0 0 0-6 0L5.5 12.5a4.2 4.2 0 0 0 6 6L13 17"/>',
    "external": '<path d="M14 4h6v6"/><line x1="20" y1="4" x2="11" y2="13"/><path d="M18 14v5.5H4.5V6H10"/>',
    # objects
    "chart": '<line x1="4" y1="20" x2="20" y2="20"/><rect x="6" y="11" width="3" height="6"/><rect x="11" y="7" width="3" height="10"/><rect x="16" y="13" width="3" height="4"/>',
    "clipboard": '<rect x="5" y="4.5" width="14" height="16" rx="1.5"/><rect x="9" y="2.8" width="6" height="3.4" rx="1"/><line x1="8.5" y1="11" x2="15.5" y2="11"/><line x1="8.5" y1="15" x2="13" y2="15"/>',
    "file": '<path d="M6 3.5h7l5 5v12H6z"/><polyline points="13 3.5 13 8.5 18 8.5"/>',
    "file-text": '<path d="M6 3.5h7l5 5v12H6z"/><polyline points="13 3.5 13 8.5 18 8.5"/><line x1="9" y1="12.5" x2="15" y2="12.5"/><line x1="9" y1="16" x2="13" y2="16"/>',
    "inbox": '<path d="M3.5 12.5 6 4.5h12l2.5 8v6.5h-17z"/><path d="M3.5 12.5h4l1.2 2.2h6.6l1.2-2.2h4"/>',
    "calendar": '<rect x="3.8" y="5.5" width="16.4" height="15" rx="1.5"/><line x1="3.8" y1="10" x2="20.2" y2="10"/><line x1="8" y1="3.5" x2="8" y2="7"/><line x1="16" y1="3.5" x2="16" y2="7"/>',
    "bell": '<path d="M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 2.5H5l1.5-2.5z"/><path d="M10 19.5a2 2 0 0 0 4 0"/>',
    "shield": '<path d="M12 3 4.5 6v6c0 4.2 3.1 7.6 7.5 9 4.4-1.4 7.5-4.8 7.5-9V6L12 3z"/>',
    "lock": '<rect x="5" y="10.5" width="14" height="9.5" rx="1.5"/><path d="M8.2 10.5V8a3.8 3.8 0 0 1 7.6 0v2.5"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><path d="M12 2.8v2.4M12 18.8v2.4M4.5 12H2.1M21.9 12h-2.4M6.7 6.7 5 5M19 19l-1.7-1.7M6.7 17.3 5 19M19 5l-1.7 1.7"/>',
    "building": '<rect x="4.5" y="3.5" width="10" height="17"/><path d="M14.5 9.5h5v11h-5"/><line x1="7.5" y1="7" x2="7.5" y2="7.01"/><line x1="11.5" y1="7" x2="11.5" y2="7.01"/><line x1="7.5" y1="11" x2="7.5" y2="11.01"/><line x1="11.5" y1="11" x2="11.5" y2="11.01"/><line x1="7.5" y1="15" x2="7.5" y2="15.01"/><line x1="11.5" y1="15" x2="11.5" y2="15.01"/>',
    "tag": '<path d="M3.5 11.5 11 4h6.5A2.5 2.5 0 0 1 20 6.5V13l-7.5 7.5L3.5 11.5z"/><circle cx="15.5" cy="8.5" r="1.3"/>',
    "flag": '<line x1="6" y1="3.5" x2="6" y2="20.5"/><path d="M6 4.5h11l-2 4 2 4H6z"/>',
    "target": '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4.5"/><circle cx="12" cy="12" r="1" fill="currentColor" stroke="none"/>',
    "rocket": '<path d="M12 3.5c3.5 2 5.5 5.5 5.5 9.5L12 17l-5.5-4c0-4 2-7.5 5.5-9.5z"/><circle cx="12" cy="9.5" r="1.8"/><path d="M8 17.5 6.5 21l3-1.5M16 17.5 17.5 21l-3-1.5"/>',
    "book": '<path d="M4 5.5A2 2 0 0 1 6 3.5h5v17H6a2 2 0 0 1-2-2z"/><path d="M20 5.5a2 2 0 0 0-2-2h-5v17h5a2 2 0 0 0 2-2z"/>',
    "sparkles": '<path d="M12 3.5 13.6 9 19 10.5 13.6 12 12 17.5 10.4 12 5 10.5 10.4 9z"/><path d="M18 16.5l.7 2.3 2.3.7-2.3.7-.7 2.3-.7-2.3-2.3-.7 2.3-.7z"/>',
    "activity": '<polyline points="3 12.5 8 12.5 10.5 6 14 18 16.5 12.5 21 12.5"/>',
    "broadcast": '<circle cx="12" cy="12" r="2"/><path d="M7.8 7.8a6 6 0 0 0 0 8.4M16.2 16.2a6 6 0 0 0 0-8.4"/><path d="M5 5a10 10 0 0 0 0 14M19 19a10 10 0 0 0 0-14"/>',
    # navigation
    "arrow-left": '<line x1="20" y1="12" x2="4" y2="12"/><polyline points="10 6 4 12 10 18"/>',
    "arrow-right": '<line x1="4" y1="12" x2="20" y2="12"/><polyline points="14 6 20 12 14 18"/>',
    "arrow-up": '<line x1="12" y1="20" x2="12" y2="4"/><polyline points="6 10 12 4 18 10"/>',
    "arrow-down": '<line x1="12" y1="4" x2="12" y2="20"/><polyline points="6 14 12 20 18 14"/>',
    "chevron-down": '<polyline points="6 9.5 12 15.5 18 9.5"/>',
    "menu": '<line x1="4" y1="7" x2="20" y2="7"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="17" x2="20" y2="17"/>',
    "logout": '<path d="M14 4.5H5.5v15H14"/><polyline points="17 8 21 12 17 16"/><line x1="21" y1="12" x2="10" y2="12"/>',
    "megaphone": '<path d="M4 10.5v3a1.5 1.5 0 0 0 1.5 1.5H8l7 4V5l-7 4H5.5A1.5 1.5 0 0 0 4 10.5z"/><path d="M18 9a4 4 0 0 1 0 6"/>',
    "trophy": '<path d="M7 4.5h10v5a5 5 0 0 1-10 0z"/><path d="M7 6H4.5v1.5A3 3 0 0 0 7 10.4M17 6h2.5v1.5a3 3 0 0 1-2.5 2.9"/><line x1="12" y1="14.5" x2="12" y2="18"/><line x1="8" y1="20.5" x2="16" y2="20.5"/>',
    "dot": '<circle cx="12" cy="12" r="5.5" fill="currentColor" stroke="none"/>',
    "eye": '<path d="M2.5 12S6 6.5 12 6.5 21.5 12 21.5 12 18 17.5 12 17.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.6"/>',
    "crown": '<path d="M4 17.5h16L19 7l-4.5 4L12 5.5 9.5 11 5 7z"/>',
    "tool": '<path d="M14.5 4.5a4.5 4.5 0 0 0-5.6 5.9l-5 5a1.8 1.8 0 0 0 2.5 2.5l5-5a4.5 4.5 0 0 0 5.9-5.6l-2.8 2.8-2.1-2.1z"/>',
    "theme": '<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5a8.5 8.5 0 0 0 0 17z" fill="currentColor" stroke="none"/>',
    "door": '<path d="M5 20.5V4.5h10v16"/><line x1="3" y1="20.5" x2="21" y2="20.5"/><circle cx="12.5" cy="12" r="0.9" fill="currentColor" stroke="none"/>',
    "play": '<path d="M8 5.5 18.5 12 8 18.5z"/>',
    "pause": '<line x1="9" y1="5.5" x2="9" y2="18.5"/><line x1="15" y1="5.5" x2="15" y2="18.5"/>',
    "skip": '<path d="M6 5.5 15 12 6 18.5z"/><line x1="18" y1="5.5" x2="18" y2="18.5"/>',
    "grid": '<rect x="4" y="4" width="6.5" height="6.5"/><rect x="13.5" y="4" width="6.5" height="6.5"/><rect x="4" y="13.5" width="6.5" height="6.5"/><rect x="13.5" y="13.5" width="6.5" height="6.5"/>',
}

# Emoji the templates used, mapped to the icon that replaces them. Keys include
# the variation selector (U+FE0F) because that is how the characters appear in
# the source.
EMOJI_TO_ICON = {
    "\U0001f4e2": "megaphone",     # 📢
    "\U0001f4e3": "megaphone",     # 📣
    "\U0001f4e8": "send",          # 📨
    "\U0001f6a8": "alert",         # 🚨
    "\U0001f3c6": "trophy",        # 🏆
    "\u2197\ufe0f": "external",   # ↗️
    "\u2197": "external",          # ↗
    "\U0001f4da": "book",          # 📚
    "\U0001f534": "dot",           # 🔴
    "\U0001f4c2": "inbox",         # 📂
    "\U0001f9d1": "user",          # 🧑
    "\u270f\ufe0f": "edit",       # ✏️
    "\u270f": "edit",              # ✏
    "\u270d\ufe0f": "edit",       # ✍️
    "\u270d": "edit",              # ✍
    "\U0001f39b\ufe0f": "settings",  # 🎛️
    "\U0001f39b": "settings",      # 🎛
    "\U0001f3db\ufe0f": "building",  # 🏛️
    "\U0001f3db": "building",      # 🏛
    "\U0001f6aa": "door",          # 🚪
    "\U0001f313": "theme",         # 🌓
    "\U0001f6e0\ufe0f": "tool",   # 🛠️
    "\U0001f6e0": "tool",          # 🛠
    "\U0001f527": "tool",          # 🔧
    "\U0001f510": "lock",          # 🔐
    "\U0001f451": "crown",         # 👑
    "\U0001f6ab": "ban",           # 🚫
    "\u2715": "x",                 # ✕
    "\u2717": "x",                 # ✗
    "\u2728": "sparkles",          # ✨
    "\U0001f441\ufe0f": "eye",    # 👁️
    "\U0001f441": "eye",           # 👁
    "\u23f8\ufe0f": "pause",       # ⏸️
    "\u23f8": "pause",             # ⏸
    "\u25b6\ufe0f": "play",       # ▶️
    "\u25b6": "play",              # ▶
    "\u23ed\ufe0f": "skip",       # ⏭️
    "\u23ed": "skip",              # ⏭
    "\u23f0": "clock",             # ⏰
    "\u2139\ufe0f": "info",       # ℹ️
    "\u2139": "info",              # ℹ
    "\u2705": "check-circle",      # ✅
    "\u274c": "x-circle",          # ❌
    "\u26a0\ufe0f": "alert",       # ⚠️
    "\u26a0": "alert",             # ⚠
    "\u2699\ufe0f": "settings",    # ⚙️
    "\u2699": "settings",          # ⚙
    "\U0001f4ca": "chart",         # 📊
    "\u2190": "arrow-left",        # ←
    "\u2192": "arrow-right",       # →
    "\u2191": "arrow-up",          # ↑
    "\u2193": "arrow-down",        # ↓
    "\U0001f50d": "search",        # 🔍
    "\u2714\ufe0f": "check",       # ✔️
    "\u2714": "check",             # ✔
    "\u2713": "check",             # ✓
    "\U0001f4ed": "inbox",         # 📭
    "\U0001f465": "users",         # 👥
    "\U0001f4dc": "file-text",     # 📜
    "\U0001f3e2": "building",      # 🏢
    "\U0001f4d6": "book",          # 📖
    "\U0001f4c5": "calendar",      # 📅
    "\U0001f514": "bell",          # 🔔
    "\U0001f6e1\ufe0f": "shield",  # 🛡️
    "\U0001f6e1": "shield",        # 🛡
    "\U0001f4dd": "edit",          # 📝
    "\U0001f4cb": "clipboard",     # 📋
    "\U0001f680": "rocket",        # 🚀
    "\U0001f4be": "save",          # 💾
    "\U0001f393": "cap",           # 🎓
    "\u2716\ufe0f": "x",           # ✖️
    "\u2716": "x",                 # ✖
    "\u2718": "x",                 # ✘
    "\U0001f4c4": "file",          # 📄
    "\U0001f5d1\ufe0f": "trash",   # 🗑️
    "\U0001f5d1": "trash",         # 🗑
    "\U0001f464": "user",          # 👤
    "\U0001f504": "refresh",       # 🔄
    "\u26d4": "ban",               # ⛔
    "\U0001f517": "link",          # 🔗
    "\U0001f512": "lock",          # 🔒
    "\U0001f4e5": "download",      # 📥
    "\U0001f3f7\ufe0f": "tag",     # 🏷️
    "\U0001f3f7": "tag",           # 🏷
    "\U0001f389": "sparkles",      # 🎉
    "\U0001f3af": "target",        # 🎯
    "\U0001f4d1": "file-text",     # 📑
    "\U0001f4e1": "broadcast",     # 📡
    "\U0001f6a9": "flag",          # 🚩
    "\u2b07\ufe0f": "arrow-down",  # ⬇️
    "\u2b07": "arrow-down",        # ⬇
    "\u2b06\ufe0f": "arrow-up",    # ⬆️
    "\u2b06": "arrow-up",          # ⬆
    "\u27a1\ufe0f": "arrow-right", # ➡️
    "\u27a1": "arrow-right",       # ➡
    "\U0001f4e4": "upload",        # 📤
    "\U0001f4e7": "send",          # 📧
    "\U0001f511": "lock",          # 🔑
    "\U0001f4c8": "activity",      # 📈
    "\U0001f4c9": "activity",      # 📉
    "\U0001f5a5\ufe0f": "grid",    # 🖥️
    "\U0001f5a5": "grid",          # 🖥
    "\U0001f4f7": "target",        # 📷
    "\U0001f4f1": "grid",          # 📱
    "\u2795": "plus",              # ➕
    "\u27f3": "refresh",           # ⟳
    "\U0001f9ed": "target",        # 🧭
    "\U0001f9d1\u200d\U0001f393": "cap",  # 🧑‍🎓
    "\U0001f4bc": "clipboard",     # 💼
    "\U0001f3eb": "building",      # 🏫
    "\u23f3": "clock",             # ⏳
    "\U0001f552": "clock",         # 🕒
    "\U0001f3c5": "trophy",        # 🏅
    "\u23f1\ufe0f": "clock",       # ⏱️
    "\u23f1": "clock",             # ⏱
}


def icon(name: str, cls: str = "", title: str = "") -> Markup:
    """Inline SVG for `name`. Unknown names render nothing at all."""
    path = _PATHS.get(name)
    if not path:
        return Markup("")
    extra = f" {cls}" if cls else ""
    label = f'<title>{title}</title>' if title else ""
    return Markup(
        f'<svg class="icon{extra}" viewBox="0 0 24 24" width="1em" height="1em" '
        f'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
        f'stroke-linejoin="round" role="img" aria-hidden="{"false" if title else "true"}" '
        f'style="vertical-align:-0.125em;flex-shrink:0">{label}{path}</svg>'
    )


def replace_emoji(text: str) -> str:
    """Swap known emoji for icon markup. Used by the template loader migration."""
    for emoji, name in EMOJI_TO_ICON.items():
        if emoji in text:
            text = text.replace(emoji, str(icon(name)))
    return text
