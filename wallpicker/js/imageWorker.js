const fs = require('fs');
const path = require('path');

const sharp = require('sharp');
sharp.cache(false);

const utils = require('./utils');
const nodeUtils = require('./nodeUtils');
const sqliteDb = require('./sqliteDb');
const childProcessHelper = require('./childProcessHelper');

const DB_CREATE_THUMBNAIL_TABLE = 'CREATE TABLE IF NOT EXISTS "thumbnail" (' +
    '"id" INTEGER PRIMARY KEY AUTOINCREMENT,' +
    '"path" varchar(1024) NOT NULL,' +
    '"last_used" INTEGER NOT NULL' +
    ');';
const DB_CREATE_THUMBNAIL_PATH_INDEX =
    'CREATE INDEX IF NOT EXISTS "idx_thumbnail_path" ON "thumbnail" ("path")';
const DB_SELECT_THUMBNAIL_BY_PATH = 'SELECT * FROM thumbnail WHERE path = ?';
const DB_INSERT_THUMBNAIL = 'INSERT INTO thumbnail (path, last_used) VALUES (?, ?)';
const DB_UPDATE_THUMBNAIL_LAST_USED_BY_ID = 'UPDATE thumbnail SET last_used = ? WHERE id = ?';
const DB_DELETE_THUMBNAIL_BY_LAST_USED_BEFORE = 'DELETE FROM thumbnail WHERE last_used < ?';

const DB_CREATE_IMAGETAG_TABLE = 'CREATE TABLE IF NOT EXISTS "imagetag" (' +
    '"id" INTEGER PRIMARY KEY AUTOINCREMENT,' +
    '"hash" varchar(1024) NOT NULL,' +
    '"path" varchar(1024) NOT NULL,' +
    '"tags" TEXT NOT NULL,' +
    '"colors" TEXT NOT NULL,' +
    '"last_updated" INTEGER NOT NULL' +
    ');';
const DB_CREATE_IMAGETAG_HASH_INDEX =
    'CREATE INDEX IF NOT EXISTS "idx_imagetag_hash" ON "imagetag" ("hash")';
const DB_SELECT_ALL_THUMBNAIL_PATH = 'SELECT path FROM thumbnail';
const DB_SELECT_ALL_IMAGETAG = 'SELECT id, hash FROM imagetag';
const DB_DELETE_IMAGETAG_BY_ID = 'DELETE FROM imagetag WHERE id = ?';
const DB_SELECT_IMAGETAG_BY_HASH = 'SELECT * FROM imagetag WHERE hash = ?';
const DB_INSERT_IMAGETAG = 'INSERT INTO imagetag (hash, path, tags, colors, last_updated) ' +
    'VALUES (?, ?, ?, ?, ?)';
const DB_UPDATE_IMAGETAG_BY_ID = 'UPDATE imagetag SET hash = ?, tags = ?, colors = ?, ' +
    'last_updated = ? WHERE id = ?';

let imageDB = null;
let scanImageOptions = null;
let scanImageList = [];
let imageTagsProcessMap = new Map();
// The daemon of the current round. Every tag request goes to this one.
let currentImageTagsProcess = null;
// The picture the daemon is working on. The renderer asks for the pictures
// one after the other, so there is only ever one.
let pendingImageTagResult = null;
// How many pictures the daemon analyzed in this round. A picture that was
// read from the table does not count.
let imageTagGeneratedCount = 0;

function initWorker(options) {
    let imageDBPath = options.imageDBPath;
    imageDB = new sqliteDb(imageDBPath, false, true);
    imageDB.open();
    imageDB.exec(DB_CREATE_THUMBNAIL_TABLE, [], (err, info) => {
        let result = {
            'messageId': 'initWorker'
        };
        if (err) {
            // utils.log('initWorker, init table error, err=\n%s', err.message);
            result.err = err;
            postMessage(result);
            return;
        }
        // utils.log('initWorker, info=\n%s', utils.objToJsonBeautify(info));
        // utils.log('initWorker, create table success.');
        imageDB.exec(DB_CREATE_THUMBNAIL_PATH_INDEX, [], (err, info) => {
            if (err) {
                // utils.log('initWorker, init index error, err=\n%s', err.message);
                result.err = err;
            }
            postMessage(result);
        });
    });
}

