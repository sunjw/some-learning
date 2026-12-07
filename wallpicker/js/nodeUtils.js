const crypto = require('crypto');
const fs = require('fs');

const sharp = require('sharp');
const { parse: parseIcc } = require('icc');
const probeImageSize = require('probe-image-size');

const utils = require('./utils');

function hashMd5(strOrBuffer) {
    let md5 = crypto.createHash('md5');
    md5.update(strOrBuffer);
    return md5.digest('hex');
}

// Read full image metadata using sharp.
// Returns { width, height, iccProfileName } or null on failure.
async function readImageMeta(filePath) {
    try {
        let metadata = await sharp(filePath).metadata();
        if (metadata && metadata.width && metadata.height) {
            let iccProfileName = '';
            if (metadata.icc) {
                let profile = parseIcc(metadata.icc);
                if (profile.description) {
                    // A `desc` tag is a NUL-terminated string that is padded
                    // with NULs, and the `icc` package hands the padding over
                    // as part of the description - it strips the padding for a
                    // `text` tag but not for a `desc` one. Only the name is
                    // wanted here, so the padding is dropped.
                    iccProfileName = profile.description.replace(/\0+$/, '');
                }
            }
            return {
                width: metadata.width,
                height: metadata.height,
                iccProfileName: iccProfileName
            };
        }
    } catch (err) {
        // swallow
    }
    return null;
}

// Read image size only using probe-image-size.
// Returns { width, height } or null on failure.
function readImageSizeSlow(filePath) {
    try {
        let imgData = fs.readFileSync(filePath);
        let imgDim = probeImageSize.sync(imgData);
        if (imgDim && imgDim.width && imgDim.height) {
            return {
                width: imgDim.width,
                height: imgDim.height
            };
        }
    } catch (err) {
        // swallow
    }
    return null;
}

function convertSizeToShortSize(size) {
    let shortSize = size;
    let kValue = 1024.0;
    if (utils.isMacOS()) {
        kValue = 1000.0;
    }
    const shortSizeUnit = ['KB', 'MB', 'GB'];
    for (let i = 0; i < shortSizeUnit.length; ++i) {
        if (size >= kValue) {
            shortSize = (size / kValue).toFixed(2) + shortSizeUnit[i];
            size = size / kValue;
        } else {
            break;
        }
    }
    return shortSize;
}

// Make sure a file can be executed, by adding the execute bits for all
// (chmod a+x). Windows has no execute bits, so nothing is done there.
// The file is left alone when it is executable already.
//
// Returns true when the mode was changed, false when it was not needed.
// A failure of the file system is thrown, so the caller can report it.
function fixExecutableMode(filePath) {
    if (utils.isWindows()) {
        return false;
    }

    let fileMode = fs.statSync(filePath).mode;
    if ((fileMode & 0o111) === 0o111) {
        // Executable for user, group and others already.
        return false;
    }

    fs.chmodSync(filePath, fileMode | 0o111);
    return true;
}

exports.hashMd5 = hashMd5;
exports.readImageMeta = readImageMeta;
exports.readImageSizeSlow = readImageSizeSlow;
exports.convertSizeToShortSize = convertSizeToShortSize;
exports.fixExecutableMode = fixExecutableMode;
