"""The startup scenario: from launching the app to the worker finishing up.

The app starts up in a fixed order:

    1. the main process hands the user data path to the renderer,
    2. the renderer starts the image worker, which opens the thumbnail
       database and creates its table,
    3. the worker scans the configured picture directory,
    4. the renderer renders the pictures and the worker generates their
       thumbnails, recording every thumbnail in the database,
    5. the worker removes the thumbnails that expired.

This suite walks exactly that sequence. It only ever observes: no button is
clicked, the filter box is left alone and the wallpaper is never touched.
"""

import os
import re

from base import Suite, SkipTest, expect_true

suite = Suite('startup')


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
