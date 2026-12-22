"""check_leaks.py on this repo and on small temporary git repos: no Docker, no network, no real private list.

Every URL here is built from parts, so this file holds none that the check would flag.
"""
import importlib.util
import subprocess  # noqa: S404 - fixed argument lists, no shell
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location("check_leaks", ROOT / "scripts/check_leaks.py")
leaks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(leaks)

HUB = "git" + "hub.com"
REPO_URL = "https://" + HUB + "/made-up-owner/made-up-repo"
ALLOWED = HUB + "/made-up-owner/made-up-repo"
NAME = "Zorblax"


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],  # noqa: S603,S607
                          capture_output=True, text=True, check=True)
    return done.stdout.strip()


def put(repo, name, content):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())


def add(repo, name, content):
    put(repo, name, content)
    git(repo, "add", "-f", name)


@pytest.fixture
def repo(tmp_path):
    """One clean commit, which origin/main points to."""
    folder = tmp_path / "repo"
    folder.mkdir()
    git(folder, "init", "-q")
    add(folder, "docs/url-allowlist.txt", "# comment\n")
    git(folder, "commit", "-qm", "start")
    git(folder, "update-ref", "refs/remotes/origin/main", "HEAD")
    return folder


@pytest.fixture
def names(tmp_path):
    put(tmp_path, "names.txt", f"# made-up names\nother-name\n{NAME}\n")
    return tmp_path / "names.txt"


def run(repo, capsys, *args):
    code = leaks.main(["--repo", str(repo), *map(str, args)])
    return code, capsys.readouterr().out


def test_this_repo_has_no_unlisted_url(capsys):
    code, out = run(ROOT, capsys)
    assert code == 0, out
    assert int(out.split("check: ")[1].split()[0]) > 100


@pytest.mark.parametrize(("text", "url"), [
    (REPO_URL, ALLOWED),
    (f"see {HUB.upper()}/Made-Up-Owner/Made-Up-Repo.git.", ALLOWED),
    (f"www.{HUB}/made-up-owner/made-up-repo/blob/main/a.sql", ALLOWED),
    (f"gist.{HUB}/0a1b2c3d", f"gist.{HUB}/0a1b2c3d"),
    ("raw.git" + "hubusercontent.com/o/r/main/a.sql", "raw.git" + "hubusercontent.com/o/r"),
    ("api." + HUB + "/repos/o/r", "api." + HUB + "/o/r"),
    ("git" + "lab.com/o/r", "git" + "lab.com/o/r"),
    ("bit" + "bucket.org/o/r", "bit" + "bucket.org/o/r"),
    ("code" + "berg.org/o/r", "code" + "berg.org/o/r"),
    ("git" + "@example.test:o/r.git", "git" + "@example.test:o/r"),
    ("ssh:" + "//example.test/o/r", "ssh:" + "//example.test/o/r"),
    ("git:" + "//example.test/o/r", "git:" + "//example.test/o/r"),
    ("made-up-owner.git" + "hub.io/app", "made-up-owner.git" + "hub.io"),
    ("https://abcd.supa" + "base.co/rest/v1", "abcd.supa" + "base.co"),
    ("my-app.lov" + "able.app", "my-app.lov" + "able.app"),
    ("my-app.ver" + "cel.app.", "my-app.ver" + "cel.app"),
    ("preview--my-app.net" + "lify.app", "preview--my-app.net" + "lify.app"),
])
def test_unlisted_url_fails_and_listed_url_passes(repo, capsys, text, url):  # negative control
    add(repo, "notes.md", f"first line\n{text}\n")
    code, out = run(repo, capsys)
    assert code == 1 and f"notes.md:2: URL not in docs/url-allowlist.txt: {url.lower()}" in out
    add(repo, "docs/url-allowlist.txt", url.lower() + "\n")
    assert run(repo, capsys)[0] == 0


def test_things_without_a_name_are_not_urls(repo, capsys):
    add(repo, "notes.md", "\n".join([
        HUB, f"https://{HUB}/", f"{HUB}/only-owner", "*.supa" + "base.co", "*.git" + "hub.io", "git" + "@",
        "`ssh:" + "//`", "supa" + "base.com/docs/guides", "uses: actions/checkout@v7", "owner/repo",
    ]))
    assert run(repo, capsys) == (0, "URL check: 2 tracked files, 0 hits\n")


