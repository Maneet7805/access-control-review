"""Fail if a repository or app URL, or a private name, is about to reach the repo (docs/ROADMAP.md M7.1).

Usage: python scripts/check_leaks.py [--repo DIR] [--private NAMES.txt] [EXTRA_FILE ...]
Without --private: every tracked file (and EXTRA_FILE) is searched for URLs not in docs/url-allowlist.txt.
With --private: tracked and staged files, their paths, the messages, files and paths of the commits since
origin/main and each EXTRA_FILE (a PR body draft) are searched for the names in NAMES.txt. A hit shows the
list line number, never the name.
Exit 0 = nothing found, 1 = found, 2 = cannot check.

shortcut: text is read as stored, so a name inside a compressed file (zip, docx, pdf, image) is not seen;
unpack such files here if the repo ever holds one.
"""
import argparse
import codecs
import re
import subprocess  # noqa: S404 - fixed argument lists, no shell
import sys
from pathlib import Path

ALLOWLIST = "docs/url-allowlist.txt"

_PART = r"[\w.~-]*\w[\w.~-]*"
_START = r"(?<![\w.-])(?:www\.)?"
_PORT = r"(?::\d+(?=/))?"
URL_PATTERNS = [re.compile(p, re.IGNORECASE) for p in (
    # code host, then owner and name
    rf"{_START}((?:github\.com|raw\.githubusercontent\.com|gitlab\.com|bitbucket\.org|codeberg\.org)"
    rf"){_PORT}[/:]({_PART}/{_PART})",
    rf"(?<![\w.-])(api\.github\.com){_PORT}/repos/({_PART}/{_PART})",
    # a gist id alone already points at someone's code
    rf"{_START}(gist\.github\.com){_PORT}[/:]({_PART}(?:/{_PART})?)",
    # git@, ssh:// and git:// addresses
    r"((?:git@|ssh://|git://)[\w\[][^\s\"'`<>()|\\,;]*)",
    # app hosts, which need a name in front
    r"(?<![\w-])((?:[\w-]+\.)*(?!_)\w[\w-]*\.(?:supabase\.co|lovable\.app|vercel\.app|netlify\.app|github\.io))"
    r"(?![\w-]|\.\w)",
)]


class CannotCheck(Exception):
    pass


