"""Where the test run writes its temporary artefacts.

Everything the suite produces (the text log, the machine-readable report and
the captured Electron output) lands under `test/output/` so the repository
never gets polluted and a failed run can be inspected after the fact.
"""

import os
import shutil

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'output')

LOG_NAME = 'run.log'
REPORT_NAME = 'report.json'
ELECTRON_STDOUT_NAME = 'electron-stdout.log'
ELECTRON_STDERR_NAME = 'electron-stderr.log'


def ensure_output_dir():
    """Create test/output/ if missing and return its path."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    return OUTPUT_DIR


def output_path(name):
    return os.path.join(ensure_output_dir(), name)


def reset_output_dir():
    """Start each run from a clean output directory."""
    if os.path.isdir(OUTPUT_DIR):
        shutil.rmtree(OUTPUT_DIR, ignore_errors=True)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    return OUTPUT_DIR