async function scanImageDir(options) {
    scanImageOptions = options;
    scanImageList = [];

    let result = {
        'messageId': 'scanImageDir'
    };
    try {
        await scanDir(scanImageOptions.imageDirPath, 0);
        utils.log('scanDir, finished, found %d images.', scanImageList.length);
        result.scanImageList = scanImageList;
    } catch (err) {
        result.err = err;
    }
    postMessage(result);
}

async function scanDir(dirPath, deep) {
    utils.log('scanDir, dirPath=[%s], deep=%d', dirPath, deep);
    let files = await readdirExAsync(dirPath, (deep != 0));

    for (let fileName of files) {
        let filePath = path.join(dirPath, fileName);
        let stat = fs.lstatSync(filePath);
        if (stat.isDirectory() && !stat.isSymbolicLink()) {
            // dir
            await scanDir(filePath, deep + 1);
        } else if (stat.isFile()) {
            // file
            // utils.log('scanDir, found filePath=[%s]', filePath);
            await processFile(filePath, stat);
        } else {
            utils.log('scanDir, ignore filePath=[%s]', filePath);
        }
    }
}

function readdirEx(dirPath, isSync, callback) {
    try {
        if (!isSync) {
            // async
            fs.readdir(dirPath, (err, files) => {
                callback(err, files);
            });
        } else {
            // sync
            let files = fs.readdirSync(dirPath);
            callback(null, files);
        }
    } catch (e) {
        utils.log('readdirEx, error, dirPath=[%s]', dirPath);
        callback(null, []);
    }
}

function readdirExAsync(dirPath, isSync) {
    return new Promise((resolve, reject) => {
        readdirEx(dirPath, isSync, (err, files) => {
            if (err) {
                reject(err);
                return;
            }
            resolve(files);
        });
    });
}

async function processFile(filePath, stat) {
    let basename = path.basename(filePath);
    let extname = path.extname(filePath);
    if (extname.startsWith('.')) {
        extname = extname.substring(1);
    }
    let extnameLower = extname.toLowerCase();
    if (!scanImageOptions.imageExts.includes(extnameLower)) {
        // not image
        utils.log('processFile, not an image, filePath=[%s]', filePath);
        return;
    }

    let fileObj = {
        path: filePath,
        basename: basename,
        extname: extname,
        size: stat.size,
        atime: stat.atime.getTime(),
        mtime: stat.mtime.getTime(),
        ctime: stat.ctime.getTime(),
        iccProfileName: '',
        tags: null,
        colors: null
    }

    let imgMetaCombo = fileObj.path + '|' + fileObj.size + '|' + fileObj.mtime;
    utils.log('processFile, image, imgMetaCombo=[%s]', imgMetaCombo);
    let imgMetaHash = nodeUtils.hashMd5(imgMetaCombo);
    fileObj.hash = imgMetaHash;

    let imgMeta = await nodeUtils.readImageMeta(filePath);
    if (!imgMeta) {
        utils.log('processFile, fall back to readImageSizeSlow, filePath=[%s]', filePath);
        imgMeta = nodeUtils.readImageSizeSlow(filePath);
    }
    if (!imgMeta) {
        utils.log('processFile, corrupt image, filePath=[%s]', filePath);
        return;
    }
    fileObj.width = imgMeta.width;
    fileObj.height = imgMeta.height;
    if (imgMeta.iccProfileName) {
        fileObj.iccProfileName = imgMeta.iccProfileName;
    }

    fileObj.thumbPath = null;
    let imageThumbPath = generateImageThumbnailPath(fileObj);
    if (await checkImageThumbnail(imageThumbPath)) {
        // found thumbnail
        fileObj.thumbPath = imageThumbPath;
    }

    // utils.log('processFile, image, fileObj=\n%s', utils.objToJsonBeautify(fileObj));
    scanImageList.push(fileObj);
}

