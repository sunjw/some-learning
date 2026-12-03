"""Runs the Wallpicker Electron end-to-end suite.

    python3 test/run_tests.py                  # everything
    python3 test/run_tests.py startup          # only suites/cases matching "startup"
    python3 test/run_tests.py -x               # stop at the first failure
    python3 test/run_tests.py -x startup       # ...restricted to one suite

One Electron instance is launched for the whole run and driven over the
Chrome DevTools Protocol, so the tests exercise the real renderer, the real
web worker and the real SQLite statements.

The suite never clicks a button and never changes the wallpaper, so a run
cannot modify the user's pictures or desktop.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from base import Runner, main          # noqa: E402
import test_filter                    # noqa: E402
import test_select                    # noqa: E402
import test_startup                   # noqa: E402

MODULES = [test_startup, test_filter, test_select]


def parse_args(argv):
    fail_fast = False
    only = None
    for arg in argv:
        if arg in ('-x', '--fail-fast'):
            fail_fast = True
        else:
            only = arg
    return only, fail_fast


if __name__ == '__main__':
    only, fail_fast = parse_args(sys.argv[1:])
    runner = Runner(only=only, fail_fast=fail_fast)
    for module in MODULES:
        runner.add(module.suite)
    main(runner)
