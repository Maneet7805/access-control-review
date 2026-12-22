"""M7.2: the case-study runner, on planted apps only."""
import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest
from conftest import PLANTED, ROOT

from access_review.cli import review
from access_review.sandbox import LABEL, sandbox
from case_studies import cases, tally
from case_studies.__main__ import main

FIXTURE = ROOT / "tests" / "fixtures" / "casestudies" / "profiles"
USERS_ONLY = ("insert into auth.users (id, email) values "
              "('00000000-0000-0000-0000-000000000001', 'a@example.test'), "
              "('00000000-0000-0000-0000-000000000002', 'b@example.test');\n")
APP_USER = "00000000-0000-0000-0000-000000000000"


@pytest.fixture
def case(tmp_path):
    return shutil.copytree(FIXTURE, tmp_path / "cases" / "case-01")


def _hash(folder):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}


def _migration(case, name, sql):
    (case / "migrations" / name).write_text(sql, encoding="utf-8")


def _edit_seed(case):
    with open(case / "seed.sql", "a", encoding="utf-8") as seed:
        seed.write("-- changed\n")


def _leftovers():
    done = subprocess.run(["docker", "ps", "-a", "-q", "--filter", f"label={LABEL}"],
                          capture_output=True, text=True, check=True)
    return done.stdout.split()


def test_seeded_run_gives_the_same_flaws_as_the_planted_original(case, capsys):
    before = _hash(case / "migrations")
    with sandbox(PLANTED / "rows-01-profiles" / "vulnerable" / "migrations", baseline=True) as box:
        planted = {(f.flaw_id, f.table) for f in review(box)[0]}
    assert main(["rebuild", str(case)]) == 0
    assert main(["seed-check", str(case)]) == 0
    assert main(["run", str(case)]) == 0
    result = json.loads((case / "run.json").read_text(encoding="utf-8"))
    assert result["completed"]
    assert planted and {(f["flaw_id"], f["table"]) for f in result["findings"]} == planted
    assert result["users_from_app"] == []
    assert (case / "report.md").read_text(encoding="utf-8").startswith(cases.MADE_UP + "\n")
    assert _hash(case / "migrations") == before
    assert "| case-01 | rebuilt | done | 1 | 0 |" in tally.tally(case.parent)
    assert _leftovers() == []


def test_empty_table_seed_fails_and_names_the_table(case, capsys):
    (case / "seed.sql").write_text(USERS_ONLY, encoding="utf-8")
    assert main(["seed-check", str(case)]) == 1
    assert 'table "profiles" is empty' in capsys.readouterr().out
    assert not (case / "seed-check.json").exists()
    assert main(["run", str(case)]) == 2
    assert not (case / "run.json").exists()


def test_seed_edited_after_seed_check_is_refused_by_the_first_run(case, capsys):
    assert main(["seed-check", str(case)]) == 0
    _edit_seed(case)
    assert main(["run", str(case)]) == 2
    assert "not the one that passed seed-check" in capsys.readouterr().err
    assert not (case / "run.json").exists()


def test_seed_is_fixed_after_the_first_run(case, capsys):
    assert main(["seed-check", str(case)]) == 0
    assert main(["run", str(case)]) == 0
    record = (case / "seed-check.json").read_bytes()
    run = (case / "run.json").read_bytes()
    assert main(["seed-check", str(case)]) == 0  # the same seed may be checked again, nothing is rewritten
    _edit_seed(case)
    capsys.readouterr()
    assert main(["run", str(case)]) == 2
    assert main(["seed-check", str(case)]) == 2
    assert "fixed" in capsys.readouterr().err
    assert (case / "seed-check.json").read_bytes() == record
    assert (case / "run.json").read_bytes() == run


def test_a_crashed_run_is_recorded_and_still_fixes_the_seed(case, monkeypatch, capsys):
    assert main(["seed-check", str(case)]) == 0

    def crash(box):
        raise RuntimeError("probe crashed")

    monkeypatch.setattr(cases, "review", crash)
    assert main(["run", str(case)]) == 2
    result = json.loads((case / "run.json").read_text(encoding="utf-8"))
    assert not result["completed"] and "probe crashed" in result["error"]
    assert not (case / "report.md").exists()
    _edit_seed(case)
    assert main(["seed-check", str(case)]) == 2


