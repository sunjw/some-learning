"""The filter box: narrowing the picture list down.

The app filters on Enter, not on every keystroke. A filter word is matched
against three things of each picture:

    * the path relative to the scanned directory,
    * one of its tags,
    * one of its colors.

A word counts when any of the three contains it, and every word of the
filter has to count for the picture to stay visible.

The tags and the colors are stored by the tag loop (see `test_startup.py`),
so the cases that need them wait for that loop to finish, and skip when the
pictures have no tags yet.

The words for these tests are derived from the pictures that are actually
there, so they work on any machine and no directory or file name of the
user is hardcoded.
"""

import json
import os
import sqlite3

import pictures as pictures_mod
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


def _stored_tags(app, paths):
    """The tags and the colors the app has stored for these pictures.

    The table is only created on macOS, and it is empty until the tag loop
    has run, so a missing table or a missing row simply means "no tags".
    The loop has to be finished first: reading while it writes could hit a
    locked database.
    """
    info = {}
    try:
        connection = sqlite3.connect('file:%s?mode=ro' % app.db_path(), uri=True)
    except sqlite3.Error:
        return {path: ([], []) for path in paths}
    try:
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")]
        if 'imagetag' not in tables:
            return {path: ([], []) for path in paths}
        rows = connection.execute('SELECT hash, tags, colors FROM imagetag').fetchall()
    except sqlite3.Error:
        return {path: ([], []) for path in paths}
    finally:
        connection.close()

    by_hash = {}
    for tag_hash, tags_json, colors_json in rows:
        try:
            tags = [item['tag'] for item in json.loads(tags_json)]
            colors = [item['color'] for item in json.loads(colors_json)]
        except (ValueError, KeyError, TypeError):
            continue
        by_hash[tag_hash] = (tags, colors)

    for path in paths:
        try:
            stat = os.lstat(path)
        except OSError:
            info[path] = ([], [])
            continue
        # The app rounds the modification time down to whole milliseconds,
        # so both roundings are tried.
        found = ([], [])
        for mtime_ms in (int(stat.st_mtime * 1000), int(stat.st_mtime * 1000) + 1):
            combo = '%s|%d|%d' % (path, stat.st_size, mtime_ms)
            tag_hash = pictures_mod.hash_md5(combo)
            if tag_hash in by_hash:
                found = by_hash[tag_hash]
                break
        info[path] = found
    return info


def _word_matches(word, rel_path, tags, colors):
    """Whether one filter word counts for a picture.

    A word counts when the relative path, one of the tags or one of the
    colors contains it.
    """
    targets = [rel_path] + list(tags) + list(colors)
    return any(word in target.lower() for target in targets)


def _expected_visible(app, paths, info, text):
    """The pictures the app has to keep visible for this filter text.

    Every word of the filter has to count, and a word counts when any of
    the three sources contains it.
    """
    words = text.lower().split(' ')
    visible = []
    for path in paths:
        rel_path = _relative(app, path)
        tags, colors = info.get(path, ([], []))
        if all(_word_matches(word, rel_path, tags, colors) for word in words):
            visible.append(path)
    return visible


def _require_tags(app, paths):
    """Wait for the tag loop, or skip when it does not run here.

    The tag loop only runs on macOS, because the ImageTags binary is a
    macOS build.
    """
    if not app.is_macos():
        raise SkipTest('the tags are only stored on macOS')
    app.wait_for_log('generateImageTagInWorker, finished',
                     what='the tag loop to finish')
    info = _stored_tags(app, paths)
    if not any(tags for tags, _colors in info.values()):
        raise SkipTest('no picture has a tag yet')
    return info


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
    # every picture that matches the word really is visible. A word counts
    # when the path, a tag or a color contains it.
    info = _stored_tags(app, blocks)
    for path in visible:
        tags, colors = info.get(path, ([], []))
        expect_true(_word_matches(match_word, _relative(app, path), tags, colors),
                    'the picture %s does not match the filter %r'
                    % (os.path.basename(path), match_word))
    for path in blocks:
        tags, colors = info.get(path, ([], []))
        if _word_matches(match_word, _relative(app, path), tags, colors):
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

    # The path may not match it. A tag or a color still may, since those
    # are matched as well now - so the visible set is compared with what
    # the three sources really contain.
    info = _stored_tags(app, blocks)
    expected = _expected_visible(app, blocks, info, dir_name)
    expect_eq(sorted(app.visible_image_block_paths()), sorted(expected),
              'the name of the scanned directory did not match the pictures '
              'its path, tags and colors really contain')

    # And the path alone must not be what matched.
    path_only = [path for path in blocks
                 if word in _relative(app, path)]
    expect_eq(path_only, [],
              'the name of the scanned directory matched a relative path, '
              'so this case cannot show anything')


