"""Tests for sync_recipes.py.  Run:  python -m pytest tests -q"""

import json, sys, urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import sync_recipes as s


class FakeGitHub:
    def __init__(self, files, commit="c1"):
        self.files, self.commit, self.downloads = dict(files), commit, []

    def push(self, commit, **changes):
        self.commit = commit
        for k, v in changes.items():
            name = k.replace("__", "/") + ".json"
            if v is None:
                self.files.pop(name)
            else:
                self.files[name] = v

    def run(self, root, check=False):
        return s.sync(root, check=check,
                      fetch_commit=lambda: self.commit,
                      fetch_tree=lambda c: {k: s.blob_sha(v) for k, v in self.files.items()},
                      fetch_file=lambda c, rel: self.downloads.append(rel) or self.files[rel])


@pytest.fixture
def gh():
    return FakeGitHub({"a.json": b'{"name":"a"}', "Finishing/f.json": b'{"name":"f"}'})


def test_first_run_takes_github_and_backs_up(tmp_path, gh):
    root = tmp_path / "profiles"
    root.mkdir()
    (root / "a.json").write_bytes(b"old")
    (root / "server-only.json").write_bytes(b"x")
    r = gh.run(root)
    assert (root / "a.json").read_bytes() == b'{"name":"a"}'
    assert (root / "Finishing" / "f.json").read_bytes() == b'{"name":"f"}'
    assert r["updated"] == ["a.json"] and r["added"] == ["Finishing/f.json"]
    assert r["only_here"] == ["server-only.json"] and (root / "server-only.json").exists()
    backups = list(tmp_path.glob("profiles.bak-*"))
    assert len(backups) == 1 and (backups[0] / "a.json").read_bytes() == b"old"


def test_github_change_is_pulled(tmp_path, gh):
    root = tmp_path / "profiles"
    gh.run(root)
    gh.push("c2", a=b'{"name":"a2"}')
    r = gh.run(root)
    assert r["updated"] == ["a.json"] and (root / "a.json").read_bytes() == b'{"name":"a2"}'


def test_server_edit_is_never_overwritten(tmp_path, gh):
    root = tmp_path / "profiles"
    gh.run(root)
    (root / "a.json").write_bytes(b"edited on server")
    gh.push("c2", a=b'{"name":"a2"}')
    r = gh.run(root)
    assert r["kept_local_edit"] == ["a.json"] and (root / "a.json").read_bytes() == b"edited on server"
    # still protected on the following run too
    gh.push("c3", Finishing__f=b'{"name":"f3"}')
    r = gh.run(root)
    assert r["kept_local_edit"] == ["a.json"] and (root / "a.json").read_bytes() == b"edited on server"
    assert (root / "Finishing" / "f.json").read_bytes() == b'{"name":"f3"}'


def test_deleting_local_edit_takes_github_again(tmp_path, gh):
    root = tmp_path / "profiles"
    gh.run(root)
    (root / "a.json").write_bytes(b"edited on server")
    gh.push("c2", a=b'{"name":"a2"}')
    gh.run(root)
    (root / "a.json").unlink()
    gh.push("c3", Finishing__f=b'{"name":"f3"}')
    gh.run(root)
    assert (root / "a.json").read_bytes() == b'{"name":"a2"}'


def test_deleted_on_github_is_kept_here(tmp_path, gh):
    root = tmp_path / "profiles"
    gh.run(root)
    gh.push("c2", a=None)
    r = gh.run(root)
    assert (root / "a.json").exists() and r["only_here"] == ["a.json"]


def test_same_commit_downloads_nothing(tmp_path, gh):
    root = tmp_path / "profiles"
    gh.run(root)
    gh.downloads.clear()
    assert gh.run(root) == {"commit": "c1", "unchanged": True} and gh.downloads == []


def test_check_mode_writes_nothing(tmp_path, gh):
    root = tmp_path / "profiles"
    root.mkdir()
    r = gh.run(root, check=True)
    assert r["added"] == ["Finishing/f.json", "a.json"] and list(root.iterdir()) == []
    assert not list(tmp_path.glob("profiles.bak-*"))


def test_corrupt_download_is_refused(tmp_path, gh):
    root = tmp_path / "profiles"
    with pytest.raises(RuntimeError):
        s.sync(root, fetch_commit=lambda: "c1", fetch_tree=lambda c: {"a.json": s.blob_sha(b"real")},
               fetch_file=lambda c, rel: b"tampered")
    assert not (root / "a.json").exists()


def test_path_escape_is_refused(tmp_path):
    root = tmp_path / "profiles"
    with pytest.raises(ValueError):
        s.sync(root, fetch_commit=lambda: "c1", fetch_tree=lambda c: {"../evil.json": "x"},
               fetch_file=lambda c, rel: b"")


