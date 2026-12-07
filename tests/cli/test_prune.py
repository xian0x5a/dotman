"""`dotman prune` deletes what `dotman doctor` reports as unowned or unusable (#381).

Orphan folders: entries of `<config root>/repos/` and `<state root>/repos/` that no configured repo owns.
Unusable Sync Bases: the corrupt and orphaned records `doctor` counts.
JSON: {"operation": "prune", "mode": "dry-run" | "execute",
       "folders": [{"kind": "local_override" | "state", "path": str}],
       "sync_bases": [{"repo": str, "corrupt": int, "orphaned": int}]}
"""

import json
import os
from pathlib import Path

import pytest

from dotman.cli import main
from dotman.interaction import ScriptedInteraction
from dotman.operation_lock import OperationBusy, OperationLock
from dotman.sync_base_store import FilePresent, Missing, SyncBaseRecord, SyncBaseStore
from tests.cli.test_sync_base_inspection import fixture_engine, store_record
from tests.helpers import write_named_manager_config_with_state_keys

USABLE = "main:app.unit"
LEGACY_NON_CANONICAL = "main:app.unit\nlegacy"  # control character: _identity() rejects it
ORPHAN_UNTRACKED_TARGET = "main:app.gone"


def config_repos() -> Path:
    return Path(os.environ["XDG_CONFIG_HOME"]) / "dotman" / "repos"


def state_repos() -> Path:
    return Path(os.environ["XDG_STATE_HOME"]) / "dotman" / "repos"


def make_dir(path: Path, name: str = "local.toml") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    # The smallest valid file of each kind: doctor fails on a malformed orphan tracked-packages.toml.
    (path / name).write_text("schema_version = 1\n" if name == "tracked-packages.toml" else "")
    return path


def stored_identities(engine, repo="main"):
    with SyncBaseStore.open(engine._tracked_state_context.state_root, repo, read_only=True) as store:
        return {identity.decode() for identity in store.identities()}


def doctor_counts(engine):
    checks = {check.key: check.count for check in engine.doctor().checks if check.key.startswith("sync_bases_")}
    return checks["sync_bases_corrupt"], checks["sync_bases_orphaned"]


def with_second_repo(engine, tmp_path):
    """Add a second, empty repo `extra` so every record stored under it is orphaned."""
    from dotman.command_runtime import ArgvCommand, CommandRequest
    from dotman.engine import DotmanEngine
    from tests.helpers import current_command_runtime, write_named_manager_config

    extra = tmp_path / "extra"
    (extra / "profiles").mkdir(parents=True)
    (extra / "profiles" / "default.toml").write_text("")
    (extra / "packages").mkdir()
    (extra / "packages" / ".gitkeep").write_text("")
    runtime = current_command_runtime()
    for args in [("init", "-q"), ("add", "."), ("-c", "user.name=Test", "-c", "user.email=t@example.test", "commit", "-qm", "x")]:
        assert runtime.run(CommandRequest(ArgvCommand(("git", *args)), cwd=extra)).exit_code == 0
    config_path = write_named_manager_config(tmp_path, {"main": tmp_path / "repo", "extra": extra})
    return DotmanEngine.from_config_path(config_path)


def run(engine, *args, interaction=None, json_output=False):
    argv = ["--config", str(engine.config.config_path), *(["--json"] if json_output else []), *args]
    return main(argv, interaction=interaction) if interaction else main(argv)


def run_json(engine, capsys, *args):
    code = run(engine, *args, json_output=True)
    out = capsys.readouterr().out
    return code, json.loads(out)


def orphan_checks(engine):
    return {(c.key, c.path): c for c in engine.doctor().checks if c.key in ("orphan_local_override_dir", "orphan_state_dir")}


# --- doctor -----------------------------------------------------------------


