"""Grist API client for downloading documents and fetching metadata."""

import contextlib
import http.client
import json
import logging
import lzma
import os
import shutil
import tempfile
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Container
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from grist_backup.config import DiscoverEntry, DocRef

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


class DiscoveryError(Exception):
    """Raised when listing documents via the API fails."""


def _as_dict(value: object) -> dict:
    """A JSON object, or an empty one -- for the paths that must not raise."""
    return value if isinstance(value, dict) else {}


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
    except (OSError, http.client.HTTPException) as exc:
        # urlopen only wraps the connect phase in a URLError; a read timeout
        # or a reset connection surfaces as a bare OSError, and a truncated
        # body as an HTTPException, which is not even one.
        logger.warning("Metadata fetch for %s failed: %s", doc_id, exc)
        return DocMetadata()

    try:
        data = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("Metadata for %s: invalid JSON (%s)", doc_id, exc)
        return DocMetadata()

    if not isinstance(data, dict):
        logger.warning(
            "Metadata for %s: expected a JSON object, got %s",
            doc_id,
            type(data).__name__,
        )
        return DocMetadata()

    workspace = _as_dict(data.get("workspace"))
    org = _as_dict(workspace.get("org"))
    return DocMetadata(
        name=data.get("name"),
        workspace_name=workspace.get("name"),
        team_name=org.get("name"),
    )


def _get_json(server: str, api_key: str, path: str) -> object:
    """Internal helper for GET requests returning JSON. Raises DiscoveryError."""
    url = f"{server}{path}"
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {api_key}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=METADATA_TIMEOUT) as response:
            if response.status != 200:
                msg = f"HTTP {response.status} from {url}"
                raise DiscoveryError(msg)
            payload = response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read(512).decode("utf-8", errors="replace")
        msg = f"HTTP {exc.code} from {url}: {body}"
        raise DiscoveryError(msg) from exc
    except urllib.error.URLError as exc:
        msg = f"Connection error for {url}: {exc.reason}"
        raise DiscoveryError(msg) from exc
    except (OSError, http.client.HTTPException) as exc:
        # A read failure is an OSError, or not even that -- see above.
        msg = f"Connection error for {url}: {exc}"
        raise DiscoveryError(msg) from exc

    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        # json.loads decodes the bytes first, so a bad byte raises
        # UnicodeDecodeError -- a ValueError, but not a JSONDecodeError.
        msg = f"Invalid JSON from {url}: {exc}"
        raise DiscoveryError(msg) from exc


def _require_object(item: object, what: str) -> dict:
    """Return a JSON object, or raise DiscoveryError describing what failed."""
    if not isinstance(item, dict):
        msg = (
            f"Unexpected {what} in the API response: "
            f"expected an object, got {type(item).__name__}"
        )
        raise DiscoveryError(msg)
    return item


def _require_hashable(value: object, what: str) -> object:
    """Return a value fit to key a dict, or raise DiscoveryError.

    `_require_object` proves an element is an object and says nothing about
    its values: a JSON array reaching `orgs_by_id[org_id]` would raise a bare
    TypeError, which no caller catches.
    """
    if isinstance(value, (dict, list)):
        msg = (
            f"Unexpected {what} in the API response: "
            f"expected a scalar, got {type(value).__name__}"
        )
        raise DiscoveryError(msg)
    return value


def _in_filter(name: object, allowed: Container[str] | None) -> bool:
    """Is `name` listed in a scope filter? Tolerates a malformed name.

    A filter entry is always a string, so a name of any other type matches
    nothing -- and an unhashable one would make a bare `in` test raise
    TypeError instead of simply not matching.
    """
    return allowed is not None and isinstance(name, str) and name in allowed


def _team_labels(orgs: dict[int, dict], used: set[int]) -> dict[int, str | None]:
    """Map org id to the team name to display, disambiguating homonyms.

    Only the orgs listed in `used` -- those that actually contributed a
    document, necessarily a subset of `orgs` -- take part, so an org filtered
    down to nothing (a support-only org, say) never forces a suffix onto its
    homonym. When several orgs do share a name, every one of them is suffixed
    with its domain, or with its id when the API reports no domain.

    Consequence to know: since only contributing orgs are counted, a team's
    label depends on the rest of the run. A homonym team appearing (or losing
    its last document) moves the backups of the other one to a different
    directory.
    """
    names = Counter(
        name
        for org_id in used
        if isinstance(name := orgs[org_id].get("name"), str) and name
    )
    duplicated = {name for name, count in names.items() if count > 1}

    labels: dict[int, str | None] = {}
    for org_id in used:
        org = orgs[org_id]
        name = org.get("name")
        if isinstance(name, str) and name in duplicated:
            name = f"{name} ({org.get('domain') or org_id})"
        labels[org_id] = name
    return labels


