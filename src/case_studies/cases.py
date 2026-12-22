"""Rebuild, seed-check and run one case folder, which holds migrations/ and seed.sql.

The seeded copy is a throwaway copy of the migrations plus the seed as one file that applies last.
"""
import hashlib
import json
import tempfile
from contextlib import contextmanager
from pathlib import Path

from psycopg import sql

from access_review.cli import TABLES_QUERY, TEST_USERS_QUERY, review
from access_review.report import render_report
from access_review.rules import owner_column
from access_review.sandbox import NotCheckable, sandbox
from case_studies.access import access_state, changes
from fix_check.attempt import AttemptRefused, build_attempt

MADE_UP_USERS = ["00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"]
MADE_UP = "The users and rows in this test were made up. They are not from the app or its owner."
ALL_USERS_QUERY = "SELECT coalesce(json_agg(id), '[]') FROM auth.users"
TOOL_FAILED = "tool_failed"

# Table statuses. The first two need no reason.
BOTH = "rows for both users"
TWO_ROWS = "at least two rows"
ONE_USER = "only one user"
ONE_ROW = "a single row"
EMPTY = "empty"


class CaseError(Exception):
    """The command cannot go ahead. The message is a plain reason."""


def _migrations(case):
    folder = Path(case) / "migrations"
    if not any(folder.glob("*.sql")):
        raise CaseError(f"there are no .sql files in {folder}")
    return folder


def _seed(case):
    path = Path(case) / "seed.sql"
    if not path.is_file():
        raise CaseError(f"there is no {path}")
    data = path.read_bytes()
    return data, hashlib.sha256(data).hexdigest()


def _migrations_hash(folder):
    digest = hashlib.sha256()
    for file in sorted(folder.glob("*.sql")):  # the files the sandbox applies
        digest.update(json.dumps([file.name, hashlib.sha256(file.read_bytes()).hexdigest()]).encode())
    return digest.hexdigest()


