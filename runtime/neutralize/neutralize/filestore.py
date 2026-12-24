# SPDX-License-Identifier: Apache-2.0
"""On-disk filestore PHI attachment scrubbing."""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .hashing import generate_run_salt, placeholder_blob
from .rules import ASSET_MIMETYPES, ASSET_RES_MODELS


def _write_bytes_replace(path: Path, data: bytes) -> None:
    """Replace file contents even when the blob is mode 0444 (Community filestore).

    Community writes attachment blobs as ``-r--r--r--``. In-place
    ``Path.write_bytes`` then raises ``PermissionError`` for non-root uid 1000.
    Writing a temp file in the same directory and ``os.replace``-ing works
    because directory write permission (not file mode) governs unlink/rename.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=".scrub-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, path)
        try:
            os.chmod(path, 0o644)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@dataclass
class FilestoreScrubResult:
    """Machine-readable report for audit evidence."""

    mode: str
    dry_run: bool
    filestore_root: str
    files_scanned: int = 0
    files_would_scrub: int = 0
    files_scrubbed: int = 0
    files_preserved: int = 0
    attachments_updated: int = 0
    sample_paths: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _iter_filestore_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    files: list[Path] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if name.startswith("."):
                continue
            files.append(Path(dirpath) / name)
    return files


def _rel(root: Path, path: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def _is_asset_attachment(row: dict[str, Any]) -> bool:
    res_model = row.get("res_model")
    if res_model in ASSET_RES_MODELS:
        # Null/empty res_model alone is not enough — require asset-like mimetype or url.
        if res_model in (None, ""):
            mimetype = (row.get("mimetype") or "").lower()
            name = (row.get("name") or "").lower()
            url = (row.get("url") or "").lower()
            if mimetype in ASSET_MIMETYPES:
                return True
            if name.endswith((".js", ".css", ".scss", ".svg", ".woff", ".woff2", ".ttf", ".map")):
                return True
            if url.startswith("/web/") or "/web/assets/" in url:
                return True
            return False
        return True
    mimetype = (row.get("mimetype") or "").lower()
    if mimetype in ASSET_MIMETYPES:
        return True
    return False


def _store_fname_to_path(root: Path, store_fname: str | None) -> Path | None:
    if not store_fname:
        return None
    # Community store_fname is typically "<db>/ab/abcdef..." or "ab/abcdef..."
    candidate = root / store_fname
    if candidate.exists():
        return candidate
    # Also try relative to each db subdirectory.
    if root.exists():
        for child in root.iterdir():
            if child.is_dir():
                alt = child / store_fname
                if alt.exists():
                    return alt
                # store_fname may already include db name
    return candidate if store_fname else None


def _load_attachments(database_url: str) -> list[dict[str, Any]]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "psycopg is required to load ir_attachment metadata. "
            "Install with: pip install 'psycopg[binary]>=3.1'"
        ) from exc

    rows: list[dict[str, Any]] = []
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT column_name FROM information_schema.columns
                 WHERE table_schema = 'public' AND table_name = 'ir_attachment'
                """
            )
            cols = {r["column_name"] if isinstance(r, dict) else r[0] for r in cur.fetchall()}
            if not cols:
                return []
            wanted = [
                c
                for c in (
                    "id",
                    "name",
                    "res_model",
                    "res_id",
                    "store_fname",
                    "checksum",
                    "file_size",
                    "mimetype",
                    "url",
                    "type",
                )
                if c in cols
            ]
            cur.execute(f"SELECT {', '.join(wanted)} FROM ir_attachment")
            for row in cur.fetchall():
                rows.append(dict(row))
    return rows