function generateImageThumbnailPath(fileObj) {
    return path.join(scanImageOptions.imageThumbDir, fileObj.hash + '.' + scanImageOptions.imageThumbFormat);
}

async function checkImageThumbnail(imageThumbPath) {
    if (!fs.existsSync(imageThumbPath)) {
        return false;
    }

    let imgDim = await nodeUtils.readImageMeta(imageThumbPath);
    if (!imgDim) {
        utils.log('checkImageThumbnail, fall back to readImageSizeSlow, imageThumbPath=[%s]',
            imageThumbPath);
        imgDim = nodeUtils.readImageSizeSlow(imageThumbPath);
    }
    return !!(imgDim && imgDim.width && imgDim.height);
}

function generateImageThumbnail(options) {
    // utils.log('generateImageThumbnail, options=\n%s', utils.objToJsonBeautify(options));

    let imageSrcPath = options.imageSrcPath;
    let imageThumbPath = options.imageThumbPath;
    let imageThumbWidth = options.imageThumbWidth;
    let imageThumbHeight = options.imageThumbHeight;
    let imageThumbFormat = options.imageThumbFormat;

    let sharpImage = sharp(imageSrcPath).resize({
        width: imageThumbWidth,
        height: imageThumbHeight,
        fit: 'fill'
    });
    switch (imageThumbFormat) {
    case 'jpg':
        sharpImage.jpeg();
        break;
    case 'png':
        sharpImage.png();
        break;
    }
    sharpImage.toFile(imageThumbPath, function (err, info) {
        let result = {
            'messageId': 'generateImageThumbnail',
            'imageSrcPath': imageSrcPath,
            'imageThumbPath': imageThumbPath
        };
        if (err) {
            // utils.log('generateImageThumbnail, error=[%s]', err);
            result.err = err;
        } else {
            // utils.log('generateImageThumbnail, thumbnail generated, imageThumbPath=[%s]', imageThumbPath);
        }
        postMessage(result);
    });
}

function updateImageThumbnailDb(options) {
    let imageThumbPath = options.imageThumbPath;
    imageDB.query(DB_SELECT_THUMBNAIL_BY_PATH, [imageThumbPath], (err, rows) => {
        let result = {
            'messageId': 'updateImageThumbnailDb'
        };
        if (err) {
            // utils.log('updateImageThumbnailDb, query error, err=\n%s', err.message);
            result.err = err;
            postMessage(result);
            return;
        }

        let curTimestamp = utils.getCurTimestamp();
        if (rows.length == 0) {
            // insert
            imageDB.exec(DB_INSERT_THUMBNAIL, [imageThumbPath, curTimestamp], (err, info) => {
                if (err) {
                    // utils.log('updateImageThumbnailDb, insert error, err=\n%s', err.message);
                    result.err = err;
                } else {
                    // utils.log('updateImageThumbnailDb, insert success, info=\n%s', utils.objToJsonBeautify(info));
                }
                postMessage(result);
            });
        } else {
            // update
            let thumbId = rows[0].id;
            imageDB.exec(DB_UPDATE_THUMBNAIL_LAST_USED_BY_ID, [curTimestamp, thumbId], (err, info) => {
                if (err) {
                    // utils.log('updateImageThumbnailDb, update error, err=\n%s', err.message);
                    result.err = err;
                } else {
                    // utils.log('updateImageThumbnailDb, update success, info=\n%s', utils.objToJsonBeautify(info));
                }
                postMessage(result);
            });
        }
    });
}

