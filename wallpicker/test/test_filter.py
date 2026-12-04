"""The filter box: narrowing the picture list down by path.

The app filters on Enter, not on every keystroke. The filter words are
matched against the path of each picture *relative to the scanned
directory*, and every word has to match.

The words for these tests are derived from the pictures that are actually
there, so they work on any machine and no directory or file name of the
user is hardcoded.
"""

import os

from base import Suite, SkipTest, expect_eq, expect_true

suite = Suite('filter')


def _require_pictures(app):
    """The rendered picture blocks, or skip when there are none."""
    blocks = app.image_block_paths()
    if not blocks:
        raise SkipTest('no picture was rendered')
    return blocks


def _relative(app, path):
    """The path of a picture relative to the scanned directory.

    This is what the app matches the filter words against.
    """
    image_dir = app.configured_image_dir()
    return os.path.relpath(path, image_dir).lower()


def _pick_filter_words(app, blocks):
    """Words that match some, but not all, of the pictures.

    The matching word is taken from the path of a picture, so it is
    guaranteed to match at least that one. A word that cannot occur in any
    path is added as well, to check that the filter can rule everything
    out.
    """
    relative = [_relative(app, path) for path in blocks]

    # A word that matches nothing: a run of characters that cannot occur
    # in the path of a picture.
    miss_word = 'zzz-no-such-picture-zzz'

    # A word that matches at least one but not every picture. The words of
    # the path are tried from the shortest to the longest, so the word is
    # a short one - a part of a directory name, say - and not a whole
    # path. A single character is not used, it would match too much.
    match_word = None
    for candidate in relative:
        parts = [part for part in candidate.replace('\\', '/').split('/') if part]
        words = []
        for part in parts:
            if len(part) > 3 and part not in words:
                words.append(part)
        for word in sorted(words, key=len):
            hits = sum(1 for path in relative if word in path)
            if 0 < hits < len(relative):
                match_word = word
                break
        if match_word:
            break

    if not match_word:
        raise SkipTest('no word distinguishes the pictures from each other')
    return match_word, miss_word


@suite.case('the filter box narrows the picture list down')
def _(app):
    blocks = _require_pictures(app)
    match_word, miss_word = _pick_filter_words(app, blocks)

    # Nothing is filtered out before the filter is used.
    expect_eq(len(app.visible_image_block_paths()), len(blocks),
              'not every picture is visible before filtering')

    app.set_filter_text(match_word)

    # The app logs the filter it applied, so the test can confirm what it
    # thinks it did.
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be applied')

    visible = app.visible_image_block_paths()
    expect_true(len(visible) < len(blocks),
                'the filter %r did not hide any picture' % match_word)
    expect_true(len(visible) > 0,
                'the filter %r hid every picture' % match_word)

    # Every picture that stayed visible really does match the word, and
    # every picture that matches the word really is visible.
    for path in visible:
        expect_true(match_word in _relative(app, path),
                    'the picture %s does not match the filter %r'
                    % (os.path.basename(path), match_word))
    for path in blocks:
        if match_word in _relative(app, path):
            expect_true(path in visible,
                        'the picture %s matches the filter %r but is hidden'
                        % (os.path.basename(path), match_word))


@suite.case('a filter that matches nothing hides every picture')
def _(app):
    blocks = _require_pictures(app)
    _match_word, miss_word = _pick_filter_words(app, blocks)

    app.set_filter_text(miss_word)
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be applied')

    expect_eq(app.visible_image_block_paths(), [],
              'pictures are still visible although the filter matches none')


@suite.case('clearing the filter brings every picture back')
def _(app):
    blocks = _require_pictures(app)
    match_word, _miss_word = _pick_filter_words(app, blocks)

    app.set_filter_text(match_word)
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be applied')
    expect_true(len(app.visible_image_block_paths()) < len(blocks),
                'the filter did not hide any picture')

    # An empty filter shows everything again.
    app.set_filter_text('')
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be cleared')

    visible = app.visible_image_block_paths()
    expect_eq(len(visible), len(blocks),
              'not every picture is visible after clearing the filter')
    expect_eq(sorted(visible), sorted(blocks),
              'the visible pictures differ from the rendered ones')


@suite.case('every filter word has to match')
def _(app):
    """The app splits the filter on spaces and requires all of them."""
    blocks = _require_pictures(app)
    match_word, miss_word = _pick_filter_words(app, blocks)

    # Two words: one that matches, one that does not. Together they have
    # to rule every picture out.
    app.set_filter_text('%s %s' % (match_word, miss_word))
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be applied')

    expect_eq(app.visible_image_block_paths(), [],
              'pictures are still visible although one of the two words '
              'matches nothing')


@suite.case('the filter matches the relative path only')
def _(app):
    """The scanned directory itself is not part of the match.

    The app matches the path relative to the scanned directory, so the
    name of that directory must not influence the result.
    """
    blocks = _require_pictures(app)
    image_dir = app.configured_image_dir()

    # The name of the scanned directory, as one word. It is not part of
    # any relative path, so it must not match anything.
    dir_name = os.path.basename(image_dir.rstrip(os.sep))
    if not dir_name or ' ' in dir_name:
        raise SkipTest('the scanned directory name is not usable as a word')

    # The case only holds while that name occurs in no relative path. A
    # directory called `Stock` that holds a `Stock/` subdirectory would
    # make the word match for real, and the app would be right to show
    # those pictures - the failure would be this case's, not the app's.
    word = dir_name.lower()
    if any(word in _relative(app, path) for path in blocks):
        raise SkipTest('the scanned directory name %r occurs in the path of '
                       'a picture, so it cannot show that only the relative '
                       'path is matched' % dir_name)

    app.set_filter_text(dir_name)
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be applied')

    expect_eq(app.visible_image_block_paths(), [],
              'the name of the scanned directory matched a picture although '
              'the app matches the relative path only')