def test_windows_line_endings_count_as_unchanged(tmp_path, gh):
    root = tmp_path / "profiles"
    (root / "Finishing").mkdir(parents=True)
    gh.files["a.json"] = b'{\n  "name": "a"\n}\n'
    (root / "a.json").write_bytes(b'{\r\n  "name": "a"\r\n}\r\n')
    (root / "Finishing" / "f.json").write_bytes(gh.files["Finishing/f.json"])
    r = gh.run(root)
    assert r["updated"] == [] and r["added"] == [] and gh.downloads == []


def test_github_file_with_crlf_is_not_mistaken_for_a_server_edit(tmp_path, gh):
    # Some recipes (and binary files) are stored on GitHub with CRLF bytes
    root = tmp_path / "profiles"
    gh.files["crlf.json"] = b'{\r\n  "name": "c"\r\n}\r\n'
    gh.files["grommet.pdf"] = b"%PDF\r\n\x00\xff\r\nbinary"
    gh.run(root)
    gh.push("c2", Finishing__f=b'{"name":"f2"}')
    r = gh.run(root)
    assert r["kept_local_edit"] == [] and r["updated"] == ["Finishing/f.json"]
    gh.push("c3", crlf=b'{\r\n  "name": "c3"\r\n}\r\n')
    r = gh.run(root)
    assert r["kept_local_edit"] == [] and r["updated"] == ["crlf.json"]
    assert (root / "crlf.json").read_bytes() == gh.files["crlf.json"]


def run_tables(gh, root, check=False):
    return s.sync(root, check=check, only=s.TABLE_FILES, state_file=s.TABLE_STATE_FILE,
                  fetch_commit=lambda: gh.commit,
                  fetch_tree=lambda c: {k: s.blob_sha(v) for k, v in gh.files.items()},
                  fetch_file=lambda c, rel: gh.downloads.append(rel) or gh.files[rel])


@pytest.fixture
def repo():
    # Whole repo as GitHub lists it with prefix "": the table, code, and profiles/
    return FakeGitHub({"location_profiles.json": b'{"version":1}', "callas_api.py": b"code",
                       "profiles/a.json": b'{"name":"a"}'})


def test_tables_sync_takes_only_the_table(tmp_path, repo):
    (tmp_path / "callas_api.py").write_bytes(b"server code")
    (tmp_path / "profiles").mkdir()
    r = run_tables(repo, tmp_path)
    assert r["added"] == ["location_profiles.json"] and r["only_here"] == []
    assert (tmp_path / "location_profiles.json").read_bytes() == b'{"version":1}'
    assert (tmp_path / "callas_api.py").read_bytes() == b"server code"
    assert not (tmp_path / "profiles" / "a.json").exists()
    assert not list(tmp_path.glob("*.bak-*"))         # nothing there to back up
    assert (tmp_path / s.TABLE_STATE_FILE).exists() and not (tmp_path / s.STATE_FILE).exists()


def test_tables_first_run_backs_up_only_the_table(tmp_path, repo):
    (tmp_path / "location_profiles.json").write_bytes(b"old table")
    r = run_tables(repo, tmp_path)
    assert r["updated"] == ["location_profiles.json"]
    backups = list(tmp_path.glob("location_profiles.json.bak-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == b"old table"
    assert not list(tmp_path.glob(f"{tmp_path.name}.bak-*"))


def test_tables_change_is_pulled_and_server_edit_kept(tmp_path, repo):
    run_tables(repo, tmp_path)
    repo.commit, repo.files["location_profiles.json"] = "c2", b'{"version":2}'
    assert run_tables(repo, tmp_path)["updated"] == ["location_profiles.json"]
    (tmp_path / "location_profiles.json").write_bytes(b"edited on server")
    repo.commit, repo.files["location_profiles.json"] = "c3", b'{"version":3}'
    r = run_tables(repo, tmp_path)
    assert r["kept_local_edit"] == ["location_profiles.json"]
    assert (tmp_path / "location_profiles.json").read_bytes() == b"edited on server"


def test_main_runs_both_syncs_from_one_commit(tmp_path, monkeypatch, repo):
    calls = []
    monkeypatch.setattr(s, "latest_commit", lambda: calls.append("commit") or "c1")
    monkeypatch.setattr(s, "_tree", lambda c: [{"path": k, "type": "blob", "sha": s.blob_sha(v)}
                                              for k, v in repo.files.items()])
    monkeypatch.setattr(s, "_get", lambda url, accept=None: repo.files[urllib.parse.unquote(url.split("/c1/", 1)[1])])
    monkeypatch.setattr(s, "HERE", tmp_path)
    monkeypatch.setattr(s, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(sys, "argv", ["sync_recipes.py"])
    assert s.main() == 0 and calls == ["commit"]
    assert (tmp_path / "profiles" / "a.json").read_bytes() == b'{"name":"a"}'
    assert (tmp_path / "location_profiles.json").read_bytes() == b'{"version":1}'
    assert not (tmp_path / "callas_api.py").exists()


def test_blob_sha_matches_git():
    # `git hash-object` of the 3 bytes "hi\n"
    assert s.blob_sha(b"hi\n") == "45b983be36b73c0788dc9cbcb76cbb80fc7bb057"