def test_doctor_warns_per_orphan_folder_with_path_and_prune_hint(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    local = make_dir(config_repos() / "gone")
    state = make_dir(state_repos() / "oldkey", "tracked-packages.toml")
    sync_only = state_repos() / "bases-only"
    sync_only.mkdir(parents=True)
    (sync_only / "sync-base-file").write_text("x")  # no tracked-packages.toml

    checks = orphan_checks(engine)

    assert set(checks) == {
        ("orphan_local_override_dir", local),
        ("orphan_state_dir", state),
        ("orphan_state_dir", sync_only),
    }
    for check in checks.values():
        assert check.status == "warn"
        assert "dotman prune" in check.hint

    code = run(engine, "doctor")
    out = capsys.readouterr().out
    assert code == 0  # warnings alone keep doctor healthy
    assert str(local) in out and str(state) in out and str(sync_only) in out


def test_doctor_ignores_configured_folders_and_regular_files(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    make_dir(config_repos() / "main")
    make_dir(state_repos() / "main")
    (config_repos() / "stray-file").write_text("x")
    (state_repos() / "stray-file").write_text("x")

    assert orphan_checks(engine) == {}


def test_doctor_matches_state_folders_by_state_key_not_repo_name(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    write_named_manager_config_with_state_keys(tmp_path, {"main": tmp_path / "repo"}, state_keys={"main": "m"})
    make_dir(state_repos() / "m")
    stale = make_dir(state_repos() / "main")  # the old key, now unowned

    assert set(orphan_checks(engine.from_config_path(engine.config.config_path))) == {("orphan_state_dir", stale)}


def test_shared_xdg_home_does_not_mistake_a_repos_other_folder_for_an_orphan(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    write_named_manager_config_with_state_keys(tmp_path, {"main": tmp_path / "repo"}, state_keys={"main": "m"})
    shared = tmp_path / "shared"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(shared))
    monkeypatch.setenv("XDG_STATE_HOME", str(shared))
    make_dir(shared / "dotman" / "repos" / "main")  # local override of `main`
    make_dir(shared / "dotman" / "repos" / "m")  # state of `main`
    engine = engine.from_config_path(engine.config.config_path)

    assert orphan_checks(engine) == {}
    code = run(engine, "--no-confirm", "prune")
    assert code == 0
    assert "nothing to prune" in capsys.readouterr().out
    assert (shared / "dotman" / "repos" / "main").is_dir() and (shared / "dotman" / "repos" / "m").is_dir()


def test_unusable_sync_base_hint_points_at_prune(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    store_record(engine, identity=LEGACY_NON_CANONICAL)
    check = next(c for c in engine.doctor().checks if c.key == "sync_bases_corrupt")
    assert "dotman prune" in check.hint and "reset sync-base" not in check.hint


# --- prune: what gets deleted -------------------------------------------------


def test_prune_deletes_orphan_folders_and_keeps_configured_ones(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    keep_local = make_dir(config_repos() / "main")
    keep_state = make_dir(state_repos() / "main")
    stray = config_repos() / "stray-file"
    stray.write_text("x")
    orphan_local = make_dir(config_repos() / "gone")
    orphan_state = make_dir(state_repos() / "oldkey")

    code = run(engine, "--no-confirm", "prune")

    assert code == 0
    assert not orphan_local.exists() and not orphan_state.exists()
    assert keep_local.is_dir() and keep_state.is_dir() and stray.is_file()
    assert "pruned 2 folders and 0 unusable Sync Bases" in capsys.readouterr().out


def test_prune_unlinks_a_symlinked_orphan_and_keeps_its_target(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    target = make_dir(tmp_path / "elsewhere")
    config_repos().mkdir(parents=True, exist_ok=True)
    link = config_repos() / "gone"
    link.symlink_to(target, target_is_directory=True)

    assert run(engine, "--no-confirm", "prune") == 0

    assert not link.is_symlink() and not link.exists()
    assert (target / "local.toml").is_file()


def test_prune_drops_legacy_non_canonical_record_and_keeps_usable(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    store_record(engine, identity=USABLE)
    store_record(engine, identity=LEGACY_NON_CANONICAL)
    assert doctor_counts(engine) == (1, 0)

    code = run(engine, "--no-confirm", "prune")

    out = capsys.readouterr().out
    assert code == 0
    assert "pruned 0 folders and 1 unusable Sync Base\n" in out
    assert doctor_counts(engine) == (0, 0)
    assert stored_identities(engine) == {USABLE}
    assert engine.info_sync_base(USABLE)["status"] == "usable"


def test_prune_drops_orphaned_untracked_target_and_vanished_directory_child(tmp_path, monkeypatch):
    from tests.engine.test_sync_directory_observation import directory_engine

    engine = directory_engine(tmp_path, monkeypatch)
    store_record(engine, identity=ORPHAN_UNTRACKED_TARGET)
    store_record(engine, identity="main:app.tree/gone", payload=Missing())
    assert doctor_counts(engine) == (0, 2)

    assert run(engine, "--no-confirm", "prune") == 0

    assert doctor_counts(engine) == (0, 0)
    assert stored_identities(engine) == set()


def test_prune_drops_record_files_that_fail_validation(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    store_record(engine, identity=USABLE)
    store_record(engine, identity=ORPHAN_UNTRACKED_TARGET).write_bytes(b"not a record")
    assert doctor_counts(engine) == (1, 0)

    assert run(engine, "--no-confirm", "prune") == 0

    assert doctor_counts(engine) == (0, 0)
    assert stored_identities(engine) == {USABLE}


def test_prune_covers_every_repo(tmp_path, monkeypatch):
    engine = with_second_repo(fixture_engine(tmp_path, monkeypatch), tmp_path)
    state_root = engine._tracked_state_context.state_root
    for repo in ("main", "extra"):
        with SyncBaseStore.open(state_root, repo) as store:
            store.replace(SyncBaseRecord(f"{repo}:app.gone".encode(), FilePresent(b"orphan")))

    assert run(engine, "--no-confirm", "prune") == 0

    assert stored_identities(engine, "main") == set() and stored_identities(engine, "extra") == set()


def test_prune_leaves_a_store_of_only_usable_bases_untouched(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    database = store_record(engine, identity=USABLE)
    before = database.read_bytes()

    code = run(engine, "--no-confirm", "prune")

    assert code == 0
    assert "nothing to prune" in capsys.readouterr().out
    assert database.read_bytes() == before


# --- prune: modes -------------------------------------------------------------


def seed_everything(engine):
    store_record(engine, identity=LEGACY_NON_CANONICAL)
    return make_dir(config_repos() / "gone"), make_dir(state_repos() / "oldkey")


def test_dry_run_lists_and_deletes_nothing(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    local, state = seed_everything(engine)

    for flag in ("--dry-run", "-d"):
        code = run(engine, "prune", flag)
        out = capsys.readouterr().out
        assert code == 0
        assert str(local) in out and str(state) in out
        assert "main: 1 corrupt, 0 orphaned" in out
        assert local.is_dir() and state.is_dir()
        assert stored_identities(engine) == {LEGACY_NON_CANONICAL}


def test_dry_run_does_not_take_the_lock(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    seed_everything(engine)
    with OperationLock.acquire(engine._tracked_state_context.state_root):
        assert run(engine, "prune", "--dry-run") == 0


def test_nothing_to_prune_needs_no_terminal_and_no_confirmation(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)

    assert run(engine, "prune") == 0
    assert capsys.readouterr().out.strip() == "nothing to prune"


@pytest.mark.parametrize("json_output", [False, True], ids=["no-terminal", "json"])
def test_unattended_prune_without_no_confirm_fails_and_deletes_nothing(tmp_path, monkeypatch, json_output):
    engine = fixture_engine(tmp_path, monkeypatch)
    local, state = seed_everything(engine)

    code = run(engine, "prune", json_output=json_output)

    assert code == 1
    assert local.is_dir() and state.is_dir()
    assert stored_identities(engine) == {LEGACY_NON_CANONICAL}


def test_declining_the_confirmation_exits_130_and_deletes_nothing(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    local, state = seed_everything(engine)
    interaction = ScriptedInteraction(confirmations=[False])

    code = run(engine, "prune", interaction=interaction)

    assert code == 130
    assert len(interaction.requests) == 1  # one confirmation for everything
    assert local.is_dir() and state.is_dir()
    assert stored_identities(engine) == {LEGACY_NON_CANONICAL}


def test_accepting_the_confirmation_deletes(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    local, state = seed_everything(engine)

    code = run(engine, "prune", interaction=ScriptedInteraction(confirmations=[True]))

    assert code == 0
    assert not local.exists() and not state.exists()
    assert stored_identities(engine) == set()


def test_prune_takes_the_manager_lock(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    local, _ = seed_everything(engine)
    with OperationLock.acquire(engine._tracked_state_context.state_root):
        # The busy error may surface as an exception or as a nonzero exit; either way nothing is removed.
        try:
            code = run(engine, "--no-confirm", "prune")
        except OperationBusy:
            code = None
        assert code != 0
    assert local.is_dir()
    assert stored_identities(engine) == {LEGACY_NON_CANONICAL}


# --- output -------------------------------------------------------------------


@pytest.mark.parametrize("mode_args,mode,deleted", [(("--dry-run",), "dry-run", False), ((), "execute", True)])
def test_json_shape(tmp_path, monkeypatch, capsys, mode_args, mode, deleted):
    engine = fixture_engine(tmp_path, monkeypatch)
    local, state = seed_everything(engine)

    code, payload = run_json(engine, capsys, "--no-confirm", "prune", *mode_args)

    assert code == 0
    assert payload["operation"] == "prune" and payload["mode"] == mode
    assert sorted(payload["folders"], key=lambda f: f["kind"]) == [
        {"kind": "local_override", "path": str(local)},
        {"kind": "state", "path": str(state)},
    ]
    assert payload["sync_bases"] == [{"repo": "main", "corrupt": 1, "orphaned": 0}]
    assert local.exists() is not deleted


def test_human_output_never_prints_sync_base_identities(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    store_record(engine, identity=LEGACY_NON_CANONICAL)

    for args in (("prune", "--dry-run"), ("--no-confirm", "prune")):
        run(engine, *args)
        out = capsys.readouterr().out
        assert "legacy" not in out and "app.unit" not in out
        assert "1 corrupt" in out


# --- removed flag ---------------------------------------------------------------


def test_reset_sync_base_unusable_flag_is_gone(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    store_record(engine, identity=LEGACY_NON_CANONICAL)
    for extra in ((), ("main",)):
        with pytest.raises(SystemExit) as caught:
            run(engine, "reset", "sync-base", "--unusable", *extra)
        assert caught.value.code == 2
    assert stored_identities(engine) == {LEGACY_NON_CANONICAL}


def test_reset_sync_base_requires_a_unit(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    with pytest.raises(SystemExit) as caught:
        run(engine, "reset", "sync-base")
    assert caught.value.code == 2


def test_a_link_is_its_own_entry_whether_it_points_at_a_repo_folder_or_an_orphan(tmp_path, monkeypatch):
    # Following links would merge entries: a link to an orphan would hide the
    # orphan, and a link to a repo's folder would pass for that folder.
    engine = fixture_engine(tmp_path, monkeypatch)
    owned = make_dir(config_repos() / "main")
    to_owned = config_repos() / "alias"
    to_owned.symlink_to(owned, target_is_directory=True)
    orphan = make_dir(state_repos() / "old", "tracked-packages.toml")
    to_orphan = config_repos() / "old"
    to_orphan.symlink_to(orphan, target_is_directory=True)

    assert run(engine, "--no-confirm", "prune") == 0

    assert owned.is_dir()
    assert not to_owned.is_symlink() and not to_orphan.is_symlink() and not orphan.exists()


def test_a_link_to_a_regular_file_is_not_a_repo_folder(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    target = tmp_path / "README.md"
    target.write_text("x")
    link = config_repos() / "README.md"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)

    assert orphan_checks(engine) == {}
    assert run(engine, "--no-confirm", "prune") == 0
    assert link.is_symlink()



def test_prune_keeps_the_folder_a_configured_repos_link_points_at(tmp_path, monkeypatch):
    # The repo's overrides live in the link's target; deleting it deletes them.
    engine = fixture_engine(tmp_path, monkeypatch)
    actual = make_dir(config_repos() / "actual_main")
    (config_repos() / "main").symlink_to("actual_main", target_is_directory=True)

    assert orphan_checks(engine) == {}
    assert run(engine, "--no-confirm", "prune") == 0
    assert (actual / "local.toml").is_file()


def test_prune_keeps_a_folder_holding_what_a_configured_repos_link_points_at(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    nested = make_dir(config_repos() / "archive" / "main")
    (config_repos() / "main").symlink_to(nested, target_is_directory=True)

    assert orphan_checks(engine) == {}
    assert run(engine, "--no-confirm", "prune") == 0
    assert (nested / "local.toml").is_file()


def test_prune_keeps_every_link_in_a_chain_of_links(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    actual = make_dir(config_repos() / "actual_main")
    (config_repos() / "current").symlink_to("actual_main", target_is_directory=True)
    (config_repos() / "main").symlink_to("current", target_is_directory=True)

    assert orphan_checks(engine) == {}
    for _ in range(2):
        assert run(engine, "--no-confirm", "prune") == 0
        assert (config_repos() / "current").is_symlink()
        assert (actual / "local.toml").is_file()


def test_prune_keeps_a_real_folder_holding_the_next_link_of_the_chain(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    external = make_dir(tmp_path / "external" / "main")
    wrapper = config_repos() / "wrapper"
    wrapper.mkdir(parents=True)
    (wrapper / "link").symlink_to(external, target_is_directory=True)
    (config_repos() / "main").symlink_to("wrapper/link", target_is_directory=True)

    assert orphan_checks(engine) == {}
    assert run(engine, "--no-confirm", "prune") == 0
    assert wrapper.is_dir() and (external / "local.toml").is_file()


def test_prune_keeps_the_folders_a_dotdot_link_passes_through(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    (config_repos() / "wrapper" / "sub").mkdir(parents=True)
    actual = make_dir(config_repos() / "actual_main")
    (config_repos() / "main").symlink_to("wrapper/sub/../../actual_main", target_is_directory=True)

    assert orphan_checks(engine) == {}
    for _ in range(2):
        assert run(engine, "--no-confirm", "prune") == 0
        assert (config_repos() / "wrapper").is_dir()
        assert (actual / "local.toml").is_file()


def test_a_configured_repos_broken_link_does_not_stop_prune_deleting_real_orphans(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    repos = config_repos()
    repos.mkdir(parents=True)
    (repos / "stray").write_text("x")  # a regular file cannot be walked through
    (repos / "main").symlink_to("stray/sub", target_is_directory=True)
    orphan = make_dir(state_repos() / "oldkey", "tracked-packages.toml")

    # doctor adds an `orphan_folders` check only when the scan fails.
    assert "orphan_folders" not in {check.key for check in engine.doctor().checks}
    assert ("orphan_state_dir", str(orphan)) in {(key, str(path)) for key, path in orphan_checks(engine)}
    assert run(engine, "--no-confirm", "prune") == 0
    assert not orphan.exists()


requires_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")


@requires_permissions
def test_prune_reports_a_folder_it_cannot_delete_as_a_runtime_error(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    locked = make_dir(config_repos() / "locked")
    locked.chmod(0o500)
    try:
        code = run(engine, "--no-confirm", "prune")
    finally:
        locked.chmod(0o700)

    err = capsys.readouterr().err
    assert code == 1
    assert "Traceback" not in err and "cannot delete repo folder" in err and str(locked) in err


@requires_permissions
def test_doctor_reports_an_unreadable_repos_dir_as_a_failed_check(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    repos = config_repos()
    repos.mkdir(parents=True, exist_ok=True)
    repos.chmod(0o100)
    try:
        checks = {check.key: check for check in engine.doctor().checks}
    finally:
        repos.chmod(0o700)

    assert checks["orphan_folders"].status == "failed"
    assert "cannot list repo folders" in checks["orphan_folders"].detail



@requires_permissions
def test_a_link_into_an_unreadable_folder_is_an_orphan_that_prune_unlinks(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    locked = make_dir(tmp_path / "locked" / "inner").parent
    link = config_repos() / "gone"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(locked / "inner", target_is_directory=True)
    orphan = make_dir(state_repos() / "oldkey", "tracked-packages.toml")
    locked.chmod(0o000)
    try:
        listed = {path for _, path in orphan_checks(engine)}
        code = run(engine, "--no-confirm", "prune")
    finally:
        locked.chmod(0o700)

    assert listed == {link, orphan}
    assert code == 0
    assert not link.is_symlink() and not orphan.exists()
    assert (locked / "inner" / "local.toml").is_file()


@pytest.mark.parametrize("side", ["config", "state"])
def test_prune_keeps_what_a_link_inside_a_configured_repos_folder_points_at(tmp_path, monkeypatch, side):
    engine = fixture_engine(tmp_path, monkeypatch)
    root, name = (config_repos(), "local.toml") if side == "config" else (state_repos(), "tracked-packages.toml")
    shared = make_dir(root / "shared", name)
    make_dir(root / "main", name)
    (root / "main" / name).unlink()
    (root / "main" / name).symlink_to(f"../shared/{name}")

    assert orphan_checks(engine) == {}
    assert run(engine, "--no-confirm", "prune") == 0
    assert (shared / name).is_file()


def moved_checkout_engine(tmp_path, declared: Path):
    from dotman.engine import DotmanEngine
    from tests.helpers import write_named_manager_config

    return DotmanEngine.from_config_path(write_named_manager_config(tmp_path, {"main": declared}))


def test_prune_keeps_a_checkout_stored_inside_the_repos_folder(tmp_path, monkeypatch):
    fixture_engine(tmp_path, monkeypatch)
    checkout = config_repos() / "dotfiles"
    config_repos().mkdir(parents=True, exist_ok=True)
    (tmp_path / "repo").rename(checkout)
    engine = moved_checkout_engine(tmp_path, checkout)

    assert orphan_checks(engine) == {}
    assert run(engine, "--no-confirm", "prune") == 0
    assert (checkout / "packages").is_dir() and (checkout / "profiles").is_dir()


def test_prune_keeps_a_link_to_the_checkout_that_the_declared_path_runs_through(tmp_path, monkeypatch):
    fixture_engine(tmp_path, monkeypatch)
    link = config_repos() / "dotfiles"
    config_repos().mkdir(parents=True, exist_ok=True)
    link.symlink_to(tmp_path / "repo", target_is_directory=True)
    engine = moved_checkout_engine(tmp_path, link)

    assert orphan_checks(engine) == {}
    assert run(engine, "--no-confirm", "prune") == 0
    assert link.is_symlink() and (tmp_path / "repo" / "packages").is_dir()


@requires_permissions
def test_dotdot_through_an_unsearchable_folder_fails_prune_instead_of_skipping_it(tmp_path, monkeypatch, capsys):
    engine = fixture_engine(tmp_path, monkeypatch)
    locked = config_repos() / "locked"
    locked.mkdir(parents=True)
    (config_repos() / "old").mkdir()
    (config_repos() / "main").symlink_to("locked/../old", target_is_directory=True)
    locked.chmod(0o000)
    try:
        checks = {check.key: check for check in engine.doctor().checks}
        code = run(engine, "prune", "--dry-run")
    finally:
        locked.chmod(0o700)

    err = capsys.readouterr().err
    assert "orphan_folders" in checks and checks["orphan_folders"].status == "failed"
    assert code == 1
    assert "Traceback" not in err and "cannot list repo folders" in err


# --- entries dotman could never have created ---------------------------------


def test_prune_ignores_hidden_entries_and_names_that_are_not_repo_names(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    # `.git` of a git backup rooted at repos/, Syncthing's markers, and `main.bak` (repo names cannot contain `.`)
    foreign = [
        make_dir(config_repos() / ".git" / "objects"),
        make_dir(config_repos() / "main.bak"),
        make_dir(state_repos() / ".stversions", "tracked-packages.toml"),
        make_dir(state_repos() / ".stfolder", "tracked-packages.toml"),
    ]

    assert orphan_checks(engine) == {}
    assert run(engine, "--no-confirm", "prune") == 0
    assert all(path.is_dir() for path in foreign)


def test_prune_still_deletes_a_state_folder_whose_name_contains_a_dot(tmp_path, monkeypatch):
    engine = fixture_engine(tmp_path, monkeypatch)
    old = make_dir(state_repos() / "old.key", "tracked-packages.toml")

    assert [check.path for check in orphan_checks(engine).values()] == [old]
    assert run(engine, "--no-confirm", "prune") == 0
    assert not old.exists()


@pytest.mark.parametrize("value", ["", "rel"])
def test_prune_ignores_an_empty_or_relative_xdg_variable(tmp_path, monkeypatch, capsys, value):
    engine = fixture_engine(tmp_path, monkeypatch)
    cwd = tmp_path / "cwd"
    base = cwd / value if value else cwd
    precious = [make_dir(base / "dotman" / "repos" / "precious", "tracked-packages.toml")]
    (precious[0] / "keep.txt").write_text("x")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("XDG_STATE_HOME", value)
    monkeypatch.setenv("XDG_CONFIG_HOME", value)

    code, payload = run_json(engine, capsys, "prune", "--dry-run")
    assert code == 0 and "precious" not in json.dumps(payload)
    assert run(engine, "--no-confirm", "prune") == 0
    assert (precious[0] / "keep.txt").is_file()