@pytest.mark.parametrize("content", [
    b"\x00\x01\xff" + REPO_URL.encode() + b"\x00",  # binary
    "caf\xe9 ".encode("latin-1") + REPO_URL.encode(),  # not UTF-8
    REPO_URL.encode("utf-16"),
    REPO_URL.encode("utf-16-le"),  # no byte order mark
    REPO_URL.encode("utf-32"),
])
def test_url_is_found_in_any_encoding(repo, capsys, content):
    add(repo, "blob.bin", content)
    code, out = run(repo, capsys)
    assert code == 1 and f"blob.bin:1: URL not in docs/url-allowlist.txt: {ALLOWED}" in out


@pytest.mark.parametrize("content", [b"\x00\x01\xff plain \x00", "caf\xe9".encode("latin-1"), "clean".encode("utf-16")])
def test_binary_file_without_a_url_passes(repo, capsys, content):
    add(repo, "blob.bin", content)
    assert run(repo, capsys)[0] == 0


def test_staged_and_unstaged_copies_are_both_read(repo, capsys):
    add(repo, "a.md", REPO_URL)
    put(repo, "a.md", "clean")  # still staged
    found = f"a.md:1: URL not in docs/url-allowlist.txt: {ALLOWED}"
    code, out = run(repo, capsys)
    assert code == 1 and found in out
    add(repo, "a.md", "clean")
    put(repo, "a.md", REPO_URL)  # not yet staged
    code, out = run(repo, capsys)
    assert code == 1 and found in out


def test_clean_staged_and_working_copies_that_differ_pass(repo, capsys):
    add(repo, "a.md", "one")
    put(repo, "a.md", "two")
    assert run(repo, capsys)[0] == 0


def test_extra_file_is_checked(repo, tmp_path, capsys):
    put(tmp_path, "body.md", REPO_URL)
    code, out = run(repo, capsys, tmp_path / "body.md")
    assert code == 1 and f"body.md:1: URL not in docs/url-allowlist.txt: {ALLOWED}" in out


def test_clean_extra_file_passes(repo, tmp_path, capsys):
    put(tmp_path, "body.md", "nothing to see")
    assert run(repo, capsys, tmp_path / "body.md")[0] == 0


def test_clean_repo_passes_private_mode(repo, names, capsys):
    add(repo, "a.md", f"{NAME}ville is another word, and so is x{NAME}\n")
    assert run(repo, capsys, "--private", names)[0] == 0


@pytest.mark.parametrize("content", [
    f"about {NAME.lower()} here", f"{NAME.upper()}_orders", f"my-{NAME}", f"{NAME}.sql",
    f"{NAME}".encode("utf-16"),
])
def test_private_name_in_file_fails_without_printing_it(repo, names, capsys, content):  # negative control
    add(repo, "a.md", content)
    code, out = run(repo, capsys, "--private", names)
    assert code == 1 and "a.md:1: name on list line 3" in out
    assert NAME.lower() not in out.lower()


def test_private_name_wrapped_over_two_lines_fails(repo, tmp_path, capsys):
    put(tmp_path, "list.txt", "Zorblax Hub\n")
    add(repo, "a.md", "one\nthe Zorblax\n  hub app\n")
    code, out = run(repo, capsys, "--private", tmp_path / "list.txt")
    assert code == 1 and "a.md:2: name on list line 1" in out


def test_private_name_in_path_fails_and_is_masked(repo, names, capsys):
    add(repo, f"cases/{NAME}/x.sql", "select 1;")
    code, out = run(repo, capsys, "--private", names)
    assert code == 1 and "cases/***/x.sql (file path): name on list line 3" in out
    assert NAME not in out


def test_private_name_in_commit_message_fails(repo, names, capsys):  # negative control
    git(repo, "commit", "-qm", f"add stuff\n\nfrom {NAME}", "--allow-empty")
    code, out = run(repo, capsys, "--private", names)
    commit = git(repo, "rev-parse", "--short", "HEAD")
    assert code == 1 and f"commit {commit} message:3: name on list line 3" in out


def test_private_name_in_extra_file_fails(repo, names, tmp_path, capsys):
    put(tmp_path, "body.md", f"PR about {NAME}")
    code, out = run(repo, capsys, "--private", names, tmp_path / "body.md")
    assert code == 1 and "body.md:1: name on list line 3" in out


