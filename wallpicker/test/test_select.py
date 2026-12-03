"""Selecting a picture: the status bar and the arrow keys.

The pictures are never clicked. The random button of the toolbar picks one
and the arrow keys move the selection from there.

Every picture that gets selected is checked against the status bar: the
size, the file size, the ICC profile name and the path have to be the
ones of the picture that is really selected.

Everything here is read-only. The status bar is filled by the app itself
and the checks only read the file system.
"""

import os

import pictures as pictures_mod
from base import Suite, SkipTest, expect_eq, expect_true

suite = Suite('select')


# --- helpers ---------------------------------------------------------------

def _require_pictures(app):
    """The rendered picture blocks, or skip when there are none."""
    blocks = app.wait_for_pictures() or app.image_block_paths()
    if not blocks:
        raise SkipTest('no picture was rendered')
    return blocks


def _plain(text):
    """Undo what the app does to the text it puts into the status bar.

    The app escapes the text before putting it into the page: a space
    becomes a non-breaking space, so the text of the element is compared
    with the spaces turned back into plain ones.
    """
    return (text or '').replace('\xa0', ' ')


def _grid(app):
    """The visible picture blocks, row by row.

    The rows come from the layout of the page: the blocks of one row
    share the same position. Every row but the last one is full.
    """
    layout = app.image_block_layout()
    visible = [item for item in layout if not item['hidden']]
    rows = []
    for item in visible:
        if rows and rows[-1][0]['top'] == item['top']:
            rows[-1].append(item)
        else:
            rows.append([item])
    return visible, rows


def _position(rows, path):
    """Where the picture at `path` sits in the grid: (row, column)."""
    for row_index, row in enumerate(rows):
        for column_index, item in enumerate(row):
            if item['path'] == path:
                return row_index, column_index
    return None, None


def _expected_status_bar(app, path):
    """What the status bar has to show for the picture at `path`.

    The size and the ICC name need the picture to be decoded, which the
    test only does for PNG and JPEG - the range the app scans for. For a
    picture of another format those two are None, and the check leaves
    them out. The file size and the path are known for every picture.
    """
    size = pictures_mod.picture_size(path)
    # The app divides by 1000 on macOS and by 1024 everywhere else.
    base = 1000.0 if app.is_macos() else 1024.0
    if size is None:
        return {
            'size': None,
            'fileSize': pictures_mod.short_size(pictures_mod.file_size(path), base),
            'icc': None,
            'path': path,
        }
    width, height = size
    return {
        'size': '%d x %d' % (width, height),
        'fileSize': pictures_mod.short_size(pictures_mod.file_size(path), base),
        'icc': pictures_mod.icc_profile_name(path),
        'path': path,
    }


def _check_status_bar(app, path, context):
    """Check the status bar against the picture that is selected."""
    status = app.status_bar()
    expected = _expected_status_bar(app, path)
    if expected is None:
        return

    for field, label in (('size', 'the size'),
                         ('fileSize', 'the file size'),
                         ('icc', 'the ICC profile name'),
                         ('path', 'the path')):
        if expected[field] is None:
            # The test cannot read this part of the picture, so it does
            # not check it. The app still shows it.
            continue
        expect_eq(_plain(status[field]), expected[field],
                  '%s: %s in the status bar is wrong' % (context, label))


def _reset_view(app):
    """Bring the picture list back to its unfiltered state.

    A filter that hides every picture would keep the app from picking
    one, and a filter that hides some of them would change what the
    arrow keys do, so the filter is taken away before the checks run.
    """
    if app.filter_text():
        app.set_filter_text('')
        app.wait_for_log('onFilter, curFilter=',
                         what='the filter to be cleared')
    # The app ignores the arrow keys while the filter box has the focus.
    app.blur_focus()


def _clear_selection(app):
    """Let the app drop its selection.

    The app drops the selection when the selected picture is filtered
    out, so a filter that matches nothing is used to clear it.
    """
    app.set_filter_text('zzz-no-such-picture-zzz')
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter that hides every picture')
    app.set_filter_text('')
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be cleared')
    app.blur_focus()


def _random_select(app):
    """Pick a picture with the random button of the toolbar."""
    mark = app.log_mark()
    app.page.click('#btnToolbarRandom')
    app.wait_for_log_since(mark, 'randomSelect, randomImagePath=',
                            what='the random selection')
    selected = app.selected_image_path()
    expect_true(selected, 'the random button did not select a picture')
    return selected


def _press(app, key):
    """Press an arrow key and wait until the app reacted to it.

    The app moves the selection and logs the picture it moved to, so the
    log is what tells the test that the key was received.
    """
    app.blur_focus()
    mark = app.log_mark()
    app.press_arrow(key)
    app.wait_for_log_since(mark, 'nextSelect, count=',
                            what='the app to react to the %s key' % key)
    return app.selected_image_path()


# --- the cases -------------------------------------------------------------

@suite.case('the random button selects a picture and fills the status bar')
def _(app):
    _require_pictures(app)
    _reset_view(app)
    _clear_selection(app)

    # Nothing is selected before the random button is used.
    expect_eq(app.selected_image_path(), None,
              'a picture is selected although none was picked')
    status = app.status_bar()
    expect_eq(status['path'], '', 'the status bar is not empty')
    expect_eq(status['size'], '', 'the status bar is not empty')

    selected = _random_select(app)
    expect_eq(app.selected_image_block_count(), 1,
              'more than one picture is selected')

    _check_status_bar(app, selected, 'the randomly selected picture')


