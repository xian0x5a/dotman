"""`dotman register` and `dotman unregister` edit `[repos.<name>]` in config.toml (issue #380).

Behavior contract: plans/issue-380-register-repo.md. Tests run in-process; the autouse
fixtures in conftest.py point HOME and XDG_* at tmp_path.
"""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

import pytest

from dotman.cli import main
from dotman.config import load_manager_config
from dotman.interaction import ScriptedInteraction

CONFIG_TEXT = """\
# machine-wide settings
[snapshots]
enabled = true

# the primary repo
[repos.main]
path = "/nonexistent/main"
order = 10

[repos.extra]
path = "/nonexistent/extra"
order = 30
state_key = "shared-extra"

# snapshot retention, owned by the table below
[snapshots.retention]
keep = 3
"""

TWO_REPOS = """\
[repos.main]
path = "/nonexistent/main"
order = 10

# the second repo
[repos.extra]
path = "/nonexistent/extra"
order = 20
"""


# tests/conftest.py points the XDG homes into tmp_path; read them back rather than guess.
def config_home(tmp_path: Path) -> Path:
    return Path(os.environ["XDG_CONFIG_HOME"])


def default_config(tmp_path: Path) -> Path:
    return config_home(tmp_path) / "dotman" / "config.toml"


def write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_bytes(text.encode("utf-8"))
    return path


def make_repo_dir(tmp_path: Path, name: str = "newrepo") -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def local_folder(tmp_path: Path, name: str) -> Path:
    return config_home(tmp_path) / "dotman" / "repos" / name


def state_folder(tmp_path: Path, state_key: str) -> Path:
    return Path(os.environ["XDG_STATE_HOME"]) / "dotman" / "repos" / state_key


def make_folders(tmp_path: Path, name: str, state_key: str | None = None) -> tuple[Path, Path]:
    local = local_folder(tmp_path, name)
    state = state_folder(tmp_path, state_key or name)
    for folder in (local, state):
        folder.mkdir(parents=True)
        (folder / "marker.txt").write_text("x", encoding="utf-8")
    return local, state


def run(args: list[str], capsys: pytest.CaptureFixture[str], **kwargs: object) -> tuple[int, str, str]:
    exit_code = main(args, **kwargs)  # type: ignore[arg-type]
    captured = capsys.readouterr()
    return exit_code, captured.out, captured.err


# --- register: editing the file -------------------------------------------------------------


def test_register_inserts_after_the_last_repo_table_and_leaves_every_other_byte(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, CONFIG_TEXT)
    repo_dir = make_repo_dir(tmp_path)

    exit_code, out, err = run(["--config", str(config_path), "register", "fresh", str(repo_dir)], capsys)

    assert exit_code == 0, out + err
    updated = config_path.read_text(encoding="utf-8")
    marker = "# snapshot retention, owned by the table below\n"
    before, after = updated.split(marker)
    assert before.startswith(CONFIG_TEXT.split(marker)[0])
    assert after == CONFIG_TEXT.split(marker)[1]
    inserted = before[len(CONFIG_TEXT.split(marker)[0]) :]
    assert "[repos.fresh]" in inserted
    assert f'path = "{repo_dir}"' in inserted
    # Removing the inserted table gives back the original bytes.
    assert updated.replace(inserted, "", 1) == CONFIG_TEXT
    config = load_manager_config(config_path)
    assert config.repos["fresh"].path == repo_dir


def test_register_creates_a_missing_config_and_its_parent_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = tmp_path / "nested" / "dir" / "config.toml"
    repo_dir = make_repo_dir(tmp_path)

    exit_code, out, err = run(["--config", str(config_path), "register", "main", str(repo_dir)], capsys)

    assert exit_code == 0, out + err
    config = load_manager_config(config_path)
    assert config.repos["main"].path == repo_dir
    assert config.repos["main"].order == 10


