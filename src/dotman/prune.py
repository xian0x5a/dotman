"""`dotman prune`: delete what doctor reports as unowned or unusable.

That is local override and state folders no configured repo owns, and the
corrupt or orphaned Sync Bases of configured repos.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotman.config import default_config_root
from dotman.models import ManagerConfig
from dotman.operation_lock import OperationLock
from dotman.printable import terminal_safe_line
from dotman.sync_base_inspection import UnusableBases, collect_unusable_sync_bases, discard_unusable_sync_bases


class PruneError(ValueError):
    """A repo folder that could not be listed or deleted: a runtime failure (exit 1)."""


@dataclass(frozen=True)
class OrphanFolder:
    kind: Literal["local_override", "state"]
    path: Path


@dataclass(frozen=True)
class PrunePlan:
    folders: tuple[OrphanFolder, ...]
    sync_bases: tuple[UnusableBases, ...]

    @property
    def empty(self) -> bool:
        return not self.folders and not self.sync_bases


def orphan_repo_folders(config: ManagerConfig, *, config_root: Path, state_root: Path) -> tuple[OrphanFolder, ...]:
    """Folders under `repos/` in the config and state roots that no configured repo owns.

    Judged against this config only: a second config sharing the state root
    makes the other config's repos look orphaned.
    """
    try:
        owned = {
            *(_entry_identity(config_root / "repos" / repo.name) for repo in config.ordered_repos),
            *(_entry_identity(state_root / "repos" / repo.state_key) for repo in config.ordered_repos),
        }
        seen = set(owned)
        orphans: list[OrphanFolder] = []
        kinds: tuple[tuple[Literal["local_override", "state"], Path], ...] = (
            ("local_override", config_root / "repos"),
            ("state", state_root / "repos"),
        )
        for kind, repos_dir in kinds:
            if not repos_dir.is_dir():
                continue
            for entry in sorted(repos_dir.iterdir()):
                identity = _entry_identity(entry)
                if identity in seen or not _is_folder_entry(entry):
                    continue
                seen.add(identity)
                orphans.append(OrphanFolder(kind, entry))
    except OSError as exc:
        raise PruneError(f"cannot list repo folders: {_os_error_text(exc)}") from exc
    return tuple(orphans)


def plan_prune(context) -> PrunePlan:
    return PrunePlan(
        folders=orphan_repo_folders(
            context.config, config_root=default_config_root(), state_root=context.tracked_state.state_root
        ),
        sync_bases=collect_unusable_sync_bases(context),
    )


@contextmanager
def prune_session(context) -> Iterator[PrunePlan]:
    """Plan under the manager lock and keep it through confirmation and `execute_prune`.

    Sync, Push and Pull cannot write a Base or use a state folder meanwhile, so
    the plan still holds when it executes.
    """
    with OperationLock.acquire(context.tracked_state.state_root):
        yield plan_prune(context)


def execute_prune(context, plan: PrunePlan) -> int:
    """Delete the plan's folders and Sync Bases; returns the Sync Base records dropped.

    Stops at the first folder it cannot delete, leaving the rest in place.
    """
    for folder in plan.folders:
        try:
            _delete_folder(folder.path)
        except OSError as exc:
            raise PruneError(f"cannot delete repo folder: {_os_error_text(exc)}; prune stopped there") from exc
    return discard_unusable_sync_bases(context, plan.sync_bases)


def _entry_identity(path: Path) -> tuple[int, int] | None:
    """The directory entry a path names, never its link target; None when absent.

    One entry can have several names, so names alone would take a folder a repo
    owns for an orphan: both XDG homes may be one directory, and a
    case-insensitive filesystem gives repo `Main` the folder `main`. A link is
    its own entry, so a link to a repo's folder or to an orphan stays distinct
    from it.
    """
    try:
        status = path.lstat()
    except FileNotFoundError:
        return None
    return (status.st_dev, status.st_ino)


def _is_folder_entry(entry: Path) -> bool:
    # A directory, a link to one, or a dangling link. A regular file, or a link
    # to one, is not a repo folder.
    return entry.is_dir() or (entry.is_symlink() and not entry.exists())


def _os_error_text(exc: OSError) -> str:
    location = "" if exc.filename is None else f"{terminal_safe_line(str(exc.filename))}: "
    return f"{location}{exc.strerror or exc}"


def _delete_folder(folder: Path) -> None:
    if folder.is_dir() and not folder.is_symlink():
        shutil.rmtree(folder)
        return
    # A symlinked folder may point into a backup; only the link is dotman's.
    folder.unlink(missing_ok=True)
