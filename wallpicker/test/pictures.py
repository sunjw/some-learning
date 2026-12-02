"""Reading the picture directory the way the app does.

The app finds its pictures by walking the configured directory, and it names
every thumbnail after a hash of the picture's path, size and modification
time. This module reproduces both, so the tests can work out which pictures
*should* end up in the thumbnail database and compare that with what the
app actually stored.

Everything here is read-only.
"""

import hashlib
import math
import os
import stat as stat_module
import struct

# The extensions the app scans for (js/imageWorker.js).
IMAGE_EXTENSIONS = ('jpg', 'jpeg', 'png')

# The preview sizes the app renders pictures at (js/renderer.js). They decide
# whether a picture is too small to deserve a thumbnail of its own.
MAX_PREVIEW_WIDTH = 200
MAX_PREVIEW_HEIGHT = 160

# The extension of the thumbnail files.
THUMBNAIL_FORMAT = 'png'


def hash_md5(text):
    """The same digest the app computes (js/nodeUtils.js)."""
    return hashlib.md5(text.encode('utf-8')).hexdigest()


def find_pictures(root):
    """Every picture under `root`, the way the app finds them.

    Symlinks are skipped, just like the app skips them: it looks at the
    link itself and not at what it points to.
    """
    found = []
    for dir_path, _dir_names, file_names in os.walk(root, followlinks=False):
        for name in file_names:
            full_path = os.path.join(dir_path, name)
            try:
                stat = os.lstat(full_path)
            except OSError:
                continue
            if not stat_module.S_ISREG(stat.st_mode):
                continue
            extension = os.path.splitext(name)[1].lstrip('.').lower()
            if extension not in IMAGE_EXTENSIONS:
                continue
            found.append((full_path, stat))
    return found


def _png_size(head):
    """The size of a PNG, read from its IHDR chunk."""
    if len(head) < 24:
        return None
    width, height = struct.unpack('>II', head[16:24])
    return width, height


def _jpeg_size(handle):
    """The size of a JPEG, read from its frame header."""
    handle.seek(2)
    while True:
        byte = handle.read(1)
        if not byte:
            return None
        if byte != b'\xff':
            continue
        marker = handle.read(1)
        while marker == b'\xff':
            marker = handle.read(1)
        if not marker:
            return None
        code = marker[0]
        if code in (0xd8, 0xd9) or 0xd0 <= code <= 0xd7:
            continue
        length_bytes = handle.read(2)
        if len(length_bytes) < 2:
            return None
        length = struct.unpack('>H', length_bytes)[0]
        if code in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7,
                    0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf):
            payload = handle.read(5)
            if len(payload) < 5:
                return None
            height, width = struct.unpack('>HH', payload[1:5])
            return width, height
        handle.seek(length - 2, os.SEEK_CUR)


def picture_size(path):
    """The pixel size of a picture, or None when it cannot be read.

    A picture that cannot be read is skipped by the app as well, so it is
    treated the same way here.
    """
    try:
        with open(path, 'rb') as handle:
            head = handle.read(24)
            if head[:8] == b'\x89PNG\r\n\x1a\n':
                return _png_size(head)
            if head[:2] == b'\xff\xd8':
                return _jpeg_size(handle)
    except OSError:
        return None
    return None


# -- the format of a file ------------------------------------------------

# The magic bytes of the formats the app is able to read. The app uses
# sharp, which understands every one of them, so a picture whose real
# format differs from its extension is still rendered and thumbnailed
# correctly by the app.
#
# The test only needs to know the format, not the size: a picture of an
# unknown format is skipped by `picture_size()`, which is a blind spot
# that the format report makes visible.
_FORMAT_SIGNATURES = (
    (b'\x89PNG\r\n\x1a\n', 'png'),
    (b'\xff\xd8\xff', 'jpeg'),
    (b'GIF87a', 'gif'),
    (b'GIF89a', 'gif'),
    (b'BM', 'bmp'),
    (b'II*\x00', 'tiff'),
    (b'MM\x00*', 'tiff'),
)

