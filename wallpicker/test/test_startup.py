"""The startup scenario: from launching the app to the worker finishing up.

The app starts up in a fixed order:

    1. the main process hands the user data path to the renderer,
    2. the renderer starts the image worker, which opens the thumbnail
       database and creates its table,
    3. the worker scans the configured picture directory,
    4. the renderer renders the pictures and the worker generates their
       thumbnails, recording every thumbnail in the database,
    5. the worker removes the thumbnails that expired,
    6. the worker creates the imagetag table and drops the imagetag rows
       whose thumbnail is gone.

This suite walks exactly that sequence. It only ever observes: no button is
clicked, the filter box is left alone and the wallpaper is never touched.
"""

import os
import re
import signal
import sqlite3
import time

import pictures as pictures_mod
from base import Suite, SkipTest, expect_eq, expect_true

suite = Suite('startup')


def _read_imagetag(app):
    """The imagetag table and the paths of the thumbnail table, read-only.

    The thumbnail table has no hash column: the hash is the name of the
    thumbnail file, so the paths are handed over and the caller derives
    the hashes the way the app does.
    """
    connection = sqlite3.connect('file:%s?mode=ro' % app.db_path(), uri=True)
    try:
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")]
        if 'imagetag' not in tables:
            return {'exists': False}
        columns = [(row[1], row[2], row[3]) for row in
                   connection.execute('PRAGMA table_info(imagetag)')]
        indexes = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' "
            "AND tbl_name = 'imagetag' AND name NOT LIKE 'sqlite_%'")]
        tag_rows = connection.execute('SELECT id, hash FROM imagetag').fetchall()
        thumb_paths = [row[0] for row in
                       connection.execute('SELECT path FROM thumbnail')]
        return {
            'exists': True,
            'columns': columns,
            'indexes': indexes,
            'tag_rows': tag_rows,
            'thumb_paths': thumb_paths,
        }
    finally:
        connection.close()


def _thumbnail_hashes(thumb_paths):
    """The hashes of the thumbnail table, the way the app derives them.

    The app uses `path.basename(p, path.extname(p))`, which is the file
    name without its extension.
    """
    return {os.path.splitext(os.path.basename(path))[0]
            for path in thumb_paths}


def _require_picture_dir(app):
    """Skip the case when no picture directory is configured.

    Without a directory the app has nothing to scan, so steps 3 to 5 of the
    startup never happen.
    """
    image_dir = app.configured_image_dir()
    if not image_dir:
        raise SkipTest('no picture directory is configured')
    return image_dir


def _normalize(text):
    """Collapse every kind of space into a single plain space.

    The path bar renders spaces as non-breaking spaces, so a plain
    comparison would never match.
    """
    return re.sub(r'\s+', ' ', (text or '').replace('\xa0', ' ')).strip()


def _known_thumbnail_paths(app):
    """The thumbnail paths of the pictures that are in the configured directory.

    The thumbnail is named after the picture it belongs to, so the name is
    all that is compared - no file of the picture directory is touched.
    """
    known = set()
    for picture_path, stat in pictures_mod.find_pictures(
            app.configured_image_dir()):
        known |= pictures_mod.thumbnail_candidates(picture_path, stat,
                                                   app.thumb_dir())
    return known


@suite.case('the app starts and the worker creates the thumbnail table')
def _(app):
    # The renderer builds its layout when the main process hands it the
    # user data path, so the status bar only exists once init() ran.
    app.wait_ready('#divStatusBarWrapper')

    expect_true(os.path.isdir(app.user_data_dir()),
                'the user data directory does not exist')
    expect_true(os.path.isfile(app.db_path()),
                'the thumbnail database does not exist')
    expect_true(os.path.isdir(app.thumb_dir()),
                'the thumbnail directory does not exist')

    # The worker opens the database and creates its table. A database that
    # was opened read-only would fail right here.
    app.wait_for_log('initWorker.onInitWorker, create table success.',
                     what='the thumbnail table to be created')
    app.expect_no_failure_marker('init table error', 'the worker')


@suite.case('the worker scans the configured picture directory')
def _(app):
    image_dir = _require_picture_dir(app)

    app.wait_for_log('initWorker.onScanImageDir, scanDuration=',
                     what='the directory scan')
    app.expect_no_failure_marker('onScanImageDir, error', 'the directory scan')

    # The scanned directory is shown in the path bar.
    path_text = _normalize(app.text('#divPathContent'))
    expect_true(path_text, 'the path bar is empty')
    leaf = _normalize(os.path.basename(image_dir.rstrip(os.sep)))
    expect_true(leaf in path_text,
                'the path bar does not show the configured directory')

    # The pictures are rendered as image blocks once the scan is done.
    app.wait_ready('.imageBlock')
    expect_true(app.count('.imageBlock') > 0, 'no picture was rendered')