def _pick_tag_and_color(app, paths, info):
    """A tag and a color that the relative paths barely contain.

    Such a word is matched through the tags or the colors for nearly every
    picture that shows up, so the case can tell those apart from the path.
    """
    rel_paths = [_relative(app, path) for path in paths]

    tag_counts = {}
    color_counts = {}
    for tags, colors in info.values():
        for tag in tags:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
        for color in colors:
            color_counts[color] = color_counts.get(color, 0) + 1

    def pick(counts, floor):
        # Most used first, so the word hides a good part of the list.
        for word in sorted(counts, key=lambda w: -counts[w]):
            if counts[word] < floor:
                break
            if ' ' in word:
                continue
            path_hits = sum(1 for rel_path in rel_paths if word in rel_path)
            # The path may contain the word, as long as it stays a small
            # part of what the word matches.
            if path_hits * 10 <= counts[word]:
                return word
        return None

    floor = max(2, len(paths) // 20)
    return pick(tag_counts, floor), pick(color_counts, floor)


@suite.case('a word that only a tag contains filters the list')
def _(app):
    """The tags take part in the match, not only the path."""
    blocks = _require_pictures(app)
    info = _require_tags(app, blocks)
    tag_word, _color_word = _pick_tag_and_color(app, blocks, info)
    if tag_word is None:
        raise SkipTest('no tag is absent from every path')

    app.set_filter_text(tag_word)
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be applied')

    visible = app.visible_image_block_paths()
    expect_true(visible, 'the tag %r hid every picture' % tag_word)

    # Nearly everything visible has to come from a tag: the path may hold
    # the word too, but only for a small part of them.
    by_tag = [path for path in visible
              if tag_word in [tag.lower()
                              for tag in info.get(path, ([], []))[0]]]
    expect_true(len(by_tag) * 2 >= len(visible),
                'the tag %r matched %d of %d visible pictures, so the case '
                'cannot tell the tags from the path'
                % (tag_word, len(by_tag), len(visible)))

    # And the visible set is exactly what the three sources contain.
    expected = _expected_visible(app, blocks, info, tag_word)
    expect_eq(sorted(visible), sorted(expected),
              'the tag %r did not match the pictures that carry it' % tag_word)


@suite.case('a word that only a color contains filters the list')
def _(app):
    """The colors take part in the match, not only the path."""
    blocks = _require_pictures(app)
    info = _require_tags(app, blocks)
    _tag_word, color_word = _pick_tag_and_color(app, blocks, info)
    if color_word is None:
        raise SkipTest('no color is absent from every path')

    app.set_filter_text(color_word)
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be applied')

    visible = app.visible_image_block_paths()
    expect_true(visible, 'the color %r hid every picture' % color_word)

    by_color = [path for path in visible
                if color_word in [color.lower()
                                  for color in info.get(path, ([], []))[1]]]
    expect_true(len(by_color) * 2 >= len(visible),
                'the color %r matched %d of %d visible pictures, so the '
                'case cannot tell the colors from the path'
                % (color_word, len(by_color), len(visible)))

    expected = _expected_visible(app, blocks, info, color_word)
    expect_eq(sorted(visible), sorted(expected),
              'the color %r did not match the pictures that carry it'
              % color_word)


@suite.case('one word can be matched by a tag and another by a color')
def _(app):
    """A word counts when any of the three sources contains it."""
    blocks = _require_pictures(app)
    info = _require_tags(app, blocks)
    tag_word, color_word = _pick_tag_and_color(app, blocks, info)
    if tag_word is None or color_word is None:
        raise SkipTest('no tag and color pair is absent from every path')

    app.set_filter_text('%s %s' % (tag_word, color_word))
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be applied')

    visible = app.visible_image_block_paths()
    expected = _expected_visible(app, blocks, info,
                                 '%s %s' % (tag_word, color_word))
    expect_eq(sorted(visible), sorted(expected),
              'the tag %r and the color %r did not match together'
              % (tag_word, color_word))

    # A picture may satisfy the two words through different sources: the
    # tag for the first word, the color for the second one.
    both = [path for path in visible
            if tag_word in [tag.lower()
                            for tag in info.get(path, ([], []))[0]]
            and color_word in [color.lower()
                               for color in info.get(path, ([], []))[1]]]
    expect_true(both,
                'no picture carries the tag %r and the color %r, so the '
                'case shows nothing' % (tag_word, color_word))


@suite.case('every word still has to match when tags are involved')
def _(app):
    """A word that nothing contains hides the picture, tags or not."""
    blocks = _require_pictures(app)
    info = _require_tags(app, blocks)
    tag_word, _color_word = _pick_tag_and_color(app, blocks, info)
    if tag_word is None:
        raise SkipTest('no tag is absent from every path')

    # The first word matches through a tag, the second one matches nothing.
    app.set_filter_text('%s zzz-no-such-picture-zzz' % tag_word)
    app.wait_for_log('onFilter, curFilter=',
                     what='the filter to be applied')

    expect_eq(app.visible_image_block_paths(), [],
              'a picture stayed visible although one of the two words '
              'matches nothing')
