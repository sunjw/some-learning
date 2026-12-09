const { ipcRenderer, webUtils } = require('electron');
const remote = require('@electron/remote');

const fs = require('fs');
const path = require('path');

window.$ = window.jQuery = require('jquery');
const bootstrap = require('bootstrap');
const wallpaper = require('wallpaper');

const utils = require('./utils');
const jqueryUtils = require('./jqueryUtils');
const nodeUtils = require('./nodeUtils');
const eleUtils = require('./eleUtils');

const TAG_IMAGE_SRC = 'data-image-src';
const TAG_IMAGE_THUMB_SRC = 'data-image-thumb-src';
const TAG_IMAGE_PLACEHOLDER = 'data-image-placeholder';

function handleImageIntersection(entries) {
    // utils.log('handleImageIntersection');
    let showCount = 0;
    let hideCount = 0;
    for (let entryDom of entries) {
        let entryObj = $(entryDom.target);
        let entryImageSrc = entryObj.attr(TAG_IMAGE_SRC);
        let entryImageThumbSrc = entryObj.attr(TAG_IMAGE_THUMB_SRC);
        let entryImagePlaceholder = entryObj.attr(TAG_IMAGE_PLACEHOLDER);
        if (entryImageThumbSrc) {
            entryImageSrc = entryImageThumbSrc;
        }
        if (entryDom.isIntersecting) {
            entryObj.attr('src', entryImageSrc);
            entryObj.addClass('imageFull');
            showCount++;
        } else {
            entryObj.attr('src', entryImagePlaceholder);
            entryObj.removeClass('imageFull');
            hideCount++;
        }
        // utils.log('handleImageIntersection, showCount=%d, hideCount=%d', showCount, hideCount);
    }
}

const obsImageLazyload = new IntersectionObserver(handleImageIntersection);

class WallpickerPage {

    constructor() {
        // init consts
        this.TAG_IMAGE_PATH = 'data-image-path';
        this.TAG_IMAGE_NAME = 'data-image-name';
        this.TAG_SORT_ID = 'data-sort-id';
        this.THUMBNAIL_FORMAT = 'png';
        this.THUMBNAIL_EXPIRE = 60 * 60 * 24 * 7; // 7 days
        this.SCAN_MIN_TIME = 2000; // ms
        this.LOOP_STOPPED_INDEX = -100; // stops a picture loop
        this.KEY_IMAGE_DIR = 'imageDir';
        this.KEY_SORT = 'sort';

        this.TIP_DROP_SCAN = 'Drop a directory to scan...';
        this.TIP_NO_DIR_DROP = 'No directory dropped.';
        this.TIP_DROP_ONE_DIR = 'Drop only one directory.';
        this.TIP_READ_DIR_ERROR = 'Read directory error.';

        this.CLASS_IMAGE_SELECTED = 'imageSelected';
        this.CLASS_IMAGE_TRASHING = 'imageTrashing';
        this.CLASS_FILETER_OUT = 'filterOut';
    }

    init(options) {
        let that = this;

        this.title = 'Wallpicker';

        this.imageExts = ['jpg', 'jpeg', 'png'];
        this.imagePlaceholder = 'assets/placeholder.png';
        this.imageBlockWidth = 230; // width + margin
        this.maxImagePreviewWidth = 200;
        this.maxImagePreviewHeight = 160;
        this.maxImagePreviewRatio = this.maxImagePreviewWidth / this.maxImagePreviewHeight;

        this.webWorkerImage = new Worker('js/imageWorker.js');

        this.options = options;
        this.eleConfig = new eleUtils.EleConfig(this.options.userDataPath);
        this.curImageDir = this.getConfig(this.KEY_IMAGE_DIR);
        this.curImageList = [];
        this.imagesPerLine = 0;
        this.scanStart = 0;
        this.curFilter = '';
        this.sortOptions = {};
        this.curSortId = '';

        this.selectedImageBlock = null;
        this.imageThumbDir = path.join(this.options.userDataPath, 'imageThumb');
        this.imageDBPath = path.join(this.options.userDataPath, 'thumbnail.sqlite');
        this.curGenThumbIndex = 0;
        this.genThumbStart = 0;
        this.genThumbCount = 0;
        this.curImageThumbMap = new Map();
        // The pids of the ImageTags daemons the worker is running.
        this.imageTagsPidSet = new Set();
        this.curGenTagIndex = 0;
        this.genTagStart = 0;
        this.genTagCount = 0;
        this.genTagGeneratedCount = 0;

        this.body = $('body');
        this.divToolbarWrapper = null;
        this.divToolbarContent = null;
        this.divPathWrapper = null;
        this.divToolsWrapper = null;
        this.divPathDropInfo = null;
        this.divPathContent = null;
        this.divFilterBlock = null;
        this.inputFilter = null;
        this.divFilterClear = null;
        this.btnToolbarRefresh = null;
        this.btnToolbarRandom = null;
        this.btnToolbarSetWallpaper = null;
        this.btnToolbarShowFile = null;
        this.btnToolbarTrashFile = null;
        this.btnToolbarShowSelected = null;
        this.btnToolbarSort = null;
        this.divContentWrapper = null;
        this.divImageList = null;
        this.divLoadingWrapper = null;
        this.divLoadingBlock = null;
        this.divStatusBarWrapper = null;
        this.iSizeIcon = null;
        this.divImageSizeInfo = null;
        this.divFileSizeInfo = null;
        this.divIccInfo = null;
        this.divImagePath = null;
        this.divToastWrapperLeft = null;
        this.divToastWrapperRight = null;

        this.initWorker();
        this.initLayout();
        this.initHandler();

        // handle window resize and scroll
        this.onWindowResize();
        $(window).on('resize', function () {
            that.onWindowResize();
        });
        $(window).on('scroll', function () {
            that.onWindowScroll();
        });

        // start logic
        this.disableAllButtons();
        this.hideLoading();

        this.checkAndLoadImageDir();
    }

    getConfig(key) {
        let value = this.eleConfig.getConfig(key);
        utils.log('getConfig, [%s]=[%s]', key, value);
        return value;
    }

    setConfig(key, value) {
        utils.log('setConfig, [%s]=[%s]', key, value);
        this.eleConfig.setConfig(key, value);
    }

