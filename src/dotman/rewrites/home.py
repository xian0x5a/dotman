from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping

from dotman.errors import UsageError


# Repository spelling of the active home path. Not `~`: the rewrite serves apps
# that do not expand `~`, so a raw copy of a `~/...` file would look valid yet
# point at a literal `~` directory, and a bare `~` is null in YAML. No format
# or shell gives this token a meaning, so a raw copy shows its placeholder.
HOME_TOKEN = "__USER_HOME__"

_WORD_CHARACTER = re.compile(r"\w")
# Treat path/name punctuation as attachment on the left to protect URLs and
# escapes. Slash stays open on the right so genuine child paths still rewrite.
_LEFT_ATTACHMENT_PUNCTUATION = frozenset(".~+-/\\")
_RIGHT_ATTACHMENT_PUNCTUATION = frozenset(".~+-\\")


def _is_word_or_mark(character: str) -> bool:
    return bool(_WORD_CHARACTER.fullmatch(character)) or unicodedata.category(character).startswith("M")


def _is_standalone_fragment(text: str, *, start: int, end: int) -> bool:
    left = text[start - 1] if start > 0 else ""
    right = text[end] if end < len(text) else ""
    left_attached = bool(left) and (
        _is_word_or_mark(left) or left in _LEFT_ATTACHMENT_PUNCTUATION
    )
    right_attached = bool(right) and (
        _is_word_or_mark(right) or right in _RIGHT_ATTACHMENT_PUNCTUATION
    )
    return not left_attached and not right_attached


def active_home_path(environment: Mapping[str, str]) -> str:
    home = environment.get("HOME", "")
    trimmed_home = home.rstrip("/")
    if not trimmed_home.startswith("/"):
        raise UsageError("$HOME must be a non-root absolute POSIX path")
    return trimmed_home


def expand_home_paths(text: str, *, home: str) -> str:
    """Replace every home token with the active home path."""

    return text.replace(HOME_TOKEN, home)


def collapse_home_paths(text: str, *, home: str) -> str:
    """Replace standalone active-home fragments with the home token, without parsing paths.

    The caller must reject text that already holds the token: expand could not
    tell it from a collapsed home path.
    """

    def rewrite(match: re.Match[str]) -> str:
        if _is_standalone_fragment(text, start=match.start(), end=match.end()):
            return HOME_TOKEN
        return match.group()

    return re.compile(re.escape(home)).sub(rewrite, text)
