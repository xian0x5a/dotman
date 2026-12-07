---
status: in-progress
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
  `<state root>/repos/` (`$XDG_STATE_HOME/dotman`). A directory or a symlink
  there is an orphan when no configured repo owns it: no repo with that name
  for local overrides, no repo with that `state_key` for state. Regular files
  are not repo folders and are left alone.
- Ownership compares file identity (device and inode; the resolved path when
  nothing is there to stat), so a folder a repo owns under another name is kept:
  both XDG homes as one directory, a case-insensitive filesystem (`Main` vs
  `main`), or a link to the repo's folder. One folder is listed once.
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
5. [ ] Scoped tests, then the full suite once.
6. [ ] Independent review; fix findings.
7. [ ] PR closing #381.

## Progress

- 2026-12-07: plan written.