    initWorker() {
        let that = this;
        if (!fs.existsSync(this.imageThumbDir)) {
            utils.log('initWorker, make thumbnail directory [%s]', this.imageThumbDir);
            fs.mkdirSync(this.imageThumbDir);
        }

        let onInitWorker = function (result) {
            if (result.err) {
                utils.log('initWorker.onInitWorker, init table error, err=\n%s', result.err.message);
            } else {
                utils.log('initWorker.onInitWorker, create table success.');
            }
        };
        let onScanImageDir = function (result) {
            if (result.err) {
                eleUtils.sendToMain({
                    type: 'warning',
                    title: that.title,
                    message: that.TIP_READ_DIR_ERROR
                });
                return;
            }
            that.curImageList = result.scanImageList;
            let scanEnd = utils.getCurTimestamp();
            let scanDuration = scanEnd - that.scanStart;
            if (scanDuration < that.SCAN_MIN_TIME) {
                let waitSome = that.SCAN_MIN_TIME - scanDuration;
                utils.log('initWorker.onScanImageDir, scanDuration=%dms, waitSome=%dms', scanDuration, waitSome);
                setTimeout(() => {
                    that.renderAll();
                }, waitSome);
            } else {
                utils.log('initWorker.onScanImageDir, scanDuration=%dms', scanDuration);
                that.renderAll();
            }
        };
        let onGenerateImageThumbnail = function (result) {
            that.processImageThumbnailResult(result);
            that.generateImageThumbnailNext();
        };
        let onUpdateImageThumbnailDb = function (result) {
            if (result.err) {
                utils.log('initWorker.onUpdateImageThumbnailDb, error, err=\n%s', result.err);
            } else {
                // utils.log('initWorker.onUpdateImageThumbnailDb, create table success.');
            }
        };
        let onClearImageThumbnail = function (result) {
            if (result.err) {
                utils.log('initWorker.onClearImageThumbnail, error, err=\n%s', result.err);
            } else {
                utils.log('initWorker.onClearImageThumbnail, finished, dbChanges=%d, imageThumbDeleted=%d',
                    result.dbChanges, result.imageThumbDeleted);
                that.initImageTagsInWorker();
            }
        };

        let onInitImageTags = function (result) {
            if (result.err) {
                utils.log('initWorker.onInitImageTags, error, err=\n%s', result.err.message);
            } else {
                that.imageTagsPidSet.add(result.pid);
                utils.log('initWorker.onInitImageTags, success, pid=%d, binPath=[%s]',
                    result.pid, result.binPath);
                that.generateImageTagStart();
            }
        };

        let onImageTagsExited = function (result) {
            that.imageTagsPidSet.delete(result.pid);
            utils.log('initWorker.onImageTagsExited, pid=%d, code=%s', result.pid, result.code);
        };

        let onGenerateImageTag = function (result) {
            if (result.err) {
                utils.log('initWorker.onGenerateImageTag, error, err=\n%s', result.err);
            } else {
                that.genTagCount++;
                // The worker counts the pictures it analyzed itself and
                // hands the running total over.
                that.genTagGeneratedCount = result.generatedCount;
            }
            that.processImageTagResult(result);

            if (result.stopLoop) {
                // The daemon is gone, so asking for the rest would fail the
                // same way. The sentinel stops the round.
                utils.log('initWorker.onGenerateImageTag, stop loop, the daemon is gone');
                that.showToast('Generate image tag error on "<span class="highlight">'
                    + utils.escapeHtml(result.imageSrcPath) + '</span>".', 'right', true);
                that.curGenTagIndex = that.LOOP_STOPPED_INDEX;
            }
            that.generateImageTagNext();
        };

        const messageHandlerMap = {
            'initWorker': onInitWorker,
            'scanImageDir': onScanImageDir,
            'generateImageThumbnail': onGenerateImageThumbnail,
            'updateImageThumbnailDb': onUpdateImageThumbnailDb,
            'clearImageThumbnail': onClearImageThumbnail,
            'initImageTags': onInitImageTags,
            'imageTagsExited': onImageTagsExited,
            'generateImageTag': onGenerateImageTag
        };

        this.webWorkerImage.onmessage = function (e) {
            let messageData = e.data;
            let messageHandler = messageHandlerMap[messageData.messageId];
            if (!messageHandler) {
                utils.log('initWorker.webWorkerImage, unknown messageId=[%s]', messageData.messageId);
                return;
            }
            messageHandler(messageData);
        };

        // init worker
        let initWorkerOptions = {
            'messageId': 'initWorker',
            'imageDBPath': this.imageDBPath
        }
        this.webWorkerImage.postMessage(initWorkerOptions);
    }

    onWindowResize() {
        // on window resize
        this.fitContentHeight();
        this.fitImageListWidth();
    }

    onWindowScroll() {
        let windowScrollTop = $(window).scrollTop();
        if (windowScrollTop >= 6) {
            this.divToolbarWrapper.addClass('toolbarScrolled');
        } else {
            this.divToolbarWrapper.removeClass('toolbarScrolled');
        }
    }

    onArrowKeydown(e) {
        utils.log('onArrowKeydown, key=[%s]', e.key);
        if (this.selectedImageBlock) {
            e.preventDefault();
            if (e.key == 'ArrowUp') {
                // up
                this.nextSelect(-this.imagesPerLine);
            } else if (e.key == 'ArrowDown') {
                // down
                this.nextSelect(this.imagesPerLine);
            } else if (e.key == 'ArrowLeft') {
                // left
                this.nextSelect(-1);
            } else if (e.key == 'ArrowRight') {
                // right
                this.nextSelect(1);
            }
        }
    }