function clearImageThumbnail(options) {
    let curTimestamp = utils.getCurTimestamp();
    let deleteThumbnailThreshold = curTimestamp - scanImageOptions.imageThumbExpire * 1000;
    imageDB.exec(DB_DELETE_THUMBNAIL_BY_LAST_USED_BEFORE, [deleteThumbnailThreshold], (err, info) => {
        let result = {
            'messageId': 'clearImageThumbnail'
        };
        if (err) {
            // utils.log('clearImageThumbnail, delete error, err=\n%s', err.message);
            result.err = err;
            postMessage(result);
            return;
        }

        result.dbChanges = info.changes;
        result.imageThumbDeleted = 0;

        let curImageThumbDir = scanImageOptions.imageThumbDir;
        readdirEx(curImageThumbDir, false, (err, files) => {
            if (err) {
                result.err = err;
                postMessage(result);
                return;
            }

            utils.log('clearImageThumbnail, found %d thumbnails.', files.length);
            for (let fileName of files) {
                let imageThumbPath = path.join(curImageThumbDir, fileName);
                let stat = fs.lstatSync(imageThumbPath);
                if (stat.isFile()) {
                    // file
                    imageDB.query(DB_SELECT_THUMBNAIL_BY_PATH, [imageThumbPath], (err, rows) => {
                        if (err) {
                            result.err = err;
                            postMessage(result);
                            return;
                        }
                        if (rows.length == 0) {
                            // not exists in db, to delete
                            fs.unlink(imageThumbPath, (err) => {
                                if (err) {
                                    utils.log('clearImageThumbnail, unlink error, imageThumbPath=[%s], err=\n%s',
                                        imageThumbPath, err);
                                } else {
                                    utils.log('clearImageThumbnail, unlink imageThumbPath=[%s]',
                                        imageThumbPath);
                                }
                            });
                            result.imageThumbDeleted++;
                        }
                    });
                }
            }

            // utils.log('clearImageThumbnail, delete success, dbChanges=%d, imageThumbDeleted=%d',
            //     result.dbChanges, result.imageThumbDeleted);
            postMessage(result);
        });
    });
}

function initImageTagsWorker(options) {
    let result = {
        'messageId': 'initImageTags'
    };

    // A new round starts here, so the count of the last one is dropped.
    imageTagGeneratedCount = 0;

    // The binary is a macOS build only.
    if (!utils.isMacOS()) {
        result.err = new Error('not macOS');
        postMessage(result);
        return;
    }

    // The table is made sure to exist and cleaned once, before the daemon
    // is started. A table that cannot be created stops the daemon from
    // starting, because the tags could not be stored. A cleanup that fails
    // is only logged.
    createImageTagTable((createErr) => {
        if (createErr) {
            utils.log('initImageTagsWorker, create table error, err=\n%s', createErr);
            result.err = createErr;
            postMessage(result);
            return;
        }
        utils.log('initImageTagsWorker, create table success.');

        clearImageTagTable((clearErr, deleted) => {
            if (clearErr) {
                utils.log('initImageTagsWorker, clear table error, err=\n%s', clearErr);
            } else {
                utils.log('initImageTagsWorker, clear table finished, deleted=%d', deleted);
            }
            result.imagetagDeleted = deleted;
            startImageTagsProcess(result);
            postMessage(result);
        });
    });
}

// The table is made sure to exist and cleaned once, before the daemon is
// started. Neither step stops the daemon from starting: a failure is
// logged, and writing the tags later reports its own failure.
function createImageTagTable(callback) {
    imageDB.exec(DB_CREATE_IMAGETAG_TABLE, [], (err, info) => {
        if (err) {
            callback(err);
            return;
        }
        imageDB.exec(DB_CREATE_IMAGETAG_HASH_INDEX, [], (err, info) => {
            callback(err);
        });
    });
}

