"""Grist API client for downloading documents and fetching metadata."""

import contextlib
import json
import logging
import lzma
import os
import shutil
import tempfile
import urllib.error
import urllib.request
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

CHUNK_SIZE = 8192
TIMEOUT = 60
METADATA_TIMEOUT = 15


@dataclass
class DocMetadata:
    """Metadata about a Grist document fetched from the API.

    Any field may be None if the metadata could not be retrieved.
    """

    name: str | None = None
    workspace_name: str | None = None
    team_name: str | None = None


class DownloadError(Exception):
    """Raised when a document download fails."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def fetch_doc_metadata(server: str, api_key: str, doc_id: str) -> DocMetadata:
    """Fetch document metadata via GET /api/docs/{docId}.

    Returns a DocMetadata with all-None fields on any failure.
    Never raises — logs a warning on error.
    """
    url = f"{server}/api/docs/{doc_id}"
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {api_key}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=METADATA_TIMEOUT) as response:
            if response.status != 200:
                logger.warning(
                    "Metadata fetch for %s returned HTTP %d", doc_id, response.status
                )
                return DocMetadata()
            payload = response.read()
    except urllib.error.HTTPError as exc:
        logger.warning("Metadata fetch for %s failed: HTTP %d", doc_id, exc.code)
        return DocMetadata()
    except urllib.error.URLError as exc:
        logger.warning("Metadata fetch for %s failed: %s", doc_id, exc.reason)
        return DocMetadata()

    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        logger.warning("Metadata for %s: invalid JSON (%s)", doc_id, exc)
        return DocMetadata()

    workspace = data.get("workspace") or {}
    org = workspace.get("org") or {}
    return DocMetadata(
        name=data.get("name"),
        workspace_name=workspace.get("name"),
        team_name=org.get("name"),
    )


def download_document(
    server: str,
    api_key: str,
    doc_id: str,
    output_path: Path,
    *,
    no_history: bool = False,
    compress: bool = True,
) -> None:
    """Download a Grist document as a .grist SQLite file.

    Streams the response to disk. When `compress` is True, pipes the stream
    through lzma (xz) compression on the fly. Writes to a temporary file
    first, then renames on success. Cleans up partial files on failure.
    """
    url = f"{server}/api/docs/{doc_id}/download"
    if no_history:
        url += "?nohistory=true"

    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {api_key}"}
    )

    output_dir = output_path.parent
    output_dir.mkdir(parents=True, exist_ok=True)

    tmp_fd, tmp_path_str = tempfile.mkstemp(
        suffix=output_path.suffix + ".tmp", dir=output_dir
    )
    tmp_path = Path(tmp_path_str)

    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            status = response.status
            if status != 200:
                body = response.read(512).decode("utf-8", errors="replace")
                msg = f"HTTP {status} from {url}: {body}"
                raise DownloadError(msg, status=status)

            total_in = 0
            with ExitStack() as stack:
                raw_out = stack.enter_context(os.fdopen(tmp_fd, "wb"))
                out = (
                    stack.enter_context(lzma.open(raw_out, "wb"))
                    if compress
                    else raw_out
                )
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    out.write(chunk)
                    total_in += len(chunk)

        shutil.move(str(tmp_path), str(output_path))
        size = output_path.stat().st_size
        if compress:
            ratio = (1 - size / total_in) * 100 if total_in else 0
            logger.info(
                "Downloaded %s (%d -> %d bytes, %.1f%% saved)",
                output_path.name,
                total_in,
                size,
                ratio,
            )
        else:
            logger.info("Downloaded %s (%d bytes)", output_path.name, size)

    except urllib.error.HTTPError as exc:
        body = exc.read(512).decode("utf-8", errors="replace")
        _cleanup(tmp_path)
        msg = f"HTTP {exc.code} from {url}: {body}"
        raise DownloadError(msg, status=exc.code) from exc

    except urllib.error.URLError as exc:
        _cleanup(tmp_path)
        msg = f"Connection error for {url}: {exc.reason}"
        raise DownloadError(msg) from exc

    except Exception:
        _cleanup(tmp_path)
        raise


def _cleanup(path: Path) -> None:
    """Remove a temporary file, ignoring errors."""
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