    initLayout() {
        let that = this;
        // init layout

        // init toolbar
        this.divToolbarWrapper = $('<div/>')
            .attr('id', 'divToolbarWrapper');
        this.divToolbarContent = $('<div/>')
            .attr('id', 'divToolbarContent')
            .addClass('d-flex justify-content-between');
        this.divToolbarWrapper.append(this.divToolbarContent);

        // init path
        this.divPathWrapper = $('<div/>')
            .attr('id', 'divPathWrapper')
            .addClass('flex-shrink-1 overflow-hidden');
        this.divPathDropInfo = $('<div/>')
            .attr('id', 'divPathDropInfo')
            .text(this.TIP_DROP_SCAN);
        this.divPathContent = $('<div/>')
            .attr('id', 'divPathContent')
            .addClass('text-truncate');
        if (!this.curImageDir) {
            this.divPathContent.text(this.TIP_DROP_SCAN);
        }
        this.divPathContent.on('click', function () {
            that.scrollToTop();
        });
        this.divPathWrapper.append(this.divPathDropInfo);
        this.divPathWrapper.append(this.divPathContent);

        this.divToolbarContent.append(this.divPathWrapper);

        // init tools
        this.divToolsWrapper = $('<div/>')
            .attr('id', 'divToolsWrapper')
            .addClass('d-flex ps-2');

        this.divFilterBlock = $('<div/>')
            .attr('id', 'divFilterBlock')
            .addClass('d-flex me-2');
        this.inputFilter = $('<input/>')
            .attr({
                'id': 'inputFilter',
                'type': 'text',
                'placeholder': 'filter path...',
                'aria-label': '.form-control-sm'
            })
            .addClass('form-control form-control-sm mt-auto mb-auto noBsFocus');
        jqueryUtils.inputOnTextChanged(this.inputFilter, function () {
            that.onFilterTextChanged();
        });
        jqueryUtils.inputOnEnter(this.inputFilter, function () {
            that.onFilter();
        });
        this.divFilterBlock.append(this.inputFilter);
        this.divFilterClear = $('<div/>')
            .attr('id', 'divFilterClear');
        let iClose = $('<i/>').addClass('bi bi-x filterClear');
        iClose.on('click', function () {
            utils.log('iClose.click');
            let thisObj = $(this);
            thisObj.addClass('focus');
            that.inputFilter.val('');
            jqueryUtils.focusOnInput(that.inputFilter);
            that.onFilter();
            setTimeout(() => {
                that.onFilterTextChanged();
                thisObj.removeClass('focus');
            }, 250);
        });
        this.divFilterClear.append(iClose);
        this.divFilterBlock.append(this.divFilterClear);
        this.onFilterTextChanged();
        this.divToolsWrapper.append(this.divFilterBlock);

        this.btnToolbarRefresh = this.generateButton('btnToolbarRefresh', 'bi-arrow-clockwise', 'Random select');
        this.autoBlurButtonClick(this.btnToolbarRefresh, function () {
            utils.log('btnToolbarRefresh.click');
            that.checkAndLoadImageDir();
        });
        this.divToolsWrapper.append(this.btnToolbarRefresh);

        this.btnToolbarRandom = this.generateButton('btnToolbarRandom', 'bi-lightbulb', 'Random select');
        this.autoBlurButtonClick(this.btnToolbarRandom, function () {
            utils.log('btnToolbarRandom.click');
            that.randomSelect();
        });
        this.divToolsWrapper.append(this.btnToolbarRandom);

        this.btnToolbarSetWallpaper = this.generateButton('btnToolbarSetWallpaper', 'bi-image', 'Set wallpaper');
        this.autoBlurButtonClick(this.btnToolbarSetWallpaper, function () {
            utils.log('btnToolbarSetWallpaper.click');
            that.setOsWallpaper();
        });
        this.divToolsWrapper.append(this.btnToolbarSetWallpaper);

        this.btnToolbarShowFile = this.generateButton('btnToolbarShowFile', 'bi-folder2-open', 'Show file');
        this.autoBlurButtonClick(this.btnToolbarShowFile, function () {
            utils.log('btnToolbarShowFile.click');
            that.openImageInDirectory();
        });
        this.divToolsWrapper.append(this.btnToolbarShowFile);

        this.btnToolbarTrashFile = this.generateButton('btnToolbarTrashFile', 'bi-trash3', 'Trash file');
        this.autoBlurButtonClick(this.btnToolbarTrashFile, function () {
            utils.log('btnToolbarTrashFile.click');
            that.trashSelectedImage();
        });
        this.divToolsWrapper.append(this.btnToolbarTrashFile);

        this.btnToolbarShowSelected = this.generateButton('btnToolbarShowSelected', 'bi-fullscreen-exit', 'Show selected image');
        this.autoBlurButtonClick(this.btnToolbarShowSelected, function () {
            utils.log('btnToolbarShowSelected.click');
            that.scrollToSelected();
        });
        this.divToolsWrapper.append(this.btnToolbarShowSelected);

        this.initSort();

        this.divToolbarContent.append(this.divToolsWrapper);

        this.body.append(this.divToolbarWrapper);

        // init content
        this.divContentWrapper = $('<div/>')
            .attr('id', 'divContentWrapper')
            .on('click', function () {
                utils.log('divContentWrapper click');
                that.clearSelection();
            });

        // image list
        this.divImageList = $('<div/>')
            .attr('id', 'divImageList')
            .addClass('ms-auto me-auto d-flex align-content-start flex-wrap');
        this.divContentWrapper.append(this.divImageList);

        // loading
        this.divLoadingWrapper = $('<div/>').attr('id', 'divLoadingWrapper');
        this.divLoadingBlock = $('<div/>')
            .attr('id', 'divLoadingBlock')
            .addClass('d-flex justify-content-center align-items-center');
        let divLoadingSpinner = $('<div/>')
            .attr({
                'role': 'status',
                'aria-hidden': 'true'
            })
            .addClass('spinner-border');
        let divLoadingText = $('<div/>')
            .attr('id', 'divLoadingText')
            .text('Scanning...');
        this.divLoadingBlock.append(divLoadingSpinner);
        this.divLoadingBlock.append(divLoadingText);
        this.divLoadingWrapper.append(this.divLoadingBlock);
        this.divContentWrapper.append(this.divLoadingWrapper);

        this.body.append(this.divContentWrapper);

        // statusbar
        this.divStatusBarWrapper = $('<div/>')
            .attr('id', 'divStatusBarWrapper')
            .addClass('d-flex justify-content-between');

        // left
        let divStatusBarLeft = $('<div/>')
            .attr('id', 'divStatusBarLeft')
            .addClass('d-flex');
        let divImageMetaInfo = $('<div/>')
            .attr('id', 'divImageMetaInfo')
            .addClass('d-flex flex-row align-items-center lh-base');
        let divImageSizeIcon = $('<div/>').attr('id', 'divImageSizeIcon');
        this.iSizeIcon = $('<i/>')
            .attr('id', 'iSizeIcon')
            .addClass('bi bi-aspect-ratio');
        this.iSizeIcon.hide();
        divImageSizeIcon.append(this.iSizeIcon);
        this.divImageSizeInfo = $('<div/>').attr('id', 'divImageSizeInfo');
        this.divFileSizeInfo = $('<div/>').attr('id', 'divFileSizeInfo');
        this.divIccInfo = $('<div/>')
            .attr('id', 'divIccInfo')
            .addClass('text-truncate');
        divImageMetaInfo.append(divImageSizeIcon);
        divImageMetaInfo.append(this.divImageSizeInfo);
        divImageMetaInfo.append(this.divFileSizeInfo);
        divImageMetaInfo.append(this.divIccInfo);
        divStatusBarLeft.append(divImageMetaInfo);

        // right
        let divStatusBarRight = $('<div/>')
            .attr('id', 'divStatusBarRight')
            .addClass('d-flex flex-shrink-1 ps-2 overflow-hidden');
        let divImagePathInfo = $('<div/>')
            .attr('id', 'divImagePathInfo')
            .addClass('d-flex flex-row align-items-center lh-base overflow-hidden');
        this.divImagePath = $('<div/>')
            .attr('id', 'divImagePath')
            .addClass('text-truncate');
        divImagePathInfo.append(this.divImagePath);
        divStatusBarRight.append(divImagePathInfo);

        this.divStatusBarWrapper.append(divStatusBarLeft);
        this.divStatusBarWrapper.append(divStatusBarRight);

        this.body.append(this.divStatusBarWrapper);

        // toast
        this.divToastWrapperLeft = $('<div/>').attr('id', 'divToastWrapperLeft');
        this.divToastWrapperRight = $('<div/>').attr('id', 'divToastWrapperRight');
        this.body.append(this.divToastWrapperLeft);
        this.body.append(this.divToastWrapperRight);

    }

    initSort() {
        let that = this;
        let sortByTime = {
            'id': 'sortByTime',
            'icon': 'bi-sort-numeric-down-alt',
            'title': 'Sort by time',
            'sortImageFunc': function (fo1, fo2) {
                return (fo2.mtime - fo1.mtime); // modified time reverse
            },
            'next': 'sortByName'
        };
        let sortByName = {
            'id': 'sortByName',
            'icon': 'bi-sort-alpha-down',
            'title': 'Sort by name',
            'sortImageFunc': function (fo1, fo2) {
                // basename
                let bn1 = fo1.basename;
                let bn2 = fo2.basename;
                if (bn1 < bn2) {
                    return -1;
                }
                if (bn1 > bn2) {
                    return 1;
                }
                return 0;
            },
            'next': 'sortByTime'
        };
        this.sortOptions[sortByTime.id] = sortByTime;
        this.sortOptions[sortByName.id] = sortByName;

        let savedSort = this.getConfig(this.KEY_SORT);
        if (!savedSort || savedSort == '') {
            savedSort = sortByTime.id;
        }

        this.curSortId = savedSort;
        let savedSortOption = this.sortOptions[this.curSortId];
        this.btnToolbarSort = this.generateButton('btnToolbarSort', savedSortOption.icon, savedSortOption.title);
        this.btnToolbarSort.attr(this.TAG_SORT_ID, savedSortOption.id);
        this.autoBlurButtonClick(this.btnToolbarSort, function (button) {
            let sortId = button.attr(that.TAG_SORT_ID);
            let curSortOption = that.sortOptions[sortId];
            let nextSortOption = that.sortOptions[curSortOption.next];
            utils.log('btnToolbarSort.click, sortId=[%s], nextSortId=[%s]', curSortOption.id, nextSortOption.id);
            that.setConfig(that.KEY_SORT, nextSortOption.id);
            // change button
            that.btnToolbarSort.attr(that.TAG_SORT_ID, nextSortOption.id);
            that.btnToolbarSort.find('i').removeClass(curSortOption.icon);
            that.btnToolbarSort.find('i').addClass(nextSortOption.icon);
            that.btnToolbarSort.attr('title', nextSortOption.title);
            // render
            that.curSortId = nextSortOption.id;
            let oldSelectedImageBlock = that.selectedImageBlock;
            that.clearDisplayImageList();
            that.renderImageList();
            if (oldSelectedImageBlock) {
                // restore select
                let imagePath = oldSelectedImageBlock.attr(that.TAG_IMAGE_PATH);
                let imageBlock = that.getImageBlockByImagePath(imagePath);
                that.selectImage(imageBlock);
            }
        });
        this.divToolsWrapper.append(this.btnToolbarSort);
    }

