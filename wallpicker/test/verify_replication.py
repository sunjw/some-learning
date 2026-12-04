"""Checks that `pictures.py` reproduces what the app itself would show.

`pictures.py` re-implements the rules the app uses, in Python, so that the
tests can work out what the app *should* be showing. A re-implementation is
only worth anything when it agrees with the original, so this script runs
both over the same pictures and compares the results.

The app's own side is a small Node script that uses the very modules the
app uses (`sharp` and `icc`), so the comparison is against the real
behaviour and not against a second guess of it.

    python3 test/verify_replication.py [picture-directory]

Without an argument the directory from `ele-config.json` is used. The
script only reads the pictures; it changes nothing.
"""

import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pictures as pictures_mod   # noqa: E402

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The app divides the file size by 1000 on macOS and by 1024 everywhere
# else (js/utils.js isMacOS, js/nodeUtils.js convertSizeToShortSize), so
# the comparison has to use the same base as the platform it runs on.
SIZE_BASE = 1000.0 if sys.platform == 'darwin' else 1024.0

# The Node side of the comparison. It asks the app's own modules what they
# would put into the status bar for every picture.
NODE_PROBE = r"""
const fs = require('fs');
const path = require('path');
const nodeUtils = require(process.argv[2]);

const root = process.argv[3];
const extensions = ['jpg', 'jpeg', 'png'];

function walk(dir, found) {
    for (const name of fs.readdirSync(dir)) {
        const full = path.join(dir, name);
        const stat = fs.lstatSync(full);
        if (stat.isDirectory() && !stat.isSymbolicLink()) {
            walk(full, found);
        } else if (stat.isFile()) {
            const extension = path.extname(name).replace('.', '').toLowerCase();
            if (extensions.includes(extension)) {
                found.push(full);
            }
        }
    }
    return found;
}

(async () => {
    const out = [];
    for (const file of walk(root, [])) {
        const stat = fs.statSync(file);
        let meta = await nodeUtils.readImageMeta(file);
        if (!meta) {
            const slow = nodeUtils.readImageSizeSlow(file);
            if (!slow) {
                // The app skips a picture it cannot read at all.
                out.push({ path: file, unreadable: true });
                continue;
            }
            meta = { width: slow.width, height: slow.height, iccProfileName: '' };
        }
        out.push({
            path: file,
            size: stat.size,
            width: meta.width,
            height: meta.height,
            icc: meta.iccProfileName,
            short: nodeUtils.convertSizeToShortSize(stat.size),
        });
    }
    process.stdout.write(JSON.stringify(out));
})();
"""


def _image_dir(argument):
    """The directory to check, either given or from the app's config."""
    if argument:
        return os.path.abspath(os.path.expanduser(argument))
    config = os.path.expanduser(
        '~/Library/Application Support/wallpicker/ele-config.json')
    if not os.path.isfile(config):
        config = os.path.join(
            os.environ.get('APPDATA', ''), 'wallpicker', 'ele-config.json')
    if not os.path.isfile(config):
        raise SystemExit('no picture directory given and no config found')
    with open(config) as handle:
        return json.load(handle)['imageDir']


def _app_expectations(image_dir, work_dir):
    """What the app itself would show, computed by the app's own modules."""
    probe = os.path.join(work_dir, 'probe.js')
    with open(probe, 'w') as handle:
        handle.write(NODE_PROBE)
    result = subprocess.run(
        ['node', probe, os.path.join(APP_DIR, 'js', 'nodeUtils.js'), image_dir],
        cwd=APP_DIR, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def main():
    image_dir = _image_dir(sys.argv[1] if len(sys.argv) > 1 else None)
    if not os.path.isdir(image_dir):
        raise SystemExit('not a directory: %s' % image_dir)

    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__))) as work_dir:
        expected = _app_expectations(image_dir, work_dir)

    # The test only decodes PNG and JPEG - the range the app scans for.
    # A picture whose real format is another one is a known blind spot,
    # so it is listed instead of being compared.
    mismatched = {path for path, _extension, _actual
                  in pictures_mod.format_mismatches(image_dir)}

    checked = 0
    skipped = []
    mismatches = []
    for entry in expected:
        if entry.get('unreadable'):
            continue
        path = entry['path']
        if path in mismatched:
            skipped.append(path)
            continue
        checked += 1

        size = pictures_mod.picture_size(path)
        if size is None or size[0] != entry['width'] or size[1] != entry['height']:
            mismatches.append(('size', path, size,
                               (entry['width'], entry['height'])))
        if pictures_mod.file_size(path) != entry['size']:
            mismatches.append(('file size', path,
                               pictures_mod.file_size(path), entry['size']))
        short = pictures_mod.short_size(entry['size'], SIZE_BASE)
        if short != entry['short']:
            mismatches.append(('short size', path, short, entry['short']))
        icc = pictures_mod.icc_profile_name(path)
        if (icc or '') != (entry['icc'] or ''):
            mismatches.append(('icc', path, icc, entry['icc']))

    print('pictures checked: %d' % checked)
    if skipped:
        print('pictures skipped (the test cannot decode them, the app can): %d'
              % len(skipped))
        for path in skipped:
            print('    %s' % path)
    if mismatches:
        print('mismatches: %d' % len(mismatches))
        for kind, path, mine, theirs in mismatches[:20]:
            print('  %-11s %s\n      python: %r\n      app:    %r'
                  % (kind, os.path.basename(path), mine, theirs))
        return 1
    print('the Python re-implementation agrees with the app on every picture')
    return 0


if __name__ == '__main__':
    sys.exit(main())
