"""Performance changes to conflict rebuilds must not change results.

- rebuild_conflicts skips a snapshot whose inputs are unchanged, unless forced.
- A scoped rebuild (only the asset paths of the paks that changed) must leave the
  conflict tables exactly as a full forced rebuild would.
- The rewritten v_local_downloads_with_tags view returns the same tags as the
  original definition.
"""
from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path

import pytest

from core.db.db import (
    conflict_scope_for_downloads,
    delete_local_downloads,
    init_schema,
    rebuild_conflicts,
    run_migrations,
    update_local_download_active_paks,
)

CHARS = ["magik", "luna", "mantis", "hela"]


@pytest.fixture
def lib(tmp_path: Path):
    """40 downloads; same-character mods share assets, so there are conflicts."""
    rng = random.Random(7)
    conn = sqlite3.connect(str(tmp_path / "lib.db"))
    conn.execute("PRAGMA foreign_keys = ON;")
    init_schema(conn)
    run_migrations(conn)
    for d in range(1, 41):
        ch = CHARS[d % len(CHARS)]
        paks = [f"{ch.title()}_Mod{d}_{k}_9999999_P.pak" for k in range(rng.choice([1, 2]))]
        contents = [x for p in paks for x in (p, p[:-4] + ".utoc", p[:-4] + ".ucas")]
        active = contents if rng.random() < 0.4 else []
        mod_id = 1000 + (d % 30)  # some downloads share a Nexus mod id
        conn.execute("INSERT OR IGNORE INTO mods(mod_id, game, name) VALUES(?, 'marvelrivals', ?)", (mod_id, f"m{mod_id}"))
        conn.execute(
            "INSERT INTO local_downloads(path,id,name,mod_id,version,contents,active_paks) VALUES(?,?,?,?,?,?,?)",
            (f"C:/dl/{d}.zip", d, f"Mod {d}", mod_id, "1", json.dumps(contents), json.dumps(active)),
        )
        for p in paks:
            # Mixed case between mod_paks and contents on purpose
            stored = p.lower() if d % 5 == 0 else p
            conn.execute(
                "INSERT INTO mod_paks(pak_name,mod_id,source_zip,local_download_id) VALUES(?,?,?,?)",
                (stored, mod_id, f"{d}.zip", d),
            )
            shared = [f"/Game/{ch}/SK_{i}.uasset" for i in rng.sample(range(30), 12)]
            own = [f"/Game/own/{p}/{i}.uasset" for i in range(5)]
            conn.executemany("INSERT OR IGNORE INTO pak_assets(pak_name, asset_path) VALUES(?,?)",
                             [(stored, a) for a in shared + own])
    conn.commit()
    rebuild_conflicts(conn, force=True)
    yield conn
    conn.close()


def _snapshot(conn):
    out = {}
    for tbl in ("asset_conflicts", "asset_conflicts_active"):
        out[tbl] = sorted(conn.execute(f"SELECT asset_path, distinct_mods, distinct_paks FROM {tbl}").fetchall())
    for tbl in ("asset_conflict_participants", "asset_conflict_participants_active"):
        out[tbl] = sorted(conn.execute(f"SELECT asset_path, pak_name, mod_id, source_zip FROM {tbl}").fetchall())
    return out


def _full(conn):
    """Expected state: a forced full rebuild in a scratch copy."""
    mem = sqlite3.connect(":memory:")
    conn.backup(mem)
    rebuild_conflicts(mem, force=True)
    snap = _snapshot(mem)
    mem.close()
    return snap


def test_unchanged_rebuild_is_skipped_but_force_runs(lib):
    lib.execute("UPDATE asset_conflicts SET generated_at = 'marker'")
    lib.commit()
    rebuild_conflicts(lib)  # nothing changed -> skipped
    assert lib.execute("SELECT COUNT(*) FROM asset_conflicts WHERE generated_at = 'marker'").fetchone()[0] > 0
    rebuild_conflicts(lib, force=True)
    assert lib.execute("SELECT COUNT(*) FROM asset_conflicts WHERE generated_at = 'marker'").fetchone()[0] == 0