@suite.case('the worker generates the thumbnails')
def _(app):
    _require_picture_dir(app)

    app.wait_for_log('generateImageThumbnailInWorker, finished, genThumbCount=',
                     what='the thumbnail generation to finish')
    app.expect_no_failure_marker('initWorker.webWorkerImage, error',
                                 'the thumbnail generation')
    app.expect_no_failure_marker('onUpdateImageThumbnailDb, error',
                                 'the thumbnail database updates')


@suite.case('the worker cleans up the expired thumbnails')
def _(app):
    _require_picture_dir(app)

    app.wait_for_log('initWorker.onClearImageThumbnail, finished, dbChanges=',
                     what='the thumbnail cleanup')
    app.expect_no_failure_marker('onClearImageThumbnail, error',
                                 'the thumbnail cleanup')


# The three checks below look at the data the app produced instead of at its
# own log output. The app is closed before they run, so the database is no
# longer held open by the renderer and can be read safely.

@suite.post('the thumbnail database was updated during this run')
def _(app):
    _require_picture_dir(app)

    db = app.read_db()
    expect_true('thumbnail' in db['tables'],
                'the thumbnail table is missing (tables: %s)' % db['tables'])
    expect_true(db['rows'] and db['rows'] > 0,
                'the thumbnail table is empty')

    # Every picture the app saw is recorded in the database, so the rows
    # have been refreshed - with the time of this run - while the app was
    # starting up. A database that was opened read-only would leave the
    # old timestamps in place.
    updated = app.db_rows_updated_since(app.started_at_ms)
    expect_true(updated > 0,
                'no thumbnail row was written during this run, so the '
                'database was not updated')

    # The rows of the pictures that are still there have all been
    # refreshed. A row whose picture is gone is left alone by the app -
    # the database is a cache with an expiry, so such a row is only
    # removed once it expires. It must not be refreshed, because the app
    # never sees the picture it belongs to.
    known = _known_thumbnail_paths(app)
    current = known & db['paths']
    expect_true(current, 'not a single thumbnail row belongs to a picture '
                         'of the configured directory')
    stale = [path for path in current
             if db['last_used'].get(path, 0) < app.started_at_ms]
    expect_true(not stale,
                '%d thumbnail row(s) of the pictures that are still there '
                'were not written during this run, e.g. %s'
                % (len(stale), [os.path.basename(p) for p in stale[:3]]))


@suite.post('every thumbnail is on disk and in the database')
def _(app):
    _require_picture_dir(app)

    db = app.read_db()
    files = app.thumbnail_files()

    expect_true(len(files) > 0, 'no thumbnail file was written')

    # A thumbnail that the database does not know about is a leftover: the
    # worker is supposed to delete those.
    orphans = files - db['paths']
    expect_true(not orphans,
                '%d thumbnail file(s) are on disk but not in the database, '
                'e.g. %s' % (len(orphans), sorted(orphans)[:3]))

    # A thumbnail the database knows about but that is gone from disk is a
    # record without a file.
    missing = db['paths'] - files
    expect_true(not missing,
                '%d thumbnail(s) are in the database but not on disk, '
                'e.g. %s' % (len(missing), sorted(missing)[:3]))


@suite.post('no expired thumbnail is left behind')
def _(app):
    _require_picture_dir(app)

    db = app.read_db()
    newest = db.get('newest_last_used')
    expect_true(newest is not None, 'the thumbnail table has no timestamp')

    # The worker deletes the rows that expired, so none of them may be
    # left. The expiry is a week, the same as the app uses.
    expire_seconds = 7 * 24 * 3600
    threshold = int(time.time() * 1000) - expire_seconds * 1000
    connection = sqlite3.connect('file:%s?mode=ro' % app.db_path(), uri=True)
    try:
        expired = connection.execute(
            'SELECT COUNT(*) FROM thumbnail WHERE last_used < ?',
            (threshold,)).fetchone()[0]
    finally:
        connection.close()

    expect_true(expired == 0,
                '%d expired thumbnail row(s) are still in the database'
                % expired)


