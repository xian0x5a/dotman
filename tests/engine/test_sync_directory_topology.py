import pytest

from dotman.sync_session import SetApproval, SetResolutionIntent, CommandRejected
from tests.engine.test_sync_convergence import command
from tests.engine.test_sync_directory_observation import directory_engine, open_directory, put


@pytest.mark.parametrize("direction", ["push", "pull"])
def test_deletion_prunes_intermediate_parents_but_retains_root(tmp_path, monkeypatch, direction):
    engine = directory_engine(tmp_path, monkeypatch)
    repo, live = tmp_path / "repo/packages/app/tree", tmp_path / "live/tree"
    destination = live if direction == "push" else repo
    put(destination, "nested/deep/child")
    with open_directory(engine, preview=False) as session:
        row, = session.view.rows
        command(session, SetResolutionIntent, row.row_id, "use-repository" if direction == "push" else "use-live")
        command(session, SetApproval, row.row_id, True)
        assert session.execute().result.units[0].status == "converged"
    assert destination.is_dir()
    assert list(destination.iterdir()) == []


@pytest.mark.parametrize("direction", ["push", "pull"])
@pytest.mark.parametrize("ancestor", [True, False])
def test_managed_topology_requires_all_deletion_approvals(tmp_path, monkeypatch, direction, ancestor):
    engine = directory_engine(tmp_path, monkeypatch)
    repo, live = tmp_path / "repo/packages/app/tree", tmp_path / "live/tree"
    source, destination = (repo, live) if direction == "push" else (live, repo)
    writer, blocker = ("node/child", "node") if ancestor else ("node", "node/child")
    put(source, writer, b"new")
    put(destination, blocker, b"old")
    with open_directory(engine, preview=False) as session:
        assert all(unit.state == "drifted" for unit in session.view.observations)
        intent = "use-repository" if direction == "push" else "use-live"
        for row in session.view.rows:
            command(session, SetResolutionIntent, row.row_id, intent)
        command(session, SetApproval, f"main:app.tree/{writer}", True)
        assert isinstance(session.execute(), CommandRejected)
        assert (destination / blocker).read_bytes() == b"old"
        assert next(row for row in session.view.rows if row.row_id.endswith("/" + writer)).approved
        command(session, SetApproval, f"main:app.tree/{blocker}", True)
        result = session.execute().result
        assert all(unit.status == "converged" for unit in result.units), str(result)
        mutations = [step.scope_identity for step in result.steps if step.kind == "target"]
        assert mutations.index(f"main:app.tree/{blocker}") < mutations.index(f"main:app.tree/{writer}")
    assert (destination / writer).read_bytes() == b"new"


@pytest.mark.parametrize("exists", [True, False])
def test_root_mode_is_selectable_only_when_existing(tmp_path, monkeypatch, exists):
    from dotman.sync_session import SetIncluded
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only")
    manifest = tmp_path / "repo/packages/app/package.toml"
    manifest.write_text(manifest.read_text().replace('type = "directory"', 'type = "directory"\nchmod = "0700"'))
    from dotman.engine import DotmanEngine
    engine = DotmanEngine.from_config_path(tmp_path / "config.toml")
    root = tmp_path / "live/tree"
    if exists:
        root.mkdir(parents=True); root.chmod(0o755)
    with open_directory(engine, preview=False) as session:
        roots = [row for row in session.view.rows if row.kind == "directory-root"]
        assert len(roots) == int(exists)
        if exists:
            assert not roots[0].included
            command(session, SetIncluded, roots[0].row_id, True)
        result = session.execute().result
        assert result.units == ()
    assert root.exists() == exists
    if exists:
        assert root.stat().st_mode & 0o777 == 0o700


