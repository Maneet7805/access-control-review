"""Counts by cover name, from each case's records and the label sheet."""
import csv
from collections import Counter
from pathlib import Path

from case_studies.cases import EMPTY, CaseError, read_json

LABELS = ("clear bug", "depends on intent", "cannot tell")
UNLABELLED = "not labelled"
STATUSES = ("proved", "needs_decision")
START, END = "<!-- tally:start -->", "<!-- tally:end -->"


def _labels(path, runs):
    """{(case, finding id): label}. A row that does not match a finding is an error, not a row to skip."""
    labels = {}
    if path is None:
        return labels
    known = {(case, finding["id"]) for case, run in runs.items() for finding in run["findings"]}
    with open(path, encoding="utf-8-sig", newline="") as sheet:
        reader = csv.DictReader(sheet)
        if not {"case", "finding", "label"} <= set(reader.fieldnames or ()):
            raise CaseError("the label sheet needs the columns case, finding and label")
        for row in reader:
            key, label = (row["case"], row["finding"]), (row["label"] or "").strip()
            if key not in known:
                raise CaseError(f"label sheet line {reader.line_num}: no such finding in the run files")
            if key in labels:
                raise CaseError(f"label sheet line {reader.line_num}: this finding is labelled twice")
            if label and label not in LABELS:
                raise CaseError(f"label sheet line {reader.line_num}: the label must be one of {', '.join(LABELS)}")
            labels[key] = label or UNLABELLED
    return labels


def tally(cases_dir, labels=None):
    """The counts as a Markdown block between two markers. Every folder in `cases_dir` is one case."""
    folders = sorted(path for path in Path(cases_dir).iterdir() if path.is_dir())
    if not folders:
        raise CaseError(f"there are no case folders in {cases_dir}")
    rebuilds, runs, states = {}, {}, {}
    for folder in folders:
        record = read_json(folder / "rebuild.json")
        if record is None:
            raise CaseError(f"{folder.name} has no rebuild record")
        rebuilds[folder.name] = "rebuilt" if record["rebuilt"] else record["reason"]
        run = read_json(folder / "run.json")
        if run is None:
            states[folder.name] = "not run" if record["rebuilt"] else "-"
        elif run["completed"]:
            states[folder.name], runs[folder.name] = "done", run
        else:
            states[folder.name] = "failed"
    labelled = _labels(labels, runs)
    failed = Counter(value for value in rebuilds.values() if value != "rebuilt")
    reasons = ", ".join(f"{kind}: {count}" for kind, count in sorted(failed.items()))
    empty = {name: sum(row["status"] == EMPTY for row in run["tables"].values()) for name, run in runs.items()}
    not_tested = sum(empty.values())
    tested = sum(len(run["tables"]) for run in runs.values()) - not_tested
    order = " / ".join(LABELS + (UNLABELLED,))
    lines = [START,
             f"- Apps tried: {len(folders)}",
             f"- Rebuilt: {len(folders) - sum(failed.values())}",
             f"- Not rebuilt: {sum(failed.values())}" + (f" ({reasons})" if reasons else ""),
             f"- Tables tested: {tested}, not tested: {not_tested}",
             "",
             f"Findings are counted as: {order}.",
             "",
             "| Case | Rebuild | Run | Tables tested | Not tested | proved | needs_decision |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for name in rebuilds:
        cells = ["-"] * 4
        if name in runs:
            run = runs[name]
            counts = Counter((f["status"], labelled.get((name, f["id"]), UNLABELLED)) for f in run["findings"])
            cells = [str(len(run["tables"]) - empty[name]), str(empty[name])]
            cells += [" / ".join(str(counts[status, label]) for label in LABELS + (UNLABELLED,))
                      for status in STATUSES]
        lines.append(f"| {name} | {rebuilds[name]} | {states[name]} | {' | '.join(cells)} |")
    return "\n".join(lines + [END]) + "\n"


def page_matches(page, block):
    """True when `page` holds exactly one counts block and it is the same as `block`."""
    text = "\n".join(Path(page).read_text(encoding="utf-8-sig").splitlines()) + "\n"
    return text.count(START) == 1 and text.count(END) == 1 and block in text