// Drop the imagetag rows whose hash has no thumbnail any more. The
// thumbnail table has just been cleaned, so a hash that is gone from it
// belongs to a thumbnail that expired. A row stays as long as its
// thumbnail does, which keeps the tags of a directory that is only
// switched away from temporarily.
function clearImageTagTable(callback) {
    imageDB.query(DB_SELECT_ALL_THUMBNAIL_PATH, [], (err, thumbRows) => {
        if (err) {
            callback(err, 0);
            return;
        }

        // The thumbnail table has no hash column: the hash is the name of
        // the thumbnail file. The extension is taken from the path itself,
        // so a change of the thumbnail format does not break this.
        let thumbHashSet = new Set();
        for (let thumbRow of thumbRows) {
            thumbHashSet.add(path.basename(thumbRow.path, path.extname(thumbRow.path)));
        }

        imageDB.query(DB_SELECT_ALL_IMAGETAG, [], (err, tagRows) => {
            if (err) {
                callback(err, 0);
                return;
            }

            let deleted = 0;
            for (let tagRow of tagRows) {
                if (thumbHashSet.has(tagRow.hash)) {
                    continue;
                }
                imageDB.exec(DB_DELETE_IMAGETAG_BY_ID, [tagRow.id], (err, info) => {
                    if (err) {
                        utils.log('clearImageTagTable, delete error, id=%d, err=\n%s', tagRow.id, err);
                    }
                });
                deleted++;
            }
            callback(null, deleted);
        });
    });
}

// Fills in `result.binPath` and either `result.pid` or `result.err`. The
// reply itself is posted by initImageTagsWorker.
function startImageTagsProcess(result) {
    // The worker script lives in `js/`, so the binary is one level up.
    let binPath = path.join(__dirname, '..', 'assets', 'bin', 'MLImageTags');
    result.binPath = binPath;
    if (!fs.existsSync(binPath)) {
        result.err = new Error('binary not found, binPath=[' + binPath + ']');
        return;
    }

    // The binary has to be executable. It is executable in the repository,
    // but the bit can be lost on the way - an archive that does not keep
    // permissions, a copy, an unpacked package.
    try {
        if (nodeUtils.fixExecutableMode(binPath)) {
            utils.log('initImageTagsWorker, chmod a+x, binPath=[%s]', binPath);
        }
    } catch (err) {
        // Nothing can be done about it here. Spawning below reports the
        // failure when the binary really cannot be run.
        utils.log('initImageTagsWorker, chmod a+x error, err=\n%s, binPath=[%s]', err, binPath);
    }

    let imageTagsChildProcess = new childProcessHelper.ChildProcessHelper(binPath, ['-d']);
    imageTagsChildProcess.run(
        (helper, data) => {
            // The complete lines are handed to the third callback, so
            // nothing is done with the raw chunks here.
        },
        (helper, code, err) => {
            // A daemon killed by stopAllImageTags reports a null code, which
            // is the normal outcome there.
            let exitedPid = helper.pid();
            utils.log('initImageTagsWorker, daemon exited, pid=%d, code=%s', exitedPid, code);
            if (exitedPid > 0) {
                imageTagsProcessMap.delete(exitedPid);
                postMessage({
                    'messageId': 'imageTagsExited',
                    'pid': exitedPid,
                    'code': code
                });
            }
            if (currentImageTagsProcess === helper) {
                currentImageTagsProcess = null;
            }
            // A picture that is still waiting would never get its reply, so
            // it is failed here instead of hanging.
            replyImageTagFromProcess({ 'daemonGone': true, 'code': code });
        },
        (helper, line) => {
            utils.log('initImageTagsWorker, reply: %s', line);
            replyImageTagFromProcess({ 'tagLine': line });
        }
    );

    // A spawn that fails leaves no pid behind, so that failure can be
    // reported right away.
    let pid = imageTagsChildProcess.pid();
    if (pid < 0) {
        result.err = new Error('spawn failed, binPath=[' + binPath + ']');
        return;
    }
    imageTagsProcessMap.set(pid, imageTagsChildProcess);
    currentImageTagsProcess = imageTagsChildProcess;
    result.pid = pid;
}