    initHandler() {
        let that = this;

        let lastenter = null;
        let divToolbarContentDom = this.divToolbarContent.get(0);
        divToolbarContentDom.ondragenter = function (e) {
            lastenter = e.target;
        };
        divToolbarContentDom.ondragover = function (e) {
            // utils.log('divToolbarContentDom.ondragover');
            eleUtils.stopBubble(e);
            that.divToolbarContent.addClass('dropInfo');
            return false;
        };
        divToolbarContentDom.ondragleave = function (e) {
            // utils.log('divToolbarContentDom.ondragleave');
            if (lastenter == e.target) {
                that.divToolbarContent.removeClass('dropInfo');
            }
            return false;
        };
        divToolbarContentDom.ondragend = function () {
            // utils.log('divToolbarContentDom.ondragend');
            that.divToolbarContent.removeClass('dropInfo');
            return false;
        };
        divToolbarContentDom.ondrop = function (e) {
            e.preventDefault();
            that.divToolbarContent.removeClass('dropInfo');
            that.onDropFiles(e.dataTransfer.files);
            return false;
        };

        $(window).on('keydown', function (e) {
            utils.log('window.keydown, key=[%s]', e.key);
            if (e.key == 'ArrowUp' || e.key == 'ArrowDown' ||
                e.key == 'ArrowLeft' || e.key == 'ArrowRight') {
                let target = e.target;
                if (target && (target.tagName == 'INPUT' || target.tagName == 'TEXTAREA' || target.isContentEditable)) {
                    return;
                }
                // arrow key
                that.onArrowKeydown(e);
            }
        });
    }

    fitContentHeight() {
        let windowHeight = $(window).height();
        let divContentWrapperTop = this.divContentWrapper.offset().top;
        let contentHeight = windowHeight - divContentWrapperTop - 2;
        // this.divContentWrapper.css('height', contentHeight + 'px');
        this.divLoadingBlock.css('height', contentHeight + 'px');
    }

    fitImageListWidth() {
        let contentWrapperWidth = this.divContentWrapper.width();
        this.imagesPerLine = Math.floor(contentWrapperWidth / this.imageBlockWidth);
        let divImageListWidth = this.imagesPerLine * this.imageBlockWidth + 2;
        this.divImageList.css('width', divImageListWidth + 'px');
    }

    generateButton(buttonId, iconName, title) {
        let button = $('<button/>').attr({
            'id': buttonId,
            'type': 'button'
        }).addClass('btn btn-light align-self-center noBsFocus toolbarBtn');
        if (title) {
            button.attr('title', title);
        }
        let buttonIcon = $('<i/>').addClass('bi').addClass(iconName);
        button.append(buttonIcon);
        return button;
    }

    autoBlurButtonClick(button, handler) {
        let that = this;
        button.on('click', function () {
            handler($(this));
            that.resetButtonBlur(button);
        });
    }

    resetButtonBlur(button) {
        setTimeout(function () {
            button.blur();
        }, 250);
    }

    setControlDisabled(control, disabled) {
        if (disabled) {
            control.attr('disabled', 'disabled');
        } else {
            control.removeAttr('disabled');
        }
    }

    showLoading() {
        utils.log('showLoading');
        this.divLoadingWrapper.show();
    }

    hideLoading() {
        utils.log('hideLoading');
        this.divLoadingWrapper.hide();
    }

    onFind() {
        jqueryUtils.focusOnInput(this.inputFilter);
    }

    onDropFiles(dropFiles) {
        let that = this;
        if (dropFiles.length <= 0) {
            eleUtils.sendToMain({
                type: 'warning',
                title: this.title,
                message: this.TIP_NO_DIR_DROP
            });
            return;
        }
        if (dropFiles.length > 1) {
            eleUtils.sendToMain({
                type: 'warning',
                title: this.title,
                message: this.TIP_DROP_ONE_DIR
            });
            return;
        }
        let dropPath = webUtils.getPathForFile(dropFiles[0]);
        utils.log('onDropFiles, dropPath=[%s]', dropPath);
        fs.lstat(dropPath, (err, stats) => {
            if (err || !stats.isDirectory()) {
                eleUtils.sendToMain({
                    type: 'warning',
                    title: that.title,
                    message: that.TIP_DROP_ONE_DIR
                });
                return;
            }

            // a foler, go!
            that.curImageDir = dropPath;
            that.setConfig(that.KEY_IMAGE_DIR, that.curImageDir);
            that.loadImageDir();
        });
    }

    checkAndLoadImageDir() {
        if (this.curImageDir) {
            this.loadImageDir();
        }
    }

    loadImageDir() {
        let that = this;
        // The daemons of the previous round are of no use for the new scan,
        // so they are stopped before anything else happens.
        this.stopAllImageTagsInWorker();
        this.curGenThumbIndex = this.LOOP_STOPPED_INDEX;
        this.curGenTagIndex = this.LOOP_STOPPED_INDEX;
        this.renderPath();
        this.clearImageList();
        this.disableAllButtons();
        this.showLoading();
        setTimeout(() => {
            that.scanDirInWorker();
        }, 100);
    }

    scanDirInWorker() {
        this.scanStart = utils.getCurTimestamp();
        let scanImageDirOptions = {
            'messageId': 'scanImageDir',
            'imageDirPath': this.curImageDir,
            'imageExts': this.imageExts,
            'imageThumbDir': this.imageThumbDir,
            'imageThumbFormat': this.THUMBNAIL_FORMAT,
            'imageThumbExpire': this.THUMBNAIL_EXPIRE
        }
        this.webWorkerImage.postMessage(scanImageDirOptions);
    }

    renderPath() {
        let that = this;

        // clear
        this.divPathContent.empty();

        // render
        let pathParts = this.curImageDir.split(path.sep);
        if (pathParts[0] == '') {
            pathParts = pathParts.slice(1);
        }
        utils.log('renderPath, pathPart=[%s]', pathParts.join(','));
        let pathRender = '';
        let pathPartsLen = pathParts.length;
        for (let i = 0; i < pathPartsLen - 1; i++) {
            pathRender += (' ' + path.sep + ' ' + pathParts[i]);
        }
        pathRender += (' ' + path.sep + ' ');
        if (utils.isWindows()) {
            pathRender = pathRender.substring(3);
        }
        pathRender = pathRender.trimStart();
        this.divPathContent.append($('<span/>').html(utils.escapeHtml(pathRender)));
        let spanPathDirname = $('<span/>')
            .addClass('pathDirname')
            .html(utils.escapeHtml(pathParts[pathParts.length - 1]));
        // spanPathDirname.on('click', function () {
        //     that.scrollToTop();
        // });
        this.divPathContent.append(spanPathDirname);
    }

    clearImageList() {
        utils.log('clearImageList');
        this.curImageList = [];
        this.clearDisplayImageList();
        this.inputFilter.val('');
        this.curFilter = '';
        this.onFilterTextChanged();
    }

    clearDisplayImageList() {
        this.divImageList.empty();
        this.clearSelection();
    }

    sortImageList() {
        let curSortOption = this.sortOptions[this.curSortId];
        utils.log('sortImageList, sortId=[%s]', curSortOption.id);
        this.curImageList.sort(curSortOption.sortImageFunc);
    }

    renderAll() {
        this.renderImageList();

        this.hideLoading();
        this.refreshControls();

        // toast
        this.showToast('Found <span class="highlight">' + this.curImageList.length + '</span> images.',
            'right', true);

        // start generate thumbnail
        this.generateImageThumbnailStart();
    }