# Each line changes one thing that decides access, and must be named.
ACCESS_CHANGES = {
    "alter table public.profiles disable row level security;": "table public.profiles (row_security)",
    "alter table public.profiles force row level security;": "table public.profiles (row_security_forced)",
    "drop policy own on public.profiles;": "policy own on public.profiles",
    "grant truncate on public.other to anon;\nrevoke all on public.other from authenticated;":
        "table public.other (grants)",
    "grant update (bio) on public.profiles to anon;": "column public.profiles.bio (grants)",
    "alter view public.names set (security_invoker = false);": "view public.names (options)",
    "create or replace function public.f() returns int language sql security definer as 'select 2';":
        "function public.f()",
    "create role helper;\ngrant helper to anon;": "member anon of helper",
    "alter table public.profiles drop constraint profiles_owner_id_fkey;": "constraint profiles_owner_id_fkey",
    "create unique index one_bio on public.profiles (bio);": "index one_bio",
    "alter table public.profiles disable trigger keep;": "trigger keep on public.profiles (enabled)",
}
ACCESS_APP = """
alter table public.profiles enable row level security;
create policy own on public.profiles using (owner_id = auth.uid());
create table public.other (id int);
create view public.names with (security_invoker = true) as select bio from public.profiles;
create function public.f() returns int language sql as 'select 1';
create function public.keep_row() returns trigger language plpgsql as 'begin return new; end';
create trigger keep before update on public.profiles for each row execute function public.keep_row();
"""


def test_a_seed_that_changes_what_decides_access_fails_and_names_it(case):
    _migration(case, "002_access.sql", ACCESS_APP)
    (case / "reasons.json").write_text(json.dumps({"other": "not filled"}), encoding="utf-8")
    seed = (case / "seed.sql").read_text(encoding="utf-8")
    # Data changes, and a trigger that is switched off and on again, stay allowed.
    allowed = ("\nalter table public.profiles disable trigger keep;\nupdate public.profiles set bio = 'new';\n"
               "alter table public.profiles enable trigger keep;\n")
    (case / "seed.sql").write_text(seed + allowed, encoding="utf-8")
    assert cases.seed_check(case)[1] == []
    (case / "seed.sql").write_text(seed + "\n".join(ACCESS_CHANGES), encoding="utf-8")
    problems = "\n".join(cases.seed_check(case)[1])
    assert [name for name in ACCESS_CHANGES.values() if name not in problems] == []
    assert not (case / "seed-check.json").exists()


def test_migrations_changed_after_seed_check_are_refused_by_run(case, capsys):
    assert main(["seed-check", str(case)]) == 0
    _migration(case, "002_more.sql", "create table public.later (id int);")
    assert main(["run", str(case)]) == 2
    assert "migrations are not the ones" in capsys.readouterr().err
    assert not (case / "run.json").exists()


def test_a_seed_with_no_users_fails_in_plain_words(case):
    (case / "seed.sql").write_text("select 1;", encoding="utf-8")
    assert any("the tool would act as" in p for p in cases.seed_check(case)[1])


def test_an_interrupted_rebuild_leaves_no_old_record(case, monkeypatch):
    (case / "rebuild.json").write_text('{"rebuilt": true}', encoding="utf-8")

    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cases, "sandbox", stop)
    with pytest.raises(KeyboardInterrupt):
        cases.rebuild(case)
    assert not (case / "rebuild.json").exists()