def test_selected_child_creates_missing_root_with_target_mode(tmp_path, monkeypatch):
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only")
    manifest = tmp_path / "repo/packages/app/package.toml"
    manifest.write_text(manifest.read_text().replace('type = "directory"', 'type = "directory"\nchmod = "0700"'))
    from dotman.engine import DotmanEngine
    engine = DotmanEngine.from_config_path(tmp_path / "config.toml")
    put(tmp_path / "repo/packages/app/tree", "nested/child")
    with open_directory(engine, preview=False) as session:
        row, = session.view.rows
        command(session, SetApproval, row.row_id, True)
        assert session.execute().result.units[0].status == "converged"
    assert (tmp_path / "live/tree").stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("ancestor", [True, False])
@pytest.mark.parametrize("child", ["child", "deep/nested/child"])
def test_topology_snapshot_restores_file_and_directory_preimages(tmp_path, monkeypatch, ancestor, child):
    from dotman.snapshot import list_snapshots, build_restore_actions, execute_restore_action
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only")
    source, destination = tmp_path / "repo/packages/app/tree", tmp_path / "live/tree"
    writer, blocker = ("node/" + child, "node") if ancestor else ("node", "node/" + child)
    put(source, writer, b"new"); put(destination, blocker, b"old")
    with open_directory(engine, preview=False) as session:
        for row in session.view.rows:
            command(session, SetApproval, row.row_id, True)
        assert session.execute().result.status == "completed"
        snapshots = list_snapshots(session._context.config.snapshots.path)
    actions = build_restore_actions(snapshots[0])
    for action in actions:
        if action.action != "noop":
            result = execute_restore_action(action)
            assert result.status == "ok", result
    assert (destination / blocker).read_bytes() == b"old"


def test_obsolete_base_requires_a_later_complete_successful_real_census(tmp_path, monkeypatch):
    from dotman.sync_base_store import SyncBaseStore
    engine = directory_engine(tmp_path, monkeypatch)
    repo, live = tmp_path / "repo/packages/app/tree", tmp_path / "live/tree"
    put(repo, "gone"); put(live, "gone")
    with open_directory(engine, preview=False) as session:
        state_root = session._context.tracked_state.state_root
        key = next(iter(session._root_inputs.values()))[0].repo.config.state_key
    def stored():
        with SyncBaseStore.open(state_root, key, read_only=True) as store:
            return store.read(b"main:app.tree/gone")
    assert stored() is not None
    (live / "gone").unlink()
    with open_directory(engine, preview=False) as session:
        row, = session.view.rows
        command(session, SetResolutionIntent, row.row_id, "use-live")
        command(session, SetApproval, row.row_id, True)
        assert session.execute().result.units[0].status == "converged"
    assert stored() is not None
    with open_directory(engine) as session:
        assert session.view.rows == ()
    assert stored() is not None
    with open_directory(engine, ["main:app.tree/gone"], preview=False) as session:
        session.execute()
    assert stored() is not None
    with open_directory(engine, preview=False) as session:
        assert stored() is not None
        session.execute()
    assert stored() is None


@pytest.mark.parametrize("blocker", ["ignored/child", "node/child"])
def test_unmanaged_blockers_are_typed_and_never_mutated(tmp_path, monkeypatch, blocker):
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only", extra='[targets.tree.ignore]\npatterns = ["' + blocker + '"]')
    writer = blocker.split("/")[0]
    put(tmp_path / "repo/packages/app/tree", writer, b"new")
    blocked = put(tmp_path / "live/tree", blocker, b"private")
    with open_directory(engine, preview=False) as session:
        row, = session.view.rows
        command(session, SetApproval, row.row_id, True)
        rejected = session.execute()
        assert isinstance(rejected, CommandRejected)
        assert rejected.diagnostics[0].code == "structural-conflict"
        assert session.view.rows[0].approved
    assert blocked.read_bytes() == b"private"