def test_register_uses_the_default_config_location_when_not_given(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo_dir = make_repo_dir(tmp_path)

    exit_code, out, err = run(["register", "main", str(repo_dir)], capsys)

    assert exit_code == 0, out + err
    assert "main" in load_manager_config(default_config(tmp_path)).repos


@pytest.mark.parametrize(
    ("existing", "expected_order"),
    [
        pytest.param("", 10, id="first-repo"),
        pytest.param(TWO_REPOS, 30, id="max-existing-plus-ten"),
    ],
)
def test_register_default_order_is_the_largest_existing_plus_ten(
    existing: str, expected_order: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, existing)
    repo_dir = make_repo_dir(tmp_path)

    exit_code, out, err = run(["--config", str(config_path), "register", "fresh", str(repo_dir)], capsys)

    assert exit_code == 0, out + err
    assert load_manager_config(config_path).repos["fresh"].order == expected_order
    assert f"order = {expected_order}" in config_path.read_text(encoding="utf-8")


def test_register_writes_order_and_state_key_when_given(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    repo_dir = make_repo_dir(tmp_path)

    exit_code, out, err = run(
        ["--config", str(config_path), "register", "fresh", str(repo_dir), "--order", "5", "--state-key", "custom"],
        capsys,
    )

    assert exit_code == 0, out + err
    repo = load_manager_config(config_path).repos["fresh"]
    assert (repo.order, repo.state_key) == (5, "custom")
    assert 'state_key = "custom"' in config_path.read_text(encoding="utf-8")


def test_register_omits_state_key_when_not_given(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    repo_dir = make_repo_dir(tmp_path)

    exit_code, out, err = run(["--config", str(config_path), "register", "fresh", str(repo_dir)], capsys)

    assert exit_code == 0, out + err
    # Parsed, not a text search: tmp_path itself contains "state_key".
    assert "state_key" not in tomllib.loads(config_path.read_text(encoding="utf-8"))["repos"]["fresh"]


# --- register: path normalization -----------------------------------------------------------


def test_register_makes_a_relative_path_absolute_from_the_working_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    work = tmp_path / "work"
    (work / "rel-repo").mkdir(parents=True)
    monkeypatch.chdir(work)

    exit_code, out, err = run(["--config", str(config_path), "register", "fresh", "rel-repo"], capsys)

    assert exit_code == 0, out + err
    assert f'path = "{work / "rel-repo"}"' in config_path.read_text(encoding="utf-8")


def test_register_writes_a_tilde_path_as_typed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    (tmp_path / "isolated-home" / "dots").mkdir()

    exit_code, out, err = run(["--config", str(config_path), "register", "fresh", "~/dots"], capsys)

    assert exit_code == 0, out + err
    assert 'path = "~/dots"' in config_path.read_text(encoding="utf-8")
    assert load_manager_config(config_path).repos["fresh"].path == tmp_path / "isolated-home" / "dots"


def test_register_keeps_a_symlinked_config_a_link_and_edits_its_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "backup" / "config.toml"
    target.parent.mkdir()
    target.write_text(TWO_REPOS, encoding="utf-8")
    link = tmp_path / "link-config.toml"
    link.symlink_to(target)
    repo_dir = make_repo_dir(tmp_path)

    exit_code, out, err = run(["--config", str(link), "register", "fresh", str(repo_dir)], capsys)

    assert exit_code == 0, out + err
    assert link.is_symlink()
    assert os.readlink(link) == str(target)
    assert "[repos.fresh]" in target.read_text(encoding="utf-8")


def test_register_keeps_crlf_line_endings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = write_config(tmp_path, TWO_REPOS.replace("\n", "\r\n"))
    repo_dir = make_repo_dir(tmp_path)

    exit_code, out, err = run(["--config", str(config_path), "register", "fresh", str(repo_dir)], capsys)

    assert exit_code == 0, out + err
    raw = config_path.read_bytes()
    assert b"[repos.fresh]" in raw
    assert raw.count(b"\n") == raw.count(b"\r\n")


# --- register: rejected input leaves the file alone -----------------------------------------


def _invalid_register_cases() -> list[pytest.ParameterSet]:
    return [
        pytest.param(["main", "{dir}"], id="name-already-registered"),
        pytest.param(["bad.name", "{dir}"], id="name-with-dot"),
        pytest.param(["bad:name", "{dir}"], id="name-with-colon"),
        pytest.param(["fresh", "{dir}", "--order", "10"], id="duplicate-order"),
        pytest.param(["fresh", "{dir}", "--state-key", "shared-extra"], id="duplicate-state-key"),
        pytest.param(["fresh", "{dir}/bad\u0007dir"], id="unprintable-path"),
        pytest.param(["fresh", "{missing}"], id="path-does-not-exist"),
        pytest.param(["fresh", "{file}"], id="path-is-a-file"),
        # Not the current directory, which "" would otherwise resolve to.
        pytest.param(["fresh", ""], id="empty-path"),
    ]


@pytest.mark.parametrize("register_args", _invalid_register_cases())
def test_register_rejects_invalid_input_with_a_usage_error_and_leaves_the_config_unchanged(
    register_args: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, CONFIG_TEXT)
    before = config_path.read_bytes()
    repo_dir = make_repo_dir(tmp_path)
    plain_file = tmp_path / "plain-file"
    plain_file.write_text("x", encoding="utf-8")
    substitutions = {"dir": str(repo_dir), "missing": str(tmp_path / "missing"), "file": str(plain_file)}
    args = [argument.format(**substitutions) for argument in register_args]

    exit_code, out, err = run(["--config", str(config_path), "register", *args], capsys)

    assert exit_code == 2, out + err
    assert config_path.read_bytes() == before


@pytest.mark.parametrize(
    "config_text",
    [
        # tomlkit would insert [repos.fresh] between the dotted keys and capture
        # `repos.main.order` into the new table.
        pytest.param('repos.main.path = "/nonexistent/main"\nrepos.main.order = 10\n', id="captures-a-key"),
        # ...or capture the top-level `path`, which then repeats inside [repos.fresh].
        pytest.param(
            'repos.main.path = "/nonexistent/main"\nrepos.main.order = 10\npath = "top"\n', id="repeats-a-key"
        ),
    ],
)
def test_register_refuses_a_layout_where_the_new_table_would_change_other_entries(
    config_text: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, config_text)
    before = config_path.read_bytes()

    exit_code, out, err = run(["--config", str(config_path), "register", "fresh", str(make_repo_dir(tmp_path))], capsys)

    assert exit_code == 2, out + err
    assert "without changing its other entries" in err
    assert config_path.read_bytes() == before


def test_register_names_the_repo_in_the_already_registered_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)

    exit_code, out, err = run(["--config", str(config_path), "register", "main", str(make_repo_dir(tmp_path))], capsys)

    assert exit_code == 2
    assert "repo 'main' is already registered" in out + err


# --- register: output -----------------------------------------------------------------------


def test_register_emits_the_new_repo_in_json_like_list_repo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    repo_dir = make_repo_dir(tmp_path)

    exit_code, out, err = run(
        ["--config", str(config_path), "--json", "register", "fresh", str(repo_dir), "--state-key", "key"], capsys
    )

    assert exit_code == 0, out + err
    payload = json.loads(out)
    assert payload["operation"] == "register"
    assert payload["repo"]["name"] == "fresh"
    assert payload["repo"]["order"] == 30
    assert payload["repo"]["path"] == str(repo_dir)
    assert payload["repo"]["state_key"] == "key"
    _, listed, _ = run(["--config", str(config_path), "--json", "list", "repo"], capsys)
    assert payload["repo"] in json.loads(listed)["repos"]


def test_register_human_output_names_the_repo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)

    exit_code, out, err = run(["--config", str(config_path), "register", "fresh", str(make_repo_dir(tmp_path))], capsys)

    assert exit_code == 0, out + err
    assert "registered" in out
    assert "fresh" in out


def test_missing_config_error_hint_points_at_dotman_register(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code, out, err = run(["--config", str(tmp_path / "absent.toml"), "list", "repo"], capsys)

    assert exit_code == 2
    assert "dotman register" in out + err


# --- unregister -----------------------------------------------------------------------------


def test_unregister_removes_the_table_with_its_comment_and_deletes_both_folders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, CONFIG_TEXT)
    local, state = make_folders(tmp_path, "extra", "shared-extra")

    exit_code, out, err = run(["--config", str(config_path), "--no-confirm", "unregister", "extra"], capsys)

    assert exit_code == 0, out + err
    expected = CONFIG_TEXT.replace(
        '[repos.extra]\npath = "/nonexistent/extra"\norder = 30\nstate_key = "shared-extra"\n\n', ""
    )
    assert config_path.read_text(encoding="utf-8") == expected
    assert not local.exists()
    assert not state.exists()
    assert "unregistered" in out
    assert str(local) in out and str(state) in out


def test_unregister_takes_the_comment_directly_above_the_table_with_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)

    exit_code, out, err = run(["--config", str(config_path), "--no-confirm", "unregister", "extra"], capsys)

    assert exit_code == 0, out + err
    updated = config_path.read_text(encoding="utf-8")
    assert "# the second repo" not in updated
    assert "extra" not in updated
    assert updated.startswith('[repos.main]\npath = "/nonexistent/main"\norder = 10\n')


