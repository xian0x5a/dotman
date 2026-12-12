from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

from dotman import cli
import pytest


def test_root_rewrite_home_expand_reads_stdin_and_writes_stdout(
    monkeypatch,
    capsysbinary,
) -> None:
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"path = __USER_HOME__/project\r\n")))

    assert cli.main(["rewrite", "home", "expand"]) == 0
    assert capsysbinary.readouterr() == (b"path = /home/alice/project\r\n", b"")


def test_root_rewrite_home_collapse_reads_utf8_file(
    tmp_path: Path,
    monkeypatch,
    capsysbinary,
) -> None:
    source = tmp_path / "settings.txt"
    source.write_bytes("é /home/alice/project\n".encode())
    monkeypatch.setenv("HOME", "/home/alice///")

    assert cli.main(["rewrite", "home", "collapse", str(source)]) == 0
    assert capsysbinary.readouterr() == ("é __USER_HOME__/project\n".encode(), b"")


def test_root_rewrite_home_accepts_explicit_stdin_operand(
    monkeypatch,
    capsysbinary,
) -> None:
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"__USER_HOME__/project")))

    assert cli.main(["rewrite", "home", "expand", "-"]) == 0
    assert capsysbinary.readouterr().out == b"/home/alice/project"


def test_root_rewrite_home_collapses_exact_home_and_round_trips(
    monkeypatch,
    capsysbinary,
) -> None:
    source = b"dir: /home/alice\nsub: /home/alice/x\nkeep: ~/x /home/alice2\n"
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(source)))

    assert cli.main(["rewrite", "home", "collapse"]) == 0
    collapsed, err = capsysbinary.readouterr()
    assert err == b""
    assert collapsed == b"dir: __USER_HOME__\nsub: __USER_HOME__/x\nkeep: ~/x /home/alice2\n"

    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(collapsed)))
    assert cli.main(["rewrite", "home", "expand"]) == 0
    assert capsysbinary.readouterr() == (source, b"")


@pytest.mark.parametrize("action", ["expand", "collapse"])
def test_root_rewrite_home_leaves_tilde_text_unchanged(
    action: str,
    monkeypatch,
    capsysbinary,
) -> None:
    source = b"proxy: ~\ndir: ~/projects ~/\n"
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(source)))

    assert cli.main(["rewrite", "home", action]) == 0
    assert capsysbinary.readouterr() == (source, b"")


def test_root_rewrite_home_round_trips_repo_text_through_expand_then_collapse(
    monkeypatch,
    capsysbinary,
) -> None:
    repo_text = b'a=__USER_HOME__\nb=__USER_HOME__/x\nc="__USER_HOME__"\nd=/home/alice2 ~/x\n'
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(repo_text)))

    assert cli.main(["rewrite", "home", "expand"]) == 0
    rendered, err = capsysbinary.readouterr()
    assert err == b""
    assert rendered == b'a=/home/alice\nb=/home/alice/x\nc="/home/alice"\nd=/home/alice2 ~/x\n'

    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(rendered)))
    assert cli.main(["rewrite", "home", "collapse"]) == 0
    assert capsysbinary.readouterr() == (repo_text, b"")


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(b"file://__USER_HOME__/x\n", id="url-attached"),
        pytest.param(b"-I__USER_HOME__/inc\n", id="prefix-attached"),
        pytest.param(b"__USER_HOME__.bak\n", id="suffix-dot"),
        pytest.param(b"__USER_HOME__-old\n", id="suffix-dash"),
        pytest.param(b"pre__USER_HOME__\n", id="word-attached"),
        pytest.param(b"dir=/home/alice/x\n", id="absolute-home"),
    ],
)
def test_root_rewrite_home_expand_refuses_input_collapse_cannot_restore(
    source: bytes,
    monkeypatch,
    capsysbinary,
) -> None:
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(source)))

    assert cli.main(["rewrite", "home", "expand"]) == 1
    captured = capsysbinary.readouterr()
    assert captured.out == b""
    assert b"__USER_HOME__" in captured.err
    assert b"Traceback" not in captured.err


def test_root_rewrite_home_collapse_refuses_input_already_holding_the_token(
    monkeypatch,
    capsysbinary,
) -> None:
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr(
        "sys.stdin",
        io.TextIOWrapper(io.BytesIO(b"a=/home/alice/x\nb=__USER_HOME__/y\n")),
    )

    assert cli.main(["rewrite", "home", "collapse"]) == 1
    captured = capsysbinary.readouterr()
    assert captured.out == b""
    assert b"__USER_HOME__" in captured.err
    assert b"Traceback" not in captured.err