    renderImageList() {
        let that = this;

        // sort
        this.sortImageList();

        // render
        for (let fileObj of this.curImageList) {
            let filePath = fileObj.path;
            let divImageBlock = $('<div/>')
                .attr(this.TAG_IMAGE_PATH, filePath)
                .addClass('imageBlock');

            let fnClickToSelectImage = function () {
                utils.log('renderImageList, fnClickToSelectImage.');
                let imgParentBlock = divImageBlock;
                that.selectImage(imgParentBlock);
            };

            // let fileObjJson = utils.objToJsonBeautify(fileObj);
            // fileObjJson = utils.escapeHtml(fileObjJson);
            // fileObjJson = utils.stringReplaceAll(fileObjJson, '\n', '<br/>');
            // divImageBlock.html(fileObjJson);

            let divImageWrapper = $('<div/>').addClass('d-flex justify-content-center imageWrapper');
            let divInfoWrapper = $('<div/>').addClass('d-flex justify-content-center infoWrapper');

            let imgContent = $('<img/>')
                .attr('src', this.imagePlaceholder)
                .addClass('align-self-end rounded imageContent');
            imgContent.attr(TAG_IMAGE_SRC, filePath);
            imgContent.attr(TAG_IMAGE_PLACEHOLDER, this.imagePlaceholder);
            if (fileObj.thumbPath) {
                imgContent.attr(TAG_IMAGE_THUMB_SRC, fileObj.thumbPath);
            }
            let imagePreviewWidth = fileObj.width;
            let imagePreviewHeight = fileObj.height;
            let imageRatio = fileObj.width / fileObj.height;
            if (imageRatio > this.maxImagePreviewRatio) {
                imagePreviewWidth = this.maxImagePreviewWidth;
                imagePreviewHeight = imagePreviewWidth / imageRatio;
            } else {
                imagePreviewHeight = this.maxImagePreviewHeight;
                imagePreviewWidth = imagePreviewHeight * imageRatio;
            }
            fileObj.previewWidth = imagePreviewWidth;
            fileObj.previewHeight = imagePreviewHeight;
            imgContent.css({
                'width': imagePreviewWidth + 'px',
                'height': imagePreviewHeight + 'px'
            });
            // lazy
            obsImageLazyload.observe(imgContent.get(0));
            imgContent.on('click', function (e) {
                eleUtils.stopBubble(e);
                fnClickToSelectImage();
            });
            imgContent.on('dblclick', function (e) {
                eleUtils.stopBubble(e);
                // fnClickToSelectImage();
                that.openImage();
            });
            imgContent.on('contextmenu', function (e) {
                eleUtils.stopBubble(e);
                fnClickToSelectImage();
                that.copyImagePath();
            });
            divImageWrapper.append(imgContent);

            // meta icon
            // let imageMetaInfo = fileObj.width + 'x' + fileObj.height +
            //     ' ' + nodeUtils.convertSizeToShortSize(fileObj.size);
            // let imageMetaIcon = $('<i/>').addClass('imageMeta bi bi-info-circle');
            // let imageMetaIconRight = 6;
            // if (imagePreviewWidth < this.maxImagePreviewWidth) {
            //     imageMetaIconRight = imageMetaIconRight + ((this.maxImagePreviewWidth - imagePreviewWidth) / 2);
            // }
            // imageMetaIcon.css('right', imageMetaIconRight + 'px');
            // let imageMetaIconTipPlace = 'left';
            // if (imagePreviewWidth < (this.maxImagePreviewWidth / 2)) {
            //     imageMetaIconTipPlace = 'top';
            // }
            // imageMetaIcon.attr({
            //     'data-bs-toggle': 'tooltip',
            //     'data-bs-placement': imageMetaIconTipPlace,
            //     'data-bs-delay': '{"show":400,"hide":500}',
            //     // 'data-bs-trigger': 'click',
            //     'data-bs-title': imageMetaInfo
            // });
            // imageMetaIcon.on('click', function (e) {
            //     eleUtils.stopBubble(e);
            //     fnClickToSelectImage();
            // });
            // new bootstrap.Tooltip(imageMetaIcon.get(0));
            // divImageWrapper.append(imageMetaIcon);

            let divImageInfo = $('<div/>').addClass('align-self-start rounded imageInfo');
            let imageBasenameFull = fileObj.basename;
            let imageBasename = imageBasenameFull;
            // let imageExtname = fileObj.extname;
            if (imageBasename.length > 45) {
                let imageBasenameShortLen = 36;
                if (utils.isMacOS()) {
                    imageBasenameShortLen = 32;
                }
                let imageBasenameFix = imageBasename.substring(0, imageBasenameShortLen);
                imageBasenameFix += '...';
                imageBasenameFix += imageBasename.substring(imageBasename.length - 8, imageBasename.length);
                imageBasename = imageBasenameFix;
            }
            divImageInfo.attr('title', imageBasenameFull);
            divImageInfo.attr(this.TAG_IMAGE_NAME, imageBasenameFull);
            divImageInfo.html(utils.escapeHtml(imageBasename));
            divImageInfo.on('click', function (e) {
                eleUtils.stopBubble(e);
                fnClickToSelectImage();
            });
            divImageInfo.on('dblclick', function (e) {
                eleUtils.stopBubble(e);
                // fnClickToSelectImage();
                that.openImage();
            });
            divImageInfo.on('contextmenu', function (e) {
                eleUtils.stopBubble(e);
                fnClickToSelectImage();
                that.copyImagePath();
            });
            divInfoWrapper.append(divImageInfo);

            divImageBlock.append(divImageWrapper);
            divImageBlock.append(divInfoWrapper);

            this.filterImageBlock(divImageBlock);

            this.divImageList.append(divImageBlock);
        }
    }

    refreshControls() {
        // toolbar
        if (this.selectedImageBlock) {
            // selected
            this.setControlDisabled(this.btnToolbarSetWallpaper, false);
            this.setControlDisabled(this.btnToolbarShowFile, false);
            this.setControlDisabled(this.btnToolbarTrashFile, false);
            this.setControlDisabled(this.btnToolbarShowSelected, false);
        } else {
            // no selection
            this.setControlDisabled(this.btnToolbarSetWallpaper, true);
            this.setControlDisabled(this.btnToolbarShowFile, true);
            this.setControlDisabled(this.btnToolbarTrashFile, true);
            this.setControlDisabled(this.btnToolbarShowSelected, true);
        }
        this.setControlDisabled(this.inputFilter, false);
        this.setControlDisabled(this.btnToolbarRefresh, false);
        this.setControlDisabled(this.btnToolbarRandom, false);
        this.setControlDisabled(this.btnToolbarSort, false);

        // statusbar
        if (this.selectedImageBlock) {
            let imageSrcPath = this.selectedImageBlock.attr(this.TAG_IMAGE_PATH);
            let fileObj = this.getFileObjectByImagePath(imageSrcPath);
            if (fileObj) {
                this.iSizeIcon.show();
                this.divImageSizeInfo.html(fileObj.width + ' x ' + fileObj.height);
                this.divFileSizeInfo.html(nodeUtils.convertSizeToShortSize(fileObj.size));
                this.divIccInfo.html(utils.escapeHtml(fileObj.iccProfileName));
                this.divImagePath.html(utils.escapeHtml(imageSrcPath));
            }
        } else {
            this.iSizeIcon.hide();
            this.divImageSizeInfo.html('');
            this.divFileSizeInfo.html('');
            this.divIccInfo.html('');
            this.divImagePath.html('');
        }
    }

    disableAllButtons() {
        this.setControlDisabled(this.inputFilter, true);
        this.setControlDisabled(this.btnToolbarRefresh, true);
        this.setControlDisabled(this.btnToolbarSetWallpaper, true);
        this.setControlDisabled(this.btnToolbarShowFile, true);
        this.setControlDisabled(this.btnToolbarShowSelected, true);
        this.setControlDisabled(this.btnToolbarRandom, true);
        this.setControlDisabled(this.btnToolbarSort, true);
    }

    getFileObjectByImagePath(imagePath) {
        for (let fileObj of this.curImageList) {
            if (fileObj.path == imagePath) {
                return fileObj;
            }
        }
        return null;
    }

