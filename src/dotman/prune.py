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
from dotman.sync_base_inspection import UnusableBases, collect_unusable_sync_bases, discard_unusable_sync_bases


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
    owned = {
        *(_folder_identity(config_root / "repos" / repo.name) for repo in config.ordered_repos),
        *(_folder_identity(state_root / "repos" / repo.state_key) for repo in config.ordered_repos),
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
            identity = _folder_identity(entry)
            # A regular file here is not a repo folder.
            if identity in seen or not (entry.is_symlink() or entry.is_dir()):
                continue
            seen.add(identity)
            orphans.append(OrphanFolder(kind, entry))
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
    """Delete the plan's folders and Sync Bases; returns the Sync Base records dropped."""
    for folder in plan.folders:
        _delete_folder(folder.path)
    return discard_unusable_sync_bases(context, plan.sync_bases)


def _folder_identity(folder: Path) -> object:
    """Which folder a path names, so a folder a repo owns is never taken for an orphan.

    One folder can have several names: both XDG homes may be one directory, a
    case-insensitive filesystem gives repo `Main` the folder `main`, and a link
    may point at a repo's folder.
    """
    try:
        status = folder.stat()
    except OSError:
        # Absent, or a dangling link: nothing to compare but the name.
        return folder.parent.resolve() / folder.name
    return (status.st_dev, status.st_ino)


def _delete_folder(folder: Path) -> None:
    if folder.is_dir() and not folder.is_symlink():
        shutil.rmtree(folder)
        return
    # A symlinked folder may point into a backup; only the link is dotman's.
    folder.unlink(missing_ok=True)