def test_unregister_keep_files_keeps_folders_and_asks_nothing_without_a_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    local, state = make_folders(tmp_path, "extra")

    exit_code, out, err = run(["--config", str(config_path), "unregister", "extra", "--keep-files"], capsys)

    assert exit_code == 0, out + err
    assert "[repos.extra]" not in config_path.read_text(encoding="utf-8")
    assert (local / "marker.txt").exists()
    assert (state / "marker.txt").exists()
    assert f"kept {local}" in out
    assert f"kept {state}" in out


@pytest.mark.parametrize(
    "global_flags",
    [pytest.param([], id="no-terminal"), pytest.param(["--json"], id="json-without-no-confirm")],
)
def test_unregister_without_a_terminal_or_no_confirm_fails_and_changes_nothing(
    global_flags: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    before = config_path.read_bytes()
    local, state = make_folders(tmp_path, "extra")

    exit_code, out, err = run(["--config", str(config_path), *global_flags, "unregister", "extra"], capsys)

    assert exit_code == 1, out + err
    assert config_path.read_bytes() == before
    assert (local / "marker.txt").exists()
    assert (state / "marker.txt").exists()


def test_unregister_needs_no_confirmation_when_no_folder_exists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)

    exit_code, out, err = run(["--config", str(config_path), "unregister", "extra"], capsys)

    assert exit_code == 0, out + err
    assert "[repos.extra]" not in config_path.read_text(encoding="utf-8")


