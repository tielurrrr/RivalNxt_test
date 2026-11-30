"""Mods shipped as a zip of zips ("Full Pack", "All Versions") used to ingest
with no paks at all, so they could never be enabled or shown as active."""
import io
import zipfile

from core.utils.archive import extract_archive, extract_member, list_entries


def _zip_bytes(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _full_pack(tmp_path):
    inner_a = _zip_bytes({"Magik_SoulSurfer_A_9999999_P.pak": b"A", "Magik_SoulSurfer_A_9999999_P.utoc": b"Au"})
    inner_b = _zip_bytes({"sub/Magik_SoulSurfer_B_9999999_P.pak": b"B"})
    outer = tmp_path / "COSY_Magik_SoulSurfer_Full_Pack.zip"
    outer.write_bytes(_zip_bytes({
        "Full Pack/Variant A.zip": inner_a,
        "Full Pack/Variant B.zip": inner_b,
        "readme.txt": b"hi",
    }))
    return outer


def test_extract_archive_expands_inner_archives(tmp_path):
    outer = _full_pack(tmp_path)
    out = tmp_path / "out"
    files = sorted(extract_archive(str(outer), str(out)))
    assert "Full Pack/Variant A/Magik_SoulSurfer_A_9999999_P.pak" in files
    assert "Full Pack/Variant B/sub/Magik_SoulSurfer_B_9999999_P.pak" in files
    assert not any(f.endswith(".zip") for f in files)


def test_list_entries_sees_nested_paks(tmp_path):
    entries = list_entries(str(_full_pack(tmp_path)))
    assert "Full Pack/Variant A/Magik_SoulSurfer_A_9999999_P.pak" in entries


def test_extract_member_from_nested(tmp_path):
    outer = _full_pack(tmp_path)
    dest = tmp_path / "mods" / "Magik_SoulSurfer_B_9999999_P.pak"
    extract_member(str(outer), "Full Pack/Variant B/sub/Magik_SoulSurfer_B_9999999_P.pak", str(dest))
    assert dest.read_bytes() == b"B"
    # basename-only lookups (how activation resolves companions) also work
    dest2 = tmp_path / "mods" / "a.utoc"
    extract_member(str(outer), "Magik_SoulSurfer_A_9999999_P.utoc", str(dest2))
    assert dest2.read_bytes() == b"Au"


def test_plain_archives_unchanged(tmp_path):
    p = tmp_path / "plain.zip"
    p.write_bytes(_zip_bytes({"Foo_P.pak": b"x"}))
    assert list_entries(str(p)) == ["Foo_P.pak"]
    assert extract_archive(str(p), str(tmp_path / "o")) == ["Foo_P.pak"]