@suite.case('the right and left arrows move the selection')
def _(app):
    _require_pictures(app)
    _reset_view(app)

    visible, _rows = _grid(app)
    paths = [item['path'] for item in visible]
    first = _random_select(app)
    expect_true(first in paths,
                'the randomly selected picture is not one of the visible ones')
    _check_status_bar(app, first, 'the randomly selected picture')

    index = paths.index(first)

    # Right moves to the next picture, left back to the previous one.
    second = _press(app, 'ArrowRight')
    if index + 1 < len(paths):
        expect_eq(second, paths[index + 1],
                  'the right arrow did not move the selection to the next '
                  'picture')
    else:
        expect_eq(second, first,
                  'the right arrow moved the selection although the last '
                  'picture was selected')
    _check_status_bar(app, second, 'the picture after the right arrow')

    back = _press(app, 'ArrowLeft')
    expect_eq(back, first, 'the left arrow did not move the selection back')
    _check_status_bar(app, back, 'the picture after the left arrow')


@suite.case('the up and down arrows move the selection by a whole row')
def _(app):
    _require_pictures(app)
    _reset_view(app)

    visible, rows = _grid(app)
    first = _random_select(app)
    row, column = _position(rows, first)
    expect_true(row is not None,
                'the randomly selected picture is not on the page')
    _check_status_bar(app, first, 'the randomly selected picture')

    # The app moves by the number of pictures per row, so the selection
    # ends up in the row below, in the same column.
    down = _press(app, 'ArrowDown')
    if row + 1 < len(rows):
        expect_eq(_position(rows, down), (row + 1, column),
                  'the down arrow did not move the selection by a whole row')
    else:
        expect_eq(down, first,
                  'the down arrow moved the selection although the last row '
                  'was selected')
    _check_status_bar(app, down, 'the picture after the down arrow')

    up = _press(app, 'ArrowUp')
    expect_eq(up, first, 'the up arrow did not move the selection back')
    _check_status_bar(app, up, 'the picture after the up arrow')


@suite.case('the arrow keys do nothing without a selection')
def _(app):
    _require_pictures(app)
    _reset_view(app)
    _clear_selection(app)

    expect_eq(app.selected_image_path(), None,
              'a picture is selected although none was picked')

    # Without a selection the app ignores the arrow keys.
    app.blur_focus()
    mark = app.log_mark()
    app.press_arrow('ArrowRight')
    app.press_arrow('ArrowDown')
    app.page.wait_for_timeout(300)

    expect_eq(app.selected_image_path(), None,
              'an arrow key selected a picture although none was selected')
    for line in app.logs_since(mark):
        expect_true('nextSelect' not in line,
                    'the app moved a selection although none was selected: '
                    '%s' % line)
    status = app.status_bar()
    expect_eq(status['path'], '', 'the status bar is not empty')


@suite.case('the status bar follows the selection')
def _(app):
    """Every picture the selection lands on is checked."""
    _require_pictures(app)
    _reset_view(app)

    visible, _rows = _grid(app)
    paths = [item['path'] for item in visible]

    selected = _random_select(app)
    index = paths.index(selected)

    # Walk away from the end of the list, so there is always room to move.
    step = 1 if index + 4 < len(paths) else -1

    checked = set()
    for _ in range(4):
        current = app.selected_image_path()
        if not current:
            break
        _check_status_bar(app, current, 'the selected picture')
        checked.add(current)

        moved = _press(app, 'ArrowRight' if step > 0 else 'ArrowLeft')
        if moved == current:
            break

    expect_true(len(checked) > 1,
                'the selection did not move to another picture')


@suite.case('the arrow keys skip the pictures the filter hides')
def _(app):
    """A hidden picture is not selected by the arrow keys."""
    _require_pictures(app)
    _reset_view(app)

    # A word that matches some of the pictures, taken from their paths.
    image_dir = app.configured_image_dir()
    all_paths = app.image_block_paths()
    candidates = set()
    for path in all_paths:
        relative = os.path.relpath(path, image_dir).lower()
        for part in relative.replace('\\', '/').split('/'):
            if len(part) > 3:
                candidates.add(part)
    if not candidates:
        raise SkipTest('no word distinguishes the pictures from each other')

    # A word that leaves some pictures visible and hides others.
    word = None
    for candidate in sorted(candidates):
        visible = [path for path in all_paths
                   if candidate in os.path.relpath(path, image_dir).lower()]
        if 2 <= len(visible) < len(all_paths):
            word = candidate
            break
    if word is None:
        raise SkipTest('no word hides some of the pictures but not all of '
                       'them')

    app.set_filter_text(word)
    app.wait_for_log('onFilter, curFilter=', what='the filter to be applied')
    app.blur_focus()

    visible, _rows = _grid(app)
    paths = [item['path'] for item in visible]

    selected = _random_select(app)
    index = paths.index(selected)

    second = _press(app, 'ArrowRight')
    expect_eq(second, paths[index + 1],
              'the right arrow did not move to the next visible picture')
    _check_status_bar(app, second, 'the picture after the right arrow')

    # The pictures the filter hides are really skipped.
    hidden = [path for path in all_paths if path not in paths]
    expect_true(hidden, 'the filter did not hide any picture')
    expect_true(second not in hidden,
                'the arrow key selected a picture the filter hides')