// Looks up the row of one picture. `row` is null when the picture has no
// row, which is different from a row whose tags are empty.
function selectImageTagDb(imageHash, callback) {
    imageDB.query(DB_SELECT_IMAGETAG_BY_HASH, [imageHash], (err, rows) => {
        if (err) {
            callback(err, null);
            return;
        }
        if (rows.length == 0) {
            callback(null, null);
            return;
        }
        callback(null, rows[0]);
    });
}

// Stores what the daemon returned. The table keeps the JSON as the tool
// wrote it, with the confidence and the ratio.
function updateImageTagDb(imageHash, imageSrcPath, tagsJson, colorsJson, callback) {
    imageDB.query(DB_SELECT_IMAGETAG_BY_HASH, [imageHash], (err, rows) => {
        if (err) {
            callback(err);
            return;
        }

        let curTimestamp = utils.getCurTimestamp();
        if (rows.length == 0) {
            // insert
            imageDB.exec(DB_INSERT_IMAGETAG,
                [imageHash, imageSrcPath, tagsJson, colorsJson, curTimestamp],
                (err, info) => { callback(err); });
        } else {
            // update
            imageDB.exec(DB_UPDATE_IMAGETAG_BY_ID,
                [imageHash, tagsJson, colorsJson, curTimestamp, rows[0].id],
                (err, info) => { callback(err); });
        }
    });
}

// Answers the renderer from a stored row. The table keeps the JSON the tool
// returned, with the confidence and the ratio, so only the names are handed
// out here.
//
// Returns false when the row could not be read, so the caller can analyze
// the picture instead.
function replyImageTagFromDb(result, imageHash, tagRow) {
    try {
        result.tag = {
            'hash': tagRow.hash,
            'tags': JSON.parse(tagRow.tags).map((item) => item.tag),
            'colors': JSON.parse(tagRow.colors).map((item) => item.color)
        };
    } catch (parseErr) {
        utils.log('generateImageTag, parse error, imageHash=[%s], err=\n%s', imageHash, parseErr);
        return false;
    }
    // A picture read from the table was not analyzed in this round, so the
    // count stays where it is - but it is still handed over, so the renderer
    // never has to deal with a missing number.
    result.generatedCount = imageTagGeneratedCount;
    postMessage(result);
    return true;
}

// Asks the daemon of the current round to analyze one picture. The answer
// is handled by replyImageTagFromProcess, so nothing is handed back here.
function callImageTagsProcess(result, imageHash, imageSrcPath) {
    if (pendingImageTagResult) {
        // Only one picture may be in flight, because the replies carry no
        // request id of their own.
        utils.log('callImageTagsProcess, busy, imageSrcPath=[%s]', imageSrcPath);
        result.err = new Error('the image tags daemon is busy');
        postMessage(result);
        return;
    }
    pendingImageTagResult = {
        'result': result,
        'imageHash': imageHash,
        'imageSrcPath': imageSrcPath
    };

    if (!currentImageTagsProcess) {
        replyImageTagFromProcess({ 'daemonGone': true });
        return;
    }

    let written = currentImageTagsProcess.writeLine('"' + imageSrcPath + '"');
    if (!written) {
        // The pipe is gone, so no reply will come. The exit callback fails
        // the pending picture as well, whichever happens first.
        utils.log('callImageTagsProcess, write failed, imageSrcPath=[%s]', imageSrcPath);
    }
}