@suite.post('every picture of the configured directory is accounted for')
def _(app):
    image_dir = _require_picture_dir(app)

    db = app.read_db()
    db_paths = db['paths']
    thumb_dir = app.thumb_dir()

    pictures = pictures_mod.find_pictures(image_dir)
    expect_true(pictures, 'no picture was found in the configured directory')

    # Every row the app wrote during this run has to belong to a picture
    # that is really in the configured directory. The thumbnail is named
    # after the picture it belongs to, so the name is all that is compared
    # - no file of the picture directory is touched.
    #
    # A row that was NOT written during this run is not checked here: the
    # database is a cache with an expiry, so a row of a picture that has
    # been deleted since stays in the database until it expires. The app
    # cannot know that the picture is gone - the row only stores the name
    # of the thumbnail, which is a hash - so it leaves the row alone.
    known = _known_thumbnail_paths(app)
    written = app.db_paths_updated_since(app.started_at_ms)
    unknown = written - known
    expect_true(not unknown,
                '%d database row(s) written during this run do not belong '
                'to any picture of the configured directory' % len(unknown))

    # Every picture that is big enough to get a thumbnail of its own has to
    # be recorded. Small pictures are skipped by the app on purpose, and
    # pictures it cannot read are skipped as well.
    small = unreadable = 0
    missing = []
    for picture_path, stat in pictures:
        size = pictures_mod.picture_size(picture_path)
        if size is None or not min(size) > 0:
            unreadable += 1
            continue
        if pictures_mod.is_small(*size):
            small += 1
            continue
        candidates = pictures_mod.thumbnail_candidates(picture_path, stat, thumb_dir)
        if not candidates & db_paths:
            missing.append(picture_path)

    expect_true(not missing,
                '%d picture(s) are big enough for a thumbnail but are not '
                'recorded in the database, e.g. %s'
                % (len(missing), [os.path.basename(p) for p in missing[:3]]))

    # The pictures whose real format differs from their extension are
    # reported, not failed: the app picks a picture by its extension and
    # then reads it with sharp, so it handles them correctly. The test is
    # the one that cannot read them, because picture_size() only knows
    # PNG and JPEG - the same range the app scans for. Every one of them
    # is listed, so it can be looked at.
    mismatches = pictures_mod.format_mismatches(image_dir)
    if mismatches:
        lines = []
        lines.append('The file extension does NOT match the real format '
                     'of these %d picture(s):' % len(mismatches))
        lines.append('')
        for path, extension, actual in mismatches:
            lines.append('    extension .%s  ->  real format %s'
                         % (extension, actual))
            lines.append('        %s' % path)
        lines.append('')
        lines.append('The app picks a picture by its extension and then '
                     'reads it with sharp,')
        lines.append('so it handles these correctly. This is NOT an app '
                     'bug.')
        lines.append('The test only decodes PNG and JPEG - the same range '
                     'the app scans for -')
        lines.append('so these %d picture(s) are skipped by the size '
                     'check above.' % len(mismatches))
        app.report('the file extension does not match the real format of '
                   '%d picture(s)' % len(mismatches), lines)


@suite.post('the imagetag table has the designed shape')
def _(app):
    # The renderer only asks the worker for the tags on macOS, so the table
    # is not created anywhere else.
    if not app.is_macos():
        raise SkipTest('the imagetag table is only created on macOS')
    _require_picture_dir(app)

    # The table is created by initImageTagsWorker, which returns early when
    # the app does not run on macOS - the ImageTags binary is a macOS build.
    # So on any other platform there is no table to check.
    if not app.is_macos():
        raise SkipTest('the imagetag table is only created on macOS')

    db = _read_imagetag(app)
    expect_true(db['exists'], 'the imagetag table is missing')

    # The columns, in order, with the type and the NOT NULL flag. The id is
    # the primary key, so it carries no NOT NULL of its own.
    expect_eq(db['columns'],
              [('id', 'INTEGER', 0),
               ('hash', 'varchar(1024)', 1),
               ('path', 'varchar(1024)', 1),
               ('tags', 'TEXT', 1),
               ('colors', 'TEXT', 1),
               ('last_updated', 'INTEGER', 1)],
              'the imagetag table does not have the designed columns')

    # The lookups filter on the hash, so that column is indexed.
    expect_eq(db['indexes'], ['idx_imagetag_hash'],
              'the imagetag table does not have the designed index')


@suite.post('every imagetag row still has a thumbnail')
def _(app):
    """The app drops an imagetag row once its thumbnail expired.

    Nothing is written by the test, so this holds trivially while the
    table is empty. It becomes the check of the cleanup once the tags are
    stored.
    """
    if not app.is_macos():
        raise SkipTest('the imagetag table is only created on macOS')
    _require_picture_dir(app)

    # The table only exists on macOS, see the case above.
    if not app.is_macos():
        raise SkipTest('the imagetag table is only created on macOS')

    db = _read_imagetag(app)
    expect_true(db['exists'], 'the imagetag table is missing')

    thumb_hashes = _thumbnail_hashes(db['thumb_paths'])
    orphans = [(row_id, tag_hash) for row_id, tag_hash in db['tag_rows']
               if tag_hash not in thumb_hashes]
    expect_true(not orphans,
                '%d imagetag row(s) have no thumbnail any more, e.g. %s'
                % (len(orphans), orphans[:3]))


