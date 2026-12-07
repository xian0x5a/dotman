"""`dotman prune`: delete what doctor reports as unowned or unusable.

That is local override and state folders no configured repo owns, and the
corrupt or orphaned Sync Bases of configured repos.
"""

from __future__ import annotations

import errno
import os
import shutil
import stat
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
    owned_paths = [
        *(config_root / "repos" / repo.name for repo in config.ordered_repos),
        *(state_root / "repos" / repo.state_key for repo in config.ordered_repos),
    ]
    kinds: tuple[tuple[Literal["local_override", "state"], Path], ...] = (
        ("local_override", config_root / "repos"),
        ("state", state_root / "repos"),
    )
    try:
        seen, in_use = _owned_identities(owned_paths)
        orphans: list[OrphanFolder] = []
        for kind, repos_dir in kinds:
            if not repos_dir.is_dir():
                continue
            for entry in sorted(repos_dir.iterdir()):
                status = entry.lstat()
                identity = (status.st_dev, status.st_ino)
                if identity in seen:
                    continue
                if stat.S_ISDIR(status.st_mode):
                    if identity in in_use:
                        continue
                elif not stat.S_ISLNK(status.st_mode) or _links_to_a_file(entry):
                    continue
                seen.add(identity)
                orphans.append(OrphanFolder(kind, entry))
    except OSError as exc:
        raise PruneError(f"cannot list repo folders: {_os_error_text(exc)}") from exc
    return tuple(orphans)


def _owned_identities(owned_paths: list[Path]) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """The owned entries, and every directory the repos reach their folders through.

    Entries compare by `lstat` (device, inode), never by name: one entry can
    have several names (both XDG homes as one directory; repo `Main` and folder
    `main` on a case-insensitive filesystem). A link is its own entry, so a link
    to a repo's folder or to an orphan stays distinct from it.

    An owned folder can be a link into another folder under `repos/`, even a
    nested one (`main -> archive/main`). Deleting any directory on the way to
    its real location deletes the repo's files, so all of them are in use.
    """
    owned: set[tuple[int, int]] = set()
    in_use: set[tuple[int, int]] = set()
    for path in owned_paths:
        try:
            entry = path.lstat()
        except FileNotFoundError:
            continue
        owned.add((entry.st_dev, entry.st_ino))
        try:
            # os.path.realpath, not Path.resolve: Python 3.12 raises RuntimeError for a link loop.
            real = Path(os.path.realpath(path, strict=True))
        except OSError as exc:
            # A dangling or looping link leads nowhere.
            if exc.errno in (errno.ENOENT, errno.ELOOP):
                continue
            raise
        for folder in (real, *real.parents):
            status = folder.stat()
            in_use.add((status.st_dev, status.st_ino))
    return owned, in_use


def _links_to_a_file(link: Path) -> bool:
    # A link to a regular file is not a repo folder. Any other link (to a
    # directory, dangling, or into an unreadable folder) is one, and unlinking
    # it never touches its target.
    try:
        return stat.S_ISREG(link.stat().st_mode)
    except OSError:
        return False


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


def _os_error_text(exc: OSError) -> str:
    location = "" if exc.filename is None else f"{terminal_safe_line(str(exc.filename))}: "
    return f"{location}{exc.strerror or exc}"


def _delete_folder(folder: Path) -> None:
    # lstat, so a link is never followed: its target may be a backup.
    try:
        mode = folder.lstat().st_mode
    except FileNotFoundError:
        # Gone since the plan, e.g. during the prompt.
        return
    if stat.S_ISDIR(mode):
        shutil.rmtree(folder)
    else:
        folder.unlink()
