"""Oxidized Git integration — read-only access to the config-backup repository.

Oxidized writes one file per device (named by the device's Oxidized name, which is
expected to match its NetBox name) and creates a commit whenever a backup changes.
This module *consumes* that repository — we clone/pull it into a local working copy
and read three things:

    * the latest configuration for a device (working-tree file),
    * the per-device commit history (git log restricted to that file),
    * the diff between any two commits of that file.

We never write to the repo and we never touch a device. GitPython is used for all
Git access; the `git` binary must be present (it is installed in the backend image).

The source (`OXIDIZED_GIT_URL`) may be a remote URL *or* a local path (including a
bare `*.git` repo) — GitPython clones from either transparently.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from git import Repo
from git.exc import GitCommandError, InvalidGitRepositoryError, NoSuchPathError

from app.core.config import settings

logger = logging.getLogger("nsmp.oxidized")


def sha256_text(text: str) -> str:
    """Stable content fingerprint used to detect whether a config actually changed."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


@dataclass
class CommitInfo:
    """A single commit touching a device's config file."""

    sha: str
    committed_at: datetime
    author: str | None
    message: str | None
    diff_summary: str | None = None


class OxidizedRepo:
    """A thin, read-only wrapper over the Oxidized Git backup repository."""

    def __init__(
        self,
        source: str,
        branch: str = "master",
        work_dir: str = "/data/oxidized-cache",
        timeout: int | None = None,
    ):
        self.source = source
        self.branch = branch
        self.work_dir = work_dir
        # Clone/fetch against an unreachable remote otherwise blocks forever, holding
        # the worker. GitPython kills the child process once this elapses.
        self.timeout = timeout if timeout is not None else settings.oxidized_git_timeout
        self._repo: Repo | None = None
        # basename/relpath (lower-cased) -> repo-relative path. Built lazily.
        self._index: dict[str, str] | None = None

    # ------------------------------------------------------------------ #
    # Repository lifecycle
    # ------------------------------------------------------------------ #
    def sync(self) -> OxidizedRepo:
        """Ensure a fresh local working copy: clone on first use, else fetch + pull.

        Falls back to a clean re-clone if the local copy is corrupt or the pull fails
        (e.g. history was rewritten). Blocking Git I/O — call from a worker thread.
        """
        if not self.source:
            raise RuntimeError("OXIDIZED_GIT_URL is not configured")
        try:
            repo = Repo(self.work_dir)
        except (InvalidGitRepositoryError, NoSuchPathError):
            repo = self._clone()
        except PermissionError:
            # A cache written by a different uid (e.g. left over from before the
            # container switched to a non-root user) is unreadable, not invalid.
            logger.warning("oxidized cache at %s is not readable; re-cloning", self.work_dir)
            repo = self._clone()
        else:
            try:
                repo.remotes.origin.fetch(prune=True, kill_after_timeout=self.timeout)
                repo.git.checkout(self.branch)
                repo.remotes.origin.pull(self.branch, kill_after_timeout=self.timeout)
            except GitCommandError as exc:
                logger.warning("oxidized pull failed (%s); re-cloning %s", exc, self.work_dir)
                repo = self._reclone()
        self._repo = repo
        self._index = None
        logger.info("oxidized repo ready at %s (branch=%s)", self.work_dir, self.branch)
        return self

    def open_local(self) -> OxidizedRepo:
        """Open the existing working copy WITHOUT any network access (for read-only API calls)."""
        try:
            self._repo = Repo(self.work_dir)
        except (InvalidGitRepositoryError, NoSuchPathError) as exc:
            raise RuntimeError(
                f"Oxidized repo not initialized at {self.work_dir}; run a sync first"
            ) from exc
        self._index = None
        return self

    def _clear_work_dir(self) -> None:
        """Empty the working directory in place, leaving the directory itself.

        The contents are emptied rather than the directory removed because work_dir is
        normally a container volume mount point — unlinking it fails with EBUSY. Doing
        this before every clone also lets the reader recover from a cache left by a
        different uid or a half-finished checkout, instead of failing with
        "destination path already exists". The directory holds only a disposable clone;
        the Oxidized repository itself is the source of truth and is never touched.
        """
        root = Path(self.work_dir)
        if not root.is_dir():
            root.mkdir(parents=True, exist_ok=True)
            return
        for child in root.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

    def _clone(self) -> Repo:
        Path(self.work_dir).parent.mkdir(parents=True, exist_ok=True)
        self._clear_work_dir()
        try:
            return Repo.clone_from(
                self.source, self.work_dir, branch=self.branch, kill_after_timeout=self.timeout
            )
        except GitCommandError as exc:
            # Requested branch may not exist under that name (master vs main) — take the default.
            logger.warning(
                "clone of branch %s failed (%s); cloning default branch", self.branch, exc
            )
            self._clear_work_dir()
            return Repo.clone_from(self.source, self.work_dir, kill_after_timeout=self.timeout)

    def _reclone(self) -> Repo:
        return self._clone()

    def _work_tree(self) -> Path:
        """Root of the checked-out working tree.

        `working_tree_dir` is None for a bare repository. The reader always clones a
        working copy, so that means the cache is not what we expect — say so plainly
        rather than failing later inside Path().
        """
        work_tree = self._require_repo().working_tree_dir
        if work_tree is None:
            raise RuntimeError(
                f"Oxidized cache at {self.work_dir} has no working tree (bare repository)"
            )
        return Path(work_tree)

    def _require_repo(self) -> Repo:
        """Return the opened repository, or explain that one was never opened.

        Previously an `assert`, which `python -O` strips — the failure then surfaced
        as an AttributeError on None far from the cause. Callers must have run
        `sync()` or `open_local()` first.
        """
        if self._repo is None:
            raise RuntimeError("Oxidized repository is not open; call sync() or open_local() first")
        return self._repo

    # ------------------------------------------------------------------ #
    # Device -> file resolution
    # ------------------------------------------------------------------ #
    def _build_index(self) -> None:
        root = self._work_tree()
        index: dict[str, str] = {}
        for p in root.rglob("*"):
            if not p.is_file() or ".git" in p.parts:
                continue
            rel = str(p.relative_to(root))
            # Prefer the first hit; exact relpath and bare basename are both resolvable.
            index.setdefault(rel.lower(), rel)
            index.setdefault(p.name.lower(), rel)
        self._index = index

    def resolve_file(self, device_name: str) -> str | None:
        """Map a device name to its repo-relative config path (case-insensitive).

        Handles both a flat layout (`<repo>/r1`) and Oxidized group sub-directories
        (`<repo>/group/r1`) by also matching on the bare file name.
        """
        if self._index is None:
            self._build_index()
        index = self._index or {}
        name = device_name.strip()
        for key in (name.lower(), Path(name).name.lower()):
            hit = index.get(key)
            if hit:
                return hit
        return None

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #
    def read_latest(self, relpath: str) -> str:
        """Return the current (HEAD) contents of a config file."""
        full = self._work_tree() / relpath
        return full.read_text(encoding="utf-8", errors="replace")

    def latest_commit(self, relpath: str) -> CommitInfo | None:
        """Return the most recent commit that touched this file, if any."""
        for c in self.history(relpath, limit=1):
            return c
        return None

    def history(self, relpath: str, limit: int = 100) -> list[CommitInfo]:
        """Return commits touching this file, newest first."""
        repo = self._require_repo()
        out: list[CommitInfo] = []
        for c in repo.iter_commits(paths=relpath, max_count=limit):
            author = None
            if c.author and c.author.name:
                author = f"{c.author.name} <{c.author.email}>" if c.author.email else c.author.name
            # GitPython types `message` as str | bytes; normalise before it reaches the DB.
            raw_message = c.message or ""
            if isinstance(raw_message, bytes):
                raw_message = raw_message.decode("utf-8", "replace")
            message = raw_message.strip() or None
            out.append(
                CommitInfo(
                    sha=c.hexsha,
                    committed_at=datetime.fromtimestamp(c.committed_date, tz=UTC),
                    author=author,
                    message=message,
                    diff_summary=self._shortstat(c, relpath),
                )
            )
        return out

    def diff(self, relpath: str, from_sha: str, to_sha: str) -> str:
        """Unified diff of a file between two commits (empty string if identical)."""
        return self._require_repo().git.diff(from_sha, to_sha, "--", relpath)

    def _shortstat(self, commit, relpath: str) -> str | None:
        """`git diff --shortstat` for one file vs its first parent (None for a root commit)."""
        if not commit.parents:
            return None
        try:
            out = (
                self._require_repo()
                .git.diff(commit.parents[0].hexsha, commit.hexsha, "--shortstat", "--", relpath)
                .strip()
            )
            return out or None
        except GitCommandError:
            return None