def test_unregister_declined_confirmation_aborts_with_130_and_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    before = config_path.read_bytes()
    local, state = make_folders(tmp_path, "extra")
    interaction = ScriptedInteraction(confirmations=[False])

    exit_code, out, err = run(["--config", str(config_path), "unregister", "extra"], capsys, interaction=interaction)

    assert exit_code == 130, out + err
    assert len(interaction.requests) == 1
    assert config_path.read_bytes() == before
    assert (local / "marker.txt").exists()
    assert (state / "marker.txt").exists()


def test_unregister_accepted_confirmation_lists_the_folders_and_deletes_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    local, state = make_folders(tmp_path, "extra")
    interaction = ScriptedInteraction(confirmations=[True])

    exit_code, out, err = run(["--config", str(config_path), "unregister", "extra"], capsys, interaction=interaction)

    assert exit_code == 0, out + err
    prompt_text = " ".join(f"{request.prompt} {getattr(request, 'message', '') or ''}" for request in interaction.requests)
    assert str(local) in prompt_text and str(state) in prompt_text
    assert not local.exists()
    assert not state.exists()
    assert "[repos.extra]" not in config_path.read_text(encoding="utf-8")


def test_unregister_unlinks_a_symlinked_state_folder_without_following_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    survivor = tmp_path / "elsewhere"
    survivor.mkdir()
    (survivor / "precious.txt").write_text("keep", encoding="utf-8")
    state = state_folder(tmp_path, "extra")
    state.parent.mkdir(parents=True)
    state.symlink_to(survivor)

    exit_code, out, err = run(["--config", str(config_path), "--no-confirm", "unregister", "extra"], capsys)

    assert exit_code == 0, out + err
    assert not state.is_symlink() and not state.exists()
    assert (survivor / "precious.txt").read_text(encoding="utf-8") == "keep"


