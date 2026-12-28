"""Post-unblinding order check. Swap the two files for each existing case, never add votes."""

import argparse
import json
from dataclasses import replace
from pathlib import Path

from reelnester.io import read, write
from reelnester.tree import require
from tests.picture_blind import VERSION, cases, trial

OTHER = {"A": "B", "B": "A", None: None}


def compare(before, after):
    if any(row.get("error") or not row.get("valid") or not row.get("replay") for row in (before, after)):
        return "failed trial"
    for side in ("A", "B"):
        if before["headers"][side]["sha256"] != after["headers"][OTHER[side]]["sha256"]:
            return "different input bytes"
    if before["outcome"] != after["outcome"] or OTHER[before["advice"]] != after["advice"]:
        return "different recommendation"
    return "consistent"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    require(not args.out.exists() and not args.out.is_symlink(), "use a new output file")
    original = read(args.original)
    corpus = cases()
    require(original["sample"] == VERSION and len(original["cases"]) == len(corpus), "unknown sample")
    rows = []
    for case, before in zip(corpus, original["cases"], strict=True):
        require(
            case.name == before["name"]
            and case.seed == before["seed"]
            and case.original == before["original"],
            "different case manifest",
        )
        opposite = trial(replace(case, original=OTHER[case.original]))
        rows.append(
            dict(
                name=case.name,
                before=before["advice"],
                after=opposite["advice"],
                status=compare(before, opposite),
            )
        )
    result = dict(
        sample=VERSION,
        checked=len(rows),
        consistent=sum(row["status"] == "consistent" for row in rows),
        cases=rows,
    )
    write(args.out, result)
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}))
    return int(result["checked"] != result["consistent"])


if __name__ == "__main__":
    raise SystemExit(main())