def _update_attachment_row(
    database_url: str,
    attachment_id: int,
    *,
    checksum: str,
    file_size: int,
    store_fname: str | None,
) -> None:
    import psycopg

    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT column_name FROM information_schema.columns
                 WHERE table_schema='public' AND table_name='ir_attachment'
                """
            )
            cols = {r[0] for r in cur.fetchall()}
            sets = []
            params: list[Any] = []
            if "checksum" in cols:
                sets.append("checksum = %s")
                params.append(checksum)
            if "file_size" in cols:
                sets.append("file_size = %s")
                params.append(file_size)
            if "store_fname" in cols and store_fname is not None:
                sets.append("store_fname = %s")
                params.append(store_fname)
            if "db_datas" in cols:
                sets.append("db_datas = NULL")
            if not sets:
                return
            params.append(attachment_id)
            cur.execute(
                f"UPDATE ir_attachment SET {', '.join(sets)} WHERE id = %s",
                params,
            )
        conn.commit()


def scrub_filestore(
    filestore_root: str | Path,
    *,
    dry_run: bool = True,
    max_sample_paths: int = 25,
    database_url: str | None = None,
    attachments: Iterable[dict[str, Any]] | None = None,
    run_salt: str | None = None,
    preserve_unreferenced_assets: bool = True,
) -> FilestoreScrubResult:
    """
    Inventory and scrub PHI-bearing attachment binaries under the filestore root.

    Community layouts typically look like::

        /var/lib/erp/filestore/<db_name>/XX/YYYY...

    Behavior:
    - Static web assets / icons / theme bundles (by ``res_model`` / mimetype) are preserved.
    - Business-record attachments and orphans are replaced with a tiny deterministic
      placeholder blob (or reported in dry-run).
    - When ``database_url`` is provided, ``ir_attachment`` checksum/file_size/store_fname
      are updated so the ERP renders without broken links.
    """
    root = Path(filestore_root)
    salt = run_salt or generate_run_salt()
    notes: list[str] = [
        "SQL neutralization alone is insufficient — always run filestore scrubbing.",
        "Placeholder blobs are deterministic for a given run salt and path key.",
    ]

    files = _iter_filestore_files(root)
    attachment_rows: list[dict[str, Any]]
    if attachments is not None:
        attachment_rows = list(attachments)
    elif database_url:
        attachment_rows = _load_attachments(database_url)
    else:
        attachment_rows = []
        notes.append(
            "No ir_attachment metadata supplied — treating all on-disk files as "
            "scrub candidates except hidden/dotfiles."
        )

    # Map store_fname / absolute paths that must be preserved.
    preserve_paths: set[str] = set()
    scrub_attachments: list[dict[str, Any]] = []
    for row in attachment_rows:
        store = row.get("store_fname")
        path = _store_fname_to_path(root, store) if store else None
        rel = _rel(root, path) if path else (store or "")
        if _is_asset_attachment(row):
            if rel:
                preserve_paths.add(rel)
                # Also preserve basename key
                if store:
                    preserve_paths.add(store)
            continue
        scrub_attachments.append(row)

    would_scrub: list[Path] = []
    preserved = 0
    for path in files:
        rel = _rel(root, path)
        # Preserve if explicitly marked as asset path.
        if rel in preserve_paths or any(rel.endswith(p) for p in preserve_paths if p):
            preserved += 1
            continue
        # If we have attachment metadata, only scrub paths tied to scrub candidates
        # plus orphans (files not referenced by any attachment).
        if attachment_rows:
            referenced = False
            is_scrub_target = False
            for row in attachment_rows:
                store = row.get("store_fname") or ""
                if store and (rel == store or rel.endswith(store) or store.endswith(rel)):
                    referenced = True
                    if row in scrub_attachments or not _is_asset_attachment(row):
                        is_scrub_target = True
                    break
            if referenced and not is_scrub_target:
                preserved += 1
                continue
            if not referenced and preserve_unreferenced_assets:
                # Orphans are scrubbed — they may contain PHI from deleted records.
                pass
        would_scrub.append(path)

    sample = [_rel(root, p) for p in would_scrub[:max_sample_paths]]
    scrubbed = 0
    attachments_updated = 0

    if dry_run:
        notes.append("Dry-run: no files deleted or replaced.")
        return FilestoreScrubResult(
            mode="filestore",
            dry_run=True,
            filestore_root=str(root),
            files_scanned=len(files),
            files_would_scrub=len(would_scrub),
            files_scrubbed=0,
            files_preserved=preserved,
            attachments_updated=0,
            sample_paths=sample,
            notes=notes,
        )

    # Apply: replace binaries with placeholder; update DB metadata when possible.
    path_to_meta: dict[str, dict[str, Any]] = {}
    for row in scrub_attachments:
        store = row.get("store_fname")
        if not store:
            continue
        path = _store_fname_to_path(root, store)
        if path is not None:
            path_to_meta[_rel(root, path)] = row

    for path in would_scrub:
        rel = _rel(root, path)
        blob = placeholder_blob(salt, rel)
        _write_bytes_replace(path, blob)
        scrubbed += 1
        meta = path_to_meta.get(rel)
        if meta and database_url and meta.get("id") is not None:
            _update_attachment_row(
                database_url,
                int(meta["id"]),
                checksum=_sha1(blob),
                file_size=len(blob),
                store_fname=meta.get("store_fname"),
            )
            attachments_updated += 1

    # Also update attachment rows whose store_fname file was missing (unlink metadata cleanly).
    if database_url:
        for row in scrub_attachments:
            store = row.get("store_fname")
            path = _store_fname_to_path(root, store) if store else None
            if path is None or not path.exists():
                # Create placeholder at expected location when store_fname is known.
                if store:
                    dest = root / store
                    blob = placeholder_blob(salt, store)
                    _write_bytes_replace(dest, blob)
                    scrubbed += 1
                    if row.get("id") is not None:
                        _update_attachment_row(
                            database_url,
                            int(row["id"]),
                            checksum=_sha1(blob),
                            file_size=len(blob),
                            store_fname=store,
                        )
                        attachments_updated += 1

    notes.append("Apply: PHI-bearing binaries replaced with deterministic placeholders.")
    return FilestoreScrubResult(
        mode="filestore",
        dry_run=False,
        filestore_root=str(root),
        files_scanned=len(files),
        files_would_scrub=len(would_scrub),
        files_scrubbed=scrubbed,
        files_preserved=preserved,
        attachments_updated=attachments_updated,
        sample_paths=sample,
        notes=notes,
    )
