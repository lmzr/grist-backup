"""`download_document` and `_cleanup`.

This is the code that writes to disk, so the invariant that matters most
is the one checked by `assert_clean`: after any failure, no temporary file
is left behind and no partial target exists.
"""

import lzma
import os
import shutil

import pytest

from grist_backup import api
from grist_backup.api import TIMEOUT, DownloadError, _cleanup, download_document
from tests.conftest import (
    API_KEY,
    DOC_ID,
    SERVER,
    FakeResponse,
    url_error,
)

CONTENT = b"SQLite format 3\x00" + b"payload" * 500


@pytest.fixture
def target(tmp_path):
    """Destination two levels deep, as the team/workspace layout produces.

    Nothing on this path exists yet: creating it is download_document's job.
    """
    return tmp_path / "out" / "Acme" / "Budget.grist.xz"


def assert_clean(target):
    """No target, and no temporary file left in the destination directory."""
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


def download(target, **kwargs):
    return download_document(
        server=SERVER, api_key=API_KEY, doc_id=DOC_ID, output_path=target, **kwargs
    )


# --- nominal --------------------------------------------------------------


def test_compressed_roundtrip(fake_urlopen, target):
    fake_urlopen(FakeResponse(CONTENT))
    download(target)
    with lzma.open(target, "rb") as fh:
        assert fh.read() == CONTENT


def test_uncompressed_writes_raw_bytes(fake_urlopen, target):
    fake_urlopen(FakeResponse(CONTENT))
    download(target, compress=False)
    assert target.read_bytes() == CONTENT


def test_creates_the_destination_directory(fake_urlopen, target):
    fake_urlopen(FakeResponse(CONTENT))
    download(target)
    assert target.parent.is_dir()


def test_leaves_no_temporary_file_behind(fake_urlopen, target):
    fake_urlopen(FakeResponse(CONTENT))
    download(target)
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def test_temp_file_lives_next_to_the_target(fake_urlopen, target):
    """Same directory as the destination, so the final move is a rename.

    mkstemp runs before urlopen, so the responder sees the temp file.
    """
    during = []

    def _watch(_request):
        during.append([p.name for p in target.parent.iterdir()])
        return FakeResponse(CONTENT)

    fake_urlopen(_watch)
    download(target)
    assert len(during[0]) == 1
    assert during[0][0].endswith(".xz.tmp")


def test_request_shape(fake_urlopen, target):
    calls = fake_urlopen(FakeResponse(CONTENT))
    download(target)
    assert calls[0].url == f"{SERVER}/api/docs/{DOC_ID}/download"
    assert calls[0].authorization == f"Bearer {API_KEY}"
    assert calls[0].timeout == TIMEOUT


def test_no_history_adds_the_query_parameter(fake_urlopen, target):
    calls = fake_urlopen(FakeResponse(CONTENT))
    download(target, no_history=True)
    assert calls[0].url.endswith("/download?nohistory=true")


def test_empty_body_produces_a_file(fake_urlopen, target):
    """A 200 with no body is accepted and reported as a download."""
    fake_urlopen(FakeResponse(b""))
    download(target, compress=False)
    assert target.read_bytes() == b""


def test_overwrites_an_existing_target(fake_urlopen, target):
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous backup")
    fake_urlopen(FakeResponse(CONTENT))
    download(target, compress=False)
    assert target.read_bytes() == CONTENT


def test_logs_the_compression_ratio(fake_urlopen, target, caplog):
    caplog.set_level("INFO", logger="grist_backup.api")
    fake_urlopen(FakeResponse(CONTENT))
    download(target)
    size = target.stat().st_size
    ratio = (1 - size / len(CONTENT)) * 100
    assert f"({len(CONTENT)} -> {size} bytes, {ratio:.1f}% saved)" in caplog.text


def test_logs_plain_size_without_compression(fake_urlopen, target, caplog):
    caplog.set_level("INFO", logger="grist_backup.api")
    fake_urlopen(FakeResponse(CONTENT))
    download(target, compress=False)
    assert f"Downloaded {target.name} ({len(CONTENT)} bytes)" in caplog.text


# --- failure paths --------------------------------------------------------


def test_non_200_raises_and_cleans_up(fake_urlopen, target):
    """204 rather than an error code: urlopen raises HTTPError on 4xx/5xx,
    so this defensive branch is only reachable for a non-200 success."""
    fake_urlopen(FakeResponse(b"Z" * 1000, status=204))
    with pytest.raises(DownloadError) as exc:
        download(target)
    assert exc.value.status == 204
    assert str(exc.value) == (
        f"HTTP 204 from {SERVER}/api/docs/{DOC_ID}/download: {'Z' * 512}"
    )
    assert_clean(target)


