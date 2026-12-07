---
status: done
---

# Doctor reports orphan repo folders; `dotman prune` deletes them (#381)

## Goal

`doctor` warns about local override and state folders that no configured repo
owns, and one command deletes everything doctor reports as unowned or
unusable:

```sh
dotman [--json] [--no-confirm] prune [-d | --dry-run]
```

It replaces `dotman reset sync-base --unusable [repo]`.

## Intention

A repo removed from `config.toml`, renamed, or given a new `state_key` leaves
`$XDG_CONFIG_HOME/dotman/repos/<name>/` and
`$XDG_STATE_HOME/dotman/repos/<state_key>/` behind. The owner backs up dotman's
config and state in git, so these leftovers persist there. #380 proposed
register/unregister commands; the owner chose this instead (2026-12-07,
options F2 + P1 + R1): cleanup covers every way a folder loses its owner and
never edits `config.toml`. `prune` also absorbs the unusable Sync Base reset,
so `reset` means "discard something valid on purpose" and `prune` means
"delete what is broken or unowned". PR #382 (closed) holds the register attempt.

## Behavior

### Orphan folders

- Scan the entries of `<config root>/repos/` (`$XDG_CONFIG_HOME/dotman`) and
  `<state root>/repos/` (`$XDG_STATE_HOME/dotman`). A folder there (a
  directory, a link to one, or a dangling link) whose name dotman could have
  created there (a valid repo name or `state_key`, not hidden) is an orphan when no configured
  repo owns it: no repo with that name for local overrides, no repo with that
  `state_key` for state. Regular files and links to them are left alone.
- Ownership compares the entry itself (`lstat` device and inode), never a link's
  target: a folder a repo owns under another name is kept (both XDG homes as one
  directory, a case-insensitive filesystem's `Main` vs `main`), and a link to a
  repo's folder or to an orphan is its own orphan. One entry is listed once.
- Nothing a configured repo uses is an orphan: its checkout (`path` as
  declared, before links and `..` resolve), its local override and state
  folders, and the entries those folders hold directly. Each such path is
  walked one entry at a time, as the kernel resolves it (`..` taken through
  its folder), and every link and directory it passes through is kept
  (`main -> current -> actual_main`, `main -> archive/main`,
  `main -> wrapper/sub/../../actual_main`). A path that leads nowhere
  (missing entry, a file midway, more than 40 links) keeps what it passed;
  any other error is a `PruneError`. An unowned link into an unreadable
  folder is still an orphan link.
- A `repos/` folder that cannot be listed, or a folder that cannot be deleted,
  is a `PruneError` (exit 1); deletion stops there. Doctor turns a listing
  failure into a failed `orphan_folders` check, where earlier doctor checks
  do not crash on the same folder first (#384).
- Orphans are judged against the config in use. A second config sharing the
  state root makes the other config's repos look orphaned; doctor already
  reports their tracked rows the same way. The confirmation lists every folder.

### doctor

- One `warn` check per orphan folder: key `orphan_local_override_dir` or
  `orphan_state_dir`, with its path and hint ``Run `dotman prune` to delete it.``
  Category "state" in human output. Warnings alone keep doctor's exit code 0.
- The unusable Sync Base hint becomes ``Run `dotman prune` to discard them.``

### prune

- Collects the orphan folders and, per configured repo, the corrupt and
  orphaned Sync Bases with the classification doctor uses
  (`_classify_unusable`). Unversioned stores are skipped, as now.
- Nothing to delete: prints `nothing to prune`, exits 0, asks nothing.
- `--dry-run`: lists what it would delete and exits 0. No lock, no deletion.
- Otherwise it holds the manager `OperationLock` from collection through
  deletion (as Push and Pull hold it through review), lists everything, and:
  - interactive: confirms once; declining deletes nothing and exits 130;
  - `--no-confirm`: deletes without asking;
  - no terminal, or `--json` without `--no-confirm`: `InteractionRequiredError`
    (exit 1), nothing deleted.
- Deletion: a symlinked folder is unlinked, never followed; a directory is
  removed with `shutil.rmtree`; a folder already gone is fine. Sync Bases are
  deleted per record as `reset --unusable` does now (`discard_corrupt_files`,
  then `delete` per identity). Sync Base identities are never printed, only
  counts, because they may hold control characters.
- Human listing: one row per folder (`local override` or `state`, then the
  escaped full path) and one row per repo with unusable Sync Bases
  (`<repo>: N corrupt, M orphaned`). Result line after deletion:
  `pruned N folders and M unusable Sync Bases` (singular for one).
- JSON: `{"operation": "prune", "mode": "dry-run" | "execute", "folders":
  [{"kind": "local_override" | "state", "path": "..."}], "sync_bases":
  [{"repo": "...", "corrupt": N, "orphaned": M}]}`.

### Removed

- `reset sync-base --unusable [repo]`, `reset_unusable_sync_bases`, its emitter
  and tests. `reset sync-base <sync-unit>` becomes a plain required argument.

## Work Plan

1. [x] Independent agent writes tests from this Behavior section
   (`tests/cli/test_prune.py`, doctor orphan-folder cases), moving the cases of
   `tests/cli/test_reset_unusable_sync_bases.py` to `prune`; they fail on main.
2. [x] `src/dotman/prune.py`: orphan folder discovery (shared with doctor),
   prune plan and execution; split the unusable Sync Base reset in
   `sync_base_inspection.py` into collect and discard.
3. [x] doctor checks, parser, `StateCommandRunner`, `cli_emit`; remove
   `--unusable`.
4. [x] Docs: `docs/cli.md`, `docs/sync-base-storage.md`, `docs/sync.md`,
   `docs/config.md`, `docs/code-structure.md`, `skills/dotman/SKILL.md`.
5. [x] Scoped tests, then the full suite once.
6. [x] Independent review; fix findings.
7. [x] PR closing #381 (#385).

## Progress

- 2026-12-07: plan written.
- 2026-12-07: implemented. Review round 1: identity by link target merged
  distinct entries (a link to an orphan hid it) and a link to a regular file
  counted as a folder; switched to `lstat` entry identity. Unreadable folders
  raised raw tracebacks; now `PruneError` and a failed doctor check.
- 2026-12-07: review round 2: a configured repo's folder linking to a sibling
  or nested folder under `repos/` got that folder pruned, deleting the repo's
  files; directories on the way to each owned folder's real path are now in
  use. Entry type now comes from `lstat` first, so a link into an unreadable
  folder no longer breaks the scan.
- 2026-12-07: review round 3: protecting only the real path and its ancestors
  missed chained links (`main -> current -> actual_main`), a folder holding
  the next link, and `..` paths, and `os.path.realpath` differs between
  Python 3.12 and 3.13. Replaced by walking each owned path entry by entry
  (fresh design after three review rounds).
- 2026-12-07: review round 4: the walk matched the kernel on searchable paths
  and on 3.12 and 3.13, but covered only the repo folders. A checkout stored
  under `repos/` with another name and a folder that `local.toml` links into
  were pruned; now the declared checkout path and the folders' entries are
  walked too. `..` is now taken through its folder, so an unsearchable folder
  fails as it does for the kernel.
- 2026-12-07: review round 5 (Opus): hidden entries (a git backup's `.git`,
  Syncthing's `.stversions`) and names dotman cannot create (`main.bak` on the
  config side) were orphans; now skipped. An empty or relative XDG variable
  rooted dotman in the current directory; now the XDG default, per spec.
  Links into `repos/` from elsewhere (inside a checkout, package targets) are
  out of reach and documented; the confirmation list is the safeguard.