def _started_image_tags_pids(app):
    """The pids of every ImageTags daemon the app reported as started."""
    started = []
    for line in app.logs:
        if 'initWorker.onInitImageTags, success' in line:
            # The log is the format string followed by its arguments, so the
            # pid is the token before the binPath.
            for token in line.split():
                if token.isdigit():
                    started.append(token)
                    break
    return started


def _image_tags_pids(app):
    """The pids of the ImageTags daemons the app reported as started.

    A daemon that exited is reported by the app as well, so the pids that
    were started and not reported as gone are the ones still expected to
    be running.
    """
    started = []
    exited = set()
    for line in app.logs:
        if 'initWorker.onInitImageTags, success' in line:
            # The log is the format string followed by its arguments, so the
            # pid is the token before the binPath.
            for token in line.split():
                if token.isdigit():
                    started.append(token)
                    break
        elif 'initWorker.onImageTagsExited' in line:
            for token in line.split():
                if token.isdigit():
                    exited.add(token)
                    break
    return [pid for pid in started if pid not in exited]


@suite.case('the image tags daemon is started')
def _(app):
    """The app reports the daemon it started, with the right binary.

    The round stops the daemon when it is over, and this case runs after
    the round, so the process may be gone already - what is checked here
    is what the app reported. A daemon that is still alive is checked as
    well.
    """
    if not app.is_macos():
        raise SkipTest('the ImageTags binary is a macOS build')

    line = app.wait_for_log('initWorker.onInitImageTags, success',
                            what='the image tags daemon to be started')
    started = _started_image_tags_pids(app)
    expect_true(started, 'the app reported no image tags daemon: %s'
                % line.strip())

    # The log is the format string followed by its arguments: the pid and
    # then the path of the binary.
    expect_true('MLImageTags' in line,
                'the daemon was not started from the ImageTags binary: %s'
                % line.strip())

    for pid in started:
        if not app.process_is_alive(pid):
            # Stopped by the round already, which the case below checks.
            continue
        command = app.process_command(pid)
        expect_true('MLImageTags' in command,
                    'the process %s is not the image tags binary: %s'
                    % (pid, command))
        expect_true(' -d' in command,
                    'the image tags daemon %s was not started in daemon '
                    'mode: %s' % (pid, command))


@suite.case('the image tags daemon is stopped when the round is over')
def _(app):
    """Nothing asks the daemon for anything after the round, so it is stopped.

    The app stops it itself once the tag loop has finished, so no daemon is
    left idling until the app is closed.
    """
    if not app.is_macos():
        raise SkipTest('the ImageTags binary is a macOS build')

    app.wait_for_log('generateImageTagInWorker, finished',
                     what='the tag loop to finish')

    # The app reports every daemon it started, and every one it stopped.
    started = _started_image_tags_pids(app)
    exited = set()
    for line in app.logs:
        if 'initWorker.onImageTagsExited' in line:
            for token in line.split():
                if token.isdigit():
                    exited.add(token)
                    break

    expect_true(started, 'the app started no image tags daemon')
    left = [pid for pid in started if pid not in exited]
    expect_true(not left,
                'the image tags daemon(s) %s were not stopped after the '
                'round' % left)

    # And they are really gone, not only reported as gone.
    deadline = time.time() + 15
    alive = [pid for pid in started if pid not in exited]
    while alive and time.time() < deadline:
        alive = [pid for pid in alive if app.process_is_alive(pid)]
        if alive:
            time.sleep(0.3)
    expect_true(not alive,
                'the image tags daemon(s) %s are still running' % alive)


@suite.finalize('the image tags daemon exits with the app')
def _(app):
    """Stopping the app the way a user does has to stop the daemon too.

    Only the main process is signalled here, so the daemon is not killed
    by this test: it has to go away on its own when the app is gone.
    """
    if not app.is_macos():
        raise SkipTest('the ImageTags binary is a macOS build')

    # The round stops its own daemon, so there is usually none left here.
    # Whatever is still alive has to go away with the app.
    pids = _image_tags_pids(app)
    for pid in pids:
        expect_true(app.process_is_alive(pid),
                    'the image tags daemon %s is not running before the app '
                    'is stopped' % pid)

    expect_true(app.stop_app_normally(), 'the app did not stop')

    # The daemon reads the end of its input and shuts down, which takes a
    # moment.
    deadline = time.time() + 15
    alive = list(pids)
    while alive and time.time() < deadline:
        alive = [pid for pid in alive if app.process_is_alive(pid)]
        if alive:
            time.sleep(0.3)

    # Whatever is left is cleaned up, so a failure does not leak processes.
    for pid in alive:
        try:
            os.kill(int(pid), signal.SIGKILL)
        except OSError:
            pass

    expect_true(not alive,
                'the image tags daemon(s) %s outlived the app' % alive)