def test_each_table_status_and_its_reason(case):
    _migration(case, "002_more.sql", """
create table public.notes (id serial primary key, owner_id uuid references auth.users (id));
create table public.settings (id int primary key check (id = 1));
create table public.colours (name text primary key);
create table public."Odd ""name" (id int);
""")
    with open(case / "seed.sql", "a", encoding="utf-8") as seed:
        seed.write("""
insert into public.notes (owner_id) values ('00000000-0000-0000-0000-000000000001'),
  ('00000000-0000-0000-0000-000000000001');
insert into public.settings values (1);
insert into public.colours values ('red'), ('blue');
""")
    record, problems = cases.seed_check(case)
    assert {name: row["status"] for name, row in record["tables"].items()} == {
        "profiles": cases.BOTH, "notes": cases.ONE_USER, "settings": cases.ONE_ROW,
        "colours": cases.TWO_ROWS, 'Odd "name': cases.EMPTY}
    assert len(problems) == 3 and not (case / "seed-check.json").exists()
    reasons = {"notes": "one note per app", "settings": "holds one row", 'Odd "name': "filled by a job"}
    (case / "reasons.json").write_text(json.dumps(reasons), encoding="utf-8")
    assert cases.seed_check(case)[1] == []
    assert cases.run(case)["completed"]
    assert 'these tables are empty: "Odd \\"name"' in (case / "report.md").read_text(encoding="utf-8")
    report = (case / "report.md").read_text(encoding="utf-8")
    assert 'Only partly tested: "notes" (only one user), "settings" (a single row).' in report
    (case / "run.json").unlink()
    (case / "reasons.json").write_text(json.dumps({**reasons, "notes": "  "}), encoding="utf-8")
    assert len(cases.seed_check(case)[1]) == 1  # a blank reason is no reason
    assert not (case / "seed-check.json").exists()  # and a failing check takes the old pass away


def test_a_user_from_the_apps_own_migrations_is_a_test_user(case):
    _migration(case, "002_user.sql", f"insert into auth.users (id, email) values ('{APP_USER}', 'app@example.test');")
    record, problems = cases.seed_check(case)
    assert record["users_from_app"] == [APP_USER]
    assert any('table "profiles" is only one user' in p for p in problems)  # the seed gave that user no rows
    seed = (case / "seed.sql").read_text(encoding="utf-8")
    seed = seed.split("insert into public.profiles")[0] + (
        "insert into public.profiles (owner_id, email) values "
        f"('{APP_USER}', 'app@example.test'), ('00000000-0000-0000-0000-000000000001', 'a@example.test');")
    (case / "seed.sql").write_text(seed, encoding="utf-8")
    assert cases.seed_check(case)[1] == []
    assert cases.run(case)["users_from_app"] == [APP_USER]
    report = (case / "report.md").read_text(encoding="utf-8")
    assert report.startswith(f"Test user {APP_USER} comes from the app's own migrations")
    assert cases.MADE_UP not in report
    assert f"made-up test account, user {APP_USER}" not in report
    assert f"account from the app's own migrations, user {APP_USER}" in report


def test_seed_with_other_user_ids_fails(case):
    seed = (case / "seed.sql").read_text(encoding="utf-8").replace("00000000-0000-0000-0000", "11111111-1111-1111-1111")
    (case / "seed.sql").write_text(seed, encoding="utf-8")
    assert any("the tool would act as" in p for p in cases.seed_check(case)[1])


def test_nothing_to_check_is_not_a_pass(case):
    (case / "migrations" / "001_init.sql").write_text("select 1;", encoding="utf-8")
    (case / "seed.sql").write_text(USERS_ONLY, encoding="utf-8")
    assert any("no tables" in p for p in cases.seed_check(case)[1])
    (case / "migrations" / "001_init.sql").unlink()
    with pytest.raises(cases.CaseError, match="no .sql files"):
        cases.rebuild(case)
    assert not (case / "rebuild.json").exists()


def test_rebuild_records_why_an_app_did_not_rebuild(case):
    _migration(case, "002_bad.sql", "create tabel oops;")
    assert main(["rebuild", str(case)]) == 0
    assert json.loads((case / "rebuild.json").read_text(encoding="utf-8"))["reason"] == "syntax_error"
    (case / "migrations" / "002_bad.sql").write_bytes(b"-- \x81\n")  # not text in UTF-8 or cp1252
    assert main(["rebuild", str(case)]) == 2
    assert json.loads((case / "rebuild.json").read_text(encoding="utf-8"))["reason"] == cases.TOOL_FAILED


