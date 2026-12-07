---
status: done
---

# Register and unregister repos (#380)

## Goal

Two commands replace hand-editing `[repos.<name>]` in `config.toml`:

```sh
dotman register <name> <path> [--order N] [--state-key KEY]
dotman unregister <name> [--keep-files]
```

`unregister` also deletes the repo's local override folder
(`$XDG_CONFIG_HOME/dotman/repos/<name>/`) and state folder
(`$XDG_STATE_HOME/dotman/repos/<state_key>/`), so a removed repo leaves
nothing behind.

## Intention

The owner backs up per-machine dotman config and tracked state in git. A repo
removed by hand stays in that backup until its folders are deleted by hand.
Naming: the owner shortlisted `repo add/remove` and `register/unregister`, and
a second opinion settled on `register`/`unregister` (2026-12-06): every
top-level command is verb-first, and a noun-first `repo` group would put
`repo add` next to `list repo` / `edit repo`. Doctor reporting of orphan
folders left by hand removal is out of scope (#381).

## Behavior

Both commands honor global `--config`, `--json` and `--no-confirm`. Neither
builds the engine. They edit the config file at its resolved path, so a
symlinked `config.toml` keeps its link and the target file changes.

### register

- Missing config file: create it (and its parent directories). A config path
  that exists but is not a file is the same usage error as loading.
- Unparseable TOML: usage error naming the config file (exit 2), nothing written.
- `repos` present but not a table: usage error.
- `<name>` already under `[repos]`: usage error `repo '<name>' is already
  registered`.
- `<path>`: written as given when absolute or starting with `~` or `$`;
  a relative path is made absolute from the current directory, because config
  resolves relative paths against the config directory. After expansion it
  must be an existing directory, else usage error (exit 2). It does not need a
  `repo.toml`.
- `--order`: default is the largest existing integer `order` + 10, or 10 when
  there is none. Written explicitly.
- `--state-key`: written only when given.
- The new table goes among the existing `[repos.*]` tables (or at the end), parsed
  with the TOML transform's comment-ownership rule (`parse_document`), so the
  rest of the file stays byte-identical apart from the inserted table. Line
  endings are kept. Inline-table style `[repos]\nmain = { ... }` gets an inline
  entry.
- The candidate text is validated with exactly the config loader's validation
  before the atomic write (`write_text_atomic`, file mode kept). Any error
  (bad name, duplicate order or state_key, unprintable path, an unrelated
  invalid section) is the loader's usage error and nothing is written.
- Output: human `registered <name>` row in the `list repo` style; JSON
  `{"operation": "register", "repo": <list repo entry>}`.

### unregister

- Loads the config with the normal loader (must be valid). `<name>` must be an
  exact configured repo name, else usage error.
- Refuses when `<name>` is the only configured repo (usage error, exit 2):
  config needs at least one repo; register the replacement first.
- Folders: the local override folder and the state folder, only those that
  exist. `--keep-files` keeps both and skips the confirmation.
- When a folder would be deleted:
  - interactive: a confirmation listing the folders; declining aborts
    everything (interrupt notice, exit 130), nothing changes;
  - `--no-confirm`: proceeds without a notice, since the result lists each
    deleted folder;
  - no terminal or `--json` without `--no-confirm`: `InteractionRequiredError`
    (exit 1), nothing changes.
- Holds the manager `OperationLock` for the config write and the deletion, so
  no Sync, Push or Pull is using that state.
- Order: remove the table from the config (same comment-ownership parse and
  atomic write), then delete folders. A failed config write deletes nothing.
- Deletion: a symlinked folder is unlinked, never followed; a real folder is
  removed with `shutil.rmtree` (which does not follow inner symlinks).
- Output: human `unregistered <name>` plus one `deleted <path>` or
  `kept <path>` line per existing folder; JSON
  `{"operation": "unregister", "repo": <entry>, "deleted": [...], "kept": [...]}`.

### Also

- The missing-config hint names `dotman register <name> <path>`.
- README quick start uses `dotman register`.

## Work Plan

1. [x] Independent agent writes CLI tests from this Behavior section in
   `tests/cli/test_register_repo.py`; they fail on main.
2. [x] `config.py`: split payload validation out of `load_manager_config` so a
   candidate text can be validated without writing.
3. [x] New `src/dotman/repo_registration.py`: document edit (insert/remove),
   path normalization, folder deletion.
4. [x] Parser (`register`, `unregister`), `StateCommandRunner` dispatch before
   engine construction, `cli_emit` output.
5. [x] Docs: `docs/cli.md`, `docs/config.md`, `docs/code-structure.md`,
   README quick start, `skills/dotman/SKILL.md`.
6. [x] Scoped tests, then the full suite once.
7. [x] Independent review; fix findings.
8. [ ] PR closing #380.

## Progress

- 2026-12-06: plan written; #381 filed for the doctor follow-up.
- 2026-12-06: implemented. A probe found tomlkit misplacing a new table under
  top-level dotted `repos.*` keys, so both commands now require the edited
  config to equal the original plus or minus that one entry. Review fixes: an
  empty path no longer means the current directory; one folder named twice
  (both XDG homes one directory) is deleted once; a repo edited during the
  confirmation is refused; a tomlkit edit that yields invalid TOML gets the
  same refusal.