def test_completed_topology_prerequisite_survives_dependent_failure(tmp_path, monkeypatch):
    from dotman import file_access
    engine = directory_engine(tmp_path, monkeypatch)
    put(tmp_path / "repo/packages/app/tree", "node", b"new")
    live = tmp_path / "live/tree"
    put(live, "node/child", b"old")
    write = file_access.write_bytes_atomic
    def fail_writer(path, content, **kwargs):
        if path == live / "node":
            raise OSError("dependent writer failed")
        return write(path, content, **kwargs)
    monkeypatch.setattr(file_access, "write_bytes_atomic", fail_writer)
    with open_directory(engine, preview=False) as session:
        for row in session.view.rows:
            command(session, SetResolutionIntent, row.row_id, "use-repository")
            command(session, SetApproval, row.row_id, True)
        result = session.execute().result
        assert {unit.identity: unit.status for unit in result.units} == {
            "main:app.tree/node": "execution-failed", "main:app.tree/node/child": "converged",
        }
    assert not (live / "node/child").exists()


def test_root_work_runs_inside_push_hooks_before_children_without_convergence(tmp_path, monkeypatch):
    from dotman.sync_session import SetIncluded
    from dotman import file_access
    log = tmp_path / "hooks"
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only", extra=f"""
[targets.tree.hooks]
pre_push = "echo pre >> {log}"
post_push = "echo post >> {log}"
""")
    manifest = tmp_path / "repo/packages/app/package.toml"
    manifest.write_text(manifest.read_text().replace('type = "directory"', 'type = "directory"\nchmod = "0700"'))
    from dotman.engine import DotmanEngine
    engine = DotmanEngine.from_config_path(tmp_path / "config.toml")
    put(tmp_path / "repo/packages/app/tree", "child", b"new")
    root = tmp_path / "live/tree"
    put(root, "child", b"old"); root.chmod(0o755)
    write = file_access.write_bytes_atomic
    def check_order(path, content, **kwargs):
        if path == root / "child":
            assert log.read_text().splitlines() == ["pre"]
            assert root.stat().st_mode & 0o777 == 0o700
        return write(path, content, **kwargs)
    monkeypatch.setattr(file_access, "write_bytes_atomic", check_order)
    with open_directory(engine, preview=False) as session:
        for row in session.view.rows:
            command(session, SetIncluded if row.kind == "directory-root" else SetApproval, row.row_id, True)
        result = session.execute().result
        assert [unit.identity for unit in result.units] == ["main:app.tree/child"]
        assert result.units[0].status == "converged"
    assert log.read_text().splitlines() == ["pre", "post"]


@pytest.mark.parametrize("restriction", ["ignore", "marker", "guard", "exclusion", "failure"])
def test_restricted_or_failed_census_never_reclaims_old_child_base(tmp_path, monkeypatch, restriction):
    from dotman.sync_base_store import SyncBaseStore
    from dotman.engine import DotmanEngine
    from dotman.sync_session import SetIncluded
    engine = directory_engine(tmp_path, monkeypatch)
    repo, live = tmp_path / "repo/packages/app/tree", tmp_path / "live/tree"
    put(repo, "gone"); put(live, "gone")
    with open_directory(engine, preview=False) as session:
        state_root = session._context.tracked_state.state_root
        key = next(iter(session._root_inputs.values()))[0].repo.config.state_key
    (repo / "gone").unlink(); (live / "gone").unlink()
    manifest = tmp_path / "repo/packages/app/package.toml"
    if restriction == "ignore":
        manifest.write_text(manifest.read_text() + '\n[targets.tree.ignore]\npatterns = ["gone"]\n')
    elif restriction == "marker":
        put(live, ".dotman-skip")
    elif restriction == "guard":
        manifest.write_text(manifest.read_text() + '\n[targets.tree.hooks]\nguard_pull = "exit 100"\n')
    elif restriction == "failure":
        import os
        os.mkfifo(live / "unsupported")
    else:
        put(repo, "other", b"repo"); put(live, "other", b"live")
    engine = DotmanEngine.from_config_path(tmp_path / "config.toml")
    with open_directory(engine, preview=False) as session:
        if restriction == "exclusion":
            command(session, SetIncluded, "main:app.tree/other", False)
        session.execute()
    with SyncBaseStore.open(state_root, key, read_only=True) as store:
        assert store.read(b"main:app.tree/gone") is not None


def test_exact_writer_selection_identifies_unselected_managed_blocker(tmp_path, monkeypatch):
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only")
    put(tmp_path / "repo/packages/app/tree", "node", b"new")
    put(tmp_path / "live/tree", "node/child", b"old")
    with open_directory(engine, ["main:app.tree/node"], preview=False) as session:
        command(session, SetApproval, "main:app.tree/node", True)
        result = session.execute()
        assert isinstance(result, CommandRejected)
        assert result.diagnostics[0].code == "structural-approval-required"


def test_empty_directory_nodes_are_structural_not_unmanaged_payloads(tmp_path, monkeypatch):
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only")
    put(tmp_path / "repo/packages/app/tree", "node", b"new")
    root = tmp_path / "live/tree"
    (root / "node/empty/nested").mkdir(parents=True)
    with open_directory(engine, preview=False) as session:
        row, = session.view.rows
        command(session, SetApproval, row.row_id, True)
        assert session.execute().result.status == "completed"
    assert (root / "node").read_bytes() == b"new"


def test_writer_requires_every_managed_descendant_deletion(tmp_path, monkeypatch):
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only")
    put(tmp_path / "repo/packages/app/tree", "node", b"new")
    root = tmp_path / "live/tree"
    put(root, "node/a", b"a"); put(root, "node/b", b"b")
    with open_directory(engine, preview=False) as session:
        command(session, SetApproval, "main:app.tree/node", True)
        command(session, SetApproval, "main:app.tree/node/a", True)
        assert isinstance(session.execute(), CommandRejected)
        assert (root / "node/a").read_bytes() == b"a"
        command(session, SetApproval, "main:app.tree/node/b", True)
        assert session.execute().result.status == "completed"
    assert (root / "node").read_bytes() == b"new"


def test_real_sync_over_a_push_only_directory_creates_no_base_store(tmp_path, monkeypatch):
    from dotman.sync_base_store import LAYOUT_FILE_NAME, LOCK_FILE_NAME
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only")
    put(tmp_path / "repo/packages/app/tree", "same"); put(tmp_path / "live/tree", "same")
    with open_directory(engine, preview=False) as session:
        session.execute()
    # Push-only units never record a Base, so nothing may establish storage for them.
    stored = {path.name for path in (tmp_path / "state/dotman/repos/main").iterdir()}
    assert not {LAYOUT_FILE_NAME, LOCK_FILE_NAME} & stored


def test_directory_base_maintenance_failure_flags_only_that_directory(tmp_path, monkeypatch):
    import os
    from dotman.engine import DotmanEngine
    from dotman.sync_base_store import LOCK_FILE_NAME, SyncBaseStore
    from tests.helpers import write_named_manager_config, write_sync_repository, write_tracked_packages_state

    directory_engine(tmp_path, monkeypatch, policy="push-only")
    put(tmp_path / "repo/packages/app/tree", "same"); put(tmp_path / "live/tree", "same")
    # A second repo whose unit agrees on both sides has nothing to report.
    write_sync_repository(tmp_path / "other", [("agree", "both", b"same", b"same", "")])
    write_tracked_packages_state(tmp_path / "state", repo_name="other", entries=[("app", "default")])
    (tmp_path / "state/dotman/repos/other").chmod(0o700)
    engine = DotmanEngine.from_config_path(write_named_manager_config(
        tmp_path, {"main": tmp_path / "repo", "other": tmp_path / "other/repo"}))
    state_root = tmp_path / "state/dotman"
    with SyncBaseStore.open(state_root, "main"):
        pass
    # A hard-linked lock is unrepairable, so main's store cannot be opened.
    os.link(state_root / "repos/main" / LOCK_FILE_NAME, tmp_path / "lock-alias")
    with open_directory(engine, preview=False) as session:
        rows = {row.row_id: row for row in session.view.rows}
        assert "other:app.agree" not in rows
        other, = [unit for unit in session.view.observations if unit.identity.repo == "other"]
        assert other.diagnostics == ()
        # The failing directory still reports it, once per unit.
        child = rows["main:app.tree/same"].observation
        assert [item.code for item in child.diagnostics].count("base-maintenance-failed") == 1


def test_blocker_without_canonical_identity_is_an_unmanaged_conflict(tmp_path, monkeypatch):
    import os
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only")
    put(tmp_path / "repo/packages/app/tree", "node", b"new")
    blocked = put(tmp_path / "live/tree", os.fsdecode(b"node/caf\xe9"), b"private")
    with open_directory(engine, preview=False) as session:
        row = next(row for row in session.view.rows if row.row_id == "main:app.tree/node")
        command(session, SetApproval, row.row_id, True)
        rejected = session.execute()
        assert isinstance(rejected, CommandRejected)
        diagnostic, = rejected.diagnostics
        # Its row can never be approved for deletion, and the message must stay printable.
        assert diagnostic.code == "structural-conflict"
        assert diagnostic.message == "main:app.tree/node: requires deletion of node/caf\\xe9"
    assert blocked.read_bytes() == b"private"


# Siblings such as "a-b", "a.b" and "a0" sort around the "a/" prefix run.
MIXED_LEAVES = ("", "a", "a-b", "a.b", "a/b", "a/b-c", "a/b/c", "a/b/c/d", "a/b0", "a0", "ab", "x/y/z")


@pytest.mark.parametrize("relative", sorted({*MIXED_LEAVES, "a/b/c/d/e", "x", "x/y", "a/q", "missing"} - {""}))
@pytest.mark.parametrize("repository", [True, False])
def test_blockers_match_ancestor_or_descendant_leaves(relative, repository):
    from dotman.sync_directory import DirectoryCensus

    leaves = tuple(sorted(MIXED_LEAVES))
    census = DirectoryCensus((), leaves if repository else (), () if repository else leaves)
    expected = tuple(path for path in leaves if path != relative and (
        relative.startswith(path + "/") or path.startswith(relative + "/")))
    assert census.blockers(relative, repository=repository) == expected
    assert census.blockers(relative, repository=not repository) == ()


GUARD_RULE_ON_X = '''
[targets.tree.path_rules.guarded]
pattern = "x"
[targets.tree.path_rules.guarded.hooks]
guard_{direction} = "exit 100"
'''


@pytest.mark.parametrize("direction", ["push", "pull"])
def test_child_left_without_route_by_path_rule_guard_is_omitted(tmp_path, monkeypatch, direction):
    engine = directory_engine(tmp_path, monkeypatch, policy=f"{direction}-only",
                              extra=GUARD_RULE_ON_X.format(direction=direction))
    source, destination = (("repo/packages/app", "live") if direction == "push" else ("live", "repo/packages/app"))
    put(tmp_path / source / "tree", "x"); put(tmp_path / source / "tree", "y")
    with open_directory(engine, preview=False) as session:
        assert [unit.identity.canonical for unit in session.view.observations] == ["main:app.tree/y"]
        assert [(row.kind, row.row_id) for row in session.view.rows if row.kind != "drift"] == [
            ("guard-skip", f"main:app.tree (guard_{direction}) (path rule: guarded)")]
        command(session, SetApproval, "main:app.tree/y", True)
        assert session.execute().result.status == "completed"
    assert not (tmp_path / destination / "tree/x").exists()


@pytest.mark.parametrize("direction", ["push", "pull"])
def test_guard_omitted_child_blocking_a_structural_write_is_named_as_such(tmp_path, monkeypatch, direction):
    engine = directory_engine(tmp_path, monkeypatch, policy=f"{direction}-only",
                              extra=GUARD_RULE_ON_X.format(direction=direction))
    source, destination = ((tmp_path / "repo/packages/app/tree", tmp_path / "live/tree") if direction == "push"
                           else (tmp_path / "live/tree", tmp_path / "repo/packages/app/tree"))
    put(source, "x/y", b"new")
    put(destination, "x", b"old")
    with open_directory(engine, preview=False) as session:
        command(session, SetApproval, "main:app.tree/x/y", True)
        rejected = session.execute()
        assert isinstance(rejected, CommandRejected)
        assert [item.code for item in rejected.diagnostics] == ["structural-guard-skipped"]
        assert rejected.diagnostics[0].message.endswith(", which a Guard skipped")
    assert (destination / "x").read_bytes() == b"old"


@pytest.mark.parametrize("direction", ["push", "pull"])
def test_exact_writer_selection_names_a_guard_skipped_unselected_blocker_as_such(tmp_path, monkeypatch, direction):
    engine = directory_engine(tmp_path, monkeypatch, policy=f"{direction}-only",
                              extra=GUARD_RULE_ON_X.format(direction=direction))
    source, destination = ((tmp_path / "repo/packages/app/tree", tmp_path / "live/tree") if direction == "push"
                           else (tmp_path / "live/tree", tmp_path / "repo/packages/app/tree"))
    put(source, "x/y", b"new")
    put(destination, "x", b"old")
    with open_directory(engine, ["main:app.tree/x/y"], preview=False) as session:
        command(session, SetApproval, "main:app.tree/x/y", True)
        rejected = session.execute()
        assert isinstance(rejected, CommandRejected)
        # The Guard skips the blocker whether or not it is selected, so approving its deletion would be futile.
        assert [item.code for item in rejected.diagnostics] == ["structural-guard-skipped"]
        assert rejected.diagnostics[0].message.endswith(", which a Guard skipped")
    assert (destination / "x").read_bytes() == b"old"


@pytest.mark.parametrize("selectors", [None, ["main:app.tree/x"]], ids=["full", "exact"])
def test_opaque_failure_blocker_stays_a_conflict_even_when_a_guard_skips_it(tmp_path, monkeypatch, selectors):
    import os
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only",
                              extra=GUARD_RULE_ON_X.format(direction="push").replace('"x"', '"x/z"'))
    live = tmp_path / "live/tree"
    put(tmp_path / "repo/packages/app/tree", "x", b"new")
    (live / "x").mkdir(parents=True)
    os.symlink("z", live / "x/z")  # self-loop: checking it fails with ELOOP, so it may hide entries below
    with open_directory(engine, selectors, preview=False) as session:
        command(session, SetApproval, "main:app.tree/x", True)
        rejected = session.execute()
        assert isinstance(rejected, CommandRejected)
        # A failed check stays visible however a Guard would route the entry, so selection must not change its class.
        codes = [item.code for item in rejected.diagnostics]
        assert "structural-conflict" in codes and "structural-guard-skipped" not in codes
    assert os.readlink(live / "x/z") == "z"


@pytest.mark.parametrize("root_failure", ["regular-file", "unreadable"])
def test_directory_root_census_failure_stays_visible_when_only_children_have_a_route(tmp_path, monkeypatch, root_failure):
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only", extra='''
[targets.tree.hooks]
guard_push = "exit 100"
[targets.tree.path_rules.incoming]
pattern = "incoming/*"
sync_policy = "pull-only"
''')
    live = tmp_path / "live/tree"
    put(tmp_path / "repo/packages/app/tree", "incoming/a")
    if root_failure == "regular-file":
        put(tmp_path / "live", "tree")
    else:
        put(live, "incoming/a", b"live")
        live.chmod(0)
    try:
        with open_directory(engine) as session:
            failing = [unit for unit in session.view.observations
                       if unit.state == "observation-failed" or any(item.severity == "error" for item in unit.diagnostics)]
            assert failing, session.view.observations
    finally:
        if live.is_dir():
            live.chmod(0o755)


GUARDED_ROOT_WITH_PULL_ONLY_CHILDREN = '''
[targets.tree.hooks]
guard_push = "exit 100"
[targets.tree.path_rules.pulled]
pattern = "sub/*"
sync_policy = "pull-only"
'''


@pytest.mark.parametrize("case,visible", [("unreadable-node", True), ("leaf-fifo", False)])
def test_census_failure_below_the_root_stays_visible_only_where_descendants_could_have_a_route(
        tmp_path, monkeypatch, case, visible):
    import os
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only", extra=GUARDED_ROOT_WITH_PULL_ONLY_CHILDREN)
    live = tmp_path / "live/tree"
    put(live, "sub/file", b"live")
    if case == "leaf-fifo":
        os.mkfifo(live / "leaf")
    else:
        (live / "sub").chmod(0)
    try:
        with open_directory(engine, preview=False) as session:
            failed = [unit.identity.canonical for unit in session.view.observations if unit.state == "observation-failed"]
            assert ("main:app.tree/sub" in failed) == visible
            assert "main:app.tree/leaf" not in {unit.identity.canonical for unit in session.view.observations}
            if not visible:
                assert failed == []
                assert session.execute().result.status == "completed"
    finally:
        (live / "sub").chmod(0o755)


def test_node_failure_stays_visible_when_its_own_path_rule_guards_skipped_it(tmp_path, monkeypatch):
    # The rule matches only the node, so descendants keep a route and the failure still concerns them.
    engine = directory_engine(tmp_path, monkeypatch, policy="both", extra='''
[targets.tree.path_rules.secret]
pattern = "secret"
[targets.tree.path_rules.secret.hooks]
guard_push = "exit 100"
guard_pull = "exit 100"
''')
    live = tmp_path / "live/tree"
    put(live, "secret/x", b"live")
    (live / "secret").chmod(0)
    try:
        with open_directory(engine) as session:
            failed = [unit.identity.canonical for unit in session.view.observations if unit.state == "observation-failed"]
            assert "main:app.tree/secret" in failed
    finally:
        (live / "secret").chmod(0o755)


def test_selected_child_that_only_inherits_an_ancestor_failure_is_omitted_with_its_route(tmp_path, monkeypatch):
    engine = directory_engine(tmp_path, monkeypatch, policy="push-only", extra=GUARDED_ROOT_WITH_PULL_ONLY_CHILDREN)
    live = tmp_path / "live/tree"
    put(live, "bad/y", b"live")
    put(live, "sub/x", b"live")
    (live / "bad").chmod(0)
    try:
        with open_directory(engine, ["main:app.tree/bad/y", "main:app.tree/sub/x"]) as session:
            observed = {unit.identity.canonical: unit for unit in session.view.observations}
            assert "main:app.tree/bad/y" not in observed
            assert not any(unit.state == "observation-failed" for unit in observed.values())
            assert observed["main:app.tree/sub/x"].state == "drifted"
    finally:
        (live / "bad").chmod(0o755)


ONE_SIDED_WITH_OPPOSITE_CHILD_RULE = '''
[targets.tree.path_rules.incoming]
pattern = "in/*"
sync_policy = "{child_policy}"
'''


def one_sided_engine_with_hidden_children(tmp_path, monkeypatch, operation, failing_node, link_kind):
    """Pull/Push over a directory whose own policy is outside the command, with a failing node only on the scanned side.

    The failing node is a link the census cannot follow: to a real directory (refused by the default
    directory-symlink mode) or to itself (stat raises ELOOP). Its would-be children exist only behind it.
    """
    own_policy, child_policy = ("push-only", "pull-only") if operation == "pull" else ("pull-only", "push-only")
    engine = directory_engine(tmp_path, monkeypatch, policy=own_policy,
                              extra=ONE_SIDED_WITH_OPPOSITE_CHILD_RULE.format(child_policy=child_policy))
    tree = tmp_path / ("live/tree" if operation == "pull" else "repo/packages/app/tree")
    node = tree if failing_node == "." else tree / "in"
    node.parent.mkdir(parents=True, exist_ok=True)
    if link_kind == "loop":
        node.symlink_to(node)
    else:
        put(tmp_path / "hidden", "new.txt")
        node.symlink_to(tmp_path / "hidden", target_is_directory=True)
    return engine, "main:app.tree" if failing_node == "." else "main:app.tree/in"


def open_one_sided(engine, operation, *, preview=True):
    opener = engine.open_pull_session if operation == "pull" else engine.open_push_session
    return opener(engine.resolve_sync_scope(), preview=preview)


@pytest.mark.parametrize("link_kind", ["directory-symlink", "loop"])
@pytest.mark.parametrize("failing_node", [".", "in"])
@pytest.mark.parametrize("operation", ["pull", "push"])
def test_failed_scan_node_outside_the_command_policy_is_still_reported_failed(
        tmp_path, monkeypatch, operation, failing_node, link_kind):
    # Children that exist only behind the failure can't inherit it, so the failure node must surface itself.
    engine, expected = one_sided_engine_with_hidden_children(tmp_path, monkeypatch, operation, failing_node, link_kind)
    with open_one_sided(engine, operation) as session:
        failed = [unit.identity.canonical for unit in session.view.observations if unit.state == "observation-failed"]
        assert failed == [expected], session.view.observations


def test_kept_failure_on_a_node_without_a_route_creates_no_base_store(tmp_path, monkeypatch):
    from dotman.sync_base_store import LAYOUT_FILE_NAME, LOCK_FILE_NAME
    engine, expected = one_sided_engine_with_hidden_children(tmp_path, monkeypatch, "push", "in", "directory-symlink")
    with open_one_sided(engine, "push", preview=False) as session:
        assert [unit.identity.canonical for unit in session.view.observations if unit.state == "observation-failed"] == [expected]
    state = tmp_path / "state/dotman/repos/main"
    stored = {path.name for path in state.iterdir()} if state.exists() else set()
    assert not {LAYOUT_FILE_NAME, LOCK_FILE_NAME} & stored


@pytest.mark.parametrize("operation", ["pull", "push"])
def test_classified_non_directory_entry_outside_the_command_policy_is_left_out(tmp_path, monkeypatch, operation):
    import os
    engine, _ = one_sided_engine_with_hidden_children(tmp_path, monkeypatch, operation, "in", "directory-symlink")
    tree = tmp_path / ("live/tree" if operation == "pull" else "repo/packages/app/tree")
    (tree / "in").unlink()
    os.mkfifo(tree / "in")
    with open_one_sided(engine, operation) as session:
        assert session.view.observations == ()


def test_exactly_selected_failed_node_outside_the_command_policy_is_left_out_of_pull(tmp_path, monkeypatch):
    engine, _ = one_sided_engine_with_hidden_children(tmp_path, monkeypatch, "pull", "in", "loop")
    live = tmp_path / "live/tree"
    (live / "in").unlink()
    (live / "bad").symlink_to(live / "bad")
    put(live, "in/a.txt", b"live")
    put(tmp_path / "repo/packages/app/tree", "in/a.txt", b"repo")
    scope = engine.resolve_sync_scope(["main:app.tree/bad", "main:app.tree/in/a.txt"])
    with engine.open_pull_session(scope) as session:
        observed = {unit.identity.canonical: unit for unit in session.view.observations}
        assert "main:app.tree/bad" not in observed, observed
        assert "main:app.tree/in/a.txt" in observed
