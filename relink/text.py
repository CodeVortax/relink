"""RTL-friendly terminal text.

Arabic and Hebrew titles get mixed up in most terminals: some (RtlTerminal, mlterm,
Windows Terminal with an RTL patch, ...) reorder right-to-left text themselves, most do
not. relink keeps text in logical order (so copying it stays correct), prints each title
on its own line, and, when RTL mode is on, wraps it in Unicode directional isolates
(RLI ... PDI). Bidi-aware terminals honour the isolates; the others ignore them and show
the same text as before.

RTL mode is chosen by:  --rtl / --no-rtl  >  RELINK_RTL=1/0  >  auto (RTL locale or RTL_TERM).
"""
import os
import re

# Arabic, Hebrew, Syriac, Thaana, N'Ko, Samaritan, Arabic supplements, presentation forms...
RTL_RE = re.compile("[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc\U00010800-\U00010fff]")
RTL_LOCALES = ("ar", "he", "fa", "ur", "ps", "sd", "ug", "yi", "dv", "ku")
RLI, PDI = "\u2067", "\u2069"          # right-to-left isolate, pop directional isolate

_mode = None                          # set once per command by the CLI


def has_rtl(text):
    return bool(RTL_RE.search(text or ""))


def rtl_mode(explicit=None):
    """True (wrap RTL text), False (plain), or the auto answer when explicit is None."""
    if explicit is not None:
        return bool(explicit)
    env = os.environ.get("RELINK_RTL")
    if env is not None:
        return env.strip().lower() not in ("", "0", "false", "off", "no")
    if os.environ.get("RTL_TERM"):
        return True
    locale = (os.environ.get("LC_ALL") or os.environ.get("LC_CTYPE")
              or os.environ.get("LANG") or "").lower()
    return locale.split(".")[0].split("_")[0] in RTL_LOCALES


def set_mode(explicit=None):
    global _mode
    _mode = rtl_mode(explicit)
    return _mode


def isolate(text):
    """Wrap every line that has RTL text in RLI...PDI. Other lines are untouched."""
    lines = []
    for line in str(text or "").split("\n"):
        lines.append(RLI + line + PDI if has_rtl(line) else line)
    return "\n".join(lines)


def out(text):
    """Text ready for the terminal in the current mode (see set_mode)."""
    return isolate(text) if (_mode if _mode is not None else rtl_mode()) else str(text or "")
