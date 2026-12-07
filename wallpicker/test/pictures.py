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
import zlib
from decimal import Decimal, ROUND_HALF_UP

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


def file_size(path):
    """The size of a file in bytes, or None when it cannot be read."""
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def _to_fixed(value, digits=2):
    """A number as JavaScript's `toFixed` writes it.

    JavaScript rounds a tie towards the larger number, Python's `%f`
    rounds it to the even one, so `0.125` is `0.13` there and `0.12`
    here. The app uses `toFixed`, so the same rounding is needed here.
    """
    quantized = Decimal(value).quantize(Decimal(1).scaleb(-digits),
                                        rounding=ROUND_HALF_UP)
    return format(quantized, 'f')


def short_size(size, base=1000.0):
    """The size as the app shows it in the status bar.

    The app divides by 1000 on macOS and by 1024 everywhere else, and
    keeps two decimals (js/nodeUtils.js). It divides the size again on
    every step and stops as soon as what is left is smaller than the
    base, so a size below the base is shown as it is.
    """
    if size is None:
        return ''
    short = size
    value = size
    for unit in ('KB', 'MB', 'GB'):
        if value >= base:
            short = _to_fixed(value / base) + unit
            value = value / base
        else:
            break
    if not isinstance(short, str):
        # Below the base the app hands the plain number to the status bar.
        short = str(short)
    return short


# --- the ICC profile of a picture -----------------------------------------
#
# The app reads the profile with the `icc` package and shows its
# description in the status bar. The same is done here, in Python, so the
# two can be compared. Only the description is needed.

_PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'


def _extract_png_icc(data):
    """The ICC profile of a PNG, or None."""
    offset = 8
    while offset + 8 <= len(data):
        length = struct.unpack('>I', data[offset:offset + 4])[0]
        tag = data[offset + 4:offset + 8]
        if tag == b'iCCP':
            body = data[offset + 8:offset + 8 + length]
            # The chunk holds the name, a null byte, the compression method
            # and the compressed profile.
            name_end = body.index(b'\x00') + 1
            try:
                return zlib.decompress(body[name_end + 1:])
            except zlib.error:
                return None
        if tag == b'IDAT':
            break
        offset += 12 + length
    return None


def _extract_jpeg_icc(data):
    """The ICC profile of a JPEG, or None.

    The profile is carried in APP2 segments. Every segment holds the
    name `ICC_PROFILE`, the number of the segment, the number of
    segments and a part of the profile. The parts are put together in
    the order of their numbers.
    """
    offset = 2
    parts = {}
    while offset + 4 <= len(data):
        if data[offset] != 0xFF:
            offset += 1
            continue
        marker = data[offset + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            offset += 2
            continue
        length = struct.unpack('>H', data[offset + 2:offset + 4])[0]
        if marker == 0xE2 and data[offset + 4:offset + 16] == b'ICC_PROFILE\0':
            # The segment holds the number of this part and the number of
            # parts before the profile data starts.
            sequence = data[offset + 16]
            parts[sequence] = data[offset + 18:offset + 2 + length]
        if marker == 0xDA:  # start of scan, no more metadata
            break
        offset += 2 + length
    if not parts:
        return None
    return b''.join(parts[key] for key in sorted(parts))


def icc_profile(path):
    """The raw ICC profile of a picture, or None when it has none."""
    try:
        with open(path, 'rb') as handle:
            data = handle.read()
    except OSError:
        return None
    if data[:8] == _PNG_SIGNATURE:
        return _extract_png_icc(data)
    if data[:2] == b'\xff\xd8':
        return _extract_jpeg_icc(data)
    return None


def _icc_description(profile):
    """The description of an ICC profile, the way the `icc` package reads it.

    The description lives in the `desc` tag, which can be of type `desc`
    (a plain string), `text` (a string with a trailing null) or `mluc`
    (a list of UTF-16 strings).
    """
    if profile is None or len(profile) < 132:
        return ''
    if profile[36:40] != b'acsp':
        return ''

    tag_count = struct.unpack('>I', profile[128:132])[0]
    header_offset = 132
    for _ in range(tag_count):
        if header_offset + 12 > len(profile):
            break
        signature = profile[header_offset:header_offset + 4]
        if signature == b'desc':
            tag_offset = struct.unpack('>I', profile[header_offset + 4:header_offset + 8])[0]
            tag_size = struct.unpack('>I', profile[header_offset + 8:header_offset + 12])[0]
            if tag_offset + 12 > len(profile):
                return ''
            tag_type = profile[tag_offset:tag_offset + 4]
            if tag_type == b'desc':
                value_size = struct.unpack('>I', profile[tag_offset + 8:tag_offset + 12])[0]
                if value_size > tag_size:
                    return ''
                return profile[tag_offset + 12:tag_offset + value_size + 11].decode(
                    'latin-1', 'replace')
            if tag_type == b'text':
                return profile[tag_offset + 8:tag_offset + tag_size].decode(
                    'latin-1', 'replace').rstrip('\x00')
            if tag_type == b'mluc':
                number_of_names = struct.unpack('>I', profile[tag_offset + 8:tag_offset + 12])[0]
                record_size = struct.unpack('>I', profile[tag_offset + 12:tag_offset + 16])[0]
                if record_size != 12 or number_of_names == 0:
                    return ''
                name_length = struct.unpack('>I', profile[tag_offset + 20:tag_offset + 24])[0]
                name_offset = struct.unpack('>I', profile[tag_offset + 24:tag_offset + 28])[0]
                start = tag_offset + name_offset
                raw = profile[start:start + name_length]
                return raw.decode('utf-16-be', 'replace')
        header_offset += 12
    return ''


def icc_profile_name(path):
    """The name of the ICC profile of a picture, as the status bar shows it.

    An empty string when the picture has no profile, or when the profile
    cannot be read - the app shows an empty string in that case as well.

    A `desc` tag is a NUL-terminated string that is padded with NULs, and
    the `icc` package hands the padding over as part of the description.
    The app drops it (js/nodeUtils.js readImageMeta), so it is dropped
    here as well.
    """
    return _icc_description(icc_profile(path)).rstrip('\x00')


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
_APP_EXTENSIONS = IMAGE_EXTENSIONS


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
    such a picture, because `picture_size()` only knows PNG and JPEG -
    the same range the app scans for.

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
