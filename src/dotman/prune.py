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

from dotman.config import default_config_root, validate_repo_name, validate_state_key
from dotman.errors import UsageError
from dotman.models import ManagerConfig
from dotman.operation_lock import OperationLock
from dotman.printable import terminal_safe_line
from dotman.sync_base_inspection import UnusableBases, collect_unusable_sync_bases, discard_unusable_sync_bases


# Linux's limit too: past this many links, a path is a loop (ELOOP).
MAX_LINKS_PER_PATH = 40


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

    Entries compare by `lstat` (device, inode), never by name: one entry can
    have several names (both XDG homes as one directory; repo `Main` and folder
    `main` on a case-insensitive filesystem). A link is its own entry, so a link
    to a repo's folder or to an orphan stays distinct from it.

    Judged against this config only: a second config sharing the state root
    makes the other config's repos look orphaned.
    """
    repos = config.ordered_repos
    repo_folders = [
        *(config_root / "repos" / repo.name for repo in repos),
        *(state_root / "repos" / repo.state_key for repo in repos),
    ]
    kinds: tuple[tuple[Literal["local_override", "state"], Path], ...] = (
        ("local_override", config_root / "repos"),
        ("state", state_root / "repos"),
    )
    try:
        # What a configured repo uses: its checkout, its folders, and what they hold
        # (`local.toml` and `tracked-packages.toml` may be links into another folder).
        used_paths = [
            *(repo.declared_path for repo in repos),
            *(path for folder in repo_folders for path in (folder, *_children(folder))),
        ]
        seen = set().union(*(_entries_on_the_way(path) for path in used_paths))
        orphans: list[OrphanFolder] = []
        for kind, repos_dir in kinds:
            if not repos_dir.is_dir():
                continue
            for entry in sorted(repos_dir.iterdir()):
                if not _dotman_could_name(kind, entry.name):
                    continue
                status = entry.lstat()
                identity = (status.st_dev, status.st_ino)
                if identity in seen:
                    continue
                if not stat.S_ISDIR(status.st_mode) and (not stat.S_ISLNK(status.st_mode) or _links_to_a_file(entry)):
                    continue
                seen.add(identity)
                orphans.append(OrphanFolder(kind, entry))
    except OSError as exc:
        raise PruneError(f"cannot list repo folders: {_os_error_text(exc)}") from exc
    return tuple(orphans)


def _dotman_could_name(kind: Literal["local_override", "state"], name: str) -> bool:
    """Whether dotman could have made a folder with this name on this side of `repos/`.

    Hidden entries belong to other tools: a git backup rooted at `repos/` keeps
    its `.git` there, and Syncthing its `.stversions`.
    """
    if name.startswith("."):
        return False
    try:
        if kind == "local_override":
            validate_repo_name(name)
            return True
        # validate_state_key strips; a padded name is not one it returns.
        return validate_state_key(name, repo_name=name) == name
    except UsageError:
        return False


def _children(folder: Path) -> list[Path]:
    try:
        return list(folder.iterdir())
    except OSError as exc:
        # A missing folder, a file, or a link loop holds nothing.
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            return []
        raise


def _entries_on_the_way(path: Path) -> set[tuple[int, int]]:
    """Every entry a path passes through: each folder, each link, and the target.

    A repo's folder can be a link through other links and folders under
    `repos/` (`main -> current -> actual_main`, `main -> archive/main`,
    `main -> wrapper/sub/../../actual_main`). Deleting any entry on the way cuts
    the repo off from its files, so the path is walked one entry at a time, as
    the kernel resolves it, instead of jumping to its real path. A path that
    leads nowhere keeps what it passed through.
    """
    absolute = path.absolute()
    # Holds no link, so its parent is what `..` names.
    folder = Path(absolute.anchor)
    remaining = list(absolute.parts[1:])
    entries: set[tuple[int, int]] = set()
    links_followed = 0
    while remaining:
        part = remaining.pop(0)
        # `folder / ".."`, not `folder.parent`: like the kernel, taking `..` needs search permission on folder.
        candidate = folder / part
        try:
            status = candidate.lstat()
        except (FileNotFoundError, NotADirectoryError):
            break
        entries.add((status.st_dev, status.st_ino))
        if stat.S_ISLNK(status.st_mode):
            links_followed += 1
            if links_followed > MAX_LINKS_PER_PATH:
                break
            target = Path(os.readlink(candidate))
            if target.is_absolute():
                folder = Path(target.anchor)
                remaining = [*target.parts[1:], *remaining]
            else:
                remaining = [*target.parts, *remaining]
        elif stat.S_ISDIR(status.st_mode):
            folder = folder.parent if part == ".." else candidate
        else:
            # A file ends the path; anything after it leads nowhere.
            break
    return entries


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
