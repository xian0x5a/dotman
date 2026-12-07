---
status: in-progress
---

# Doctor reports orphan repo folders; `dotman prune` deletes them (#381)

## Goal

`doctor` warns about local override and state folders that no configured repo
uses. One command deletes the orphan state folders, which dotman created, and
the unusable Sync Bases doctor reports:

```sh
dotman [--json] [--no-confirm] prune [-d | --dry-run]
```

It replaces `dotman reset sync-base --unusable [repo]`. Orphan local override
folders hold the user's own vars, so doctor reports them and the user moves or
deletes them.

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

Revision (2026-12-07, option S2): the first version also deleted local
override folders and defined an orphan as anything no configured repo uses.
Five review rounds kept finding layouts where that deleted user data: links
and link chains into `repos/`, a checkout stored there, a `local.toml` linked
into another folder, a git backup's `.git`. The rule is now positive: prune
deletes only a real directory under the state `repos/` that holds nothing but
the files dotman writes there and that no configured repo's state folder leads
to. A local override folder is the user's: dotman cannot tell a removed repo
from a renamed one, where the right move is `mv`, not delete.

## Behavior

### Orphan state folders (prune deletes them)

- Candidates are the entries of `<state root>/repos/`
  (`$XDG_STATE_HOME/dotman`) that are real directories by `lstat`. A link is
  never a candidate: dotman never creates one.
- A candidate is dotman's when every entry it holds has a name dotman writes
  there: `tracked-packages.toml`, `sync-bases.layout`, `sync-bases.lock`,
  `bases`. An empty directory counts. Anything else inside (a `.git`, a
  checkout, a user's file, an interrupted atomic write's temp file) and the
  folder is not prune's.
- It is an orphan when no configured repo's state folder leads to it: `stat`
  of each configured `<state root>/repos/<state_key>` (following links, as
  dotman opens it) names the directory that repo uses, and a candidate with the
  same device and inode is kept. That covers a case-insensitive filesystem
  (`Main` vs `main`) and a state folder the user replaced with a link, through
  any chain (`main -> current -> actual_main` keeps `actual_main`). A
  configured path that leads nowhere (ENOENT, ENOTDIR, ELOOP) claims nothing;
  any other error is a `PruneError`.
- Listing `repos/` or a candidate, or deleting a folder, fails as a
  `PruneError` (exit 1); deletion stops there. Doctor turns a listing failure
  into a failed `orphan_folders` check, where earlier doctor checks do not
  crash on the same folder first (#384).
- Orphans are judged against the config in use. A second config sharing the
  state root makes the other config's repos look orphaned; doctor already
  reports their tracked rows the same way. The confirmation lists every folder.

### Orphan local override folders (doctor only)

- Doctor warns about each real directory in `<config root>/repos/`
  (`$XDG_CONFIG_HOME/dotman`) whose name is a valid repo name and that no
  configured repo's local override folder leads to (the same `stat`
  comparison). Links and other names (`.git`, `main.bak`) are not reported.
- Only when both XDG homes put `repos/` in one directory (same device and
  inode) do the two sides see each other: each counts the other kind of
  configured folder as used, and a folder holding only dotman state names is
  left to the state side. With separate homes, neither looks at the other.
- Prune never deletes them.

### doctor

- One `warn` check per orphan folder, category "state" in human output;
  warnings alone keep doctor's exit code 0:
  - `orphan_state_dir`: detail `orphan state folder: no configured repo has
    this state_key`, hint ``Run `dotman prune` to delete it.``
  - `orphan_local_override_dir`: detail `orphan local override folder: no
    configured repo has this name`, hint ``If you renamed the repo, move it to
    the new name; otherwise delete it.``
- The unusable Sync Base hint is ``Run `dotman prune` to discard them.``

### prune

- Collects the orphan state folders and, per configured repo, the corrupt and
  orphaned Sync Bases with the classification doctor uses
  (`_classify_unusable`). Unversioned stores are skipped.
- Nothing to delete: prints `nothing to prune`, exits 0, asks nothing.
- `--dry-run`: lists what it would delete and exits 0. No lock, no deletion.
- Otherwise it holds the manager `OperationLock` from collection through
  deletion (as Push and Pull hold it through review), lists everything, and:
  - interactive: confirms once; declining deletes nothing and exits 130;
  - `--no-confirm`: deletes without asking, after an `Applying prune` notice;
  - no terminal, or `--json` without `--no-confirm`: `InteractionRequiredError`
    (exit 1), nothing deleted.
- Deletion: `shutil.rmtree` per folder; a folder already gone is fine. Sync
  Bases are deleted per record (`discard_corrupt_files`, then `delete` per
  identity). Sync Base identities are never printed, only counts, because they
  may hold control characters.
- Human listing: one `state <escaped path>` row per folder and one
  `Sync Bases <repo>: N corrupt, M orphaned` row per repo with unusable Sync
  Bases. Result line: `pruned N folders and M unusable Sync Bases` (singular
  for one).
- JSON: `{"operation": "prune", "mode": "dry-run" | "execute", "folders":
  ["<path>", ...], "sync_bases": [{"repo": "...", "corrupt": N, "orphaned":
  M}]}`.

### XDG roots

- An empty or relative `XDG_CONFIG_HOME`, `XDG_STATE_HOME` or `XDG_DATA_HOME`
  means its default, per the XDG Base Directory spec.

### Removed

- `reset sync-base --unusable [repo]`, `reset_unusable_sync_bases`, its emitter
  and tests. `reset sync-base <sync-unit>` becomes a plain required argument.
- From the first version: deleting local override folders, the entry-by-entry
  path walk, `RepoConfig.declared_path` and `expand_declared_path`, and the
  name and hidden-entry rule.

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
8. [x] S2 revision: independent agent rewrites `tests/cli/test_prune.py` from
   this Behavior section; the changed cases fail on cec361b.
9. [x] `prune.py` state-only positive rule; doctor local override report;
   remove the path walk and `declared_path`; `cli_emit` listing and JSON.
10. [x] Docs and skill.
11. [ ] Scoped tests, full suite, independent review.
12. [ ] Update PR #385.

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
- 2026-12-07: owner chose option S2 (see Intention); plan revised.
- 2026-12-07: S2 implemented. The test rewrite found that with both XDG homes
  as one directory, doctor reported state folders as orphan local overrides;
  fixed. Doctor's own unlistable-state-folder check stays a strict xfail
  until #384, since older doctor checks crash first. A configured state
  folder that is a broken link already fails the Sync Base store, so prune
  stops there before deleting anything.
- 2026-12-07: final review (Neon): the cross-side rule applied even with
  separate homes (an empty or unreadable orphan local override folder was
  missed or failed doctor) and only one way when shared (a configured
  repo's empty local override folder counted as orphan state); now both
  ways, only for one shared `repos/`. Fixed stale `prune --help` text and
  three tests that passed without testing their behavior.
