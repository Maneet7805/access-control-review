"""Fail if a repository or app URL, or a private name, is about to reach the repo (docs/ROADMAP.md M7.1).

Usage: python scripts/check_leaks.py [--repo DIR] [--private NAMES.txt] [EXTRA_FILE ...]
Without --private: every tracked file (and EXTRA_FILE) is searched for URLs not in docs/url-allowlist.txt.
With --private: tracked and staged files, their paths, commit messages since origin/main and each EXTRA_FILE
(a PR body draft) are searched for the names in NAMES.txt. A hit shows the list line number, never the name.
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
    return [t.replace("\x00", "") for t in texts]


def tracked(repo):
    """Return (paths, [(path, bytes)]): the staged copy and the working copy of every tracked file."""
    entries = [e.split("\t", 1) for e in git(repo, "ls-files", "-s", "-z").decode(errors="surrogateescape").split("\0")
               if e]
    if not entries:
        raise CannotCheck("no tracked files: nothing would be checked")
    paths = sorted({path for _, path in entries})
    # mode 160000 is a submodule: a commit id with no content here; its path is still checked
    blobs = [(info.split()[1], path) for info, path in entries if not info.startswith("160000")]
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
        words = line.split()
        if words and not words[0].startswith("#"):
            # Letters and digits make a word, so `_` and `-` end one. \s+ finds a name wrapped over two lines.
            body = r"\s+".join(map(re.escape, words))
            names.append((number, re.compile(rf"(?<![^\W_]){body}(?![^\W_])", re.IGNORECASE)))
    if not names:
        raise CannotCheck("the name list is empty")
    return names


def printable(text):
    return text.encode("ascii", errors="backslashreplace").decode()


def check(repo, private, extra):
    """Return (hit messages, number of tracked files)."""
    repo = Path(git(repo, "rev-parse", "--show-toplevel").decode().strip())
    names = load_names(private) if private else None
    paths, contents = tracked(repo)
    contents += [(str(f), Path(f).read_bytes()) for f in extra]
    if names:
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
        for _, pattern in names or []:
            path = pattern.sub("***", path)
        return printable(path)

    hits = set()
    for path in paths:
        hits |= {f"{shown(path)} (file path): {what}" for _, what in search(path)}
    for path, data in contents:
        for text in decode(data):
            hits |= {f"{shown(path)}:{line}: {printable(what)}" for line, what in search(text)}
    return sorted(hits), len(paths)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=Path(__file__).resolve().parents[1])
    ap.add_argument("--private", metavar="NAMES.txt")
    ap.add_argument("extra", nargs="*")
    args = ap.parse_args(argv)
    try:
        hits, files = check(args.repo, args.private, args.extra)
    except (CannotCheck, OSError, UnicodeError) as error:
        print(f"cannot check: {printable(str(error))}")
        return 2
    for hit in hits:
        print(f"LEAK: {hit}")
    print(f"{'private name' if args.private else 'URL'} check: {files} tracked files, {len(hits)} hits")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
