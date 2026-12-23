import io
import json
import sqlite3
import tarfile
from datetime import datetime, timedelta, timezone

import pytest

from scripts import offsite_backup as cli
from src import offsite_backup as ob
from src.feed_daily_report import backup_problems

KEY = ob.decode_key(ob.new_key())
NOW = datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc)


def _encrypt(data: bytes, key: bytes = KEY) -> bytes:
    out = io.BytesIO()
    ob.encrypt_stream(io.BytesIO(data), out, key)
    return out.getvalue()


@pytest.fixture
def small_chunks(monkeypatch):
    monkeypatch.setattr(ob, "CHUNK_BYTES", 16)


@pytest.mark.parametrize("size", [0, 1, 16, 17, 100])
def test_round_trip_any_size(small_chunks, size):
    data = bytes(range(256))[:size] * 1
    sealed = _encrypt(data)
    out = io.BytesIO()
    assert ob.decrypt_stream(io.BytesIO(sealed), out, KEY) == ob.hashlib.sha256(data).hexdigest()
    assert out.getvalue() == data


def test_same_plaintext_encrypts_differently():
    assert _encrypt(b"same") != _encrypt(b"same")


def test_wrong_key_flipped_byte_truncation_and_appending_are_detected(small_chunks):
    sealed = _encrypt(b"x" * 100)
    with pytest.raises(ob.BackupError, match="wrong key"):
        ob.decrypt_stream(io.BytesIO(sealed), None, ob.decode_key(ob.new_key()))
    flipped = bytearray(sealed)
    flipped[-5] ^= 1
    with pytest.raises(ob.BackupError):
        ob.decrypt_stream(io.BytesIO(bytes(flipped)), None, KEY)
    with pytest.raises(ob.BackupError, match="truncated"):
        ob.decrypt_stream(io.BytesIO(sealed[:-10]), None, KEY)
    header = len(ob.MAGIC) + ob.FILE_ID_BYTES
    chunk = 4 + 16 + ob.TAG_BYTES
    # dropping the final chunk leaves a non-final chunk at the end: detected as truncation
    with pytest.raises(ob.BackupError, match="truncated"):
        ob.decrypt_stream(io.BytesIO(sealed[:header + chunk]), None, KEY)
    with pytest.raises(ob.BackupError, match="after its final chunk"):
        ob.decrypt_stream(io.BytesIO(sealed + b"extra"), None, KEY)
    swapped = sealed[:header] + sealed[header + chunk:header + 2 * chunk] + sealed[header:header + chunk] \
        + sealed[header + 2 * chunk:]
    with pytest.raises(ob.BackupError):
        ob.decrypt_stream(io.BytesIO(swapped), None, KEY)
    with pytest.raises(ob.BackupError, match="Not an Artfolio backup"):
        ob.decrypt_stream(io.BytesIO(b"PK\x03\x04" + sealed), None, KEY)


def test_key_decoding_rejects_bad_keys():
    with pytest.raises(ob.BackupError):
        ob.decode_key("short")
    assert len(ob.decode_key(ob.new_key())) == 32


def _sources(tmp_path):
    db = tmp_path / "lib.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute("create table t (x)")
        conn.execute("insert into t values (42)")
    (tmp_path / "state.json").write_text('{"a": 1}')
    assets = tmp_path / "assets"
    (assets / "sub").mkdir(parents=True)
    (assets / "sub" / "img.jpg").write_bytes(b"jpeg")
    return [ob.Source("knowledge/lib.sqlite3", "sqlite", db),
            ob.Source("cover-lab/state.json", "file", tmp_path / "state.json"),
            ob.Source("cover-lab/assets", "dir", assets),
            ob.Source("cover-lab/optional.json", "file", tmp_path / "missing.json", required=False),
            ob.Source("r2-state/brake.json", "json", document={"engaged": False})]