# The formats the app scans for, by the extension they are named with.
# The extension decides what the app looks at; the magic bytes decide
# what the file really is.
_APP_EXTENSIONS = ('jpg', 'jpeg', 'png')


def file_format(path):
    """The real format of a file, from its magic bytes.

    Returns the format name ('png', 'jpeg', 'webp', ...) or None when the
    format is not one of the known ones.
    """
    try:
        with open(path, 'rb') as handle:
            head = handle.read(16)
    except OSError:
        return None

    for signature, name in _FORMAT_SIGNATURES:
        if head.startswith(signature):
            return name

    # RIFF....WEBP
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'webp'

    # ....ftypheic / ftypavif and friends
    if head[4:8] == b'ftyp':
        brand = head[8:12]
        if brand.startswith(b'avif') or brand.startswith(b'avis'):
            return 'avif'
        if brand.startswith(b'heic') or brand.startswith(b'heix'):
            return 'heic'

    return None


def format_mismatches(root):
    """The pictures whose real format differs from their extension.

    The app picks a picture by its extension and then reads it with
    sharp, so a picture that is named '.jpg' but really is a WebP is
    handled correctly by the app. The test is the one that cannot read
    such a picture, because `picture_size()` only knows PNG and JPEG.

    Every mismatch is reported, so it can be looked at. Nothing here is
    a failure on its own - the app handles these pictures.

    Only the pictures of the scanned directory are looked at, and only
    the ones the app scans for, so the report is about the pictures the
    app actually renders.
    """
    mismatches = []
    for dir_path, _dir_names, file_names in os.walk(root, followlinks=False):
        for name in file_names:
            full_path = os.path.join(dir_path, name)
            extension = os.path.splitext(name)[1].lstrip('.').lower()
            if extension not in _APP_EXTENSIONS:
                continue
            try:
                if not stat_module.S_ISREG(os.lstat(full_path).st_mode):
                    continue
            except OSError:
                continue

            actual = file_format(full_path)
            if actual is None:
                # Not a picture the app can read either - it is skipped
                # by both sides, so there is nothing to report.
                continue

            # The extension says which format the file claims to be.
            claimed = 'jpeg' if extension in ('jpg', 'jpeg') else extension
            if actual != claimed:
                mismatches.append((full_path, extension, actual))
    return mismatches


def is_small(width, height):
    """Whether the app skips this picture instead of thumbnailing it.

    The app compares the picture against twice the size it is previewed at
    (js/renderer.js). A picture with a zero dimension has no meaningful
    preview, so it is treated as not small.
    """
    if not width or not height:
        return False
    ratio = width / height
    if ratio > MAX_PREVIEW_WIDTH / MAX_PREVIEW_HEIGHT:
        preview_width = MAX_PREVIEW_WIDTH
        preview_height = preview_width / ratio
    else:
        preview_height = MAX_PREVIEW_HEIGHT
        preview_width = preview_height * ratio
    thumb_width = math.floor(preview_width * 2)
    thumb_height = math.floor(preview_height * 2)
    return width <= thumb_width and height <= thumb_height


def thumbnail_candidates(picture_path, stat, thumb_dir):
    """The thumbnail paths a picture may have been stored under.

    The app hashes the path, the size and the modification time of the
    picture. The modification time is a float on disk and the app rounds it
    down to whole milliseconds, so both roundings are offered here and a
    picture counts as known when either of them matches.
    """
    exact = stat.st_mtime * 1000
    candidates = set()
    for mtime_ms in (int(exact), int(exact) + 1):
        combo = '%s|%d|%d' % (picture_path, stat.st_size, mtime_ms)
        candidates.add(os.path.join(
            thumb_dir, hash_md5(combo) + '.' + THUMBNAIL_FORMAT))
    return candidates
