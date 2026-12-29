"""Score the adviser's answers to the eval questions.

    python -m evals.adviser                  # every question, real model, your credentials
    python -m evals.adviser --case afford_dinner --case swiggy_spend
    python -m evals.adviser --offline        # no model: replays the reference answers
    python -m evals.adviser --json results.json

Exit status: 0 if every question passed, 1 if any failed, 2 if it couldn't run.
"""

import argparse
import json
import sys

from .cases import CASES, get
from .runner import NoCredentials, run


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.adviser", description=__doc__.split("\n\n")[0])
    parser.add_argument("--case", action="append", metavar="ID",
                        help="Run only this question (repeatable). Default: all of them.")
    parser.add_argument("--offline", action="store_true",
                        help="Replay each question's reference answer instead of calling the model.")
    parser.add_argument("--model", help="Model to use (default: FINDISCI_MODEL or FinDisci's default).")
    parser.add_argument("--json", metavar="PATH", help="Also write the full results, answers included, here.")
    parser.add_argument("--list", action="store_true", help="List the questions and exit.")
    args = parser.parse_args(argv)

    if args.list:
        for case in CASES:
            print(f"{case.id:<20} {case.as_of}  {case.question}")
        return 0
    try:
        cases = [get(c) for c in args.case] if args.case else list(CASES)
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 2
    try:
        report = run(cases, offline=args.offline, model=args.model)
    except NoCredentials as exc:
        print(f"{exc}\nOr run with --offline to check the eval itself without a model.", file=sys.stderr)
        return 2

    print("\n".join(report.lines()))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report.as_dict(), fh, indent=2, ensure_ascii=False)
        print(f"Full results written to {args.json}.")
    return 0 if report.passed == len(report.scores) else 1


if __name__ == "__main__":
    sys.exit(main())