def test_run_backup_verify_and_restore(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    summary = ob.run_backup(_sources(tmp_path), dest, KEY, now=NOW, workdir=tmp_path)
    path = dest / "artfolio-backup-20261220-103000.afbk"
    assert summary["path"] == str(path) and path.exists()
    assert summary["files"] == 4 and summary["skipped"] == ["cover-lab/optional.json"]
    assert not list(dest.glob("*.partial"))
    restored = tmp_path / "restored"
    result = ob.verify_backup(path, KEY, extract_to=restored, workdir=tmp_path)
    assert result == {"created_at": NOW.isoformat(timespec="seconds"), "files": 4,
                      "skipped": ["cover-lab/optional.json"]}
    with sqlite3.connect(restored / "knowledge/lib.sqlite3") as conn:
        assert conn.execute("select x from t").fetchone() == (42,)
    assert (restored / "cover-lab/assets/sub/img.jpg").read_bytes() == b"jpeg"
    assert json.loads((restored / "r2-state/brake.json").read_text()) == {"engaged": False}


def test_missing_required_source_fails_before_writing(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    with pytest.raises(ob.BackupError, match="Required backup source is missing"):
        ob.run_backup([ob.Source("x.sqlite3", "sqlite", tmp_path / "nope.sqlite3")], dest, KEY, workdir=tmp_path)
    assert list(dest.iterdir()) == []


def test_destination_must_exist(tmp_path):
    with pytest.raises(ob.BackupError, match="not a folder"):
        ob.run_backup([], tmp_path / "absent", KEY)


def test_prune_keeps_newest(tmp_path):
    for day in range(1, 7):
        (tmp_path / f"artfolio-backup-202612{day:02d}-103000.afbk").write_bytes(b"x")
    (tmp_path / "other.txt").write_text("keep")
    removed = ob.prune(tmp_path, 4)
    assert [p.name for p in removed] == ["artfolio-backup-20261201-103000.afbk", "artfolio-backup-20261202-103000.afbk"]
    assert len(list(tmp_path.glob("*.afbk"))) == 4 and (tmp_path / "other.txt").exists()


def test_archive_rejects_unsafe_paths_and_manifest_mismatch():
    def archive(members):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            for name, data in members:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        buffer.seek(0)
        return buffer

    manifest = json.dumps({"files": {"a.txt": ob.hashlib.sha256(b"a").hexdigest()}}).encode()
    assert ob.check_archive(archive([("MANIFEST.json", manifest), ("a.txt", b"a")]))["files"]
    with pytest.raises(ob.BackupError, match="Unsafe path"):
        ob.check_archive(archive([("MANIFEST.json", manifest), ("../evil", b"a")]))
    with pytest.raises(ob.BackupError, match="do not match"):
        ob.check_archive(archive([("MANIFEST.json", manifest), ("a.txt", b"changed")]))


def test_key_comes_from_env_before_keychain(monkeypatch):
    key = ob.new_key()
    monkeypatch.setenv("ARTFOLIO_BACKUP_KEY", key)
    monkeypatch.setattr(cli, "read_keychain_key", lambda: pytest.fail("Keychain read"))
    assert cli.master_key(interactive=False) == ob.decode_key(key)
    monkeypatch.delenv("ARTFOLIO_BACKUP_KEY")
    monkeypatch.setattr(cli, "read_keychain_key", lambda: None)
    with pytest.raises(ob.BackupError, match="No backup key"):
        cli.master_key(interactive=False)


def test_keychain_write_keeps_the_key_out_of_argv():
    seen = {}

    class Done:
        returncode = 0

    def runner(args, **kwargs):
        seen.update(args=args, input=kwargs.get("input"))
        return Done()

    cli.write_keychain_key("secret-key", runner=runner)
    assert seen["args"] == ["/usr/bin/security", "-i"]
    assert "secret-key" in seen["input"] and " -U " not in seen["input"]


def test_r2_failure_still_backs_up_local_data(monkeypatch):
    def boom():
        raise SystemExit("Keychain credentials missing")

    monkeypatch.setattr(cli, "r2_sources", boom)
    sources = cli.default_sources(r2_state=True)
    assert sources[-1].name == "r2-state/UNAVAILABLE.json"
    assert sources[-1].document == {"error": "SystemExit"}


def test_everything_that_exists_only_on_the_mac_is_a_source():
    sources = {source.name: source for source in cli.default_sources(r2_state=False)}
    assert {"knowledge/artfolio_knowledge_v1_4_1.sqlite3", "cover-lab/design_library.sqlite3",
            "cover-lab/second_brain_state.json", "autopilot/curated", "autopilot/state"} <= set(sources)
    # The done and skipped topics; without them a restored bot would repeat its topics.
    state = sources["autopilot/state"]
    assert state.kind == "dir" and state.path.parts[-3:] == ("data", "autopilot", "state") and not state.required


def test_daily_report_flags_failed_or_stale_backup_only_after_first_run():
    assert backup_problems(None, NOW) == []
    assert backup_problems({"state": "ok", "finished_at": (NOW - timedelta(days=7)).isoformat()}, NOW) == []
    assert "8 gündür" in backup_problems({"state": "ok", "finished_at": (NOW - timedelta(days=9)).isoformat()}, NOW)[0]
    assert "başarısız" in backup_problems({"state": "failed", "error": "disk"}, NOW)[0]


def test_interrupted_write_leaves_no_partial_file(tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    dest.mkdir()

    def full_disk(source, target, master):
        target.write(b"half")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ob, "encrypt_stream", full_disk)
    with pytest.raises(OSError):
        ob.run_backup(_sources(tmp_path), dest, KEY, now=NOW, workdir=tmp_path)
    assert list(dest.iterdir()) == []


def _run_cli(monkeypatch, tmp_path, sources):
    reported = []
    monkeypatch.setattr(cli, "master_key", lambda *, interactive: KEY)
    monkeypatch.setattr(cli, "default_sources", lambda *, r2_state: sources)
    monkeypatch.setattr(cli, "report_status", lambda document, *, enabled: reported.append(document))
    dest = tmp_path / "dest"
    dest.mkdir(exist_ok=True)
    return cli.main(["run", "--dest", str(dest), "--keep", "1"]), reported[-1], dest


def test_backup_without_r2_state_is_partial_and_prunes_nothing(tmp_path, monkeypatch):
    (tmp_path / "dest").mkdir()
    full = tmp_path / "dest" / "artfolio-backup-20201201-103000.afbk"
    full.write_bytes(b"older backup with the R2 state")
    sources = [*_sources(tmp_path), ob.Source(cli.R2_UNAVAILABLE, "json", document={"error": "X"})]
    code, status, dest = _run_cli(monkeypatch, tmp_path, sources)
    assert code == 0 and status["state"] == "partial" and full.exists() and len(list(dest.iterdir())) == 2
    assert "eksik" in backup_problems({**status, "finished_at": NOW.isoformat()}, NOW)[0]
    code, status, dest = _run_cli(monkeypatch, tmp_path, sources[:-1])  # complete again: pruning resumes
    assert code == 0 and status["state"] == "ok" and not full.exists()


def test_os_error_is_reported_as_failed_without_the_local_path(tmp_path, monkeypatch):
    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device", "/Users/someone/private")

    monkeypatch.setattr(ob, "run_backup", full_disk)
    code, status, _ = _run_cli(monkeypatch, tmp_path, [])
    assert code == 1 and status == {"state": "failed", "error": "OSError: No space left on device"}
