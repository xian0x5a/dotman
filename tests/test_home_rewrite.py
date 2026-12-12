from __future__ import annotations

from collections.abc import Callable

import pytest

from dotman.rewrites.home import active_home_path, collapse_home_paths, expand_home_paths


def test_collapse_replaces_exact_home_and_descendants_with_token() -> None:
    text = "dir: /home/alice\nsub: /home/alice/projects /home/alice/"

    assert collapse_home_paths(text, home="/home/alice") == (
        "dir: __USER_HOME__\nsub: __USER_HOME__/projects __USER_HOME__/"
    )


def test_expand_replaces_the_token_wherever_it_appears() -> None:
    text = "a=__USER_HOME__ b=__USER_HOME__/x c=pre__USER_HOME__post d=\"__USER_HOME__\""

    assert expand_home_paths(text, home="/home/alice") == (
        'a=/home/alice b=/home/alice/x c=pre/home/alicepost d="/home/alice"'
    )


def test_collapse_then_expand_restores_the_input() -> None:
    text = "dir: /home/alice\nsub: /home/alice/projects\nother: /home/alice2 /mnt/home/alice ~/x\n"

    collapsed = collapse_home_paths(text, home="/home/alice")

    assert collapsed != text
    assert expand_home_paths(collapsed, home="/home/alice") == text


def test_active_home_path_removes_redundant_trailing_slashes() -> None:
    assert active_home_path({"HOME": "/home/alice///"}) == "/home/alice"


@pytest.mark.parametrize("home", [None, "", "alice", "/", "///"])
def test_active_home_path_rejects_invalid_home_values(home: str | None) -> None:
    environment = {} if home is None else {"HOME": home}

    with pytest.raises(ValueError, match=r"\$HOME must be a non-root absolute POSIX path"):
        active_home_path(environment)


@pytest.mark.parametrize("rewrite", [expand_home_paths, collapse_home_paths])
@pytest.mark.parametrize("text", ["~", "~/project", "proxy: ~\ndir: ~/projects ~/", "~user", "~user/project"])
def test_home_rewrites_leave_tilde_text_unchanged(rewrite: Callable[..., str], text: str) -> None:
    assert rewrite(text, home="/home/alice") == text


@pytest.mark.parametrize(
    "text",
    [
        "word/home/alice",
        "é/home/alice",
        "./home/alice",
        "~/home/alice",
        "+/home/alice",
        "-/home/alice",
        "//home/alice",
        r"\/home/alice",
        "https://host/home/alice",
        "/home/alice2",
        "/home/aliceé",
        "/home/alice\N{COMBINING ACUTE ACCENT}",
        "/home/alice.",
        "/home/alice~",
        "/home/alice+",
        "/home/alice-",
        r"/home/alice\share",
        "word/home/alice/project",
        "é/home/alice/project",
        "./home/alice/project",
        "~/home/alice/project",
        "+/home/alice/project",
        "-/home/alice/project",
        "//home/alice/project",
        r"\/home/alice/project",
        "https://host/home/alice/project",
    ],
)
def test_collapse_home_paths_protects_attached_lookalikes(text: str) -> None:
    assert collapse_home_paths(text, home="/home/alice") == text


@pytest.mark.parametrize("rewrite", [expand_home_paths, collapse_home_paths])
def test_home_rewrites_leave_environment_variable_text_unchanged(rewrite: Callable[..., str]) -> None:
    text = "$HOME ${HOME}"

    assert rewrite(text, home="/home/alice") == text
