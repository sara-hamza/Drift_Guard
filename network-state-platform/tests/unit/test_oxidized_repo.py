"""Unit tests for the Oxidized Git integration (backend/app/integrations/oxidized.py).

These build a real throwaway Git repository that mimics Oxidized's output — one file
per device, a commit per config change, including a device in a group sub-directory —
then drive OxidizedRepo through its clone → resolve → read → history → diff paths.

No database, no network, no running Oxidized required.
"""

import sys
from pathlib import Path

import pytest
from git import Actor, Repo

# Make `app...` importable when running pytest from the repo root.
BACKEND = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.integrations.oxidized import OxidizedRepo, sha256_text  # noqa: E402

AUTHOR = Actor("Oxidized", "oxidized@lab.local")

R1_V1 = "hostname r1\ninterface ethernet-1/1\n    ipv4 10.0.0.1/30\n"
R1_V2 = "hostname r1\ninterface ethernet-1/1\n    ipv4 10.0.0.2/30\n"
R2_V1 = "hostname r2\ninterface ethernet-1/1\n    ipv4 10.0.0.5/30\n"
CORE_V1 = "hostname CORE01\nntp server 10.0.0.1\n"


@pytest.fixture()
def origin(tmp_path: Path) -> Path:
    """A bare-ish Oxidized-style repo with a couple of devices and two commits on r1."""
    src = tmp_path / "oxidized-origin"
    repo = Repo.init(src, initial_branch="main")

    # Commit 1: r1, r2, and a grouped device group/CORE01
    (src / "r1").write_text(R1_V1)
    (src / "r2").write_text(R2_V1)
    (src / "group").mkdir()
    (src / "group" / "CORE01").write_text(CORE_V1)
    repo.index.add(["r1", "r2", "group/CORE01"])
    repo.index.commit("initial backup", author=AUTHOR, committer=AUTHOR)

    # Commit 2: r1 interface IP changes (this is the drift we'll later detect)
    (src / "r1").write_text(R1_V2)
    repo.index.add(["r1"])
    repo.index.commit("r1: interface ip change", author=AUTHOR, committer=AUTHOR)
    return src


@pytest.fixture()
def reader(origin: Path, tmp_path: Path) -> OxidizedRepo:
    """OxidizedRepo cloned from the fixture origin into a separate work dir."""
    work = tmp_path / "cache"
    return OxidizedRepo(str(origin), branch="main", work_dir=str(work)).sync()


def test_clone_creates_working_copy(reader: OxidizedRepo, tmp_path: Path):
    assert (tmp_path / "cache" / "r1").is_file()


def test_resolve_flat_and_grouped(reader: OxidizedRepo):
    assert reader.resolve_file("r1") == "r1"
    assert reader.resolve_file("r2") == "r2"
    # Grouped device resolved by bare name, case-insensitively.
    assert reader.resolve_file("core01") == "group/CORE01"
    assert reader.resolve_file("does-not-exist") is None


def test_read_latest_returns_head_content(reader: OxidizedRepo):
    text = reader.read_latest("r1")
    assert "10.0.0.2/30" in text  # v2 is HEAD
    assert "10.0.0.1/30" not in text
    assert sha256_text(text) == sha256_text(R1_V2)


def test_history_newest_first_with_messages(reader: OxidizedRepo):
    hist = reader.history("r1")
    assert len(hist) == 2
    assert hist[0].message == "r1: interface ip change"
    assert hist[1].message == "initial backup"
    assert hist[0].committed_at >= hist[1].committed_at
    assert "Oxidized" in (hist[0].author or "")
    # The changing commit has a shortstat; the root commit has none.
    assert hist[0].diff_summary and "changed" in hist[0].diff_summary
    assert hist[1].diff_summary is None


def test_history_single_commit_file(reader: OxidizedRepo):
    hist = reader.history("r2")
    assert len(hist) == 1
    assert hist[0].message == "initial backup"


def test_latest_commit_matches_history_head(reader: OxidizedRepo):
    assert reader.latest_commit("r1").sha == reader.history("r1")[0].sha


def test_diff_between_commits(reader: OxidizedRepo):
    hist = reader.history("r1")
    old_sha, new_sha = hist[1].sha, hist[0].sha
    diff = reader.diff("r1", old_sha, new_sha)
    assert "-" in diff and "+" in diff
    assert "10.0.0.1/30" in diff  # removed line
    assert "10.0.0.2/30" in diff  # added line


def test_idempotent_resync(reader: OxidizedRepo):
    """A second sync against unchanged origin still yields the same HEAD content."""
    reader.sync()
    assert "10.0.0.2/30" in reader.read_latest("r1")


def test_open_local_without_sync(origin: Path, tmp_path: Path):
    """open_local() on an un-cloned dir raises; after a sync it works offline."""
    work = tmp_path / "cache2"
    r = OxidizedRepo(str(origin), branch="main", work_dir=str(work))
    with pytest.raises(RuntimeError):
        r.open_local()
    r.sync()
    assert OxidizedRepo(str(origin), branch="main", work_dir=str(work)).open_local()


def test_clone_recovers_from_non_empty_work_dir(origin: Path, tmp_path: Path):
    """A cache left behind by a previous run must not block the clone.

    Git refuses to clone into a non-empty directory ("destination path already
    exists"). In containers the work dir is a volume that survives restarts and may
    hold a checkout written by a different uid, so the reader clears it first.
    """
    work = tmp_path / "cache"
    work.mkdir()
    (work / "leftover.txt").write_text("stale")
    (work / "subdir").mkdir()
    (work / "subdir" / "nested").write_text("also stale")

    reader = OxidizedRepo(str(origin), branch="main", work_dir=str(work)).sync()

    assert not (work / "leftover.txt").exists()
    assert not (work / "subdir").exists()
    assert reader.read_latest("r1") == R1_V2


def test_clear_work_dir_keeps_the_directory_itself(origin: Path, tmp_path: Path):
    """The work dir is a mount point in production; it must be emptied, not removed."""
    work = tmp_path / "cache"
    work.mkdir()
    (work / "stale").write_text("x")
    inode_before = work.stat().st_ino

    OxidizedRepo(str(origin), branch="main", work_dir=str(work))._clear_work_dir()

    assert work.is_dir()
    assert work.stat().st_ino == inode_before  # same directory, not recreated
    assert list(work.iterdir()) == []