def test_the_command_reads_migrations_as_utf8(case):
    # Without PYTHONUTF8=1, Windows reads this as cp1252, which has no character for the byte 0x90.
    _migration(case, "002_hyphen.sql", "-- a \u2010 hyphen\n")
    env = {key: value for key, value in os.environ.items() if key != "PYTHONUTF8"}
    done = subprocess.run([sys.executable, "-m", "case_studies", "rebuild", str(case)],
                          capture_output=True, env=env, cwd=ROOT)
    assert done.returncode == 0, done.stderr
    assert json.loads((case / "rebuild.json").read_text(encoding="utf-8")) == {"rebuilt": True}


def _record(folder, rebuild, run=None):
    folder.mkdir()
    (folder / "rebuild.json").write_text(json.dumps(rebuild), encoding="utf-8")
    if run:
        (folder / "run.json").write_text(json.dumps(run), encoding="utf-8")


@pytest.fixture
def records(tmp_path):
    root = tmp_path / "records"
    root.mkdir()
    findings = [{"id": "R1:a:visitor", "status": "proved"}, {"id": "R1:b:visitor", "status": "needs_decision"}]
    _record(root / "case-01", {"rebuilt": True},
            {"completed": True, "findings": findings,
             "tables": {"a": {"status": cases.BOTH}, "b": {"status": cases.EMPTY}}})
    _record(root / "case-02", {"rebuilt": False, "reason": "syntax_error"})
    _record(root / "case-03", {"rebuilt": True}, {"completed": False, "error": "boom"})
    _record(root / "case-04", {"rebuilt": True})
    labels = tmp_path / "labels.csv"
    labels.write_text("case,finding,label\ncase-01,R1:a:visitor,clear bug\n", encoding="utf-8")
    return root, labels


def test_tally_counts_by_cover_name(records):
    block = tally.tally(*records)
    for line in ("- Apps tried: 4", "- Rebuilt: 3", "- Not rebuilt: 1 (syntax_error: 1)",
                 "- Tables tested: 1, not tested: 1",
                 "| case-01 | rebuilt | done | 1 | 1 | 1 / 0 / 0 / 0 | 0 / 0 / 0 / 1 |",
                 "| case-02 | syntax_error | - | - | - | - | - |",
                 "| case-03 | rebuilt | failed | - | - | - | - |",
                 "| case-04 | rebuilt | not run | - | - | - | - |"):
        assert line in block.splitlines()


def test_tally_check_fails_on_a_changed_number_or_a_removed_label(records, tmp_path):
    root, labels = records
    page = tmp_path / "page.md"
    page.write_text(f"# Page\r\n\r\n{tally.tally(root, labels)}\r\nMore text.\r\n", encoding="utf-8", newline="")
    args = ["tally", str(root), "--labels", str(labels), "--check", str(page)]
    assert main(args) == 0
    good = page.read_text(encoding="utf-8")
    page.write_text(good.replace("Apps tried: 4", "Apps tried: 5"), encoding="utf-8")
    assert main(args) == 1
    page.write_text("# Page with no counts\n", encoding="utf-8")
    assert main(args) == 1
    page.write_text(good, encoding="utf-8")
    labels.write_text("case,finding,label\n", encoding="utf-8")
    assert main(args) == 1


@pytest.mark.parametrize("row", ["case-01,R9:no:such,clear bug", "case-01,R1:a:visitor,maybe",
                                 "case-01,R1:a:visitor,clear bug\ncase-01,R1:a:visitor,cannot tell"])
def test_tally_refuses_a_wrong_label_sheet(records, row):
    root, labels = records
    labels.write_text(f"case,finding,label\n{row}\n", encoding="utf-8")
    assert main(["tally", str(root), "--labels", str(labels)]) == 2


def test_tally_needs_cases_and_a_rebuild_record_for_each(records, tmp_path):
    empty = tmp_path / "none"
    empty.mkdir()
    assert main(["tally", str(empty)]) == 2
    (records[0] / "case-05").mkdir()
    assert main(["tally", str(records[0])]) == 2