def fetch_account_docs(
    server: str,
    api_key: str,
    scope: list[DiscoverEntry] | None = None,
) -> list[tuple[DocRef, DocMetadata]]:
    """List all documents accessible to the API key, with metadata hints.

    Enumerates orgs (teams) via GET /api/orgs, then their workspaces via
    GET /api/orgs/{orgId}/workspaces. When `scope` is None, returns every
    accessible doc. When `scope` is provided, each entry restricts results
    to the given team (and optionally to specific workspaces within it).

    Workspaces flagged `isSupportWorkspace` are always skipped: they hold the
    read-only sample documents Grist shares with every account, and the Grist
    web UI hides them too.

    Returns a list of (DocRef, DocMetadata) pairs; metadata is pre-populated
    with team_name, workspace_name, and name from the API — allowing callers
    to skip per-doc metadata fetches. When two teams contributing documents
    share a name, both team_name values are suffixed to keep them apart; the
    scope filter still matches on the raw name. Raises DiscoveryError on
    failure.
    """
    orgs_raw = _get_json(server, api_key, "/api/orgs")
    if not isinstance(orgs_raw, list):
        msg = "Unexpected response shape from /api/orgs: not a list"
        raise DiscoveryError(msg)

    # Map team name (case-sensitive) to list of workspace filters (or None
    # meaning whole team). If scope is None, every team included.
    if scope is None:
        team_filter: dict[str, list[str] | None] | None = None
    else:
        team_filter = {entry.team: entry.workspaces for entry in scope}

    orgs_by_id: dict[int, dict] = {}
    collected: list[tuple[DocRef, DocMetadata, int]] = []
    for org in orgs_raw:
        org = _require_object(org, "team entry")
        org_id = _require_hashable(org.get("id"), "team id")
        org_name = org.get("name")
        if org_id is None:
            continue
        if team_filter is not None and not _in_filter(org_name, team_filter):
            continue
        orgs_by_id[org_id] = org

        ws_filter: list[str] | None = (
            team_filter[org_name] if team_filter is not None else None
        )
        ws_filter_set = set(ws_filter) if ws_filter is not None else None

        ws_raw = _get_json(server, api_key, f"/api/orgs/{org_id}/workspaces")
        if not isinstance(ws_raw, list):
            msg = (
                f"Unexpected response shape from /api/orgs/{org_id}/workspaces:"
                " not a list"
            )
            raise DiscoveryError(msg)

        for ws in ws_raw:
            ws = _require_object(ws, "workspace entry")
            ws_name = ws.get("name")
            if ws.get("isSupportWorkspace"):
                # Grist shares its sample docs with every account through a
                # read-only "support" workspace the web UI hides. Skip it
                # before the scope filter so it can never be selected at all
                # -- but say so out loud when the config asked for it by name,
                # otherwise the run ends on an unexplained "no docs found".
                if _in_filter(ws_name, ws_filter_set):
                    logger.warning(
                        "Workspace %r of team %r is a Grist support workspace"
                        " (read-only samples) and is never backed up, despite"
                        " being listed in discover",
                        ws_name,
                        org_name,
                    )
                else:
                    logger.debug(
                        "Skipping support workspace %r in team %r", ws_name, org_name
                    )
                continue
            if ws_filter_set is not None and not _in_filter(ws_name, ws_filter_set):
                continue
            docs_raw = ws.get("docs")
            if docs_raw is None:
                docs_raw = []
            if not isinstance(docs_raw, list):
                msg = (
                    f"Unexpected 'docs' for workspace {ws_name!r}: "
                    f"expected a list, got {type(docs_raw).__name__}"
                )
                raise DiscoveryError(msg)

            for doc in docs_raw:
                doc = _require_object(doc, "document entry")
                doc_id = doc.get("id")
                if not doc_id:
                    continue
                doc_name = doc.get("name")
                collected.append(
                    (
                        DocRef(id=doc_id, name=None),
                        DocMetadata(
                            name=doc_name,
                            workspace_name=ws_name,
                            team_name=org_name,
                        ),
                        org_id,
                    )
                )

    labels = _team_labels(orgs_by_id, {org_id for _, _, org_id in collected})
    for _, metadata, org_id in collected:
        metadata.team_name = labels[org_id]
    return [(ref, metadata) for ref, metadata, _ in collected]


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
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_path_str = tempfile.mkstemp(
            suffix=output_path.suffix + ".tmp", dir=output_dir
        )
    except OSError as exc:
        # Outside the try below on purpose: nothing has been created yet, so
        # there is nothing to clean up -- but the caller only catches
        # DownloadError, so an unwritable destination must arrive as one.
        msg = f"Cannot write to {output_dir}: {exc}"
        raise DownloadError(msg) from exc
    tmp_path = Path(tmp_path_str)

    try:
        # The descriptor is adopted first, so unwinding the stack closes it
        # whatever the exit path -- an early failure used to leak it.
        with ExitStack() as stack:
            raw_out = stack.enter_context(os.fdopen(tmp_fd, "wb"))
            response = stack.enter_context(
                urllib.request.urlopen(request, timeout=TIMEOUT)
            )
            status = response.status
            if status != 200:
                body = response.read(512).decode("utf-8", errors="replace")
                msg = f"HTTP {status} from {url}: {body}"
                raise DownloadError(msg, status=status)

            out = stack.enter_context(lzma.open(raw_out, "wb")) if compress else raw_out
            total_in = 0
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

    except (TimeoutError, ConnectionError, http.client.HTTPException) as exc:
        # A stalled server, a reset connection, a truncated body: the read
        # failures worth translating. Narrow on purpose -- any other OSError
        # from the read loop or the final move is a local disk failure and
        # keeps propagating untranslated.
        _cleanup(tmp_path)
        msg = f"Connection error for {url}: {exc}"
        raise DownloadError(msg) from exc

    except Exception:
        _cleanup(tmp_path)
        raise


def _cleanup(path: Path) -> None:
    """Remove a temporary file, ignoring errors."""
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
