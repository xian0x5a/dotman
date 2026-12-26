from __future__ import annotations

import os
from pathlib import Path

from dotman.paths import real_path


def test_real_path_matches_resolve_for_regular_and_missing_paths(tmp_path: Path) -> None:
    target = tmp_path / "real.txt"
    target.write_text("value\n", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(target)

    assert real_path(link) == link.resolve() == target
    assert real_path(tmp_path / "missing" / "child") == (tmp_path / "missing" / "child").resolve()


def test_real_path_leaves_a_link_loop_in_the_path_without_raising(tmp_path: Path) -> None:
    first = tmp_path / "l1"
    second = tmp_path / "l2"
    first.symlink_to(second)
    second.symlink_to(first)

    assert real_path(first) == Path(os.path.realpath(first))
    assert real_path(first) == first
