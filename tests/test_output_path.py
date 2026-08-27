"""`_resolve_output_path` -- path building and the create_dirs switch.

The `create_dirs=False` tests are the core guarantee of --dry-run: the
path must be computed identically, but nothing may touch the filesystem.
"""

import os

import pytest

from grist_backup.api import DownloadError
from grist_backup.cli import _resolve_output_path

TS = "FIXED"


def resolve(**kwargs):
    """Call the function under test with sensible defaults."""
    params = {
        "doc_name": "Budget",
        "subdir_parts": [],
        "output_arg": None,
        "backup_dir": None,
        "compress": True,
        "force_directory": False,
        "timestamp_format": TS,
    }
    params.update(kwargs)
    return _resolve_output_path(
        params.pop("doc_name"),
        params.pop("subdir_parts"),
        params.pop("output_arg"),
        params.pop("backup_dir"),
        **params,
    )


def test_backup_dir_with_subdirs(tmp_path):
    path = resolve(backup_dir=tmp_path, subdir_parts=["Acme", "Finance"])
    assert path == tmp_path / "Acme" / "Finance" / "Budget_FIXED.grist.xz"


def test_create_dirs_true_creates_the_tree(tmp_path):
    resolve(backup_dir=tmp_path / "backups", subdir_parts=["Acme", "Finance"])
    assert (tmp_path / "backups" / "Acme" / "Finance").is_dir()


def test_create_dirs_false_writes_nothing(tmp_path):
    """The dry-run guarantee: same path, empty filesystem."""
    root = tmp_path / "backups"
    path = resolve(backup_dir=root, subdir_parts=["Acme", "Finance"], create_dirs=False)
    assert path == root / "Acme" / "Finance" / "Budget_FIXED.grist.xz"
    assert not root.exists()
    assert list(tmp_path.rglob("*")) == []


def test_create_dirs_false_matches_create_dirs_true(tmp_path):
    """Both modes must agree on the path -- only the side effect differs."""
    args = {"subdir_parts": ["Acme", "Finance"], "timestamp_format": TS}
    dry = resolve(backup_dir=tmp_path / "a", create_dirs=False, **args)
    real = resolve(backup_dir=tmp_path / "a", create_dirs=True, **args)
    assert dry == real


def test_output_arg_existing_directory_applies_subdirs(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    path = resolve(output_arg=str(out), subdir_parts=["Acme"])
    assert path == out / "Acme" / "Budget_FIXED.grist.xz"


def test_output_arg_as_explicit_filename_ignores_subdirs(tmp_path):
    target = tmp_path / "custom.grist"
    path = resolve(output_arg=str(target), subdir_parts=["Acme"])
    assert path == target


def test_output_arg_missing_dir_is_a_directory_when_forced(tmp_path):
    out = tmp_path / "nope"
    path = resolve(
        output_arg=str(out),
        subdir_parts=["Acme"],
        force_directory=True,
        create_dirs=False,
    )
    assert path == out / "Acme" / "Budget_FIXED.grist.xz"
    assert not out.exists()


def test_uncompressed_extension(tmp_path):
    path = resolve(backup_dir=tmp_path, compress=False)
    assert path.name == "Budget_FIXED.grist"


def test_falls_back_to_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = resolve(backup_dir=None, create_dirs=False)
    assert path == tmp_path / "Budget_FIXED.grist.xz"


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root writes to a read-only directory anyway",
)
@pytest.mark.parametrize("via", ["backup_dir", "output_arg"])
def test_unwritable_destination_raises_download_error(tmp_path, via):
    """The tree is built here, before download_document ever runs, so this
    is the layer that must turn an unwritable destination into a counted
    failure rather than a traceback."""
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    kwargs = (
        {"backup_dir": locked}
        if via == "backup_dir"
        else {"output_arg": str(locked), "force_directory": True}
    )
    with pytest.raises(DownloadError) as exc:
        resolve(subdir_parts=["Acme"], **kwargs)
    assert str(exc.value).startswith(f"Cannot write to {locked / 'Acme'}:")
