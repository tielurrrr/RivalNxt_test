"""One-off repair for mod IDs saved by the old filename parser.

The old parser took the FIRST number after the mod name as the Nexus mod ID, so
"Emma-2099-Cleavage-738-1-<ts>.zip" was stored as mod 2099 (an unrelated mod)
instead of 738. A refresh then kept pulling the wrong mod's name, images and
description. This pass finds rows whose stored ID is exactly what the old
parser would have produced, re-derives the ID with the fixed parser, checks it
against Nexus when possible, and corrects the row. Files are never renamed.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

from core.utils.mod_filename import nexus_filename_candidates

_OLD_NEXUS_PATTERN = re.compile(
    r"^(.+?)"
    r"-(\d{1,7})"
    r"-([\w][\w\.-]*\w|[\w])"
    r"-(\d{9,11})"
    r"(?:[\s\-_]+(?:\(\d+\)|\d+))?"
    r"$"
)


def old_parser_mod_id(filename: str) -> Optional[int]:
    m = _OLD_NEXUS_PATTERN.match(Path(filename).stem)
    return int(m.group(2)) if m else None


def _file_belongs(get_files: Callable, api_key: str, game: str, mod_id: int, filename: str) -> Tuple[bool, bool]:
    """(belongs, api_answered)"""
    try:
        status, response = get_files(api_key, game, mod_id)
    except Exception:
        return False, False
    if status != 200 or not isinstance(response, dict):
        return False, status == 404
    for f in response.get("files") or []:
        if str(f.get("file_name") or "").lower() == filename.lower():
            return True, True
    return False, True


def repair_misparsed_mod_ids(conn, api_key: Optional[str], game: str = "marvelrivals") -> dict[str, Any]:
    from core.nexus.nexus_api import get_mod_files

    cur = conn.cursor()
    cols = {r[1] for r in cur.execute("PRAGMA table_info(local_downloads)").fetchall()}
    has_manual = "needs_manual_mod_id" in cols
    rows = cur.execute("SELECT id, path, mod_id FROM local_downloads WHERE mod_id IS NOT NULL").fetchall()
    fixed, cleared, checked = [], [], 0
    for row_id, path, stored in rows:
        filename = os.path.basename(str(path or "").replace("\\", "/"))
        if not filename:
            continue
        old_id = old_parser_mod_id(filename)
        if old_id is None or int(stored) != old_id:
            continue  # ID didn't come from the old parser; leave it alone
        cands = nexus_filename_candidates(filename)
        if not cands or cands[0][1] == old_id:
            continue  # new parser agrees with the old one
        checked += 1
        new_id: Optional[int] = None
        api_answered = False
        if api_key:
            # Was the old ID actually right? (Verify before changing anything.)
            ok, ans = _file_belongs(get_mod_files, api_key, game, old_id, filename)
            api_answered |= ans
            if ok:
                continue
            for _, cid, _ in cands[:4]:
                if cid == old_id:
                    continue
                ok, ans = _file_belongs(get_mod_files, api_key, game, cid, filename)
                api_answered |= ans
                if ok:
                    new_id = cid
                    break
        else:
            new_id = cands[0][1]
        if new_id is not None:
            if has_manual:
                cur.execute("UPDATE local_downloads SET mod_id = ?, needs_manual_mod_id = 0 WHERE id = ?", (new_id, row_id))
            else:
                cur.execute("UPDATE local_downloads SET mod_id = ? WHERE id = ?", (new_id, row_id))
            fixed.append((filename, old_id, new_id))
        elif api_answered:
            if has_manual:
                cur.execute("UPDATE local_downloads SET mod_id = NULL, needs_manual_mod_id = 1 WHERE id = ?", (row_id,))
            else:
                cur.execute("UPDATE local_downloads SET mod_id = NULL WHERE id = ?", (row_id,))
            cleared.append((filename, old_id))
    conn.commit()
    for fn, o, n in fixed:
        print(f"Repaired mod ID for {fn}: {o} -> {n}")
    for fn, o in cleared:
        print(f"Cleared wrong mod ID {o} for {fn}; assign it manually")
    return {"checked": checked, "fixed": fixed, "cleared": cleared}


__all__ = ["repair_misparsed_mod_ids", "old_parser_mod_id"]