# The paths the tag query loop went through. The loop runs while the app is
# up, so they are captured there and used by the check that reads the
# database after the app is closed.
_tag_loop_paths = []


def _tag_loop_counts(app):
    """The counts the tag query loop logged when it finished.

    The app logs a format string followed by its arguments, so the numbers
    at the end of the line are the image count, the number of pictures
    that had a tag row, and the duration.
    """
    for line in app.startup_logs():
        if 'generateImageTagInWorker, finished' not in line:
            continue
        numbers = [token for token in line.split() if token.isdigit()]
        if len(numbers) < 2:
            return None
        return {'imageCount': int(numbers[0]), 'foundTagCount': int(numbers[1])}
    return None


def _picture_hashes(paths):
    """The hashes the app derives for these pictures.

    The app hashes the path, the size and the modification time, and it
    rounds the time down to whole milliseconds, so both roundings are
    offered here and a picture counts as known when either matches.
    """
    hashes = {}
    for path in paths:
        try:
            stat = os.lstat(path)
        except OSError:
            continue
        candidates = set()
        for mtime_ms in (int(stat.st_mtime * 1000), int(stat.st_mtime * 1000) + 1):
            candidates.add(pictures_mod.hash_md5(
                '%s|%d|%d' % (path, stat.st_size, mtime_ms)))
        hashes[path] = candidates
    return hashes


@suite.case('the tag query loop covers every picture')
def _(app):
    """The loop runs to the end and reports every picture."""
    if not app.is_macos():
        raise SkipTest('the tag loop only runs when the daemon starts')

    line = app.wait_for_log('generateImageTagInWorker, finished',
                            what='the tag query loop to finish')
    counts = _tag_loop_counts(app)
    expect_true(counts is not None,
                'the tag query loop logged no counts: %s' % line.strip())

    rendered = app.image_block_paths()
    _tag_loop_paths[:] = rendered
    expect_eq(counts['imageCount'], len(rendered),
              'the tag query loop did not cover every rendered picture')

    # The loop is cancelled by a new scan, so a `stop` line means the round
    # was cut short. None is expected in a plain startup.
    stopped = [line for line in app.startup_logs()
               if 'generateImageTagInWorker, stop' in line]
    expect_true(not stopped,
                'the tag query loop was stopped by the sentinel: %s'
                % (stopped[0].strip() if stopped else ''))

    # A failed lookup would leave a hole in the round.
    failed = [line for line in app.startup_logs()
              if 'initWorker.onGenerateImageTag, error' in line]
    expect_true(not failed,
                'a tag lookup failed: %s'
                % (failed[0].strip() if failed else ''))

    # A row whose JSON cannot be read is reported and treated as no row.
    broken = [line for line in app.startup_logs()
              if 'generateImageTag, parse error' in line]
    expect_true(not broken,
                'a stored tag could not be read: %s'
                % (broken[0].strip() if broken else ''))


@suite.post('the tag loop found a row for every picture that has one')
def _(app):
    """The count the loop logged has to match the table.

    This is what makes the loop check more than its own log: the number of
    pictures it reported as having a tag is compared with the rows that are
    really in the database. The table is empty until the tags are stored,
    so both sides are zero for now.
    """
    if not app.is_macos():
        raise SkipTest('the tag loop only runs when the daemon starts')
    if not _tag_loop_paths:
        raise SkipTest('the tag query loop did not run')

    counts = _tag_loop_counts(app)
    expect_true(counts is not None,
                'the tag query loop logged no counts')

    db = _read_imagetag(app)
    expect_true(db['exists'], 'the imagetag table is missing')
    stored = {tag_hash for _row_id, tag_hash in db['tag_rows']}

    # The loop looked up the hash of every picture it went through.
    hashes = _picture_hashes(_tag_loop_paths)
    expected = sum(1 for candidates in hashes.values()
                  if candidates & stored)

    expect_eq(counts['foundTagCount'], expected,
              'the tag query loop found a different number of pictures '
              'than the imagetag table holds')
