"""Regression tests: filenames whose mod NAME contains numbers ("Emma 2099")
were attached to the wrong Nexus mod, and ~mods matching was case-sensitive."""
import json
import sqlite3

import pytest

from core.utils.mod_filename import parse_mod_filename
from core.utils import normalize_mod_filename as nm
from core.utils.mod_id_repair import repair_misparsed_mod_ids, old_parser_mod_id


@pytest.mark.parametrize(
    "filename, mod_id, version",
    [
        ("Emma-2099-Cleavage-738-1-1764000000.zip", 738, "1"),
        ("Luna-Mirae-2099-4123-1-0-1764000000.zip", 4123, "1.0"),
        ("Spider-Man 2099 Suit-5123-1-2-1764000000.zip", 5123, "1.2"),
        ("Cool Mod-1234-1-0-2-1764000000 (1).zip", 1234, "1.0.2"),
        ("Mod-55-1-0b-1764000000.7z", 55, "1.0b"),
        ("Mod-55-beta-1764000000.zip", 55, "beta"),
        ("Azure Shade Up 4985 1 0 1763999096 8.zip", 4985, "1.0"),
    ],
)
def test_parse_prefers_real_mod_id(filename, mod_id, version):
    _, got_id, got_version = parse_mod_filename(filename)
    assert got_id == mod_id
    assert got_version == version


def test_old_parser_was_wrong_for_emma():
    assert old_parser_mod_id("Emma-2099-Cleavage-738-1-1764000000.zip") == 2099


def _files_api(owner_map):
    """Fake get_mod_files: owner_map = {mod_id: [file_name, ...]}"""
    def fake(api_key, game, mod_id):
        if mod_id not in owner_map:
            return 404, {"error": True}
        return 200, {"files": [
            {"file_id": i, "file_name": fn, "version": "1", "uploaded_timestamp": 1764000000, "size_in_bytes": -1}
            for i, fn in enumerate(owner_map[mod_id])
        ]}
    return fake


def _db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE mod_id_overrides (local_path TEXT, nexus_mod_id INTEGER)")
    return conn


def test_normalize_verifies_against_nexus(tmp_path, monkeypatch):
    f = tmp_path / "Emma-2099-Cleavage-738-1-1764000000.zip"
    f.write_bytes(b"x")
    monkeypatch.setattr(nm, "get_mod_files", _files_api({738: [f.name], 2099: ["scubby.zip"]}))
    monkeypatch.setattr(nm, "get_mod_by_md5", lambda *a: (404, []))
    # Caller passes the (old, wrong) filename guess as known_mod_id
    res = nm.normalize_mod_filename(f, "marvelrivals", api_key="k", db_conn=_db(), known_mod_id=2099)
    assert res["backendModId"] == 738
    assert not res["needsManualModId"]


def test_normalize_does_not_guess_when_nexus_disagrees(tmp_path, monkeypatch):
    f = tmp_path / "Emma-2099-Cleavage-738-1-1764000000.zip"
    f.write_bytes(b"x")
    monkeypatch.setattr(nm, "get_mod_files", _files_api({738: ["other.zip"], 2099: ["scubby.zip"]}))
    monkeypatch.setattr(nm, "get_mod_by_md5", lambda *a: (404, []))
    res = nm.normalize_mod_filename(f, "marvelrivals", api_key="k", db_conn=_db(), known_mod_id=2099)
    assert res["backendModId"] is None
    assert res["needsManualModId"]


def test_normalize_uses_md5_when_name_is_useless(tmp_path, monkeypatch):
    f = tmp_path / "my renamed mod.zip"
    f.write_bytes(b"x")
    monkeypatch.setattr(nm, "get_mod_files", _files_api({}))
    monkeypatch.setattr(nm, "get_mod_by_md5", lambda *a: (200, [{"mod": {"mod_id": 42}, "file_details": {"file_id": 1, "version": "2", "uploaded_timestamp": 1}}]))
    res = nm.normalize_mod_filename(f, "marvelrivals", api_key="k", db_conn=_db())
    assert res["backendModId"] == 42


def test_explicit_mod_id_kept_offline(tmp_path):
    f = tmp_path / "whatever.zip"
    f.write_bytes(b"x")
    res = nm.normalize_mod_filename(f, "marvelrivals", api_key="", db_conn=_db(), known_mod_id=77)
    assert res["backendModId"] == 77


def _ld_db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE local_downloads (id INTEGER, path TEXT, mod_id INTEGER, needs_manual_mod_id INTEGER DEFAULT 0)")
    conn.executemany("INSERT INTO local_downloads(id, path, mod_id) VALUES (?,?,?)", [
        (1, "Emma-2099-Cleavage-738-1-1764000000.zip", 2099),   # misparsed
        (2, "Scubby-2099-1-0-1764000000.zip", 2099),            # genuinely 2099
        (3, "Emma-2099-Cleavage-738-1-1764000000 (2).zip", 999),  # user-assigned, leave alone
    ])
    return conn


def test_repair_fixes_misparsed_rows(monkeypatch):
    import core.nexus.nexus_api as api
    monkeypatch.setattr(api, "get_mod_files", _files_api({738: ["Emma-2099-Cleavage-738-1-1764000000.zip"], 2099: ["Scubby-2099-1-0-1764000000.zip"]}))
    conn = _ld_db()
    out = repair_misparsed_mod_ids(conn, "k")
    ids = dict(conn.execute("SELECT id, mod_id FROM local_downloads").fetchall())
    assert ids == {1: 738, 2: 2099, 3: 999}
    assert out["fixed"] == [("Emma-2099-Cleavage-738-1-1764000000.zip", 2099, 738)]


def test_repair_offline_uses_new_parser():
    conn = _ld_db()
    repair_misparsed_mod_ids(conn, None)
    assert conn.execute("SELECT mod_id FROM local_downloads WHERE id=1").fetchone()[0] == 738


def test_active_scan_is_case_insensitive(tmp_path, monkeypatch):
    from core.ingestion import scan_active_mods as sam
    from core.config.settings import RELATIVE_MODS_PATH
    from core.db import get_connection, init_schema

    game = tmp_path / "game"
    mods = game / RELATIVE_MODS_PATH
    mods.mkdir(parents=True)
    (mods / "emma2099cleavage_9999999_p.pak").write_bytes(b"x")  # lower-case on disk
    db_path = tmp_path / "t.db"
    conn = get_connection(str(db_path))
    init_schema(conn)
    conn.execute(
        "INSERT INTO local_downloads(path, id, name, contents, active_paks) VALUES (?,?,?,?,?)",
        ("emma.zip", 1, "emma", json.dumps(["Emma2099Cleavage_9999999_P.pak"]), "[]"),
    )
    conn.commit()
    conn.close()
    assert sam.main(["--game-root", str(game), "--db", str(db_path)]) == 0
    conn = sqlite3.connect(db_path)
    active = json.loads(conn.execute("SELECT active_paks FROM local_downloads WHERE id=1").fetchone()[0])
    assert active == ["Emma2099Cleavage_9999999_P.pak"]
