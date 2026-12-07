"""Shared harness for the Wallpicker Electron end-to-end tests.

Playwright cannot launch Electron directly, so the app is started with a
Chromium DevTools Protocol port and the renderer is then attached over CDP.
The app is therefore exercised exactly like a browser page: the real renderer
runs, the real web worker runs, and the real SQLite statements execute.

The suite only observes. It never clicks a button, never types into the
filter box and never asks the app to change the desktop wallpaper, so a run
cannot touch the user's pictures or desktop.

Only `playwright` is required; there is no pytest dependency.
"""

import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
import urllib.request

from playwright.sync_api import sync_playwright

import paths

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IS_WINDOWS = os.name == 'nt'


def _app_name():
    """The app name Electron derives `app.getPath('userData')` from."""
    try:
        with open(os.path.join(APP_DIR, 'package.json')) as handle:
            return json.load(handle)['name']
    except Exception:
        return 'wallpicker'


APP_NAME = _app_name()

# How long a single startup step may take. The app scans the configured
# picture directory and renders a thumbnail for every picture, so this is
# generous on purpose. Override with WALLPICKER_TEST_TIMEOUT (seconds).
DEFAULT_STARTUP_TIMEOUT_MS = int(
    os.environ.get('WALLPICKER_TEST_TIMEOUT', '900')) * 1000


def _electron_binary():
    """The Electron executable to launch.

    `node_modules/.bin/electron` is a POSIX shell shim; on Windows it is not
    an executable at all, so use the packaged binary instead.
    """
    if IS_WINDOWS:
        return os.path.join(APP_DIR, 'node_modules', 'electron', 'dist', 'electron.exe')
    return os.path.join(APP_DIR, 'node_modules', '.bin', 'electron')


ELECTRON_BIN = _electron_binary()

_ANSI = re.compile(r'\x1b\[[0-9;]*m')

# Shapes of a genuine renderer failure, matched against the console output.
# The app funnels its own failures through utils.log() (a plain console.log),
# so a real failure only ever shows up as log text - never as an uncaught
# exception. Both are therefore checked.
_ERROR_PATTERNS = (
    re.compile(r'^(EvalError|RangeError|TypeError|ReferenceError|SyntaxError|'
               r'SqliteError|Error)\b'),
    re.compile(r'\bError:'),
    re.compile(r'violates the following Content Security Policy'),
    re.compile(r"'unsafe-eval' is not an allowed source of script"),
    re.compile(r'\bUnhandled\b'),
    re.compile(r'\battempt to write a readonly database\b'),
)

# The renderer logs this as the very first thing of every startup, so the
# last occurrence marks where the startup under test begins.
_START_MARKER = 'set-userData-path'

# The worker's counterpart: it opens the thumbnail database while handling
# its very first message, so this is the first line it prints on every
# startup. The worker has its own list of lines, so it needs its own cut.
_WORKER_START_MARKER = 'SqliteDb.open'


def _strip_ansi(text):
    return _ANSI.sub('', text)


def _looks_like_error(text):
    stripped = text.strip()
    if not stripped:
        return False
    return any(pattern.search(stripped) for pattern in _ERROR_PATTERNS)


class TestFailure(AssertionError):
    """Raised by the expect_* helpers when an assertion does not hold."""


class SkipTest(Exception):
    """Raised by a case that cannot run, e.g. because nothing was configured."""


def expect_true(condition, message):
    if not condition:
        raise TestFailure(message)


def expect_eq(actual, expected, message):
    if actual != expected:
        raise TestFailure('%s (expected %r, got %r)' % (message, expected, actual))


def default_user_data_dir(app_name=APP_NAME):
    """The default `app.getPath('userData')` for the current platform.

    Computed from the platform convention, never hardcoded, so the harness
    works on any machine. The app's own answer wins when it is available.
    """
    home = os.path.expanduser('~')
    if sys.platform == 'darwin':
        base = os.path.join(home, 'Library', 'Application Support')
    elif IS_WINDOWS:
        base = os.environ.get('APPDATA') or os.path.join(home, 'AppData', 'Roaming')
    else:
        base = os.environ.get('XDG_CONFIG_HOME') or os.path.join(home, '.config')
    return os.path.join(base, app_name)