def test_changes_invalidate_the_skip(lib):
    before = _snapshot(lib)
    # toggle: active snapshot must rebuild, all snapshot may skip
    dl = lib.execute("SELECT id, contents FROM local_downloads WHERE active_paks = '[]' LIMIT 1").fetchone()
    update_local_download_active_paks(lib, dl[0], json.loads(dl[1]))
    lib.commit()
    rebuild_conflicts(lib)
    assert _snapshot(lib) == _full(lib)
    assert _snapshot(lib)["asset_conflicts"] == before["asset_conflicts"]
    # mod_id reassignment changes providers -> all snapshot must rebuild
    lib.execute("INSERT INTO mods(mod_id, game, name) VALUES(4242, 'marvelrivals', 'x')")
    lib.execute("UPDATE mod_paks SET mod_id = 4242 WHERE local_download_id = 4")
    lib.commit()
    rebuild_conflicts(lib)
    assert _snapshot(lib) == _full(lib)
    # new assets -> rebuild
    lib.execute("INSERT INTO pak_assets(pak_name, asset_path) SELECT pak_name, '/Game/magik/SK_0.uasset' FROM mod_paks WHERE local_download_id = 6")
    lib.commit()
    rebuild_conflicts(lib)
    assert _snapshot(lib) == _full(lib)


def test_scoped_rebuild_matches_full_after_random_toggles_and_deletes(lib):
    rng = random.Random(3)
    ids = [r[0] for r in lib.execute("SELECT id FROM local_downloads").fetchall()]
    for step in range(25):
        if step % 5 == 4:
            victim = ids.pop(rng.randrange(len(ids)))
            scope = conflict_scope_for_downloads(lib, [victim])
            delete_local_downloads(lib, [victim])
            rebuild_conflicts(lib, active_only=None, asset_scope=scope)
        else:
            dl = rng.choice(ids)
            contents = json.loads(lib.execute("SELECT contents FROM local_downloads WHERE id=?", (dl,)).fetchone()[0])
            cur_active = json.loads(lib.execute("SELECT active_paks FROM local_downloads WHERE id=?", (dl,)).fetchone()[0] or "[]")
            update_local_download_active_paks(lib, dl, [] if cur_active else contents)
            lib.commit()
            scope = conflict_scope_for_downloads(lib, [dl])
            assert scope, "every test download has assets"
            rebuild_conflicts(lib, active_only=True, asset_scope=scope)
        assert _snapshot(lib) == _full(lib), f"diverged at step {step}"
    # After scoped rebuilds the stored signatures are current: a plain refresh skips.
    lib.execute("UPDATE asset_conflicts_active SET generated_at = 'marker'")
    lib.commit()
    rebuild_conflicts(lib)
    assert lib.execute("SELECT COUNT(*) FROM asset_conflicts_active WHERE generated_at = 'marker'").fetchone()[0] == \
        lib.execute("SELECT COUNT(*) FROM asset_conflicts_active").fetchone()[0]


def test_empty_scope_is_a_no_op(lib):
    before = _snapshot(lib)
    rebuild_conflicts(lib, asset_scope=[])
    assert _snapshot(lib) == before


