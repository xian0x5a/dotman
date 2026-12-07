"""Register and unregister repos in the manager config (`dotman register` / `dotman unregister`).

Both commands rewrite only the `[repos.<name>]` entry and keep the rest of
config.toml as written. The file is parsed with the TOML transform's comment
ownership rule, so a comment directly above a repo table moves and is deleted
with it while every other comment stays put.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import tomlkit
from tomlkit.items import InlineTable

from dotman.atomic_files import write_text_atomic
from dotman.config import (
    ManagerConfigLoadError,
    default_config_root,
    default_state_root,
    expand_path,
    manager_config_from_payload,
    validate_repo_name,
    validate_state_key,
)
from dotman.errors import UsageError
from dotman.models import ManagerConfig, RepoConfig
from dotman.operation_lock import OperationLock
from dotman.printable import terminal_safe_line, validate_printable
from dotman.toml_utils import load_toml_text
from dotman.transforms.toml import (
    choose_line_ending,
    delete_key_path,
    detect_line_ending,
    is_table_like,
    parse_source_text,
    render_document_text,
)

# Leaves room to slot a repo between two others without renumbering.
ORDER_STEP = 10


def register_repo(
    config_path: Path,
    *,
    name: str,
    path: str,
    order: int | None,
    state_key: str | None,
) -> RepoConfig:
    """Add `[repos.<name>]` to the config at config_path, creating the file when missing."""
    # The loader's own checks, run on the arguments first so their errors name the argument.
    validate_repo_name(name)
    validate_printable(path, kind="path", context=f"repo '{name}'")
    if state_key is not None:
        state_key = validate_state_key(state_key, repo_name=name)
    text = _read_config_text(config_path)
    payload = load_toml_text(text, context="manager config", path=config_path)
    repos_payload = payload.get("repos", {})
    if not isinstance(repos_payload, dict):
        raise ManagerConfigLoadError(path=config_path, detail="config [repos] must be a table")
    if name in repos_payload:
        raise UsageError(f"repo '{name}' is already registered in {config_path}")

    document = parse_source_text(text) if text else tomlkit.document()
    repos = document.get("repos")
    if repos is None:
        repos = tomlkit.table(is_super_table=True)
        document["repos"] = repos
    entry = _repo_entry(
        path=_config_path_value(path),
        order=order if order is not None else _next_order(repos_payload),
        state_key=state_key,
        inline=_uses_inline_entries(repos),
    )
    repos[name] = entry
    new_text = render_document_text(document, choose_line_ending(detect_line_ending(text)))
    if not text:
        # tomlkit opens a new document's first table with a blank line.
        new_text = new_text.lstrip("\n")

    config = _validated_config(new_text, config_path=config_path)
    repo = config.repos[name]
    if not repo.path.is_dir():
        raise UsageError(f"repo path is not an existing directory: {terminal_safe_line(str(repo.path))}")
    write_text_atomic(config_path, new_text)
    return repo


@dataclass(frozen=True)
class RepoUnregistration:
    repo: RepoConfig
    # The repo's local override and state folders that exist now.
    folders: tuple[Path, ...]


def plan_unregister(config: ManagerConfig, name: str) -> RepoUnregistration:
    repo = config.repos.get(name)
    if repo is None:
        raise UsageError(f"repo '{name}' is not registered in {config.config_path}")
    if len(config.repos) == 1:
        raise UsageError(
            f"cannot unregister '{name}': it is the only registered repo, and config needs at least one; "
            "register its replacement first"
        )
    # Unresolved on purpose: a folder that is a symlink must be unlinked, not followed.
    candidates = (default_config_root() / "repos" / repo.name, default_state_root() / "repos" / repo.state_key)
    return RepoUnregistration(
        repo=repo,
        folders=tuple(folder for folder in candidates if folder.is_symlink() or folder.exists()),
    )


def unregister_repo(config_path: Path, unregistration: RepoUnregistration, *, delete_folders: bool) -> None:
    """Drop the repo's table, then delete its folders.

    The manager lock keeps Sync, Push and Pull off the state being deleted. The
    config is written first, so a failed write leaves the folders in place.
    """
    with OperationLock.acquire(default_state_root()):
        text = _read_config_text(config_path)
        document = parse_source_text(text)
        delete_key_path(document, ("repos", unregistration.repo.name))
        new_text = render_document_text(document, choose_line_ending(detect_line_ending(text)))
        _validated_config(new_text, config_path=config_path)
        write_text_atomic(config_path, new_text)
        if delete_folders:
            for folder in unregistration.folders:
                _delete_folder(folder)


def _read_config_text(config_path: Path) -> str:
    if not config_path.exists():
        return ""
    if not config_path.is_file():
        raise ManagerConfigLoadError(path=config_path, detail="manager config path is not a file")
    # newline="" keeps CRLF, so the rewrite can keep the file's line endings.
    return config_path.read_text(encoding="utf-8", newline="")


def _validated_config(text: str, *, config_path: Path) -> ManagerConfig:
    return manager_config_from_payload(
        load_toml_text(text, context="manager config", path=config_path),
        config_path=config_path,
    )


def _config_path_value(path: str) -> str:
    # Config resolves a relative path against the config directory, but on the
    # command line it means the current directory. `~` and `$VAR` stay as typed.
    if path.startswith(("~", "$")) or os.path.isabs(path):
        return path
    return os.path.abspath(path)


def _next_order(repos_payload: dict[str, object]) -> int:
    orders = [
        entry["order"]
        for entry in repos_payload.values()
        if isinstance(entry, dict) and isinstance(entry.get("order"), int) and not isinstance(entry.get("order"), bool)
    ]
    return max(orders, default=0) + ORDER_STEP


def _uses_inline_entries(repos: object) -> bool:
    """Match the style of the existing entries: `[repos]\\nmain = { ... }` gets an inline entry."""
    if isinstance(repos, InlineTable):
        return True
    entries = [value for value in repos.values() if is_table_like(value)]  # type: ignore[attr-defined]
    return bool(entries) and isinstance(entries[-1], InlineTable)


def _repo_entry(*, path: str, order: int, state_key: str | None, inline: bool) -> object:
    entry = tomlkit.inline_table() if inline else tomlkit.table()
    entry["path"] = path
    entry["order"] = order
    if state_key is not None:
        entry["state_key"] = state_key
    return entry


def _delete_folder(folder: Path) -> None:
    if folder.is_symlink() or not folder.is_dir():
        # A symlinked folder may point into a backup; only the link is the repo's.
        folder.unlink()
        return
    shutil.rmtree(folder)