    deleteFileObjectByImagePath(imagePath) {
        for (let i = 0; i < this.curImageList.length; i++) {
            if (this.curImageList[i].path == imagePath) {
                this.curImageList.splice(i, 1);
                return true;
            }
        }
        return false;
    }

    getAllImageBlocks() {
        return this.divImageList.find('.imageBlock');
    }

    getFirstVisibleImageBlock() {
        let imageBlocks = this.getAllImageBlocks();
        for (let imageBlockDom of imageBlocks) {
            let imageBlock = $(imageBlockDom);
            if (!imageBlock.hasClass(this.CLASS_FILETER_OUT)) {
                return imageBlock;
            }
        }
        return null;
    }

    getImageBlockByFileObject(fileObj) {
        return this.getImageBlockByImagePath(fileObj.path);
    }

    getImageBlockByImagePath(targetImagePath) {
        let imageBlocks = this.getAllImageBlocks();
        for (let imageBlockDom of imageBlocks) {
            let imageBlock = $(imageBlockDom);
            let imagePath = imageBlock.attr(this.TAG_IMAGE_PATH);
            if (imagePath == targetImagePath) {
                return imageBlock;
            }
        }
        return null;
    }

    clearSelection(needRefreshControls = true) {
        utils.log('clearSelection');
        let imageBlocks = this.getAllImageBlocks();
        imageBlocks.removeClass(this.CLASS_IMAGE_SELECTED);
        this.selectedImageBlock = null;
        if (needRefreshControls) {
            this.refreshControls();
        }
    }

    selectImage(imageBlock) {
        this.clearSelection(false);
        let imagePath = imageBlock.attr(this.TAG_IMAGE_PATH);
        let fileObj = this.getFileObjectByImagePath(imagePath);
        utils.log('selectImage, imageBlock=[%s], tags=[%s], colors=[%s]',
            imagePath, fileObj.tags, fileObj.colors);
        imageBlock.addClass(this.CLASS_IMAGE_SELECTED);
        this.selectedImageBlock = imageBlock;
        this.refreshControls();
    }

    onFilterTextChanged() {
        let filterVal = this.inputFilter.val();
        utils.log('onFilterTextChanged, filterVal=[%s]', filterVal);
        if (filterVal.length > 0) {
            this.divFilterClear.show();
        } else {
            this.divFilterClear.hide();
        }
    }

    onFilter() {
        this.curFilter = this.inputFilter.val().trim();
        this.curFilter = this.curFilter.toLowerCase();
        utils.log('onFilter, curFilter=[%s]', this.curFilter);
        this.filterAllImageBlocks();
    }

    filterAllImageBlocks() {
        let imageBlocks = this.getAllImageBlocks();
        if (this.curFilter == '') {
            // show all
            imageBlocks.removeClass(this.CLASS_FILETER_OUT);
        } else {
            for (let imageBlockDom of imageBlocks) {
                let imageBlock = $(imageBlockDom);
                this.filterImageBlock(imageBlock);
            }
        }

        if (this.selectedImageBlock &&
            this.selectedImageBlock.hasClass(this.CLASS_FILETER_OUT)) {
            // selection is hidden
            this.clearSelection();
        }
    }

    filterImageBlock(imageBlock) {
        let filterWords = this.curFilter.split(' ');
        let imagePath = imageBlock.attr(this.TAG_IMAGE_PATH);
        // match relative path only, exclude the scan root dir
        let relPath = path.relative(this.curImageDir, imagePath);
        // let imageInfo = imageBlock.find('.imageInfo');
        // let imageName = imageInfo.attr(this.TAG_IMAGE_NAME);
        // let filterTarget = imageName.toLowerCase();
        // A word counts when the path, one of the tags or one of the colors
        // contains it. The tags and the colors are filled in by the tag loop,
        // so a picture that has not been analyzed yet matches on its path only.
        let filterTargets = [relPath.toLowerCase()];
        let fileObj = this.getFileObjectByImagePath(imagePath);
        if (fileObj) {
            if (fileObj.tags) {
                filterTargets = filterTargets.concat(fileObj.tags);
            }
            if (fileObj.colors) {
                filterTargets = filterTargets.concat(fileObj.colors);
            }
        }
        let allMatch = false;
        for (let filterWord of filterWords) {
            let wordMatch = false;
            for (let filterTarget of filterTargets) {
                if (filterTarget.toLowerCase().includes(filterWord)) {
                    wordMatch = true;
                    break;
                }
            }
            if (wordMatch) {
                allMatch = true;
            } else {
                allMatch = false;
                break;
            }
        }
        if (allMatch) {
            // show
            imageBlock.removeClass(this.CLASS_FILETER_OUT);
        } else {
            // hide
            imageBlock.addClass(this.CLASS_FILETER_OUT);
        }
    }

    randomSelect() {
        if (this.curImageList.length == 0) {
            return;
        }
        let randomImagePath = null;
        let imageBlocks = this.getAllImageBlocks();
        let imageBlockRandom = null;
        while (true) {
            let randomImage = this.curImageList[utils.getRandomInt(this.curImageList.length)];
            randomImagePath = randomImage.path;
            for (let imageBlockDom of imageBlocks) {
                let imageBlock = $(imageBlockDom);
                if (imageBlock.hasClass(this.CLASS_FILETER_OUT)) {
                    // filter out, skip
                    continue;
                }
                let imagePath = imageBlock.attr(this.TAG_IMAGE_PATH);
                if (imagePath == randomImagePath) {
                    imageBlockRandom = imageBlock;
                    break;
                }
            }
            if (imageBlockRandom) {
                break;
            }
        }
        utils.log('randomSelect, randomImagePath=[%s]', randomImagePath);
        this.selectImage(imageBlockRandom);
        this.scrollToSelected();
    }

    nextSelect(count) {
        utils.log('nextSelect, count=%d', count);
        if (!this.selectedImageBlock) {
            return;
        }
        let imageBlocks = this.getAllImageBlocks();
        let imageBlockCount = imageBlocks.length;
        let selectedImageBlockIdx = imageBlocks.index(this.selectedImageBlock.get(0));
        utils.log('nextSelect, imageBlockCount=%d, selectedImageBlockIdx=%d',
            imageBlockCount, selectedImageBlockIdx);
        let nextIdx = selectedImageBlockIdx;
        let moveCount = 0;
        let direction = 1;
        if (count < 0) {
            direction = -1;
            count = -count;
        }
        while (true) {
            nextIdx = nextIdx + direction;
            if (nextIdx < 0 || nextIdx >= imageBlockCount) {
                // out of range
                utils.log('nextSelect, to the end');
                break;
            }
            let nextImageBlock = $(imageBlocks[nextIdx]);
            if (!nextImageBlock.hasClass(this.CLASS_FILETER_OUT)) {
                moveCount++;
            }
            if (moveCount == count) {
                // found
                let nextImagePath = nextImageBlock.attr(this.TAG_IMAGE_PATH);
                utils.log('nextSelect, found, nextIdx=%d, randomImagePath=[%s]',
                    nextIdx, nextImagePath);
                this.selectImage(nextImageBlock);
                this.scrollToSelected();
                break;
            }
        }
    }

    setOsWallpaper() {
        let imagePath = this.selectedImageBlock.attr(this.TAG_IMAGE_PATH);
        utils.log('setWallpaper, imagePath=[%s]', imagePath);
        setTimeout(() => {
            wallpaper.setWallpaper(imagePath);
        }, 1000);
        this.showToast('Set wallpaper to "<span class="highlight">' + imagePath + '</span>".',
            'right', true);
    }

    openImageInDirectory() {
        let imagePath = this.selectedImageBlock.attr(this.TAG_IMAGE_PATH);
        utils.log('openImageInDirectory, imagePath=[%s]', imagePath);
        remote.shell.showItemInFolder(imagePath);
    }

