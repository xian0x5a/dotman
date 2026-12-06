from __future__ import annotations

import pytest

from dotman.models import target_path_rule_matches


@pytest.mark.parametrize(
    ("relative_path", "pattern", "expected"),
    [
        # Anchored at the target root, whole child path.
        ("in/x", "in/*", True),
        ("cache/in/x", "in/*", False),
        ("in/x/y", "in/*", False),
        ("a/data.json", "*/data.json", True),
        ("a/b/data.json", "*/data.json", False),
        # Slash-free patterns only match at the root.
        ("config.toml", "config.toml", True),
        ("sub/config.toml", "config.toml", False),
        ("a.conf", "*.conf", True),
        ("d/a.conf", "*.conf", False),
        # Wildcards stay within one segment.
        ("a1.txt", "a?.txt", True),
        ("a/.txt", "a?.txt", False),
        ("b.txt", "[ab].txt", True),
        ("c.txt", "[ab].txt", False),
        ("a/b", "*", False),
        # A "**" segment spans zero or more segments.
        ("x.conf", "**/x.conf", True),
        ("a/b/x.conf", "**/x.conf", True),
        ("a/b/y.conf", "**/x.conf", False),
        ("a/b", "a/**/b", True),
        ("a/x/y/b", "a/**/b", True),
        ("a/x/y/c", "a/**/b", False),
        # A trailing "**" spans at least one segment.
        ("in/x", "in/**", True),
        ("in/x/y", "in/**", True),
        ("in", "in/**", False),
        ("cache/in/x", "in/**", False),
        ("a", "**", True),
        ("a", "**/**", True),
        # "**" is a wildcard only as a whole segment; elsewhere it acts as "*".
        ("ab", "**b", True),
        ("x/ab", "**b", False),
        # Matching is case-sensitive.
        ("A", "a", False),
        # Rules match files only: a directory pattern does not cover its children.
        ("x/y", "x", False),
        ("x", "x", True),
        # An empty relative path never matches.
        ("", "*", False),
        ("", "**", False),
        ("", "**/x", False),
    ],
)
def test_target_path_rule_matches_is_anchored_at_target_root(relative_path: str, pattern: str, expected: bool) -> None:
    assert target_path_rule_matches(relative_path, pattern) is expected