def git(repo, *args, stdin=None):
    done = subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True)  # noqa: S603,S607
    if done.returncode:
        raise CannotCheck(f"git {args[0]}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def unescape(text):
    """Read `\\/`, `\\u002F` and percent-encoding as the URL they spell. Line numbers do not change."""
    text = re.sub(r"\\/|\\u002f|%2f", "/", text, flags=re.IGNORECASE)
    return re.sub("%3a", ":", text, flags=re.IGNORECASE).replace("%40", "@")


def decode(data):
    """Every reading of the bytes worth searching. No file is skipped, binary or not."""
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        texts = [data.decode("utf-32", errors="replace")]
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        texts = [data.decode("utf-16", errors="replace")]
    else:
        try:
            texts = [data.decode("utf-8-sig")]
        except UnicodeDecodeError:
            texts = [data.decode("utf-8", errors="replace"), data.decode("latin-1")]
    # Dropping NULs also reads UTF-16 that has no byte order mark.
    texts = [t.replace("\x00", "") for t in texts]
    return texts + [u for t in texts if (u := unescape(t)) != t]


def read_blobs(repo, blobs):
    """Return [(path, bytes)] for [(object id, path)]."""
    out = git(repo, "cat-file", "--batch", stdin="".join(f"{sha}\n" for sha, _ in blobs).encode())
    contents, at = [], 0
    for sha, path in blobs:
        end = out.index(b"\n", at)
        head = out[at:end].split()
        if len(head) != 3:
            raise CannotCheck(f"git cat-file: cannot read object {sha}")
        size = int(head[2])
        contents.append((path, out[end + 1:end + 1 + size]))
        at = end + size + 2
    return contents


def unpushed(repo):
    """Return (paths, [(path, bytes)]) of every file a commit since origin/main adds or changes."""
    raw = git(repo, "log", "--format=", "--raw", "-z", "--no-abbrev", "--no-renames", "-m", "origin/main..HEAD")
    changes = re.findall(rb":\d+ (\d+) [0-9a-f]+ ([0-9a-f]+) [A-Z]\d*\x00([^\x00]+)\x00", raw)
    changes = {(mode, sha.decode(), path.decode(errors="surrogateescape")) for mode, sha, path in changes}
    # mode 000000 is a deletion and 160000 a submodule: neither has content to read
    blobs = [(sha, path) for mode, sha, path in changes if mode not in (b"000000", b"160000")]
    return sorted({path for _, _, path in changes}), read_blobs(repo, sorted(blobs))


def tracked(repo):
    """Return (paths, [(path, bytes)]): the staged copy and the working copy of every tracked file."""
    entries = [e.split("\t", 1) for e in git(repo, "ls-files", "-s", "-z").decode(errors="surrogateescape").split("\0")
               if e]
    if not entries:
        raise CannotCheck("no tracked files: nothing would be checked")
    paths = sorted({path for _, path in entries})
    # mode 160000 is a submodule: a commit id with no content here; its path is still checked
    blobs = [(info.split()[1], path) for info, path in entries if not info.startswith("160000")]
    contents = read_blobs(repo, blobs)
    for path in paths:
        file = Path(repo) / path
        if file.is_file() and not file.is_symlink():
            contents.append((path, file.read_bytes()))
    return paths, contents


def line_of(text, at):
    return text.count("\n", 0, at) + 1


def urls(text):
    """Yield (line, normalised URL)."""
    for pattern in URL_PATTERNS:
        for m in pattern.finditer(text):
            url = "/".join(m.groups()).lower().rstrip("./:").removesuffix(".git")
            yield line_of(text, m.start()), url


def load_allowlist(repo):
    file = Path(repo) / ALLOWLIST
    lines = file.read_text(encoding="utf-8-sig").splitlines()
    return {line.strip().lower() for line in lines if line.strip() and not line.startswith("#")}


def load_names(file):
    """Return [(list line number, pattern)]. A list that cannot be read exactly is an error, not a pass."""
    data = Path(file).read_bytes()
    encoding = "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    text = data.decode(encoding)
    if "\x00" in text:
        raise CannotCheck("the name list is not UTF-8 text")
    names = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip() and not line.strip().startswith("#"):
            # Letters and digits make a word. The parts of a name may be joined by spaces, line breaks,
            # `_`, `-`, `.` or nothing, so "Ab Cd" also finds ab-cd, ab_cd and AbCd.
            parts = [p for p in re.split(r"[\s_.-]+", line) if p]
            if not parts:
                raise CannotCheck(f"list line {number} has no letters or digits")
            body = r"[\s_.-]*".join(map(re.escape, parts))
            names.append((number, re.compile(rf"(?<![^\W_]){body}(?![^\W_])", re.IGNORECASE)))
    if not names:
        raise CannotCheck("the name list is empty")
    return names


def printable(text):
    return text.encode("ascii", errors="backslashreplace").decode()


def mask(text, patterns):
    """Replace every match with ***, merging overlaps so no part of a name is left over."""
    merged = []
    for start, end in sorted(m.span() for pattern in patterns for m in pattern.finditer(text)):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    for start, end in reversed(merged):
        text = text[:start] + "***" + text[end:]
    return text


def check(repo, names, extra):
    """Return (hit messages, number of tracked files). names is None for the URL check."""
    repo = Path(git(repo, "rev-parse", "--show-toplevel").decode().strip())
    paths, contents = tracked(repo)
    contents += [(str(f), Path(f).read_bytes()) for f in extra]
    old_paths, old_contents = [], []
    if names:
        old_paths, old_contents = unpushed(repo)
        # only what the current files no longer show
        old_paths = sorted(set(old_paths) - set(paths))
        old_contents = sorted(set(old_contents) - set(contents))
        log = git(repo, "log", "-z", "--format=%h%n%B", "origin/main..HEAD")
        for entry in log.split(b"\0"):
            if entry:
                commit, _, message = entry.partition(b"\n")
                contents.append((f"commit {commit.decode()} message", message))
    else:
        allowed = load_allowlist(repo)

    def search(text):
        if names:
            return [(line_of(text, m.start()), f"name on list line {number}")
                    for number, pattern in names for m in pattern.finditer(text)]
        return [(line, f"URL not in {ALLOWLIST}: {url}") for line, url in urls(text) if url not in allowed]

    def shown(path):
        # a path can itself hold a listed name
        return printable(mask(path, [pattern for _, pattern in names or []]))

    hits = set()
    for path in paths:
        hits |= {f"{shown(path)} (file path): {what}" for _, what in search(path)}
    for path in old_paths:
        hits |= {f"{shown(path)} (file path, in an unpushed commit): {what}" for _, what in search(path)}
    for files, note in ((contents, ""), (old_contents, " (in an unpushed commit)")):
        for path, data in files:
            for text in decode(data):
                hits |= {f"{shown(path)}:{line}: {printable(what)}{note}" for line, what in search(text)}
    return sorted(hits), len(paths)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=Path(__file__).resolve().parents[1])
    ap.add_argument("--private", metavar="NAMES.txt")
    ap.add_argument("extra", nargs="*")
    args = ap.parse_args(argv)
    names = None
    try:
        if args.private is not None:
            if not args.private:  # e.g. an unset shell variable; never fall back to the URL check
                raise CannotCheck("--private was given an empty value")
            names = load_names(args.private)
        hits, files = check(args.repo, names, args.extra)
    except (CannotCheck, OSError, UnicodeError) as error:
        # An error can quote a path that holds a name; Windows doubles the backslashes in it.
        message = str(error).replace("\\\\", "/").replace("\\", "/")
        print(f"cannot check: {printable(mask(message, [pattern for _, pattern in names or []]))}")
        return 2
    for hit in hits:
        print(f"LEAK: {hit}")
    print(f"{'private name' if args.private else 'URL'} check: {files} tracked files, {len(hits)} hits")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