    openImage() {
        let imagePath = this.selectedImageBlock.attr(this.TAG_IMAGE_PATH);
        utils.log('openImage, imagePath=[%s]', imagePath);
        remote.shell.openPath(imagePath);
    }

    copyImagePath() {
        let imagePath = this.selectedImageBlock.attr(this.TAG_IMAGE_PATH);
        utils.log('copyImagePath, imagePath=[%s]', imagePath);
        if (!imagePath) {
            return;
        }
        ipcRenderer.invoke('clipboard-write-text', imagePath).then(() => {
            this.showToast('Copied path "<span class="highlight">' + utils.escapeHtml(imagePath) + '</span>".',
                'right', true);
        }).catch((err) => {
            utils.log('copyImagePath failed, err=%s', err);
        });
    }

    trashSelectedImage() {
        if (!this.selectedImageBlock) {
            return;
        }
        let imagePath = this.selectedImageBlock.attr(this.TAG_IMAGE_PATH);
        if (!imagePath) {
            return;
        }
        let imageBlock = this.selectedImageBlock;
        utils.log('trashSelectedImage, imagePath=[%s]', imagePath);
        imageBlock.addClass(this.CLASS_IMAGE_TRASHING);
        this.showToast('Trash "<span class="highlight">' + utils.escapeHtml(imagePath) + '</span>."',
            'right', true, (cancelOper) => {
            if (!cancelOper) {
                this.trashSelectedImageDo(imageBlock);
            } else {
                utils.log('trashSelectedImage, cancelled, not to trash.');
                imageBlock.removeClass(this.CLASS_IMAGE_TRASHING);
            }
        });
    }

    trashSelectedImageDo(imageBlock) {
        let imagePath = imageBlock.attr(this.TAG_IMAGE_PATH);
        utils.log('trashSelectedImageDo, imagePath=[%s]', imagePath);
        remote.shell.trashItem(imagePath).then(() => {
            utils.log('trashSelectedImageDo, success, imagePath=[%s]', imagePath);
            setTimeout(() => {
                // remove from curImageList
                this.deleteFileObjectByImagePath(imagePath);
                // clear selection if it points to the removed image
                if (this.selectedImageBlock &&
                    this.selectedImageBlock.attr(this.TAG_IMAGE_PATH) == imagePath) {
                    this.clearSelection();
                }
                // remove imageBlock from DOM
                if (imageBlock) {
                    imageBlock.remove();
                }
            }, 1000);
        }).catch((err) => {
            utils.log('trashSelectedImageDo failed, err=%s', err);
            if (imageBlock) {
                imageBlock.removeClass(this.CLASS_IMAGE_TRASHING);
            }
        });
    }

    scrollToImageBlockDom(imageBlockDom, scrollBlock = 'center') {
        imageBlockDom.scrollIntoView({
            behavior: 'smooth',
            block: scrollBlock
        });
    }

    scrollToTop() {
        utils.log('scrollToTop');
        let imageBlockFirstVis = this.getFirstVisibleImageBlock();
        if (imageBlockFirstVis) {
            let imageBlockFirstVisDom = imageBlockFirstVis.get(0);
            this.scrollToImageBlockDom(imageBlockFirstVisDom);
        }
    }

    scrollToSelected(scrollBlock = 'center') {
        utils.log('scrollToSelected');
        let imageBlockDom = this.selectedImageBlock.get(0);
        this.scrollToImageBlockDom(imageBlockDom, scrollBlock);
    }

    showToast(message, position, autoHide, hideCallback) {
        utils.log('showToast, position=%s, autoHide=%s', position, autoHide);

        let divToast = $('<div/>').attr({
            'role': 'alert',
            'aria-live': 'assertive',
            'aria-atomic': 'true'
        }).addClass('toast d-flex');

        if (autoHide) {
            divToast.attr({
                'data-bs-autohide': 'true',
                'data-bs-delay': '10000'
            });
        } else {
            divToast.attr('data-bs-autohide', 'false');
        }

        let divToastBody = $('<div/>')
            .addClass('toast-body flex-grow-1')
            .html(message);
        divToast.append(divToastBody);
        let buttonToastClose = $('<button/>').attr({
            'type': 'button',
            'data-bs-dismiss': 'toast',
            'aria-label': 'Close'
        }).addClass('btn-close m-auto me-2 noBsFocus');
        divToast.append(buttonToastClose);

        if (position == 'left') {
            this.divToastWrapperLeft.append(divToast);
        } else if (position == 'right') {
            this.divToastWrapperRight.append(divToast);
        }

        // cancelOper: true if user explicitly closed via X
        let cancelOper = false;
        buttonToastClose.on('click', function () {
            cancelOper = true;
        });

        divToast.on('hidden.bs.toast', function () {
            // remove self
            utils.log('showToast, clear.');
            setTimeout(() => {
                divToast.remove();
            }, 2000);
            if (hideCallback) {
                hideCallback(cancelOper);
            }
        });

        divToast.toast('show');
    }

    generateImageThumbnailPath(fileObj) {
        return path.join(this.imageThumbDir, fileObj.hash + '.' + this.THUMBNAIL_FORMAT);
    }

    async generateImageThumbnailInWorker() {
        if (this.curGenThumbIndex < 0) {
            utils.log('generateImageThumbnailInWorker, stop');
            return;
        }

        let imageListLen = this.curImageList.length;
        if (this.curGenThumbIndex >= imageListLen) {
            let genThumbEnd = utils.getCurTimestamp();
            let genThumbDuration = genThumbEnd - this.genThumbStart;
            utils.log('generateImageThumbnailInWorker, finished, genThumbCount=[%d], curImageThumbMap=[%d], genThumbDuration=%dms',
                this.genThumbCount, this.curImageThumbMap.size, genThumbDuration);
            this.clearImageThumbnailInWorker();
            return;
        }

        if (this.curGenThumbIndex == 0) {
            this.genThumbStart = utils.getCurTimestamp();
            this.genThumbCount = 0;
            utils.log('generateImageThumbnailInWorker, start...');
        }

        // utils.log('generateImageThumbnailInWorker, %d/%d', (this.curGenThumbIndex + 1), imageListLen);
        let fileObj = this.curImageList[this.curGenThumbIndex];
        // utils.log('generateImageThumbnailInWorker, fileObj=\n%s', utils.objToJsonBeautify(fileObj));

        let imagePath = fileObj.path;
        if (fileObj.thumbPath) {
            // found when init
            // utils.log('generateImageThumbnailInWorker, skip found thumbnail.');
            let result = {
                'imageSrcPath': imagePath,
                'imageThumbPath': fileObj.thumbPath
            };
            this.processImageThumbnailResult(result);
            this.generateImageThumbnailNext();
            return;
        }

        let imageThumbWidth = Math.floor(fileObj.previewWidth * 2);
        let imageThumbHeight = Math.floor(fileObj.previewHeight * 2);
        if (fileObj.width <= imageThumbWidth && fileObj.height <= imageThumbHeight) {
            utils.log('generateImageThumbnailInWorker, skip small image, imagePath=[%s]', imagePath);
            this.generateImageThumbnailNext();
            return;
        }

        let imageThumbPath = this.generateImageThumbnailPath(fileObj);
        if (await this.checkImageThumbnail(imageThumbPath)) {
            // already generated
            utils.log('generateImageThumbnailInWorker, skip generated thumbnail.');
            let result = {
                'imageSrcPath': imagePath,
                'imageThumbPath': imageThumbPath
            };
            this.processImageThumbnailResult(result);
            this.generateImageThumbnailNext();
            return;
        }

        this.genThumbCount++;
        utils.log('generateImageThumbnailInWorker, [%d]', this.genThumbCount);
        let generateImageThumbnailOptions = {
            'messageId': 'generateImageThumbnail',
            'imageSrcPath': imagePath,
            'imageThumbPath': imageThumbPath,
            'imageThumbWidth': imageThumbWidth,
            'imageThumbHeight': imageThumbHeight,
            'imageThumbFormat': this.THUMBNAIL_FORMAT
        }
        this.webWorkerImage.postMessage(generateImageThumbnailOptions);
    }

