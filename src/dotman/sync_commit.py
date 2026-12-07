"""Commit Work: commit the repository sources a run wrote, when pre-approved."""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from string import Formatter
from typing import Iterator, Literal, Sequence

from dotman.command_runtime import (
    ArgvCommand, CommandRequest, CommandRuntime, first_output_line, raise_for_command_interruption,
)
from dotman.errors import UsageError
from dotman.models import ResolvedSyncTarget, package_ref_text, target_ref_text
COMMIT_MESSAGE_FIELDS = ("operation", "count", "summary", "packages", "repo")


class CommitFailed(RuntimeError):
    pass


@dataclass(frozen=True)
class GitWorkTree:
    # The dotman repo path as configured, not git's top level: source paths keep
    # this spelling, while git spells the top level canonically, so a different
    # case on a case-insensitive file system or a symlinked ancestor would
    # make the two never match.
    root: Path
    # None on a detached HEAD.
    branch: str | None
    # `root` relative to the top level, as git spells it: "" or "sub/".
    prefix: str


@dataclass(frozen=True)
class RepositoryCommit:
    repo: str
    status: Literal["committed", "no-changes", "skipped", "failed", "interrupted"]
    commit: str | None = None
    message: str | None = None
    error: str | None = None


def _template_fields(template: str) -> Iterator[str]:
    # A format spec may nest fields, as in {summary:{width}}.
    for _, field, spec, _ in Formatter().parse(template):
        if field is not None:
            yield field
            yield from _template_fields(spec or "")


def validate_commit_message_template(template: object) -> str:
    if not isinstance(template, str) or not template.strip():
        raise UsageError("config git.commit_message must be a non-empty string")
    try:
        fields = list(_template_fields(template))
    except ValueError as exc:
        raise UsageError(f"config git.commit_message is not a valid template: {exc}") from exc
    for field in fields:
        if field not in COMMIT_MESSAGE_FIELDS:
            allowed = ", ".join(f"{{{name}}}" for name in COMMIT_MESSAGE_FIELDS)
            raise UsageError(f"config git.commit_message uses unknown placeholder {{{field}}}; use {allowed}")
    # Names alone miss bad format specs, conversions and nested fields, which
    # would otherwise fail only after a run had written its sources.
    try:
        template.format(operation="sync", count=1, summary="sync main:app.unit", packages="main:app", repo="main")
    except (ValueError, LookupError, AttributeError, TypeError) as exc:
        raise UsageError(f"config git.commit_message is not a valid template: {exc}") from exc
    return template


def render_commit_message(
    template: str, *, operation: str, repo: str, targets: Sequence[ResolvedSyncTarget],
) -> str:
    # Directory children commit under their target; a message counts targets.
    unique = tuple(dict.fromkeys(replace(target, child_path=None) for target in targets))
    packages = sorted({package_ref_text(package_id=target.package_id, bound_profile=target.bound_profile)
                       for target in unique})
    # Name the narrowest scope that covers the change, so one-line logs stay informative.
    if len(unique) == 1:
        target = unique[0]
        scope = target_ref_text(package_id=target.package_id, target_name=target.target_name,
                                bound_profile=target.bound_profile)
    elif len(packages) == 1:
        scope = f"{packages[0]} ({len(unique)} targets)"
    else:
        scope = f"{len(unique)} targets in {len(packages)} packages"
    return template.format(operation=operation, count=len(unique), summary=f"{operation} {scope}",
                           packages="\n".join(packages), repo=repo)


def probe_work_tree(path: Path, runtime: CommandRuntime) -> GitWorkTree | None:
    """The git work tree containing `path`, or None when git cannot commit there."""
    try:
        # The top level proves `path` is in a work tree: `--show-prefix` alone succeeds in a bare repo.
        top = runtime.run(_git_request(path, "rev-parse", "--show-toplevel", "--show-prefix"))
        raise_for_command_interruption(top)
        if top.exit_code != 0:
            return None
        branch = runtime.run(_git_request(path, "branch", "--show-current"))
    except InterruptedError:
        # Cancellation is an OSError too, but it must stop the operation.
        raise
    except OSError:
        # No git executable: there is nothing to offer.
        return None
    raise_for_command_interruption(branch)
    # Unstripped: the prefix line is empty at the top level, and a directory name may end in a space.
    prefix = _git_text(top.stdout).split("\n")[1]
    return GitWorkTree(path, _git_text(branch.stdout).strip() or None if branch.exit_code == 0 else None, prefix)


def committable_paths(tree: GitWorkTree, paths: Sequence[Path], runtime: CommandRuntime) -> tuple[Path, ...]:
    """The `paths` with changes a commit would record, decided before anything is staged.

    Like `git add -A`, git status leaves out untracked sources git ignores: they
    are kept out of history on purpose. It also leaves out unchanged sources and
    deleted sources git never tracked, so the message can describe exactly these.

    git matches the names by exact case, so a source spelled in another case
    than on disk would look unchanged; it fails the commit instead.
    """
    for path in paths:
        if (on_disk := _case_variant_on_disk(tree.root, path)) is not None:
            raise CommitFailed(f"{path.relative_to(tree.root)} is spelled {on_disk} on disk; "
                               "use that spelling in its configuration")
    _staged, changed = _changes_to_record(tree, paths, runtime)
    changed_paths = [tree.root / name for name in changed]
    # A directory source covers the changed files below it.
    covered = set(changed_paths).union(*(path.parents for path in changed_paths))
    return tuple(path for path in dict.fromkeys(paths) if path in covered)