def test_root_rewrite_home_preserves_all_unmatched_utf8_bytes(
    monkeypatch,
    capsysbinary,
) -> None:
    source = b"\xef\xbb\xbfdecomposed=e\xcc\x81\r\n$HOME ${HOME}\tno-final-newline"
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(source)))

    assert cli.main(["rewrite", "home", "expand"]) == 0
    assert capsysbinary.readouterr().out == source


def test_root_rewrite_home_preserves_byte_fidelity_around_matches(
    monkeypatch,
    capsysbinary,
) -> None:
    source = b"\xef\xbb\xbf first=__USER_HOME__/one\r\nsecond=__USER_HOME__/two\n  last=__USER_HOME__/"
    expected = b"\xef\xbb\xbf first=/home/alice/one\r\nsecond=/home/alice/two\n  last=/home/alice/"
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(source)))

    assert cli.main(["rewrite", "home", "expand"]) == 0
    assert capsysbinary.readouterr().out == expected


@pytest.mark.parametrize("home", [None, "", "relative/home", "/", "///"])
def test_root_rewrite_home_invalid_home_fails_without_stdout(
    home: str | None,
    monkeypatch,
    capsysbinary,
) -> None:
    if home is None:
        monkeypatch.delenv("HOME", raising=False)
    else:
        monkeypatch.setenv("HOME", home)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"__USER_HOME__")))

    assert cli.main(["rewrite", "home", "expand"]) == 2
    captured = capsysbinary.readouterr()
    assert captured.out == b""
    assert b"$HOME must be a non-root absolute POSIX path" in captured.err
    assert b"Traceback" not in captured.err


def test_root_rewrite_home_invalid_utf8_is_atomic(
    monkeypatch,
    capsysbinary,
) -> None:
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"__USER_HOME__/valid\nlate=\xff")))

    assert cli.main(["rewrite", "home", "expand"]) == 1
    captured = capsysbinary.readouterr()
    assert captured.out == b""
    assert b"input is not valid UTF-8" in captured.err
    assert b"Traceback" not in captured.err


def test_root_rewrite_home_missing_file_fails_without_stdout(
    tmp_path: Path,
    monkeypatch,
    capsysbinary,
) -> None:
    missing = tmp_path / "missing.txt"
    monkeypatch.setenv("HOME", "/home/alice")

    assert cli.main(["rewrite", "home", "collapse", str(missing)]) == 2
    captured = capsysbinary.readouterr()
    assert captured.out == b""
    assert str(missing).encode() in captured.err
    assert b"input file does not exist" in captured.err
    assert b"Traceback" not in captured.err


def test_root_rewrite_home_unreadable_file_fails_without_stdout(
    tmp_path: Path,
    monkeypatch,
    capsysbinary,
) -> None:
    source = tmp_path / "private.txt"
    source.write_bytes(b"__USER_HOME__")
    monkeypatch.setenv("HOME", "/home/alice")

    def deny_read(path: Path) -> bytes:
        if path == source:
            raise PermissionError
        return b""

    monkeypatch.setattr(Path, "read_bytes", deny_read)

    assert cli.main(["rewrite", "home", "expand", str(source)]) == 1
    captured = capsysbinary.readouterr()
    assert captured.out == b""
    assert b"input file is not readable" in captured.err
    assert b"Traceback" not in captured.err


def test_root_rewrite_home_unreadable_stdin_fails_without_stdout(
    monkeypatch,
    capsysbinary,
) -> None:
    class UnreadableInput:
        def read(self) -> bytes:
            raise OSError("input/output error")

    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=UnreadableInput()))

    assert cli.main(["rewrite", "home", "expand"]) == 1
    captured = capsysbinary.readouterr()
    assert captured.out == b""
    assert b"could not read stdin: input/output error" in captured.err
    assert b"Traceback" not in captured.err


@pytest.mark.parametrize("extra_argument", ["output.txt", "--stdout", "--in-place"])
def test_root_rewrite_home_has_no_output_or_in_place_operand(
    extra_argument: str,
    capsys,
) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(["rewrite", "home", "expand", "input.txt", extra_argument])

    assert error.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err
