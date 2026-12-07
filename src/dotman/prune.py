"""`dotman prune`: delete the leftovers dotman created that no configured repo uses.

That is orphan state folders and the corrupt or orphaned Sync Bases of
configured repos. Doctor also reports orphan local override folders, but prune
never deletes them: they hold the user's own vars, and dotman cannot tell a
removed repo from a renamed one, whose folder should move instead.
"""

from __future__ import annotations

import errno
import shutil
import stat
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from dotman.config import default_config_root, validate_repo_name
from dotman.errors import UsageError
from dotman.models import ManagerConfig
from dotman.operation_lock import OperationLock
from dotman.printable import terminal_safe_line
from dotman.sync_base_inspection import UnusableBases, collect_unusable_sync_bases, discard_unusable_sync_bases
from dotman.sync_base_store import BASES_DIRECTORY_NAME, LAYOUT_FILE_NAME, LOCK_FILE_NAME
from dotman.tracking import TRACKED_PACKAGES_FILE_NAME

# Everything dotman writes into a repo's state folder. A folder holding anything
# else is not dotman's alone, so prune leaves it.
STATE_FOLDER_ENTRY_NAMES = frozenset({TRACKED_PACKAGES_FILE_NAME, LAYOUT_FILE_NAME, LOCK_FILE_NAME, BASES_DIRECTORY_NAME})


class PruneError(ValueError):
    """A repo folder that could not be listed or deleted: a runtime failure (exit 1)."""


@dataclass(frozen=True)
class PrunePlan:
    folders: tuple[Path, ...]
    sync_bases: tuple[UnusableBases, ...]

    @property
    def empty(self) -> bool:
        return not self.folders and not self.sync_bases


def orphan_state_folders(config: ManagerConfig, *, config_root: Path, state_root: Path) -> tuple[Path, ...]:
    """State folders that dotman created and no configured repo uses.

    Judged against this config only: a second config sharing the state root
    makes the other config's repos look orphaned.
    """
    try:
        claimed = _state_folders(config, state_root)
        if _one_repos_dir(config_root, state_root):
            # An empty local override folder would otherwise pass for dotman state.
            claimed += _local_override_folders(config, config_root)
        return tuple(
            folder for folder in _unclaimed_folders(state_root / "repos", claimed) if _holds_only_dotman_state(folder)
        )
    except OSError as exc:
        raise PruneError(f"cannot list repo folders: {_os_error_text(exc)}") from exc


def orphan_local_override_folders(config: ManagerConfig, *, config_root: Path, state_root: Path) -> tuple[Path, ...]:
    """Local override folders, named like a repo, that no configured repo uses. Doctor only."""
    try:
        claimed = _local_override_folders(config, config_root)
        shared = _one_repos_dir(config_root, state_root)
        if shared:
            claimed += _state_folders(config, state_root)
        return tuple(
            folder
            for folder in _unclaimed_folders(config_root / "repos", claimed)
            # In a shared `repos/`, a folder of dotman state alone is the state side's to report.
            if _is_repo_name(folder.name) and not (shared and _holds_only_dotman_state(folder))
        )
    except OSError as exc:
        raise PruneError(f"cannot list repo folders: {_os_error_text(exc)}") from exc


def plan_prune(context) -> PrunePlan:
    return PrunePlan(
        folders=orphan_state_folders(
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
            # rmtree refuses a link, so a folder swapped for one during the prompt stops prune.
            shutil.rmtree(folder)
        except FileNotFoundError:
            # Gone since the plan, e.g. during the prompt.
            continue
        except OSError as exc:
            raise PruneError(f"cannot delete repo folder: {_os_error_text(exc)}; prune stopped there") from exc
    return discard_unusable_sync_bases(context, plan.sync_bases)


def _state_folders(config: ManagerConfig, state_root: Path) -> list[Path]:
    return [state_root / "repos" / repo.state_key for repo in config.ordered_repos]


def _local_override_folders(config: ManagerConfig, config_root: Path) -> list[Path]:
    return [config_root / "repos" / repo.name for repo in config.ordered_repos]


def _one_repos_dir(config_root: Path, state_root: Path) -> bool:
    """Whether both XDG homes put `repos/` in one directory, which then holds both kinds of folder."""
    identity = _target_identity(config_root / "repos")
    return identity is not None and identity == _target_identity(state_root / "repos")


def _unclaimed_folders(repos_dir: Path, claimed_paths: Iterable[Path]) -> list[Path]:
    """Real directories in repos_dir that no claimed path leads to.

    Compared by device and inode, not by name: on a case-insensitive filesystem
    `repos/Main` leads to the folder `main`, and a claimed path can be a link, or
    a chain of links, to another folder here. A link is never a candidate:
    dotman never creates one.
    """
    in_use = {identity for path in claimed_paths if (identity := _target_identity(path)) is not None}
    try:
        entries = sorted(repos_dir.iterdir())
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return []
        raise
    folders: list[Path] = []
    for entry in entries:
        status = entry.lstat()
        if stat.S_ISDIR(status.st_mode) and (status.st_dev, status.st_ino) not in in_use:
            folders.append(entry)
    return folders


def _target_identity(path: Path) -> tuple[int, int] | None:
    """The directory entry path leads to, following links as dotman does when it opens it."""
    try:
        status = path.stat()
    except OSError as exc:
        # A path that leads nowhere claims nothing.
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            return None
        raise
    return (status.st_dev, status.st_ino)


def _holds_only_dotman_state(folder: Path) -> bool:
    return all(child.name in STATE_FOLDER_ENTRY_NAMES for child in folder.iterdir())


def _is_repo_name(name: str) -> bool:
    try:
        validate_repo_name(name)
    except UsageError:
        return False
    return True


def _os_error_text(exc: OSError) -> str:
    location = "" if exc.filename is None else f"{terminal_safe_line(str(exc.filename))}: "
    return f"{location}{exc.strerror or exc}"