def _case_variant_on_disk(root: Path, path: Path) -> Path | None:
    """`path` relative to `root` as spelled on disk, when that differs in letter case.

    The disk cannot tell past a deleted component or a directory one may enter
    but not list; a difference found above that point still counts.
    """
    configured = path.relative_to(root).parts
    directory, spelled = root, []
    for part in configured:
        if not os.path.lexists(directory / part):
            break
        try:
            names = os.listdir(directory)
        except OSError:
            break
        if part not in names:
            # Only a case-insensitive file system opens a name its directory does not list.
            on_disk = next((name for name in names if _folded(name) == _folded(part)), None)
            if on_disk is None:
                break
            # A difference only in Unicode normalization is not one of case; git on macOS absorbs it.
            if _normalized(on_disk) != _normalized(part):
                part = on_disk
        spelled.append(part)
        directory /= part
    on_disk = Path(*spelled, *configured[len(spelled):])
    return on_disk if on_disk.parts != configured else None


def _normalized(name: str) -> str:
    return unicodedata.normalize("NFC", name)


def _folded(name: str) -> str:
    return _normalized(name).casefold()


def commit_sources(tree: GitWorkTree, paths: Sequence[Path], message: str, runtime: CommandRuntime) -> str | None:
    """Commit exactly `paths` from `committable_paths`; unrelated staged or unstaged work stays as it was.

    Returns the short commit hash, or None when the paths match HEAD.
    """
    to_stage, recorded = _changes_to_record(tree, paths, runtime)
    # Each git call needs names: an empty pathspec means the whole work tree.
    if not recorded:
        return None
    if to_stage:
        # `git add` refuses any path under an ignored directory, even a file git
        # tracks there; --force lets it through. The names come from git status,
        # which leaves out ignored untracked files, so nothing ignored is added.
        _git(runtime, tree.root, "add", "-A", "--force", "--", *to_stage)
    if runtime.run(_git_request(tree.root, "diff", "--cached", "--quiet", "--", *recorded)).exit_code == 0:
        return None
    # Pathspec commit (`--only`) leaves other staged changes in the index.
    _git(runtime, tree.root, "commit", "--quiet", "--file=-", "--", *recorded, message=message)
    return _git(runtime, tree.root, "rev-parse", "--short", "HEAD").strip()


def _changes_to_record(
    tree: GitWorkTree, paths: Sequence[Path], runtime: CommandRuntime,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The changed files under `paths` that need staging, and all the files a commit records,
    named relative to `tree.root`.

    git status leaves out ignored untracked files. A staged deletion whose file
    is still on disk, with no untracked entry beside it, is one too: the user ran
    `git rm --cached` on an ignored file. The commit names files, not `paths`,
    because `git commit --only` would re-add that file from disk.

    A nested git repository is another repository's content: git status lists it
    as one directory entry (trailing slash) where `git add` fails or records a
    gitlink, so it is left out like an ignored source.
    """
    # Pathspecs relative to `tree.root` reach git without dotman's spelling of the directories above it.
    status = _git(runtime, tree.root, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all",
                  "--", *(str(path.relative_to(tree.root)) for path in paths))
    # Each -z entry is "XY <path>", relative to the top level.
    named = [(entry[0], entry[3:]) for entry in status.split("\0") if entry and not entry.endswith("/")]
    # The pathspecs confine git status to `tree.root`; an entry elsewhere means
    # git and dotman disagree about where the repo is, and committing the rest
    # would leave that file out unseen.
    if stray := next((name for _, name in named if not name.startswith(tree.prefix)), None):
        raise CommitFailed(f"git status reported '{stray}' outside '{tree.prefix}'")
    entries = [(index_status, name.removeprefix(tree.prefix)) for index_status, name in named]
    to_stage = tuple(dict.fromkeys(name for index_status, name in entries if index_status != "D"))
    # A staged deletion is already in the index; it needs recording, not staging.
    staged_deletions = tuple(name for index_status, name in entries
                             if index_status == "D" and not os.path.lexists(tree.root / name))
    return to_stage, to_stage + staged_deletions


def _git_request(cwd: Path, *args: str, message: str | None = None) -> CommandRequest:
    # Source paths are file names, not patterns: `star*` must not also commit `start`.
    return CommandRequest(ArgvCommand(("git", "--literal-pathspecs", *args)), cwd=cwd,
                          input=message.encode() if message is not None else None)


def _git(runtime: CommandRuntime, cwd: Path, *args: str, message: str | None = None) -> str:
    result = runtime.run(_git_request(cwd, *args, message=message))
    raise_for_command_interruption(result)
    stdout = _git_text(result.stdout)
    if result.exit_code != 0:
        detail = first_output_line(_git_text(result.stderr), stdout) or f"exited with status {result.exit_code}"
        raise CommitFailed(f"git {args[0]} failed: {detail}")
    return stdout


def _git_text(output: bytes) -> str:
    # git prints names as raw bytes, and they need not be UTF-8. Decoding them
    # the way Python decodes file names keeps every byte: a name passed back to
    # git, or used as a path, is the same file, and output escapes it like any
    # other text from outside dotman.
    return os.fsdecode(output)
