from __future__ import annotations

from pathlib import Path

import pytest

from dotman.engine import DotmanEngine
from dotman.errors import UsageError
from dotman.models import target_path_rule_matches
from dotman.projection import directory_child_policy
from tests.helpers import write_single_repo_config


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


BASE_MANIFEST = """
[targets.t]
source = "files/d"
path = "~/d"
type = "directory"

[targets.t.path_rules.r]
patterns = ["a/**", "!a/keep"]
chmod = "600"
"""

# Rule `neg` is only valid once an inherited positive entry joins it.
NEGATIVE_BASE_MANIFEST = BASE_MANIFEST.replace('patterns = ["a/**", "!a/keep"]', 'patterns = ["a/**"]')


def chmods(tmp_path: Path, child_manifest: str, children: list[str], base: str = BASE_MANIFEST) -> dict[str, str | None]:
    """The chmod that planning folds into each directory child of the resolved `child` package."""
    repo_root = tmp_path / "repo"
    (repo_root / "profiles").mkdir(parents=True)
    (repo_root / "profiles" / "default.toml").write_text("", encoding="utf-8")
    for package_id, manifest in {"base": base, "child": 'extends = ["base"]\n' + child_manifest}.items():
        (repo_root / "packages" / package_id).mkdir(parents=True)
        (repo_root / "packages" / package_id / "package.toml").write_text(manifest, encoding="utf-8")
    engine = DotmanEngine.from_config_path(write_single_repo_config(tmp_path, repo_name="fixture", repo_path=repo_root))
    target = engine.get_repo("fixture").resolve_package("child").targets["t"]
    return {
        child: directory_child_policy(child, target.path_rules, default_render=None, default_capture=None)[0]
        for child in children
    }


@pytest.mark.parametrize(
    ("child_manifest", "expected"),
    [
        ("", {"a/x": "600", "a/keep": None, "b/y": None}),
        # `pattern` or `patterns` in the same-named rule replaces the inherited list wholesale.
        ('[targets.t.path_rules.r]\npattern = "b/*"\n', {"a/x": None, "a/keep": None, "b/y": "600"}),
        ('[targets.t.path_rules.r]\npatterns = ["b/*", "!b/z"]\n', {"a/x": None, "a/keep": None, "b/y": "600"}),
        # Appended entries go last, so they win.
        ('[append.targets.t.path_rules.r]\npatterns = ["!a/x"]\n', {"a/x": None, "a/keep": None, "b/y": None}),
        ('[append.targets.t.path_rules.r]\npatterns = ["a/keep"]\n', {"a/x": "600", "a/keep": "600", "b/y": None}),
    ],
)
def test_path_rule_pattern_lists_inherit_replace_and_append(
    tmp_path: Path, child_manifest: str, expected: dict[str, str | None]
) -> None:
    assert chmods(tmp_path, child_manifest, ["a/x", "a/keep", "b/y"]) == expected


def test_all_negative_pattern_list_is_judged_after_inheritance_merge(tmp_path: Path) -> None:
    # `!a/x` alone is invalid, but the child only appends it to an inherited positive entry.
    child = '[append.targets.t.path_rules.r]\npatterns = ["!a/x"]\n'
    assert chmods(tmp_path, child, ["a/x"], base=NEGATIVE_BASE_MANIFEST) == {"a/x": None}


def test_pattern_list_left_all_negative_after_inheritance_merge_is_rejected(tmp_path: Path) -> None:
    child = '[targets.t.path_rules.r]\npatterns = ["!a/x"]\n'
    with pytest.raises(UsageError, match=r"path rule 'r' has only '!' entries"):
        chmods(tmp_path, child, ["a/x"])