def test_unregister_refuses_to_remove_the_only_repo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = write_config(tmp_path, '[repos.main]\npath = "/nonexistent/main"\norder = 10\n')
    before = config_path.read_bytes()
    local, _ = make_folders(tmp_path, "main")

    exit_code, out, err = run(["--config", str(config_path), "--no-confirm", "unregister", "main"], capsys)

    assert exit_code == 2, out + err
    assert config_path.read_bytes() == before
    assert (local / "marker.txt").exists()


def test_unregister_unknown_repo_is_a_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    before = config_path.read_bytes()

    exit_code, out, err = run(["--config", str(config_path), "--no-confirm", "unregister", "ghost"], capsys)

    assert exit_code == 2, out + err
    assert config_path.read_bytes() == before


def test_unregister_json_reports_the_repo_and_the_deleted_and_kept_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    local = local_folder(tmp_path, "extra")
    local.mkdir(parents=True)
    state = state_folder(tmp_path, "extra")
    state.mkdir(parents=True)
    _, listed, _ = run(["--config", str(config_path), "--json", "list", "repo"], capsys)
    listed_entry = next(repo for repo in json.loads(listed)["repos"] if repo["name"] == "extra")

    exit_code, out, err = run(
        ["--config", str(config_path), "--json", "--no-confirm", "unregister", "extra"], capsys
    )

    assert exit_code == 0, out + err
    payload = json.loads(out)
    assert payload["operation"] == "unregister"
    assert payload["repo"] == listed_entry
    assert sorted(payload["deleted"]) == sorted([str(local), str(state)])
    assert payload["kept"] == []


def test_unregister_keep_files_json_lists_the_folders_as_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_config(tmp_path, TWO_REPOS)
    local, state = make_folders(tmp_path, "extra")

    exit_code, out, err = run(["--config", str(config_path), "--json", "unregister", "extra", "--keep-files"], capsys)

    assert exit_code == 0, out + err
    payload = json.loads(out)
    assert payload["deleted"] == []
    assert sorted(payload["kept"]) == sorted([str(local), str(state)])


def test_unregister_deletes_a_folder_once_when_both_xdg_homes_are_one_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", os.environ["XDG_CONFIG_HOME"])
    config_path = write_config(tmp_path, TWO_REPOS)
    folder = local_folder(tmp_path, "extra")
    folder.mkdir(parents=True)

    exit_code, out, err = run(["--config", str(config_path), "--json", "--no-confirm", "unregister", "extra"], capsys)

    assert exit_code == 0, out + err
    assert json.loads(out)["deleted"] == [str(folder)]
    assert not folder.exists()


def test_unregister_refuses_when_the_repo_changed_since_it_was_planned(tmp_path: Path) -> None:
    from dotman.errors import UsageError
    from dotman.repo_registration import plan_unregister, unregister_repo

    config_path = write_config(tmp_path, TWO_REPOS)
    _, state = make_folders(tmp_path, "extra")
    unregistration = plan_unregister(load_manager_config(config_path), "extra")
    # Edited while the confirmation was open: the planned state folder now belongs to main.
    config_path.write_text(
        TWO_REPOS.replace('order = 10\n', 'order = 10\nstate_key = "extra"\n').replace(
            "order = 20\n", 'order = 20\nstate_key = "other"\n'
        ),
        encoding="utf-8",
    )
    before = config_path.read_bytes()

    with pytest.raises(UsageError, match="changed"):
        unregister_repo(config_path.resolve(), unregistration, delete_folders=True)

    assert config_path.read_bytes() == before
    assert state.exists()
