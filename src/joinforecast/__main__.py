"""Command-line interface. JSON stdout, errors stderr, no input mutation."""

import argparse
import json
import sys
from contextlib import ExitStack

from . import InputError, __version__, forecast, read_csv
from .compare import compare


def _write_text(stream, text):
    if stream is None:
        raise OSError("output stream is unavailable")
    written = stream.write(text)
    if type(written) is not int or written != len(text):
        raise OSError("output stream did not accept complete text")
    stream.flush()


_DEFAULT_DESTINATION = object()


class _ArgumentParser(argparse.ArgumentParser):
    def _print_message(self, message, file=_DEFAULT_DESTINATION):
        # New argparse versions can suppress immediate write errors.
        if message:
            _write_text(sys.stderr if file is _DEFAULT_DESTINATION else file, message)


def main(argv=None):
    """Embedded entry point. Never close or replace caller streams."""
    try:
        return _main(argv)
    except (OSError, ValueError) as error:
        try:
            _write_text(sys.stderr, "joinforecast: " + str(error) + "\n")
        except (OSError, ValueError):
            pass
        return 2


def _main(argv=None):
    parser = _ArgumentParser(
        description="Forecast equality-join row counts without building the join."
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("left")
    parser.add_argument("right")
    parser.add_argument(
        "--left-key", action="append", required=True, help="Repeat for composite keys"
    )
    parser.add_argument("--right-key", action="append", help="Defaults to left key names")
    parser.add_argument("--nulls", choices=("never", "match"), default="never")
    parser.add_argument(
        "--null-value", action="append", help="Repeat; replaces default empty-field null token"
    )
    parser.add_argument("--delimiter", default=",")
    parser.add_argument(
        "--expect", choices=("one-to-one", "one-to-many", "many-to-one", "many-to-many")
    )
    parser.add_argument(
        "--require-match", choices=("none", "left", "right", "both"), default="none"
    )
    parser.add_argument("--max-output-rows", type=int, help="Cap all four reported join sizes")
    parser.add_argument(
        "--max-input-rows", type=int, default=10000000, help="Per file; fail rather than sample"
    )
    parser.add_argument(
        "--max-keys", type=int, default=1000000, help="Per file; fail rather than sample"
    )
    parser.add_argument(
        "--max-key-bytes",
        type=int,
        help="Per-file UTF-8 payload bytes across distinct normalized keys; not a RAM cap",
    )
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--baseline-left", help="Baseline left CSV; requires --baseline-right")
    parser.add_argument("--baseline-right", help="Baseline right CSV; requires --baseline-left")
    parser.add_argument(
        "--comparison-top", type=int, help="Show N changed keys in comparison; discloses values"
    )
    parser.add_argument(
        "--explain-inner-key",
        action="append",
        help="Explain inner-row delta for one normalized key as a JSON array; discloses values",
    )
    parser.add_argument(
        "--unmatched-top",
        type=int,
        help="Include top unmatched key groups per side; discloses key values",
    )
    parser.add_argument(
        "--storage",
        choices=("memory", "sqlite"),
        default="memory",
        help="sqlite writes sensitive key values to private temporary disk",
    )
    parser.add_argument("--temp-dir", help="Parent directory for sqlite temporary profiles")
    args = parser.parse_args(argv)
    try:
        options = dict(
            null_values=args.null_value if args.null_value is not None else ("",),
            delimiter=args.delimiter,
            max_rows=args.max_input_rows,
            max_keys=args.max_keys,
            max_key_bytes=args.max_key_bytes,
        )
        if (args.baseline_left is None) != (args.baseline_right is None):
            raise InputError("Use --baseline-left and --baseline-right together")
        if args.comparison_top is not None:
            if args.baseline_left is None:
                raise InputError("--comparison-top requires both baseline CSVs")
            if args.comparison_top < 0:
                raise InputError("--comparison-top must be nonnegative")
        explain_inner_key = None
        if args.explain_inner_key is not None:
            if args.baseline_left is None:
                raise InputError("--explain-inner-key requires both baseline CSVs")
            if len(args.explain_inner_key) != 1:
                raise InputError("--explain-inner-key must be supplied at most once")
            try:
                explain_inner_key = json.loads(args.explain_inner_key[0])
            except (ValueError, RecursionError) as error:
                raise InputError("--explain-inner-key requires a JSON array") from error
            if not isinstance(explain_inner_key, list):
                raise InputError("--explain-inner-key requires a JSON array")
        if args.temp_dir is not None and args.storage != "sqlite":
            raise InputError("--temp-dir requires --storage sqlite")
        with ExitStack() as stack:
            if args.storage == "sqlite":
                try:
                    from .disk import sqlite_csv
                except ImportError as error:
                    raise InputError(
                        "SQLite backend is unavailable in this Python build"
                    ) from error

                def load(path, columns):
                    return stack.enter_context(
                        sqlite_csv(path, columns, temp_dir=args.temp_dir, **options)
                    )
            else:

                def load(path, columns):
                    return read_csv(path, columns, **options)

            left = load(args.left, args.left_key)
            right = load(args.right, args.right_key or args.left_key)
            result = forecast(
                left,
                right,
                nulls=args.nulls,
                top=args.top,
                expectation=args.expect,
                max_output_rows=args.max_output_rows,
                require_match=args.require_match,
                unmatched_top=args.unmatched_top,
            )
            if args.baseline_left is not None:
                baseline_left = load(args.baseline_left, args.left_key)
                baseline_right = load(args.baseline_right, args.right_key or args.left_key)
                result["comparison"] = compare(
                    baseline_left,
                    baseline_right,
                    left,
                    right,
                    nulls=args.nulls,
                    top=args.comparison_top or 0,
                    explain_inner_key=explain_inner_key,
                )
        result["csv_null_values"] = list(options["null_values"])
        result["delimiter"] = args.delimiter
    except InputError as error:
        _write_text(sys.stderr, "joinforecast: " + str(error) + "\n")
        return 2
    _write_text(sys.stdout, json.dumps(result, ensure_ascii=True, indent=2) + "\n")
    return 0 if result["ok"] else 1


def cli(argv=None):
    """Process-owned shutdown, shared by console and module launchers."""
    try:
        code = main(argv)
    except SystemExit as error:
        code = error.code
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            continue
        try:
            stream.flush()
        except (OSError, ValueError):
            # Avoid CPython shutdown retry replacing documented exit2 with120.
            setattr(sys, name, None)
            code = 2
    return code


if __name__ == "__main__":
    raise SystemExit(cli())
