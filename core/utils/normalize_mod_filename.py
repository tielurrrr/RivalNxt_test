from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, Any, Optional

from core.utils.mod_filename import parse_mod_filename, nexus_filename_candidates
from core.nexus.nexus_api import get_mod_files, get_mod_by_md5
import hashlib

def build_canonical_filename(
    mod_name: str,
    mod_id: int,
    version: str,
    uploaded_timestamp: int,
    ext: str
) -> str:
    """
    Build the canonical Nexus filename for a mod file.
    Convention: {name}-{modId}-{version}-{timestamp}.{ext}
    """
    safe_name = mod_name.lower()
    safe_name = re.sub(r'[^a-z0-9]+', '-', safe_name)
    safe_name = re.sub(r'^-|-$', '', safe_name)
    suffix = f".{ext}" if ext else ""
    return f"{safe_name}-{mod_id}-{version}-{uploaded_timestamp}{suffix}"


def normalize_mod_filename(
    file_path: Path | str,
    game_domain: str,
    *,
    api_key: str,
    db_conn,
    known_mod_id: Optional[int] = None
) -> Dict[str, Any]:
    """
    Attempt to normalize a mod file's name by verifying its contents against the Nexus API.
    If a match is found (either via parsing the name or via a known override), 
    the file is renamed to the canonical format.
    
    Returns a dict with:
      - backendModId: int | None
      - renamed: bool
      - canonical_path: Path | None
      - needsManualModId: bool
      - version: str | None
      - file_md5: str | None  (only computed for non-conforming files)
    """
    path = Path(file_path).resolve()
    if not path.exists():
        return {"backendModId": None, "renamed": False, "canonical_path": None, "needsManualModId": True, "version": None, "file_md5": None}

    ext = path.suffix.lstrip('.')
    file_size = path.stat().st_size
    
    # 1. Collect candidate mod IDs, most trustworthy first:
    #    an explicitly known ID, a user override, then every plausible split of
    #    the filename. A filename can hold several numbers (skin names like
    #    "2099"), so the first parse alone is not trusted when the API can check.
    name, parsed_mod_id, version = parse_mod_filename(path.name)
    candidates: list[int] = []
    versions: dict[int, str] = {}
    names: dict[int, str] = {}

    def _add(mid, nm=None, ver=None):
        if mid is None:
            return
        try:
            mid = int(mid)
        except (TypeError, ValueError):
            return
        if mid not in candidates:
            candidates.append(mid)
            if nm:
                names[mid] = nm
            if ver:
                versions[mid] = ver

    _add(known_mod_id)
    try:
        cur = db_conn.cursor()
        override_row = cur.execute(
            "SELECT nexus_mod_id FROM mod_id_overrides WHERE local_path = ?",
            (path.name,)
        ).fetchone()
        if override_row:
            _add(override_row[0])
    except Exception:
        pass
    for c_name, c_id, c_ver in nexus_filename_candidates(path.name):
        _add(c_id, c_name, c_ver)
    _add(parsed_mod_id, name, version)

    computed_md5: Optional[str] = None

    def _md5() -> str:
        nonlocal computed_md5
        if computed_md5 is None:
            # Stream in 1 MiB chunks so multi-GB archives don't load into RAM.
            digest = hashlib.md5()
            with open(path, 'rb') as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(chunk)
            computed_md5 = digest.hexdigest()
        return computed_md5

    def _verified(mod_id: int, md5_file: Optional[dict] = None):
        """Return the matching Nexus file entry if this archive belongs to mod_id.
        Returns (entry|None, api_ok) where api_ok says the API answered."""
        status, response = get_mod_files(api_key, game_domain, mod_id)
        if status != 200 or not isinstance(response, dict) or "files" not in response:
            return None, status in (200, 404)
        for f in response["files"] or []:
            if md5_file and str(md5_file.get("file_id")) == str(f.get("file_id")):
                return f, True
            api_file_name = str(f.get("file_name") or "")
            if api_file_name and api_file_name.lower() == path.name.lower():
                return f, True
            # Exact byte size is only a supporting signal: accept it only when
            # the mod ID came straight out of this file's own name.
            if f.get("size_in_bytes") == file_size and mod_id in names:
                return f, True
        return None, True

    def _finish(mod_id: int, f: dict) -> Dict[str, Any]:
        uploaded_ts = f.get("uploaded_timestamp", 0)
        api_version = f.get("version") or versions.get(mod_id) or version
        canonical_name = build_canonical_filename(
            mod_name=names.get(mod_id) or f.get("name") or name or "mod",
            mod_id=mod_id,
            version=api_version,
            uploaded_timestamp=uploaded_ts,
            ext=ext
        )
        canonical_path = path.parent / canonical_name
        renamed = False
        if path.name != canonical_name:
            try:
                if not canonical_path.exists():
                    os.rename(path, canonical_path)
                    renamed = True
                else:
                    canonical_path = path
            except Exception:
                canonical_path = path
        else:
            canonical_path = path
        return {
            "backendModId": mod_id,
            "renamed": renamed,
            "canonical_path": canonical_path,
            "needsManualModId": False,
            "version": api_version,
            "file_md5": computed_md5
        }

    api_answered = False
    if api_key:
        # 2. Verify candidates from the name / overrides against Nexus.
        for mid in candidates[:4]:  # cap API calls per file
            try:
                f, ok = _verified(mid)
            except Exception:
                f, ok = None, False
            api_answered = api_answered or ok
            if f is not None:
                return _finish(mid, f)

        # 3. Nothing verified: ask Nexus which mod owns this exact file (MD5).
        try:
            status, md5_response = get_mod_by_md5(api_key, game_domain, _md5())
            if status in (200, 404):
                api_answered = True
            if status == 200 and isinstance(md5_response, list):
                for match in md5_response:
                    mod = match.get("mod") if isinstance(match, dict) else None
                    if not isinstance(mod, dict) or mod.get("mod_id") is None:
                        continue
                    mid = int(mod["mod_id"])
                    file_details = match.get("file_details") or {}
                    if file_details:
                        return _finish(mid, file_details)
                    f, _ = _verified(mid)
                    if f is not None:
                        return _finish(mid, f)
        except Exception:
            pass

    # 4. Could not verify.
    #    - Nexus answered but none of the guesses own this file: don't attach it
    #      to a random mod (that is what produced mismatched names/images);
    #      leave it for manual assignment unless the ID was explicitly known.
    #    - No API key / Nexus unreachable: keep the best guess as before.
    # known_mod_id is only "explicit" when it did NOT just come from parsing this
    # same filename (callers often pass the filename guess back in as known).
    filename_ids = {c[1] for c in nexus_filename_candidates(path.name)}
    if parsed_mod_id is not None:
        filename_ids.add(parsed_mod_id)
    explicit = None
    if known_mod_id is not None and int(known_mod_id) not in filename_ids:
        explicit = int(known_mod_id)
    if api_key and api_answered:
        best = explicit
    else:
        best = explicit if explicit is not None else (candidates[0] if candidates else None)
    return {
        "backendModId": best,
        "renamed": False,
        "canonical_path": path,
        "needsManualModId": best is None,
        "version": versions.get(best, version) if best is not None else version,
        "file_md5": computed_md5
    }