    generateImageThumbnailStart() {
        this.curGenThumbIndex = 0;
        this.generateImageThumbnailInWorker();
    }

    generateImageThumbnailNext() {
        // A negative index means the round was cancelled, so it must not
        // climb back up and start again.
        if (this.curGenThumbIndex < 0) {
            return;
        }
        this.curGenThumbIndex++;
        this.generateImageThumbnailInWorker();
    }

    processImageThumbnailResult(result) {
        let imageSrcPath = result.imageSrcPath;
        let imageThumbPath = result.imageThumbPath;
        if (result.err) {
            utils.log('initWorker.webWorkerImage, error, imageSrcPath=[%s], err=\n%s', imageSrcPath, result.err);
            if (fs.existsSync(imageThumbPath)) {
                fs.unlink(imageThumbPath, (err) => {
                    if (err) {
                        utils.log('initWorker.webWorkerImage, unlink error, imageThumbPath=[%s], err=\n%s',
                            imageThumbPath, err);
                    } else {
                        utils.log('initWorker.webWorkerImage, unlink imageThumbPath=[%s]',
                            imageThumbPath);
                    }
                });
            }
            return;
        }

        // success
        // utils.log('initWorker.webWorkerImage, result=\n%s', utils.objToJsonBeautify(result));
        if (!this.curImageThumbMap.has(imageThumbPath)) {
            // utils.log('initWorker.webWorkerImage, new imageThumbPath=[%s]', imageThumbPath);
            this.curImageThumbMap.set(imageThumbPath, []);
        }
        let imageThumbItemArray = this.curImageThumbMap.get(imageThumbPath);
        if (!imageThumbItemArray.includes(imageSrcPath)) {
            imageThumbItemArray.push(imageSrcPath);
        }
        if (imageThumbItemArray.length > 1) {
            utils.log('initWorker.webWorkerImage, found the same images\n%s', utils.objToJsonBeautify(imageThumbItemArray));
        }

        this.updateImageThumbnailDb(imageThumbPath);
        this.processImageBlockThumb(imageSrcPath, imageThumbPath);
    }

    updateImageThumbnailDb(imageThumbPath) {
        let updateImageThumbnailDbOptions = {
            'messageId': 'updateImageThumbnailDb',
            'imageThumbPath': imageThumbPath
        }
        this.webWorkerImage.postMessage(updateImageThumbnailDbOptions);
    }

    async checkImageThumbnail(imageThumbPath) {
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

    processImageBlockThumb(imageSrcPath, imageThumbPath) {
        let fileObj = this.getFileObjectByImagePath(imageSrcPath);
        if (!fileObj || fileObj.thumbPath) {
            return;
        }
        fileObj.thumbPath = imageThumbPath;

        let imageBlock = this.getImageBlockByFileObject(fileObj);
        if (!imageBlock) {
            return;
        }
        let imageContent = imageBlock.find('.imageContent');
        imageContent.attr(TAG_IMAGE_THUMB_SRC, fileObj.thumbPath);
        if (imageContent.hasClass('imageFull')) {
            imageContent.attr('src', fileObj.thumbPath);
            utils.log('processImageBlockThumb, replace shown image, imagePath=[%s]', fileObj.path);
        }
    }

    clearImageThumbnailInWorker() {
        let clearImageThumbnailOptions = {
            'messageId': 'clearImageThumbnail'
        }
        this.webWorkerImage.postMessage(clearImageThumbnailOptions);
    }

    initImageTagsInWorker() {
        // The ImageTags binary is a macOS build only, so the worker is not
        // asked to start it anywhere else.
        if (!utils.isMacOS()) {
            utils.log('initImageTagsInWorker, not macOS, skip');
            return;
        }

        let initImageTagsOptions = {
            'messageId': 'initImageTags'
        }
        this.webWorkerImage.postMessage(initImageTagsOptions);
    }

    stopAllImageTagsInWorker() {
        let stopAllImageTagsOptions = {
            'messageId': 'stopAllImageTags',
            'pids': this.imageTagsPidSet
        }
        this.webWorkerImage.postMessage(stopAllImageTagsOptions);
    }

    generateImageTagStart() {
        this.curGenTagIndex = 0;
        this.generateImageTagInWorker();
    }

    generateImageTagNext() {
        // A negative index means the round was cancelled, so it must not
        // climb back up and start again.
        if (this.curGenTagIndex < 0) {
            return;
        }
        this.curGenTagIndex++;
        this.generateImageTagInWorker();
    }

    async generateImageTagInWorker() {
        if (this.curGenTagIndex < 0) {
            utils.log('generateImageTagInWorker, stop');
            return;
        }

        let imageListLen = this.curImageList.length;
        if (this.curGenTagIndex >= imageListLen) {
            let genTagEnd = utils.getCurTimestamp();
            let genTagDuration = genTagEnd - this.genTagStart;
            utils.log('generateImageTagInWorker, finished, imageCount=[%d], foundTagCount=[%d], generatedTagCount=[%d], genTagDuration=%dms',
                imageListLen, this.genTagCount, this.genTagGeneratedCount, genTagDuration);
            this.showToast('Generated <span class="highlight">' + this.genTagGeneratedCount + '</span> images tag.',
                'right', true);
            // Nothing asks the daemon for anything once the round is over,
            // so it is stopped instead of idling until the app is closed.
            this.stopAllImageTagsInWorker();
            return;
        }

        if (this.curGenTagIndex == 0) {
            this.genTagStart = utils.getCurTimestamp();
            this.genTagCount = 0;
            // The worker starts its own count at 0 for every round; this
            // keeps the two in step until the first reply arrives.
            this.genTagGeneratedCount = 0;
            utils.log('generateImageTagInWorker, start...');
        }

        let fileObj = this.curImageList[this.curGenTagIndex];
        let generateImageTagOptions = {
            'messageId': 'generateImageTag',
            'imageHash': fileObj.hash,
            'imageSrcPath': fileObj.path
        }
        this.webWorkerImage.postMessage(generateImageTagOptions);
    }

    processImageTagResult(result) {
        let imageSrcPath = result.imageSrcPath;
        if (result.err) {
            utils.log('processImageTagResult, error, imageSrcPath=[%s], err=\n%s', imageSrcPath, result.err);
            return;
        }

        let fileObj = this.getFileObjectByImagePath(imageSrcPath);
        if (!fileObj) {
            utils.log('processImageTagResult, no file object, imageSrcPath=[%s]', imageSrcPath);
            return;
        }

        // A null tag means the picture has no row yet, so there is nothing
        // to hang on the file object. A tag whose arrays are empty is a
        // picture that was analyzed and got no label.
        let tag = result.tag;
        if (tag === null) {
            return;
        }

        // The tool names multi-word labels with an underscore, which reads
        // badly in the status bar and in a filter. The table keeps them as
        // the tool wrote them; only what is shown is tidied up.
        fileObj.tags = tag.tags.map((item) => item.replace(/_/g, ' '));
        fileObj.colors = tag.colors.map((item) => item.replace(/_/g, ' '));
    }
}

let wallpickerPage = new WallpickerPage();

ipcRenderer.on('set-userData-path', (e, arg) => {
    utils.log('set-userData-path, arg=[%s]', arg);

    // let's go.
    wallpickerPage.init({
        userDataPath: arg
    });
});

ipcRenderer.on('on-find', (e, args) => {
    wallpickerPage.onFind();
});

$(function () {
    utils.log('finish loading.');
});