// Answers the renderer from what the daemon returned, and stores it. The
// reply belongs to the picture the daemon is working on.
function replyImageTagFromProcess(reply) {
    let pending = pendingImageTagResult;
    if (!pending) {
        // Nothing is waiting, so the reply is dropped.
        return;
    }
    pendingImageTagResult = null;

    let result = pending.result;
    let imageHash = pending.imageHash;
    let imageSrcPath = pending.imageSrcPath;

    if (reply.daemonGone) {
        // Asking again would fail the same way, so the renderer is told to
        // stop the round.
        result.err = new Error('the image tags daemon is gone');
        result.stopLoop = true;
        postMessage(result);
        return;
    }

    let parsed = null;
    try {
        parsed = JSON.parse(reply.tagLine);
    } catch (parseErr) {
        result.err = new Error('bad reply from the daemon: ' + reply.tagLine);
        postMessage(result);
        return;
    }

    // The daemon reports a picture it cannot read as a normal reply with an
    // error field. That is one picture, not a dead daemon, so the round
    // goes on.
    if (parsed.error) {
        result.err = new Error(parsed.error);
        postMessage(result);
        return;
    }

    let tagsJson = JSON.stringify(parsed.tags);
    let colorsJson = JSON.stringify(parsed.colors);
    updateImageTagDb(imageHash, imageSrcPath, tagsJson, colorsJson, (dbErr) => {
        if (dbErr) {
            // The tags are known already, they just could not be stored, so
            // they are handed out and computed again next time.
            utils.log('generateImageTag, update db error, imageHash=[%s], err=\n%s', imageHash, dbErr);
        }
        result.tag = {
            'hash': imageHash,
            'tags': parsed.tags.map((item) => item.tag),
            'colors': parsed.colors.map((item) => item.color)
        };
        imageTagGeneratedCount++;
        result.generatedCount = imageTagGeneratedCount;
        postMessage(result);
    });
}

// Looks up the tags of one picture, asking the daemon when the table has
// nothing. The renderer gets the same shape either way.
function generateImageTag(options) {
    let result = {
        'messageId': 'generateImageTag',
        'imageSrcPath': options.imageSrcPath
    };
    let imageHash = options.imageHash;
    let imageSrcPath = options.imageSrcPath;

    selectImageTagDb(imageHash, (err, tagRow) => {
        if (err) {
            // The lookup failed, which is rare. The picture is analyzed
            // anyway, so a broken lookup does not cost the round.
            utils.log('generateImageTag, select db error, imageHash=[%s], err=\n%s', imageHash, err);
        } else if (tagRow !== null && replyImageTagFromDb(result, imageHash, tagRow)) {
            // Answered from the row.
            return;
        }

        // No row, a failed lookup, or a row that could not be read.
        callImageTagsProcess(result, imageHash, imageSrcPath);
    });
}

function stopAllImageTagsProcess(options) {
    let pids = options.pids;
    if (!pids) {
        return;
    }

    utils.log('stopAllImageTagsProcess, pids=[%s]', Array.from(pids).join(','));
    for (let pid of pids) {
        let imageTagsChildProcess = imageTagsProcessMap.get(pid);
        if (!imageTagsChildProcess) {
            // Already gone, or it never started.
            continue;
        }
        // The exit callback of the daemon does the cleanup: it drops the
        // entry here and tells the renderer.
        imageTagsChildProcess.stop();
    }
    // A new round starts its own daemon, so the old one is no longer the
    // one to ask.
    currentImageTagsProcess = null;
}

const messageHandlerMap = {
    'initWorker': initWorker,
    'scanImageDir': scanImageDir,
    'generateImageThumbnail': generateImageThumbnail,
    'updateImageThumbnailDb': updateImageThumbnailDb,
    'clearImageThumbnail': clearImageThumbnail,
    'initImageTags': initImageTagsWorker,
    'generateImageTag': generateImageTag,
    'stopAllImageTags': stopAllImageTagsProcess
};

onmessage = function (e) {
    // utils.log('imageWorker.onmessage, [%s]', e.data);
    // postMessage('Worker!');
    let messageData = e.data;
    let messageHandler = messageHandlerMap[messageData.messageId];
    if (!messageHandler) {
        utils.log('imageWorker.onmessage, unknown messageId=[%s]', messageData.messageId);
        return;
    }
    let result = messageHandler(messageData);
    if (result && typeof result.catch === 'function') {
        result.catch((err) => {
            utils.log('imageWorker.onmessage, handler error, messageId=[%s], err=\n%s', messageData.messageId, err);
        });
    }
};