@pytest.mark.parametrize("content", [
    None, b"", b"\n  \n# only a comment\n", b"caf\xe9\n", "name\n".encode("utf-16-le"),
])
def test_missing_empty_or_unreadable_list_exits_2(repo, tmp_path, capsys, content):
    if content is not None:
        put(tmp_path, "list.txt", content)
    code, out = run(repo, capsys, "--private", tmp_path / "list.txt")
    assert code == 2 and out.startswith("cannot check: ")


def test_empty_private_value_exits_2(repo, capsys):  # an unset variable must not fall back to the URL check
    code, out = run(repo, capsys, "--private", "")
    assert code == 2 and "cannot check: --private was given an empty value" in out


@pytest.mark.parametrize(("listed", "path"), [
    (NAME, f"{NAME}/body.md"), (f"{NAME}/app", f"{NAME}/app/body.md"),
])
def test_error_message_masks_a_name_in_a_path(repo, tmp_path, capsys, listed, path):
    put(tmp_path, "list.txt", listed + "\n")
    code, out = run(repo, capsys, "--private", tmp_path / "list.txt", tmp_path / path)  # no such file
    assert code == 2 and "***" in out and NAME.lower() not in out.lower()


def test_utf16_list_with_byte_order_mark_is_read(repo, tmp_path, capsys):  # PowerShell 5.1 writes this
    put(tmp_path, "list.txt", f"{NAME}\r\n".encode("utf-16"))
    add(repo, "a.md", NAME)
    assert run(repo, capsys, "--private", tmp_path / "list.txt")[0] == 1


def test_private_name_removed_by_a_later_commit_still_fails(repo, names, capsys):
    add(repo, f"{NAME}.sql", f"-- {NAME}")
    git(repo, "commit", "-qm", "add")
    git(repo, "rm", "-q", f"{NAME}.sql")
    git(repo, "commit", "-qm", "remove")  # the first commit would still be pushed
    code, out = run(repo, capsys, "--private", names)
    assert code == 1 and "***.sql:1: name on list line 3 (in an unpushed commit)" in out
    assert "***.sql (file path, in an unpushed commit)" in out and NAME not in out


def test_overlapping_names_are_all_masked(repo, tmp_path, capsys):
    put(tmp_path, "list.txt", "zorblax-hubbub\nhubbub-quux\n")
    add(repo, "a/zorblax-hubbub-quux.sql", "select 1;")
    out = run(repo, capsys, "--private", tmp_path / "list.txt")[1]
    assert "zorblax" not in out and "hubbub" not in out and "quux" not in out


@pytest.mark.parametrize("written", ["Zorblax-Hub", "zorblax_hub", "ZorblaxHub", "zorblax.hub", "Zorblax Hub"])
@pytest.mark.parametrize("listed", ["Zorblax Hub", "zorblax-hub"])
def test_private_name_in_another_spelling_fails(repo, tmp_path, capsys, listed, written):
    put(tmp_path, "list.txt", listed + "\n")
    add(repo, "a.md", f"the {written} app")
    assert run(repo, capsys, "--private", tmp_path / "list.txt")[0] == 1


@pytest.mark.parametrize("text", [
    REPO_URL.replace("/", "\\/"),  # JSON
    REPO_URL.replace("/", "\\u002F"),
    "?next=" + REPO_URL.replace(":", "%3A").replace("/", "%2F"),
])
def test_escaped_url_fails(repo, capsys, text):
    add(repo, "run.json", text)
    code, out = run(repo, capsys)
    assert code == 1 and f"run.json:1: URL not in docs/url-allowlist.txt: {ALLOWED}" in out


def test_not_a_git_repo_exits_2(tmp_path, capsys):
    code, out = run(tmp_path, capsys)
    assert code == 2 and "cannot check: git rev-parse" in out


def test_no_tracked_files_exits_2(tmp_path, capsys):
    git(tmp_path, "init", "-q")
    code, out = run(tmp_path, capsys)
    assert code == 2 and "no tracked files" in out


def test_missing_origin_main_exits_2(repo, names, capsys):
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    code, out = run(repo, capsys, "--private", names)
    assert code == 2 and "cannot check: git log" in out


def test_missing_allow_list_or_extra_file_exits_2(repo, tmp_path, capsys):
    assert run(repo, capsys, tmp_path / "no-such-body.md")[0] == 2
    git(repo, "rm", "-qf", "docs/url-allowlist.txt")
    add(repo, "a.md", "x")
    assert run(repo, capsys)[0] == 2
