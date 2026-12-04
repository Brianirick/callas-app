"""
sync_recipes.py
Keep a server's profiles/ folder in step with profiles/ on GitHub main, and the
tables callas_api.py reads next to itself (TABLE_FILES, e.g. location_profiles.json).
Run every 15 minutes by the "callas-recipe-sync" scheduled task on each quickproof server.

    python sync_recipes.py            sync now
    python sync_recipes.py --check    report what would change, write nothing

GitHub main is the master copy. A file is only replaced when this server has not
changed it since the last sync; a server-side edit is kept and logged instead.
Files deleted on GitHub are kept here (logged), so a product never loses its recipe
by accident. The first run backs the folder up, then takes GitHub's version.

State (what was last synced) lives in profiles/.sync-state.json, and for the
tables in .sync-state-tables.json next to this script.
"""

import functools, hashlib, json, os, shutil, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = "Brianirick/callas-app"
BRANCH = "main"
PREFIX = "profiles/"
HERE = Path(__file__).parent
PROFILES_DIR = Path(os.environ.get("CALLAS_PROFILES_DIR", HERE / "profiles"))
STATE_FILE = ".sync-state.json"
# Repo-root files callas_api.py reads from its own folder
TABLE_FILES = ("location_profiles.json",)
TABLE_STATE_FILE = ".sync-state-tables.json"


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def _get(url, accept="application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "callas-recipe-sync"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def latest_commit():
    return json.loads(_get(f"https://api.github.com/repos/{REPO}/commits/{BRANCH}"))["sha"]


@functools.lru_cache(maxsize=2)
def _tree(commit):
    """The repo's file list at that commit, fetched once per run for both syncs."""
    tree = json.loads(_get(f"https://api.github.com/repos/{REPO}/git/trees/{commit}?recursive=1"))
    if tree.get("truncated"):
        raise RuntimeError("GitHub returned a truncated file list")
    return tree["tree"]


def remote_files(commit, prefix=PREFIX):
    """{relative path under prefix: git blob sha} at that commit."""
    return {t["path"][len(prefix):]: t["sha"] for t in _tree(commit)
            if t["type"] == "blob" and t["path"].startswith(prefix)}


def download(commit, rel, prefix=PREFIX):
    return _get(f"https://raw.githubusercontent.com/{REPO}/{commit}/{urllib.parse.quote(prefix + rel)}", "*/*")


def blob_sha(data: bytes) -> str:
    """Git's id for file contents, so local files compare with GitHub without downloading."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def local_shas(path: Path) -> set:
    """blob_sha of a local file as it is and with Windows line endings made LF: a Windows
    checkout or zip has CRLF where GitHub stores LF, but some files are stored on GitHub
    with CRLF (or are binary), so either one may be GitHub's. Empty when the file is missing."""
    if not path.exists():
        return set()
    data = path.read_bytes()
    return {blob_sha(data), blob_sha(data.replace(b"\r\n", b"\n"))}


def safe_path(root: Path, rel: str, state_file: str = STATE_FILE) -> Path:
    p = (root / rel).resolve()
    if root.resolve() not in p.parents or rel.startswith(state_file):
        raise ValueError(f"unsafe path from GitHub: {rel}")
    return p


def sync(root=PROFILES_DIR, check=False, fetch_commit=latest_commit, fetch_tree=remote_files, fetch_file=download,
         only=None, state_file=STATE_FILE):
    """only: sync just these files of the remote list (root then holds other things,
    so it is neither backed up whole nor scanned for files missing on GitHub)."""
    root = Path(root)
    state_path = root / state_file
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    commit = fetch_commit()
    if state.get("commit") == commit:
        return {"commit": commit, "unchanged": True}

    first_run = "files" not in state
    synced = state.get("files", {})
    remote = fetch_tree(commit)
    if only is not None:
        remote = {rel: sha for rel, sha in remote.items() if rel in only}
    report = {"commit": commit, "updated": [], "added": [], "kept_local_edit": [], "only_here": []}

    if first_run and root.exists() and not check:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if only is None:
            backup = root.with_name(root.name + ".bak-" + stamp)
            shutil.copytree(root, backup)
            log(f"first sync: backed up {root} to {backup}")
        else:
            for rel in only:
                if (root / rel).is_file():
                    backup = root / f"{rel}.bak-{stamp}"
                    shutil.copy2(root / rel, backup)
                    log(f"first sync: backed up {root / rel} to {backup}")

    new_state, todo = {}, []
    for rel, sha in sorted(remote.items()):
        path = safe_path(root, rel, state_file)
        local = local_shas(path)
        if sha in local:
            new_state[rel] = sha
            continue
        if local and not first_run and synced.get(rel) not in local:
            # Edited on this server since the last sync: never overwrite it
            report["kept_local_edit"].append(rel)
            new_state[rel] = synced.get(rel)
            continue
        report["updated" if local else "added"].append(rel)
        todo.append((rel, sha, path))

    def fetch(item):
        rel, sha, path = item
        data = fetch_file(commit, rel)
        if blob_sha(data) != sha:
            raise RuntimeError(f"download of {rel} does not match GitHub")
        return item, data

    if todo and not check:
        # Download everything first, write only once all of it arrived intact
        with ThreadPoolExecutor(8) as pool:
            got = list(pool.map(fetch, todo))
        for (rel, sha, path), data in got:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".sync-tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
            new_state[rel] = sha

    if root.exists() and only is None:
        for p in root.rglob("*"):
            rel = p.relative_to(root).as_posix()
            if p.is_file() and rel not in remote and not rel.startswith(state_file):
                report["only_here"].append(rel)

    if not check:
        root.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_name(state_file + ".tmp")
        tmp.write_text(json.dumps({"commit": commit, "files": new_state}, indent=1), encoding="utf-8")
        os.replace(tmp, state_path)
    return report


def main():
    check = "--check" in sys.argv
    try:
        commit = latest_commit()
        jobs = [
            ("profiles", dict(root=PROFILES_DIR)),
            ("tables", dict(root=HERE, only=TABLE_FILES, state_file=TABLE_STATE_FILE,
                            fetch_tree=lambda c: remote_files(c, ""),
                            fetch_file=lambda c, rel: download(c, rel, ""))),
        ]
        results = [(name, sync(check=check, fetch_commit=lambda: commit, **kw)) for name, kw in jobs]
    except Exception as e:
        log(f"FAILED: {e}")
        return 1
    for name, r in results:
        if r.get("unchanged"):
            log(f"{name} up to date ({r['commit'][:7]})")
            continue
        log(f"{name} {'would sync' if check else 'synced'} {r['commit'][:7]}: "
            f"{len(r['updated'])} updated, {len(r['added'])} added")
        for rel in r["updated"] + r["added"]:
            log(f"  {'would get' if check else 'got'} {rel}")
        for rel in r["kept_local_edit"]:
            log(f"  WARNING kept this server's edit of {rel}: GitHub has a different version. "
                    "Commit this server's copy to GitHub, or delete it here to take GitHub's.")
        for rel in r["only_here"]:
            log(f"  note: {rel} is on this server but not on GitHub")
    return 0


if __name__ == "__main__":
    sys.exit(main())