def _free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def _cdp_ready(port, proc, timeout):
    """Poll the CDP endpoint until Electron is serving it."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise TestFailure('Electron exited early with code %s' % proc.returncode)
        try:
            with urllib.request.urlopen('http://127.0.0.1:%d/json/version' % port, timeout=1):
                return True
        except Exception:
            time.sleep(0.1)
    raise TestFailure('Electron did not open CDP port %d within %ss' % (port, timeout))


class ElectronApp:
    """A running Electron instance with its renderer attached over CDP."""

    def __init__(self, launch_timeout=60):
        self.launch_timeout = launch_timeout
        self.proc = None
        self.pw = None
        self.browser = None
        self.page = None
        self.port = None
        # Every renderer failure seen since launch; the app must stay empty.
        self.errors = []
        # Every console line of the renderer, in order. Console lines printed
        # before the debugger attached are lost, so the suite never relies on
        # a log line alone - it always checks the resulting state as well.
        self.logs = []
        # The console of the image worker, which does the database work.
        self.worker_logs = []
        # How many errors were seen before the reload; they belong to the
        # cancelled first startup and are dropped once it is over.
        self.error_mark_at = 0
        # A test that provokes errors on purpose registers them here so the
        # per-case zero-error assertion does not fire on its own fixtures.
        self.expected_errors = []
        # Findings that are worth a human's attention but are not a
        # failure: a title and the lines to show.
        self.reports = []
        # Where the app keeps its data. Resolved while the app is running.
        self._user_data_dir = None
        # When the run started, in milliseconds. The database rows carry a
        # timestamp, so this tells "written during this run" from "left over
        # from an earlier run".
        self.started_at_ms = 0

    def allow_errors(self, *needles):
        """Accept renderer errors matching `needles` for the current case."""
        self.expected_errors = list(needles)

    def report(self, title, lines):
        """Record something for the user to look at, without failing.

        Used for findings that are not a defect of the app but are worth
        a human's attention, e.g. a picture whose real format differs
        from its extension. The lines are printed after the run and are
        also written to the report.
        """
        self.reports.append((title, list(lines)))

    def _unexpected_errors(self, mark):
        found = self.errors_since(mark)
        if not self.expected_errors:
            return found
        return [entry for entry in found
                if not any(needle in entry for needle in self.expected_errors)]

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self):
        self.port = _free_port()
        paths.ensure_output_dir()
        self.started_at_ms = int(time.time() * 1000)
        stdout_handle = open(paths.output_path(paths.ELECTRON_STDOUT_NAME), 'w')
        stderr_handle = open(paths.output_path(paths.ELECTRON_STDERR_NAME), 'w')
        popen_kwargs = dict(
            cwd=APP_DIR,
            stdout=stdout_handle,
            stderr=stderr_handle,
        )
        if IS_WINDOWS:
            # New process group so the whole tree can be killed at once.
            popen_kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs['start_new_session'] = True

        # Playwright is started before Electron: booting the driver is slow,
        # and doing it up front keeps the window between the app's launch
        # and the debugger attaching as short as possible.
        self.pw = sync_playwright().start()

        self.proc = subprocess.Popen(
            [ELECTRON_BIN, '.', '--remote-debugging-port=%d' % self.port],
            **popen_kwargs
        )
        _cdp_ready(self.port, self.proc, self.launch_timeout)

        self.browser = self.pw.chromium.connect_over_cdp('http://127.0.0.1:%d' % self.port)
        self.page = self._renderer_page()
        self.page.on('console', self._on_console)
        self.page.on('pageerror', self._on_pageerror)

        # The app may already have logged its first lines before the debugger
        # attached, and those are gone for good. Reloading the page restarts
        # the app from scratch with the console already attached, so the whole
        # startup is observed. The first, aborted startup is cancelled almost
        # immediately and costs little.
        self.page.reload(wait_until='load')

        # The errors of the cancelled first startup are dropped, so only the
        # ones of the startup under test are reported. There are few of
        # them, so removing them is safe. The wait pumps the event loop,
        # which is what delivers the console events in the first place.
        self.page.wait_for_timeout(200)
        del self.errors[:self.error_mark_at]
        self.error_mark_at = 0

        # The renderer builds its layout when the main process hands it the
        # user data path, so the status bar only exists once init() ran.
        self.wait_ready('#divStatusBarWrapper', timeout=self.launch_timeout * 1000)
        self._resolve_user_data_dir()
        return self

    def __exit__(self, *exc_info):
        try:
            if self.browser is not None:
                self.browser.close()
        except Exception:
            pass
        try:
            if self.pw is not None:
                self.pw.stop()
        except Exception:
            pass
        self._kill_app()
        return False

    def stop_app_normally(self, timeout=30):
        """Stop the app the way a user does, without signalling the group.

        Only the main process gets SIGTERM, so everything the app started
        is left to shut down on its own. That is what makes it possible to
        check whether they really do.

        Returns True when the app is gone.
        """
        if self.proc is None:
            return True
        if self.proc.poll() is not None:
            return True
        try:
            self.proc.terminate()
        except Exception:
            return False
        try:
            self.proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    @staticmethod
    def process_is_alive(pid):
        """Whether the process with this pid is still running."""
        try:
            os.kill(int(pid), 0)
        except OSError:
            return False
        return True

    @staticmethod
    def process_command(pid):
        """The command line of the process, or an empty string."""
        try:
            result = subprocess.run(['ps', '-o', 'command=', '-p', str(pid)],
                                    capture_output=True, text=True)
        except Exception:
            return ''
        return result.stdout.strip()

    def _kill_app(self):
        """Make sure no Electron process of this run survives.

        The app is started in its own process group, so the whole tree -
        the browser process and its helpers - is signalled at once. The
        process group is looked up before anything is killed, because the
        browser may exit on its own in the meantime and then the group id
        can no longer be read from the (reaped) child.
        """
        if self.proc is None:
            return
        try:
            group = os.getpgid(self.proc.pid)
        except Exception:
            group = None
        if self.proc.poll() is None:
            if IS_WINDOWS:
                self._kill_tree_windows()
            else:
                if group is not None:
                    try:
                        os.killpg(group, signal.SIGTERM)
                    except Exception:
                        pass
                try:
                    self.proc.terminate()
                except Exception:
                    pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            if not IS_WINDOWS:
                if group is not None:
                    try:
                        os.killpg(group, signal.SIGKILL)
                    except Exception:
                        pass
                try:
                    self.proc.kill()
                except Exception:
                    pass
            else:
                self._kill_tree_windows(force=True)
        except Exception:
            pass

    def _kill_tree_windows(self, force=False):
        """Terminate the Electron process and all of its children.

        `taskkill /T` walks the child processes, which is the Windows
        equivalent of killing the POSIX process group.
        """
        args = ['taskkill', '/F' if force else '/T', '/PID', str(self.proc.pid)]
        try:
            subprocess.run(args, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=15)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass

    def _renderer_page(self):
        """The page showing the app's index.html.

        Electron may also expose a DevTools window (the app opens one when
        it is not a released build), so the file:// page is picked by URL.
        """
        deadline = time.time() + self.launch_timeout
        while time.time() < deadline:
            for context in self.browser.contexts:
                for candidate in context.pages:
                    if candidate.url.startswith('file://'):
                        return candidate
            # `context.pages` is fetched from the server on every access, so
            # no event pump is needed here - unlike waiting for a console
            # message, which sits in the event queue.
            time.sleep(0.2)
        raise TestFailure('no file:// renderer page found over CDP')

    def _on_console(self, message):
        text = message.text
        # A worker message shows up here as well, so it is kept apart from
        # the renderer's own output to make the two readable in a report.
        if getattr(message, 'worker', None) is not None:
            self.worker_logs.append(text)
        else:
            self.logs.append(text)
        # The app reports failures through utils.log(), i.e. a plain
        # console.log, after catching them. So a real SQL/CSP failure never
        # arrives as an uncaught exception or as console.error - it only
        # shows up as log text. Match the shapes those messages take.
        if message.type == 'error' or _looks_like_error(text):
            self._record_error('console.%s: %s' % (message.type, text))

    def _on_pageerror(self, error):
        self._record_error('pageerror: %s' % error)

    def _record_error(self, entry):
        """Remember a failure, without reporting the same line twice."""
        if entry not in self.errors:
            self.errors.append(entry)

    # -- error tracking ----------------------------------------------------

    def error_mark(self):
        """A marker for the errors seen so far."""
        return len(self.errors)

    def errors_since(self, mark):
        return self.errors[mark:]

    def expect_no_errors(self, mark, context):
        new_errors = self._unexpected_errors(mark)
        if new_errors:
            raise TestFailure('%s produced renderer errors:\n  %s'
                              % (context, '\n  '.join(new_errors)))

    def _abort_on_renderer_error(self, mark, what):
        """Turn a renderer exception into an immediate, readable failure.

        Every wait in this suite is also an implicit error detector, so a
        broken app fails with its error message instead of looking hung.
        """
        new_errors = self._unexpected_errors(mark)
        if new_errors:
            raise TestFailure('aborted while waiting for %s:\n  %s'
                              % (what, '\n  '.join(new_errors)))

    # -- log watching ------------------------------------------------------

    def log_mark(self):
        """A marker for the console lines seen so far."""
        return len(self.logs)

    def logs_since(self, mark):
        return self.logs[mark:]

    def log_text_since(self, mark):
        return '\n'.join(self.logs_since(mark))

    @staticmethod
    def _since_last_start(logs, marker):
        """The lines from the last occurrence of `marker` on.

        The app is started twice: once before the debugger attaches and
        once after the reload. Only the second startup is under test, so
        everything before its first log line belongs to the cancelled
        first one.
        """
        for index in range(len(logs) - 1, -1, -1):
            if marker in logs[index]:
                return logs[index:]
        return []

    def startup_logs(self):
        """The console lines of the startup that follows the reload.

        The renderer logs `set-userData-path` and the worker logs
        `SqliteDb.open` at the very beginning of every startup, so the
        last occurrence of each marks where the startup under test
        begins. Everything before it belongs to the cancelled first one.

        Both sides need the cut: the worker opens the database in its
        very first message, so its lines from the cancelled startup are
        in the list as well whenever the debugger attached in time.
        """
        return (self._since_last_start(self.logs, _START_MARKER)
                + self._since_last_start(self.worker_logs,
                                         _WORKER_START_MARKER))

    def wait_for_log(self, needle, timeout=DEFAULT_STARTUP_TIMEOUT_MS,
                     what=None):
        """Wait until a console line containing `needle` was printed.

        The wait pumps the Playwright event loop on purpose: the synchronous
        API only delivers CDP events while a Playwright call is in flight, so
        a plain `time.sleep()` would leave the event queue untouched and the
        logs would never arrive.
        """
        description = what or ('the log line %r' % needle)
        mark = self.error_mark()
        deadline = time.time() + timeout / 1000.0
        while time.time() < deadline:
            for line in self.startup_logs():
                if needle in line:
                    return line
            self._abort_on_renderer_error(mark, description)
            self.page.wait_for_timeout(200)
        raise TestFailure('timed out after %dms waiting for %s' % (timeout, description))

    def wait_for_log_since(self, mark, needle, timeout=DEFAULT_STARTUP_TIMEOUT_MS,
                           what=None):
        """Wait for a console line that was printed after `mark`.

        Unlike `wait_for_log` this only looks at the lines that came in
        after the marker, so a line the app printed earlier cannot be
        mistaken for the one that is waited for.
        """
        description = what or ('the log line %r' % needle)
        error_mark = self.error_mark()
        deadline = time.time() + timeout / 1000.0
        while time.time() < deadline:
            for line in self.logs[mark:]:
                if needle in line:
                    return line
            self._abort_on_renderer_error(error_mark, description)
            self.page.wait_for_timeout(200)
        raise TestFailure('timed out after %dms waiting for %s' % (timeout, description))

    def expect_no_failure_marker(self, marker, context):
        """Fail when the app logged one of its own failure markers."""
        for line in self.startup_logs():
            if marker in line:
                raise TestFailure('%s logged a failure: %s' % (context, line.strip()))

    # -- app state ---------------------------------------------------------

    def _resolve_user_data_dir(self):
        """Find where the app keeps its data.

        The renderer knows the path (the main process sends it over IPC) and
        can be asked directly, which is exact. The platform convention is
        the fallback.
        """
        reported = None
        try:
            reported = self.page.evaluate(
                "() => window.require('@electron/remote').app.getPath('userData')")
        except Exception:
            reported = None
        self._user_data_dir = reported or default_user_data_dir()

    def user_data_dir(self):
        return self._user_data_dir

    def is_macos(self):
        """Whether the app runs on macOS.

        The app divides file sizes by 1000 on macOS and by 1024
        everywhere else, so the status bar is checked with the same rule.
        """
        return sys.platform == 'darwin'

    def db_path(self):
        return os.path.join(self._user_data_dir, 'thumbnail.sqlite')

    def thumb_dir(self):
        return os.path.join(self._user_data_dir, 'imageThumb')

    def config_path(self):
        return os.path.join(self._user_data_dir, 'ele-config.json')

    def read_config(self):
        """The app's own configuration file."""
        try:
            with open(self.config_path()) as handle:
                return json.load(handle)
        except Exception:
            return {}

    def configured_image_dir(self):
        """The picture directory the app is set up to scan."""
        return self.read_config().get('imageDir') or ''

    # -- the data the app produced -----------------------------------------

    def read_db(self):
        """The thumbnail table, opened read-only.

        Read-only so a check can never change a single byte of the app's
        database. The app must be closed when this is called, otherwise the
        file is still held open by the renderer.
        """
        connection = sqlite3.connect('file:%s?mode=ro' % self.db_path(), uri=True)
        try:
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")]
            if 'thumbnail' not in tables:
                return {'tables': tables, 'rows': None, 'paths': set(),
                        'last_used': {}, 'newest_last_used': None}
            rows = connection.execute(
                'SELECT path, last_used FROM thumbnail').fetchall()
            paths = {row[0] for row in rows}
            # The time of every row, so a check can tell the rows of this
            # run from the rows that were left over from an earlier one.
            last_used = {row[0]: row[1] for row in rows}
            row_count = connection.execute(
                'SELECT COUNT(*) FROM thumbnail').fetchone()[0]
            newest = connection.execute(
                'SELECT MAX(last_used) FROM thumbnail').fetchone()[0]
            return {'tables': tables, 'rows': row_count,
                    'paths': paths, 'last_used': last_used,
                    'newest_last_used': newest}
        finally:
            connection.close()

    def db_rows_updated_since(self, timestamp_ms):
        """How many thumbnail rows were written at or after `timestamp_ms`."""
        connection = sqlite3.connect('file:%s?mode=ro' % self.db_path(), uri=True)
        try:
            return connection.execute(
                'SELECT COUNT(*) FROM thumbnail WHERE last_used >= ?',
                (timestamp_ms,)).fetchone()[0]
        finally:
            connection.close()

    def db_paths_updated_since(self, timestamp_ms):
        """The thumbnail rows that were written at or after `timestamp_ms`."""
        db = self.read_db()
        return {path for path, last_used in db['last_used'].items()
                if last_used >= timestamp_ms}

    def thumbnail_files(self):
        """The thumbnail files on disk, as absolute paths."""
        try:
            names = os.listdir(self.thumb_dir())
        except OSError:
            return set()
        return {os.path.join(self.thumb_dir(), name) for name in names
                if os.path.isfile(os.path.join(self.thumb_dir(), name))}

    # -- page helpers ------------------------------------------------------

    def text(self, selector):
        return self.page.evaluate(
            '() => { const el = document.querySelector(%r); return el ? el.textContent : null; }'
            % selector)

    def count(self, selector):
        return self.page.evaluate('document.querySelectorAll(%r).length' % selector)

    def image_block_paths(self):
        """The paths of every rendered picture block.

        The path is kept in the `data-image-path` attribute of the block.
        """
        return self.page.evaluate(
            "() => [...document.querySelectorAll('#divImageList .imageBlock')]"
            ".map(el => el.getAttribute('data-image-path'))")

    def image_block_layout(self):
        """Where every rendered picture block sits in the grid.

        The blocks are put into rows by the layout of the page, so the
        row and the column of a block tell how far it is from another one.
        """
        return self.page.evaluate(
            "() => [...document.querySelectorAll('#divImageList .imageBlock')]"
            ".map(el => ({"
            "  path: el.getAttribute('data-image-path'),"
            "  top: el.offsetTop,"
            "  left: el.offsetLeft,"
            "  hidden: el.classList.contains('filterOut')"
            "}))")

    def blur_focus(self):
        """Move the focus off the filter box.

        The app ignores the arrow keys while an input has the focus, so
        the focus has to be somewhere else before they are pressed.
        """
        self.page.evaluate(
            "() => { const el = document.activeElement;"
            " if (el && el.blur) el.blur(); }")

    def visible_image_block_paths(self):
        """The paths of the picture blocks that are not filtered out.

        A filtered block carries the `filterOut` class, which the stylesheet
        turns into `display: none`.
        """
        return self.page.evaluate(
            "() => [...document.querySelectorAll("
            "'#divImageList .imageBlock:not(.filterOut)')]"
            ".map(el => el.getAttribute('data-image-path'))")

    def filter_text(self):
        """What is currently in the filter box."""
        return self.page.evaluate(
            "() => { const el = document.querySelector('#inputFilter');"
            " return el ? el.value : null; }")

    def set_filter_text(self, text):
        """Type into the filter box, the way a user does.

        The app only filters on Enter, so the Enter key is part of it.
        """
        self.page.fill('#inputFilter', text)
        self.page.press('#inputFilter', 'Enter')

    # -- the status bar ----------------------------------------------------

    def status_bar(self):
        """What the status bar shows for the selected picture."""
        return self.page.evaluate(
            "() => ({"
            "  size: (document.querySelector('#divImageSizeInfo') || {}).textContent || '',"
            "  fileSize: (document.querySelector('#divFileSizeInfo') || {}).textContent || '',"
            "  icc: (document.querySelector('#divIccInfo') || {}).textContent || '',"
            "  path: (document.querySelector('#divImagePath') || {}).textContent || ''"
            "})")

    def selected_image_path(self):
        """The path of the picture that is selected, or None."""
        return self.page.evaluate(
            "() => { const el = document.querySelector('#divImageList .imageBlock.imageSelected');"
            " return el ? el.getAttribute('data-image-path') : null; }")

    def selected_image_block_count(self):
        """How many picture blocks carry the selected class."""
        return self.count('#divImageList .imageBlock.imageSelected')

    def press_arrow(self, key):
        """Press an arrow key, the way a user does.

        The key goes to the window, not to an input, so the app moves the
        selection.
        """
        self.page.keyboard.press(key)

    def wait_ready(self, selector, timeout=DEFAULT_STARTUP_TIMEOUT_MS, state='attached'):
        """Wait for a selector, aborting early if the renderer throws."""
        mark = self.error_mark()
        try:
            self.page.wait_for_selector(selector, state=state, timeout=timeout)
        except Exception:
            self._abort_on_renderer_error(mark, selector)
            raise

    def wait_for_pictures(self, timeout=DEFAULT_STARTUP_TIMEOUT_MS):
        """Wait until the app has rendered the pictures.

        The app renders the pictures once the worker finished the scan, so
        the number of rendered blocks is the number of pictures that were
        found. The wait is needed by every suite that runs on its own,
        without the startup suite before it.
        """
        deadline = time.time() + timeout / 1000.0
        while time.time() < deadline:
            blocks = self.image_block_paths()
            if blocks:
                return blocks
            self.page.wait_for_timeout(200)
        return []

    def wait_for_visible_count(self, expected, timeout=DEFAULT_STARTUP_TIMEOUT_MS):
        """Wait until exactly `expected` picture blocks are visible."""
        deadline = time.time() + timeout / 1000.0
        while time.time() < deadline:
            if len(self.visible_image_block_paths()) == expected:
                return True
            self.page.wait_for_timeout(200)
        return False