def read_json(path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _save(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@contextmanager
def _seeded(case, seed):
    with tempfile.TemporaryDirectory() as temp:
        try:
            folder = build_attempt(_migrations(case), seed, Path(temp) / "work")
        except AttemptRefused as error:
            raise CaseError(f"seed.sql cannot be used: {str(error).replace('fix', 'seed')}") from None
        with sandbox(folder, baseline=True) as box:
            yield box


def rebuild(case):
    """Build the app without the seed and record whether it rebuilt."""
    folder = _migrations(case)
    (Path(case) / "rebuild.json").unlink(missing_ok=True)  # an interrupted rebuild leaves no old result
    try:
        with sandbox(folder, baseline=True):
            record = {"rebuilt": True}
    except NotCheckable as error:
        record = {"rebuilt": False, "reason": error.kind, "detail": str(error)}
    except Exception as error:  # the tool itself failed, which is counted apart from an app that does not rebuild
        record = {"rebuilt": False, "reason": TOOL_FAILED, "detail": f"{type(error).__name__}: {error}"}
    _save(Path(case) / "rebuild.json", record)
    return record


def _table_status(box, table, users):
    owner = owner_column(box, table)
    both = sql.SQL("0")
    if owner:
        both = sql.SQL("count(DISTINCT {0}) FILTER (WHERE {0}::text = ANY ({1}::text[]))").format(
            sql.Identifier(owner), sql.Literal(users))
    query = sql.SQL("SELECT json_build_array(count(*), {}) FROM {}").format(both, sql.Identifier("public", table))
    rows, owners = json.loads(box.run(query.as_string()))
    if not rows:
        status = EMPTY
    elif owner:
        status = BOTH if owners == 2 else ONE_USER
    else:
        status = TWO_ROWS if rows > 1 else ONE_ROW
    return {"status": status, "owner": owner}


def seed_check(case):
    """Check the rows the seed gives, and that it changes only data. Return (record, problems); nothing is probed.

    A pass saves the record with the seed's hash. After the first run that record is never rewritten.
    """
    case = Path(case)
    migrations = _migrations(case)
    seed, digest = _seed(case)
    saved_file = case / "seed-check.json"
    ran = (case / "run.json").exists()
    if ran and (read_json(saved_file) or {}).get("seed_sha256") != digest:
        raise CaseError("seed.sql changed after the first run; it is fixed from then on")
    if not ran:
        saved_file.unlink(missing_ok=True)  # an old pass does not survive a check that does not pass
    with sandbox(migrations, baseline=True) as box:
        app_users = json.loads(box.run(ALL_USERS_QUERY))
        access = access_state(box)
    with _seeded(case, seed) as box:
        users = json.loads(box.run(TEST_USERS_QUERY))
        tables = {name: _table_status(box, name, users) for name in json.loads(box.run(TABLES_QUERY))}
        changed = changes(access, access_state(box))
    problems = [f"seed.sql changes what decides access: {what}" for what in changed]
    expected = sorted(set(app_users) | set(MADE_UP_USERS))[:2]
    if users != expected:
        problems.append(f"the tool would act as {users}, but the seed must give rows to {expected}")
    if not tables:
        problems.append("there are no tables in public, so nothing was checked")
    reasons = read_json(case / "reasons.json") or {}
    for name, row in tables.items():
        row["reason"] = str(reasons.get(name, "")).strip()
        if row["status"] not in (BOTH, TWO_ROWS) and not row["reason"]:
            problems.append(f'table "{name}" is {row["status"]}: fix the seed or write why in reasons.json')
    record = {"seed_sha256": digest, "migrations_sha256": _migrations_hash(migrations), "test_users": users,
              "users_from_app": [user for user in users if user in app_users], "tables": tables}
    if not problems and not ran:
        _save(saved_file, record)
    return record, problems


def _report(name, findings, notes, users, from_app):
    text = render_report(name, findings, notes)
    opening = MADE_UP
    if from_app:
        lines = [f"Test user {user} comes from the app's own migrations; this test did not make it up."
                 for user in from_app]
        lines += [f"Test user {user} was made up." for user in users if user not in from_app]
        opening = " ".join(lines + ["The rows this test added were made up. They are not from the app or its owner."])
        for user in from_app:  # the tool's own wording calls every test user made up
            text = text.replace(f"a made-up test account, user {user}",
                                f"an account from the app's own migrations, user {user}")
    return f"{opening}\n\n{text}"


def run(case):
    """Review the seeded copy and save run.json and report.md. Needs a saved seed-check for this exact seed."""
    case = Path(case)
    migrations = _migrations(case)
    seed, digest = _seed(case)
    checked = read_json(case / "seed-check.json")
    if checked is None:
        raise CaseError("no passing seed-check is saved for this case")
    if checked["seed_sha256"] != digest:
        raise CaseError("seed.sql is not the one that passed seed-check")
    if checked["migrations_sha256"] != _migrations_hash(migrations):
        raise CaseError("the migrations are not the ones that passed seed-check")
    result = {"completed": False, "error": "the run started and did not finish", "seed_sha256": digest}
    _save(case / "run.json", result)  # from here the seed is fixed, even if the run crashes
    (case / "report.md").unlink(missing_ok=True)
    try:
        with _seeded(case, seed) as box:
            findings, notes = review(box)
    except Exception as error:  # a crash is kept and recorded
        result["error"] = f"{type(error).__name__}: {error}"
        _save(case / "run.json", result)
        raise CaseError(f"the run failed: {result['error']}") from error
    empty = [json.dumps(name) for name, row in checked["tables"].items() if row["status"] == EMPTY]
    if empty:
        notes.append(f"Not tested, because these tables are empty: {', '.join(empty)}.")
    short = [f'{json.dumps(name)} ({row["status"]})' for name, row in checked["tables"].items()
             if row["status"] in (ONE_USER, ONE_ROW)]
    if short:
        notes.append(f"Only partly tested: {', '.join(short)}.")
    report = _report(case.resolve().name, findings, notes, checked["test_users"], checked["users_from_app"])
    (case / "report.md").write_text(report, encoding="utf-8")
    result.update(checked, completed=True, error=None, notes=notes, findings=[f.to_dict() for f in findings])
    _save(case / "run.json", result)
    return result