_OLD_TAGS_VIEW = """
CREATE VIEW v_old_tags AS
WITH candidates AS (
    SELECT l.id AS download_id, LOWER(TRIM(value)) AS pak_name
    FROM local_downloads l, json_each(l.contents)
    UNION
    SELECT mp.local_download_id AS download_id, LOWER(mp.pak_name) AS pak_name
    FROM mod_paks mp WHERE mp.local_download_id IS NOT NULL
), tags_raw AS (
    SELECT c.download_id, pt.tags_json FROM candidates c
    JOIN pak_tags_json pt ON LOWER(pt.pak_name) = c.pak_name
    UNION
    SELECT c.download_id, pt.tags_json FROM candidates c
    JOIN pak_tags_json pt ON LOWER(pt.pak_name) = (SUBSTR(c.pak_name, 1, LENGTH(c.pak_name) - 4) || '.utoc')
    WHERE c.pak_name LIKE '%.pak'
    UNION
    SELECT c.download_id, pt.tags_json FROM candidates c
    JOIN pak_tags_json pt ON LOWER(pt.pak_name) = (SUBSTR(c.pak_name, 1, LENGTH(c.pak_name) - 5) || '.pak')
    WHERE c.pak_name LIKE '%.utoc'
), expanded AS (
    SELECT download_id, value AS tag_str FROM tags_raw, json_each(tags_raw.tags_json)
)
SELECT l.id AS download_id,
       (SELECT CASE WHEN EXISTS (SELECT 1 FROM expanded e WHERE e.download_id = l.id)
               THEN (SELECT json_group_array(tag_str) FROM expanded e2 WHERE e2.download_id = l.id)
               ELSE NULL END) AS tags_json
FROM local_downloads l;
"""


def test_tags_view_matches_original_definition(lib):
    rng = random.Random(11)
    lib.execute("PRAGMA foreign_keys = OFF;")  # tags stored under names mod_paks lacks
    for (pak, mod_id) in lib.execute("SELECT pak_name, mod_id FROM mod_paks").fetchall():
        name = pak.upper() if rng.random() < 0.3 else pak  # case mismatches
        if rng.random() < 0.3:
            name = name[:-4] + ".utoc"  # tag stored under the .utoc name
        lib.execute("INSERT OR REPLACE INTO pak_tags_json(pak_name, mod_id, tags_json) VALUES(?,?,?)",
                    (name, mod_id, json.dumps(rng.sample(["mesh", "texture", "vfx", "audio"], 2))))
    lib.execute("UPDATE local_downloads SET contents = '[]' WHERE id = 3")  # tags only via mod_paks
    lib.executescript(_OLD_TAGS_VIEW)

    def norm(rows):
        return {d: (sorted(json.loads(t)) if t else None) for d, t in rows}

    old = norm(lib.execute("SELECT download_id, tags_json FROM v_old_tags").fetchall())
    new = norm(lib.execute("SELECT download_id, tags_json FROM v_local_downloads_with_tags").fetchall())
    assert new == old
    assert sum(1 for v in new.values() if v) > 10


_OLD_ALL_VIEW_SELECT = """
WITH base AS (
    SELECT pa.asset_path, pa.pak_name, mp.mod_id, mp.source_zip, mp.local_download_id,
        CASE WHEN mp.mod_id IS NOT NULL THEN CAST(mp.mod_id AS TEXT)
             WHEN mp.local_download_id IS NOT NULL THEN 'local:' || CAST(mp.local_download_id AS TEXT)
             WHEN mp.source_zip IS NOT NULL THEN 'zip:' || LOWER(mp.source_zip)
             ELSE 'pak:' || LOWER(pa.pak_name) END AS provider_key
    FROM pak_assets pa JOIN mod_paks mp ON mp.pak_name = pa.pak_name
)
SELECT asset_path, COUNT(DISTINCT provider_key) AS mod_count, COUNT(DISTINCT pak_name) AS pak_count,
       json_group_array(DISTINCT json_object('pak_name', pak_name, 'source_zip', source_zip,
                                             'mod_id', mod_id, 'local_download_id', local_download_id))
FROM base GROUP BY asset_path HAVING mod_count > 1
"""


def test_all_conflicts_view_matches_live_computation(lib):
    def norm(rows):
        return sorted(
            (a, m, p, sorted(json.dumps(x, sort_keys=True) for x in json.loads(j)))
            for a, m, p, j in rows
        )

    live = norm(lib.execute(_OLD_ALL_VIEW_SELECT).fetchall())
    view = norm(lib.execute(
        "SELECT asset_path, mod_count, pak_count, conflict_paks_json FROM v_asset_conflicts_all"
    ).fetchall())
    assert live and view == live