class Suite:
    """A named group of test cases."""

    def __init__(self, name):
        self.name = name
        self.cases = []
        self.finalize_cases = []
        self.post_cases = []

    def case(self, title):
        def decorator(fn):
            self.cases.append((title, fn))
            return fn
        return decorator

    def finalize(self, title):
        """Register a check that runs after every case, app still running.

        Used for checks that need the app to be stopped the way a user
        stops it, so that what the app started has to shut down on its
        own. The check stops the app itself.
        """
        def decorator(fn):
            self.finalize_cases.append((title, fn))
            return fn
        return decorator

    def post(self, title):
        """Register a check that runs after the app has been closed.

        Used for checks that need the database to be released, such as
        reading the thumbnail table.
        """
        def decorator(fn):
            self.post_cases.append((title, fn))
            return fn
        return decorator


class Runner:
    """Runs every suite and prints a report. Exit code 1 on any failure."""

    GREEN = '\033[32m'
    RED = '\033[31m'
    YELLOW = '\033[33m'
    DIM = '\033[2m'
    RESET = '\033[0m'

    def __init__(self, only=None, fail_fast=False):
        self.suites = []
        self.only = only
        self.fail_fast = fail_fast
        # The findings that are worth a human's attention. Filled in
        # while the run is going on.
        self._reports = []

    def add(self, suite):
        self.suites.append(suite)

    def run(self):
        passed, failed, skipped = 0, [], 0
        results = []
        log_lines = []
        aborted = False

        def emit(line=''):
            print(line)
            log_lines.append(line)

        paths.reset_output_dir()
        app = ElectronApp()
        emit(self.DIM + 'launching electron (one instance for the whole run)...' + self.RESET)
        with app:
            for suite in self.suites:
                if aborted:
                    break
                emit('\n%s== %s ==%s' % (self.YELLOW, suite.name, self.RESET))
                for title, fn in suite.cases:
                    if self.only and self.only not in title and self.only not in suite.name:
                        continue
                    mark = app.error_mark()
                    app.allow_errors()
                    started = time.time()
                    try:
                        fn(app)
                        app.expect_no_errors(mark, title)
                    except SkipTest as exc:
                        elapsed = time.time() - started
                        skipped += 1
                        results.append({
                            'suite': suite.name, 'case': title, 'status': 'skip',
                            'seconds': round(elapsed, 2), 'message': str(exc),
                        })
                        emit('  %sskip%s %s %s(%s)%s'
                             % (self.YELLOW, self.RESET, title, self.DIM, exc, self.RESET))
                        continue
                    except Exception as exc:
                        elapsed = time.time() - started
                        errors = app._unexpected_errors(mark)
                        failed.append((suite.name, title, exc, traceback.format_exc()))
                        results.append({
                            'suite': suite.name, 'case': title, 'status': 'fail',
                            'seconds': round(elapsed, 2),
                            'message': str(exc), 'renderer_errors': errors,
                        })
                        emit('  %sFAIL%s %s %s(%.1fs)%s'
                             % (self.RED, self.RESET, title, self.DIM, elapsed, self.RESET))
                        # A renderer exception is systemic, not a one-off: every
                        # remaining case would burn its full timeout and the run
                        # would look hung. Stop here instead.
                        if self.fail_fast or errors:
                            aborted = True
                            if not self.fail_fast and errors:
                                emit('    %srenderer error - stopping the run%s'
                                     % (self.DIM, self.RESET))
                            break
                        continue
                    elapsed = time.time() - started
                    passed += 1
                    results.append({
                        'suite': suite.name, 'case': title, 'status': 'pass',
                        'seconds': round(elapsed, 2),
                    })
                    emit('  %sok%s   %s %s(%.1fs)%s'
                         % (self.GREEN, self.RESET, title, self.DIM, elapsed, self.RESET))

            # The checks that need the app to be stopped the way a user
            # stops it. They run while the app is still up, because they
            # are the ones that stop it.
            for suite in self.suites:
                for title, fn in suite.finalize_cases:
                    if self.only and self.only not in title and self.only not in suite.name:
                        continue
                    started = time.time()
                    try:
                        fn(app)
                        app.expect_no_errors(app.error_mark(), title)
                    except SkipTest as exc:
                        elapsed = time.time() - started
                        skipped += 1
                        results.append({
                            'suite': suite.name, 'case': title, 'status': 'skip',
                            'seconds': round(elapsed, 2), 'message': str(exc),
                        })
                        emit('  %sskip%s %s %s(%s)%s'
                             % (self.YELLOW, self.RESET, title, self.DIM, exc, self.RESET))
                        continue
                    except Exception as exc:
                        elapsed = time.time() - started
                        failed.append((suite.name, title, exc, traceback.format_exc()))
                        results.append({
                            'suite': suite.name, 'case': title, 'status': 'fail',
                            'seconds': round(elapsed, 2),
                            'message': str(exc), 'renderer_errors': [],
                        })
                        emit('  %sFAIL%s %s %s(%.1fs)%s'
                             % (self.RED, self.RESET, title, self.DIM, elapsed, self.RESET))
                        continue
                    elapsed = time.time() - started
                    passed += 1
                    results.append({
                        'suite': suite.name, 'case': title, 'status': 'pass',
                        'seconds': round(elapsed, 2),
                    })
                    emit('  %sok%s   %s %s(%.1fs)%s'
                         % (self.GREEN, self.RESET, title, self.DIM, elapsed, self.RESET))

        # The checks that need the app to be closed first, so the database
        # is no longer held open by the renderer.
        for suite in self.suites:
            for title, fn in suite.post_cases:
                if self.only and self.only not in title and self.only not in suite.name:
                    continue
                started = time.time()
                try:
                    fn(app)
                except SkipTest as exc:
                    elapsed = time.time() - started
                    skipped += 1
                    results.append({
                        'suite': suite.name, 'case': title, 'status': 'skip',
                        'seconds': round(elapsed, 2), 'message': str(exc),
                    })
                    emit('  %sskip%s %s %s(%s)%s'
                         % (self.YELLOW, self.RESET, title, self.DIM, exc, self.RESET))
                    continue
                except Exception as exc:
                    elapsed = time.time() - started
                    failed.append((suite.name, title, exc, traceback.format_exc()))
                    results.append({
                        'suite': suite.name, 'case': title, 'status': 'fail',
                        'seconds': round(elapsed, 2),
                        'message': str(exc), 'renderer_errors': [],
                    })
                    emit('  %sFAIL%s %s %s(%.1fs)%s'
                         % (self.RED, self.RESET, title, self.DIM, elapsed, self.RESET))
                    continue
                elapsed = time.time() - started
                passed += 1
                results.append({
                    'suite': suite.name, 'case': title, 'status': 'pass',
                    'seconds': round(elapsed, 2),
                })
                emit('  %sok%s   %s %s(%.1fs)%s'
                     % (self.GREEN, self.RESET, title, self.DIM, elapsed, self.RESET))

        # The findings that are not a failure, but that the user should
        # look at. They are printed before the summary, with a banner, so
        # they cannot be lost in the noise of the test results.
        for title, lines in app.reports:
            banner = '=' * 72
            emit('%s%s%s' % (self.YELLOW, banner, self.RESET))
            emit('%s  !!  REPORT: %s%s' % (self.YELLOW, title, self.RESET))
            emit('%s%s%s' % (self.YELLOW, banner, self.RESET))
            for line in lines:
                emit('  %s' % line)
            emit('%s%s%s' % (self.YELLOW, banner, self.RESET))
            emit('')

        self._reports = list(app.reports)

        emit('')
        if aborted:
            emit('%saborted after the first failure%s' % (self.RED, self.RESET))
        if failed:
            for suite_name, title, exc, tb in failed:
                emit('%sFAILED%s %s / %s' % (self.RED, self.RESET, suite_name, title))
                if isinstance(exc, TestFailure):
                    emit('    %s' % exc)
                else:
                    emit(self.DIM + tb + self.RESET)
            emit('\n%s%d passed, %d failed%s'
                 % (self.RED, passed, len(failed), self.RESET))
        else:
            emit('%sall %d tests passed%s' % (self.GREEN, passed, self.RESET))
        if skipped:
            emit('%s%d skipped%s' % (self.DIM, skipped, self.RESET))
        if self._reports:
            # The run is green, but there is something to look at. Say so
            # next to the result, so it is not read as a clean run.
            emit('%s!! %d report(s) to look at - see above%s'
                 % (self.YELLOW, len(self._reports), self.RESET))

        self._write_artifacts(log_lines, results, passed, len(failed))
        return 1 if failed else 0

    def _write_artifacts(self, log_lines, results, passed, failed):
        """Persist the run under test/output/ for later inspection."""
        try:
            directory = paths.ensure_output_dir()
            plain = '\n'.join(_strip_ansi(line) for line in log_lines)
            with open(os.path.join(directory, paths.LOG_NAME), 'w') as handle:
                handle.write(plain + '\n')
            with open(os.path.join(directory, paths.REPORT_NAME), 'w') as handle:
                json.dump({
                    'passed': passed,
                    'failed': failed,
                    'total': passed + failed,
                    'results': results,
                    'reports': [{'title': title, 'lines': lines}
                                for title, lines in self._reports],
                }, handle, indent=2, ensure_ascii=False)
            print(self.DIM + 'artefacts: %s' % directory + self.RESET)
        except Exception as exc:  # never fail the run because of logging
            print(self.DIM + 'could not write artefacts: %s' % exc + self.RESET)


def main(runner):
    sys.exit(runner.run())
