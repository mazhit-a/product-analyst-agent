"""``analyst eval run|calibrate|gate``.

``add_eval_subcommands(subparsers)`` registers ``eval`` on the main CLI;
``main(argv)`` parses the eval arguments alone (``main(["gate", "--config", "x"])``).
"""

import argparse
import sys
from pathlib import Path

from analyst.evals.report import gate, load_report
from analyst.evals.runner import EvalError, calibrate, make_judge_client, run_eval
from analyst.evals.schema import EvalConfigError
from analyst.harness.base import HarnessConfigError
from analyst.profile import ProfileError, load_profile
from analyst.settings import Settings

ADMIN_HELP = ("admin connection string used only to create and drop disposable schema copies "
              "for tasks (default: ANALYST_EVAL_ADMIN_DATABASE_URL); use a staging or test database")


BUDGET_HELP = ("spend cap for this eval run in the eval-only ledger (default: "
               "ANALYST_EVAL_BUDGET_USD, else unlimited); later trials are recorded as not run")


def _budget(value: str) -> float:
    try:
        amount = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if amount < 0 or amount != amount:
        raise argparse.ArgumentTypeError("the budget must be zero or more US dollars")
    return amount


def _profile(args, settings: Settings):
    return load_profile(Path(args.profile) if args.profile else settings.profile_dir)


def _cmd_run(args) -> int:
    settings = Settings()
    profile = _profile(args, settings)
    configs = args.config or [profile.harness.deployed]
    report = run_eval(profile, configs, trials=args.trials, split=args.split, suite=args.suite,
                      settings=settings, admin_url=args.admin_url, budget_usd=args.budget_usd)
    for name, t in report.totals.items():
        print(f"{name} ({report.models.get(name, '')}): {t['tasks']} tasks, "
              f"pass@1 {t['pass_at_1']:.2f}, pass^{report.trials} {t['pass_power_k']:.2f}, "
              f"cost ${t['cost']:.4f}, tokens {t['input_tokens']}/{t['output_tokens']}, "
              f"tool calls {t['tool_calls']}, tool errors {t['tool_errors']}")
    print(f"Judge cost: ${report.judge_cost_usd:.4f}")
    for error in report.errors:
        print(f"warning: {error}")
    print(f"Report: {Path(report.out_dir) / 'report.md'}")
    return 0


def _cmd_calibrate(args) -> int:
    settings = Settings()
    profile = _profile(args, settings)
    report = calibrate(profile, grader=args.grader, judge_client=make_judge_client(settings),
                       settings=settings)
    print(report.to_text())
    return 0


def _cmd_gate(args) -> int:
    settings = Settings()
    if args.report:
        tasks = load_report(args.report)
        source = args.report
    else:
        profile = _profile(args, settings)
        report = run_eval(profile, [args.config], trials=args.trials, split=args.split,
                          suite="regression", settings=settings, admin_url=args.admin_url,
                          budget_usd=args.budget_usd)
        tasks, source = report.tasks, str(Path(report.out_dir) / "report.md")
    result = gate(tasks, args.config)
    status = "PASS" if result.passed else "FAIL"
    print(f"Gate {status} for {args.config}: regression pass@1 {result.pass_at_1:.2f} ({source})")
    for failure in result.failures:
        print(f"- {failure}")
    return 0 if result.passed else 1


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--profile", help="profile directory (default: ANALYST_PROFILE_DIR)")


def _build(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="eval_command", required=True)

    run = sub.add_parser("run", help="run eval tasks against harness configurations")
    _add_common(run)
    run.add_argument("--config", action="append",
                     help="harness configuration name (repeatable; default: the deployed one)")
    run.add_argument("--trials", type=int, default=3)
    run.add_argument("--split", choices=["dev", "holdout", "all"], default="dev")
    run.add_argument("--suite", choices=["regression", "capability"])
    run.add_argument("--admin-url", help=ADMIN_HELP)
    run.add_argument("--budget-usd", type=_budget, help=BUDGET_HELP)
    run.set_defaults(eval_func=_cmd_run, func=dispatch)

    cal = sub.add_parser("calibrate", help="compare judge verdicts with human labels")
    _add_common(cal)
    cal.add_argument("--grader", default="judge")
    cal.set_defaults(eval_func=_cmd_calibrate, func=dispatch)

    g = sub.add_parser("gate", help="exit 1 unless the configuration passes the deploy gate")
    _add_common(g)
    g.add_argument("--config", required=True)
    g.add_argument("--trials", type=int, default=3)
    g.add_argument("--split", choices=["dev", "holdout", "all"], default="dev")
    g.add_argument("--admin-url", help=ADMIN_HELP)
    g.add_argument("--budget-usd", type=_budget, help=BUDGET_HELP)
    g.add_argument("--report", help="gate an existing report.json instead of running the evals")
    g.set_defaults(eval_func=_cmd_gate, func=dispatch)


def add_eval_subcommands(subparsers) -> argparse.ArgumentParser:
    parser = subparsers.add_parser("eval", help="evals, judge calibration and the deploy gate")
    _build(parser)
    return parser


def dispatch(args) -> int:
    try:
        return args.eval_func(args)
    except (EvalError, EvalConfigError, HarnessConfigError, ProfileError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="analyst eval")
    _build(parser)
    return dispatch(parser.parse_args(argv))
