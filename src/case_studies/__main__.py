"""Command line for the case studies (docs/ROADMAP.md M7).

python -m case_studies rebuild <case>      build the app without the seed and record the result
python -m case_studies seed-check <case>   check the rows seed.sql gives; a pass saves the seed's hash
python -m case_studies run <case>          review the seeded copy, save run.json and report.md
python -m case_studies tally <cases> [--labels labels.csv] [--check PAGE]

Exit code 0: done. 1: seed-check found a gap, or the page differs. 2: the command cannot go ahead.
"""
import argparse
import os
import subprocess
import sys

from case_studies.cases import TOOL_FAILED, CaseError, rebuild, run, seed_check
from case_studies.tally import page_matches, tally


def _command(args):
    if args.command == "rebuild":
        record = rebuild(args.case)
        print("rebuilt" if record["rebuilt"] else f'not rebuilt ({record["reason"]}): {record["detail"]}')
        return 2 if record.get("reason") == TOOL_FAILED else 0
    if args.command == "seed-check":
        record, problems = seed_check(args.case)
        for name, row in record["tables"].items():
            print(f'table "{name}": {row["status"]}' + (f' ({row["reason"]})' if row["reason"] else ""))
        for user in record["users_from_app"]:
            print(f"test user {user} comes from the app's own migrations")
        for problem in problems:
            print(f"FAIL: {problem}")
        print("seed-check failed" if problems else "seed-check passed")
        return 1 if problems else 0
    if args.command == "run":
        result = run(args.case)
        print(f'{len(result["findings"])} finding(s). Saved run.json and report.md in {args.case}')
        return 0
    block = tally(args.cases, args.labels)
    if args.check is None:
        print(block, end="")
        return 0
    same = page_matches(args.check, block)
    print("the page matches the run files" if same else f"the page differs from the run files:\n{block}")
    return 0 if same else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m case_studies")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("rebuild", "seed-check", "run"):
        commands.add_parser(name).add_argument("case")
    counts = commands.add_parser("tally")
    counts.add_argument("cases")
    counts.add_argument("--labels")
    counts.add_argument("--check", metavar="PAGE")
    args = parser.parse_args(argv)
    try:
        return _command(args)
    except (CaseError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"Cannot {args.command}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # The tool reads migrations with the default text encoding, which on Windows is not UTF-8.
    if not sys.flags.utf8_mode:
        command = [sys.executable, "-m", "case_studies", *sys.argv[1:]]
        sys.exit(subprocess.run(command, env={**os.environ, "PYTHONUTF8": "1"}).returncode)
    sys.exit(main())