def test_http_error_raises_and_cleans_up(fake_urlopen, target, http_error):
    fake_urlopen(http_error(code=404, body=b"not found"))
    with pytest.raises(DownloadError) as exc:
        download(target)
    assert exc.value.status == 404
    assert str(exc.value) == (
        f"HTTP 404 from {SERVER}/api/docs/{DOC_ID}/download: not found"
    )
    assert_clean(target)


def test_url_error_raises_without_status_and_cleans_up(fake_urlopen, target):
    fake_urlopen(url_error("connection refused"))
    with pytest.raises(DownloadError) as exc:
        download(target)
    assert exc.value.status is None
    assert str(exc.value) == (
        f"Connection error for {SERVER}/api/docs/{DOC_ID}/download: connection refused"
    )
    assert_clean(target)


def test_read_failure_cleans_up_and_propagates(fake_urlopen, target):
    class Exploding(FakeResponse):
        def read(self, size=-1):
            raise OSError("disk went away")

    fake_urlopen(Exploding(CONTENT))
    with pytest.raises(OSError, match="disk went away"):
        download(target)
    assert_clean(target)


def test_read_timeout_raises_download_error(fake_urlopen, target):
    """A stalled server, not a local disk failure -- so it becomes a
    DownloadError instead of propagating like the OSError above."""

    class Stalling(FakeResponse):
        def read(self, size=-1):
            raise TimeoutError("timed out")

    fake_urlopen(Stalling(CONTENT))
    with pytest.raises(DownloadError) as exc:
        download(target)
    assert exc.value.status is None
    assert str(exc.value) == (
        f"Connection error for {SERVER}/api/docs/{DOC_ID}/download: timed out"
    )
    assert_clean(target)


def test_connection_reset_raises_download_error(fake_urlopen, target):
    """The server drops the connection mid-transfer: one failed document,
    not a traceback that aborts every remaining account."""

    class Dropping(FakeResponse):
        def read(self, size=-1):
            raise ConnectionResetError("connection reset by peer")

    fake_urlopen(Dropping(CONTENT))
    with pytest.raises(DownloadError) as exc:
        download(target)
    assert exc.value.status is None
    assert "connection reset by peer" in str(exc.value)
    assert_clean(target)


def test_move_failure_cleans_up_and_propagates(fake_urlopen, target, monkeypatch):
    def _boom(src, dst):
        raise OSError("cross-device link")

    monkeypatch.setattr(shutil, "move", _boom)
    fake_urlopen(FakeResponse(CONTENT))
    with pytest.raises(OSError, match="cross-device link"):
        download(target)
    assert_clean(target)


def test_directory_is_created_even_when_the_request_fails(fake_urlopen, target):
    """Consigned as-is: a failed run still leaves the empty tree behind."""
    fake_urlopen(url_error())
    with pytest.raises(DownloadError):
        download(target)
    assert target.parent.is_dir()


def open_fd_count():
    """Number of open file descriptors, or None if the OS does not expose it.

    mkstemp hands back a bare integer descriptor that no Python object
    owns, so a leak is never reclaimed by the garbage collector and never
    raises ResourceWarning -- counting is the only way to see it.
    """
    for path in ("/proc/self/fd", "/dev/fd"):
        if os.path.isdir(path):
            return len(os.listdir(path))
    return None


def test_no_file_descriptor_leak_on_failure(fake_urlopen, target):
    before = open_fd_count()
    if before is None:
        pytest.skip("no way to enumerate file descriptors on this platform")
    fake_urlopen(url_error())
    with pytest.raises(DownloadError):
        download(target)
    assert open_fd_count() - before == 0


# --- _cleanup -------------------------------------------------------------


def test_cleanup_removes_the_file(tmp_path):
    victim = tmp_path / "leftover.tmp"
    victim.write_bytes(b"x")
    _cleanup(victim)
    assert not victim.exists()


def test_cleanup_tolerates_a_missing_file(tmp_path):
    _cleanup(tmp_path / "never-existed.tmp")


def test_cleanup_swallows_os_errors(tmp_path):
    """A directory cannot be unlinked; the OSError must not escape."""
    _cleanup(tmp_path)
    assert tmp_path.is_dir()


def test_chunk_size_constant_drives_the_reads(fake_urlopen, target):
    sizes = []

    class Counting(FakeResponse):
        def read(self, size=-1):
            sizes.append(size)
            return super().read(size)

    fake_urlopen(Counting(b"a" * (api.CHUNK_SIZE * 2 + 10)))
    download(target, compress=False)
    assert api.CHUNK_SIZE == 8192
    assert sizes[0] == api.CHUNK_SIZE
    assert len(sizes) == 4  # two full chunks, the remainder, then the empty read


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root writes to a read-only directory anyway",
)
def test_unwritable_directory_raises_download_error(fake_urlopen, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    fake_urlopen(FakeResponse(CONTENT))
    with pytest.raises(DownloadError):
        download(locked / "Budget.grist.xz")
