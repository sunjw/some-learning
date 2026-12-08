# Wallpicker

**A wallpaper picker.**

本文记录 wallpicker 的运行逻辑，以及 `test/` 下端到端测试的内容。

---

## 1. 应用结构

Electron 应用，入口 `main.js`，渲染进程入口 `js/renderer.js`。

```
main.js              主进程：建窗口、转发 IPC
index.html           渲染进程入口，只 require renderer.js
js/renderer.js       全部界面逻辑与渲染进程侧的调度
js/imageWorker.js    Web Worker：扫描目录、生成缩略图、维护缩略图数据库
js/sqliteDb.js       better-sqlite3 的薄封装（回调风格）
js/nodeUtils.js      Node 侧工具：hash、读图片元信息、格式化文件大小
js/utils.js          通用工具（log / clone / 字符串 / 路径 / 平台判断）
js/eleUtils.js       DOM 工具 + 配置读写（ele-config.json）
js/jqueryUtils.js    jQuery 小工具
css/style.css        样式
assets/              placeholder.png、toolbarback.png
```

`package.json` 里的 `name` 是 `wallpicker`，Electron 据此推导 `app.getPath('userData')`：

| 平台 | 位置 |
|---|---|
| macOS | `~/Library/Application Support/wallpicker/` |
| Windows | `%APPDATA%\wallpicker\` |
| Linux | `~/.config/wallpicker/` |

该目录是应用的工作目录，包含：

| 路径 | 内容 |
|---|---|
| `ele-config.json` | 用户配置（`imageDir` 扫描目录、`sort` 排序方式） |
| `thumbnail.sqlite` | 缩略图数据库 |
| `imageThumb/` | 缩略图文件 |
| `window-state.json` | 窗口位置与大小 |

---

## 2. 启动流程

### 2.0 全流程总览

```
主进程              renderer                        worker
  │
  ├─ app ready → createWindow()
  ├─ loadFile(index.html) ──────────────►  require(renderer.js)
  │                                          new Worker(imageWorker.js)   ← 空转，等消息
  ├─ did-finish-load
  ├─ send('set-userData-path', userData) ─►  ipcRenderer.on(...)
  │                                            ↓
  │                                          init({userDataPath})
  │                                            ├─ initWorker() ────── initWorker ──────► initWorker()
  │                                            │                                           new sqliteDb / open()
  │                                            │                                           CREATE TABLE IF NOT EXISTS
  │                                            ├─ initLayout() / initHandler()
  │                                            ├─ onWindowResize()   算 imagesPerLine
  │                                            └─ checkAndLoadImageDir()
  │                                                 ↓
  │                                               loadImageDir()
  │                                                 ├─ stopAllImageTagsInWorker() ─ stopAllImageTags ─► 按 pid SIGKILL 上一轮的守护进程
  │                                                 ├─ curGenThumbIndex = -100（哨兵）
  │                                                 ├─ curGenTagIndex   = -100（哨兵）
  │                                                 ├─ 渲染路径栏、清空列表、显示 Loading
  │                                                 └─ setTimeout(100ms) → scanDirInWorker()
  │                                                        │
  │                                                        └── scanImageDir ──► scanImageDir() → scanDir() 递归
  │                                                                              processFile() 逐个文件：
  │                                                                                扩展名过滤
  │                                                                                sharp 读宽高 + ICC
  │                                                                                hash = md5(路径|大小|mtime)
  │                                                                                查缩略图文件在不在
  │                                                                              收集进 scanImageList
  │                                                 ◄──────────────── scanImageList[] ──────────────────┘
  │                                                 ↓ onScanImageDir：不足 2s 则补足到 2s
  │                                               renderAll()
  │                                                 ├─ renderImageList()  排序、渲染图片块、挂懒加载观察者
  │                                                 ├─ 隐藏 Loading、刷新控件、弹 Toast
  │                                                 └─ generateImageThumbnailStart()  curGenThumbIndex = 0
  │                                                      ↓ 逐张，严格串行
  │                                               generateImageThumbnailInWorker()
  │                                                 ├─ 哨兵 / 结束判断 / 小图跳过
  │                                                 └─ postMessage(generateImageThumbnail)
  │                                                        │
  │                                                        └── generateImageThumbnail ──► generateImageThumbnail()
  │                                                                                        sharp resize + toFile
  │                                                 ◄────────────── 生成结果 ──────────────────────────┘
  │                                                 ↓ onGenerateImageThumbnail
  │                                               processImageThumbnailResult()
  │                                                 ├─ updateImageThumbnailDb() ─ updateImageThumbnailDb ─► 写库（SELECT → INSERT / UPDATE last_used）
  │                                                 └─ processImageBlockThumb()  把 DOM 里的 placeholder 换成缩略图
  │                                                 ↓
  │                                               generateImageThumbnailNext()  curGenThumbIndex++
  │                                                 └─ 回到 generateImageThumbnailInWorker() … 直到结束
  │                                                         ↓ 全部处理完
  │                                               clearImageThumbnailInWorker() ─ clearImageThumbnail ─► clearImageThumbnail()
  │                                                                                        ① DELETE 过期的行
  │                                                                                        ② 删没有对应行的文件
  │                                                 ◄───────────── {dbChanges, imageThumbDeleted} ───────────┘
  │                                                 ↓ onClearImageThumbnail：result.err 为空才继续
  │                                               initImageTagsInWorker() ───── initImageTags ────► initImageTagsWorker()
  │                                                                                        createImageTagTable()  建表
  │                                                                                        clearImageTagTable()   删孤儿行
  │                                                                                        startImageTagsProcess()
  │                                                                                          解析 assets/bin/MLImageTags 并补执行位
  │                                                                                          spawn -d 守护进程
  │                                                 ◄───────────── {binPath, pid, imagetagDeleted} 或 {err} ─────┘
  │                                                 ↓ onInitImageTags：result.err 为空才继续
  │                                               generateImageTagStart()  curGenTagIndex = 0
  │                                                      ↓ 逐张，严格串行
  │                                               generateImageTagInWorker()
  │                                                 ├─ 哨兵 / 结束判断
  │                                                 └─ postMessage(generateImageTag, imageHash + imageSrcPath)
  │                                                        │
  │                                                        └── generateImageTag ──────► generateImageTag()
  │                                                                                        selectImageTagDb()  查 imagetag
  │                                                                                          ├─ 有行 → replyImageTagFromDb()
  │                                                                                          └─ 无行 → callImageTagsProcess()
  │                                                                                                     writeLine → 守护进程分析
  │                                                                                                     replyImageTagFromProcess()
  │                                                                                                       updateImageTagDb() 落库
  │                                                 ◄────────────── {tag:{hash,tags[],colors[]}} 或 {err[, stopLoop]} ─┘
  │                                                 ↓ onGenerateImageTag
  │                                               processImageTagResult()  把 tags / colors 挂到 fileObj
  │                                                 ↓
  │                                               generateImageTagNext()  curGenTagIndex++
  │                                                 └─ 回到 generateImageTagInWorker() … 直到结束
  │                                                         ↓ 全部做完，只打日志
```

整条流水线是 **worker 主导**的：数据库与 sharp 全在 worker 里，renderer 只碰 DOM。

每个环节都是「renderer 发一条 `postMessage` → worker 处理 → 回一条 → renderer 在回调里推进下一步」，
靠 `messageId` 关联（见 2.11）。

`initImageTags` 与 `generateImageTagStart` 是 2026-12-07 / 12-08 加的：前者启动守护进程，
后者逐张「查表 → 没有就交给守护进程分析 → 落库」。进度跨运行累积，中途退出或 Refresh 都不丢（见 2.9）。

### 2.1 主进程

1. `app.on('ready')` → `createWindow()`。
2. 建 `BrowserWindow`，开启 `nodeIntegration`、`nodeIntegrationInWorker`、`contextIsolation: false`。
3. `remoteMain.enable(webContents)`，渲染进程因此可以用 `@electron/remote` 调用主进程能力。
4. `mainWindow.loadFile('index.html')` —— 渲染进程里 `require('./js/renderer.js')`，模块顶层只是 `new WallpickerPage()`，**此时什么都不做**。
5. 非发布版（`assets/RELEASED` 不存在）会自动打开 DevTools。
6. `mainWindow.webContents.on('did-finish-load')` → 向渲染进程发 `set-userData-path`，携带 `app.getPath('userData')`。
7. `electronLocalshortcut` 注册全局快捷键（macOS 是 `Cmd+F`，其他平台 `Ctrl+F`）→ 发 `on-find` 给渲染进程 → `onFind()` 聚焦并全选筛选框。

### 2.2 渲染进程：init() 的顺序

`ipcRenderer.on('set-userData-path')` 收到路径 → `wallpickerPage.init({ userDataPath })`：

| # | 动作 | 说明 |
|---|---|---|
| 1 | `initWorker()` | 建 `imageThumb/` 目录；注册 `webWorkerImage.onmessage` 的 `messageHandlerMap`；发 `initWorker` 消息 |
| 2 | `initLayout()` | 构建工具栏、路径栏、图片列表容器、状态栏、Toast 容器 |
| 3 | `initHandler()` | 绑定按钮、拖拽、快捷键等事件 |
| 4 | `onWindowResize()` | `fitContentHeight()` + `fitImageListWidth()`，后者算出**每行几张**（`imagesPerLine`），方向键上下移动就靠它 |
| 5 | `disableAllButtons()` + `hideLoading()` | 扫描开始前先全禁 |
| 6 | `checkAndLoadImageDir()` | 配置里有 `imageDir` 才继续 |

> ⚠️ **`initWorker()` 排在 `initLayout()` 之前**：worker 可能在 DOM 还没建好时就回了 `initWorker` 的消息。
> 目前 `onInitWorker` 只打日志、不碰 DOM，所以安全；若以后往这个回调里加 DOM 操作就会踩坑。

### 2.3 触发扫描

`loadImageDir()`：

```
stopAllImageTagsInWorker()       ← 停掉上一轮的 ImageTags 守护进程（首次启动时 Set 为空，是空操作）
curGenThumbIndex = -100          ← 哨兵：本次不做缩略图生成
renderPath()                     ← 渲染路径栏（分目录逐段，最后一段高亮）
clearImageList()                 ← 清空图片列表、筛选项、选中态
disableAllButtons() / showLoading()
setTimeout(100ms) → scanDirInWorker()
```

`LOOP_STOPPED_INDEX`（`-100`）是**防重复生成的闸门**，缩略图与标签两条链都靠它：

| 防线 | 位置 | 作用 |
|---|---|---|
| ① `Next()` 入口 | `generateImageThumbnailNext()` / `generateImageTagNext()` | 负数直接 return，**索引不再递增** |
| ② `InWorker()` 头部 | `generateImageThumbnailInWorker()` / `generateImageTagInWorker()` | 负数打 `stop` 日志后 return，**不发请求** |

重新扫描目录时两条链的索引都被置成 `-100`，在飞的回调仍会调 `Next()`，但被防线①钉在原地，
链条彻底断开；下一轮 `Start()` 把索引置回 `0` 再重来。

只有防线②时索引会从 `-100` 慢慢往上爬（`-99`、`-98`…），理论上连续触发一百次会误恢复 ——
防线①把它钉住。

**停止只有这一种机制**：除了 `loadImageDir()`，`onGenerateImageTag` 收到 `stopLoop` 时也把索引
置成 `LOOP_STOPPED_INDEX`，然后照常调 `Next()` 由哨兵拦住 —— 没有「特殊路径的 return」。

`stopAllImageTagsInWorker()` 是 2026-12-07 加的：重新扫描（点 Refresh 或拖入目录）时，
上一轮的守护进程对新扫描没有用处，先停掉。新的守护进程在 `clearImageThumbnail` 成功后启动（见 2.8）。
**它只覆盖「上一轮已经存在」的守护进程** —— 两次操作间隔极短、前一轮的守护进程还没出生时，
仍可能并存；按人工操作的节奏这不会发生。

`scanDirInWorker()` 发出 `scanImageDir` 消息，带上 `imageDirPath`、`imageExts`、`imageThumbDir`、`imageThumbFormat`、`imageThumbExpire`。

### 2.4 Worker 扫描目录

`scanImageDir` → `scanDir` 逐层递归，对每个文件 `processFile`：

1. 按扩展名过滤，只处理 `jpg` / `jpeg` / `png`（符号链接跳过，用 `lstat` 看链接本身）。
2. `lstat` 取 `size` 与 `mtime`。
3. `hash = md5(路径|大小|mtime)` —— **这就是缩略图文件名**。
4. `sharp().metadata()` 取宽高与 ICC 名称；失败退回 `probe-image-size`；再失败视为损坏图片，**跳过不入列表**。
5. `checkImageThumbnail(hash.png)`：文件存在且能读出尺寸 → 记为 `fileObj.thumbPath`（复用，不重新生成）。

第 5 步意味着 **worker 在扫描阶段就已经知道哪些图有现成缩略图**。

### 2.5 渲染图片列表

`onScanImageDir` 收到列表后：

```
curImageList = result.scanImageList
扫描耗时 < SCAN_MIN_TIME(2000ms) → setTimeout 补足到 2 秒再渲染（避免 Loading 一闪而过）
renderAll():
   renderImageList()      排序；按预览尺寸设 img 宽高；IntersectionObserver 懒加载；绑定点击
   hideLoading()
   refreshControls()
   showToast('Found N images.')
   generateImageThumbnailStart()   ← curGenThumbIndex = 0
```

渲染时先挂 `placeholder.png`，缩略图好了再由 `processImageBlockThumb()` 换掉。

### 2.6 逐张生成缩略图

`generateImageThumbnailInWorker()` 是一条 **async 递归链，严格串行**——一张处理完才发下一张：

| 情况 | 处理 |
|---|---|
| `fileObj.thumbPath` 有值（扫描时发现有） | **不重新生成**，但照样走下面的流程写库（**续期**） |
| **小图**：宽 ≤ `floor(预览宽×2)` **且** 高 ≤ `floor(预览高×2)` | **跳过**：既不生成缩略图，**也不写数据库** |
| 需要生成 | 发 `generateImageThumbnail` 给 worker |

worker 用 sharp `resize().toFile()` 写出 PNG（预览尺寸的 2 倍）→ 回消息 → renderer：

```
onGenerateImageThumbnail
  → processImageThumbnailResult()
       ├─ updateImageThumbnailDb(thumbPath)   ← 写库（SELECT → INSERT 或 UPDATE last_used）
       └─ processImageBlockThumb()            ← 把 DOM 里的 placeholder 换成缩略图
  → generateImageThumbnailNext()              ← 下一张
```

预览尺寸规则（`js/renderer.js`）：最大预览 200×160，按图片比例缩放；缩略图宽高 = `floor(预览宽 × 2)` / `floor(预览高 × 2)`。

### 2.7 清理过期缩略图

所有图片处理完后 → `clearImageThumbnailInWorker()`：

```js
// worker, clearImageThumbnail()
DELETE FROM thumbnail WHERE last_used < (now - 7天)     // ① 先删过期的行
readdir(imageThumbDir) → 遍历每个文件：
    SELECT * FROM thumbnail WHERE path = ?              // ② 再查有没有行
    if (rows.length == 0) → fs.unlink(file)            //     没行就删文件
```

**顺序固定**：先删行、再删「没有对应行的文件」。删掉行之后，那个文件在第②步就查不到行，于是**同一轮清理里**被删掉。

所以一个孤儿缩略图（源图片已被替换）**不会**变成「有文件没行」被立刻清掉，而是先在 TTL 窗口内存留，**到期时与它的行一起消失**。

清理**成功**后，renderer 会接着启动 ImageTags 守护进程（见 2.8）；清理**失败**（`result.err` 非空）时不启动。

### 2.8 启动 ImageTags 守护进程

2026-12-07 加的一环。清理成功后由 renderer 触发，worker 负责启动：

```
renderer: onClearImageThumbnail 成功分支 → initImageTagsInWorker()
    → postMessage({messageId: 'initImageTags'})
        ↓
worker: initImageTagsWorker(options)
    ├─ 非 macOS                    → 回 {err: 'not macOS'}，不建表不清理不启动
    ├─ createImageTagTable          → 建表失败：回 {err}，不清理不启动
    ├─ clearImageTagTable           → 清理失败：只记日志，仍启动
    ├─ startImageTagsProcess
    │    ├─ 二进制不存在             → 回 {binPath, err: 'binary not found, ...'}
    │    ├─ spawn 失败（无 pid）     → 回 {binPath, err: 'spawn failed, ...'}
    │    └─ 成功                     → 回 {binPath, pid, imagetagDeleted}
    └─ postMessage(result)          ← 统一在入口函数回
```

**建表与清理**（2026-12-07 加，在 spawn 之前）：

| 步骤 | 作用 |
|---|---|
| `createImageTagTable` | `CREATE TABLE IF NOT EXISTS imagetag`（6 列，见 `WallImageTagsIntegrate.md` 6.1） |
| `clearImageTagTable` | 删掉 `imagetag` 中 hash 不在 `thumbnail` 表里的行 —— 即对应缩略图已过期的行 |

`imagetag` 的生命周期绑定 `thumbnail`：临时切到别的目录再切回，两张表都不丢、不用重算；
`thumbnail` 行过期被 `clearImageThumbnail` 删掉后，下次启动清掉对应的 `imagetag` 行。

`thumbnail` 表的 `path` 是缩略图文件路径，hash 要从文件名反解：
`path.basename(p, path.extname(p))`（扩展名从路径取，不依赖 `imageThumbFormat` 配置）。

二进制路径由 **worker 自己解析**：`path.join(__dirname, '..', 'assets', 'bin', 'MLImageTags')`
（worker 脚本在 `js/`，与 `assets/` 同级；打包后布局不变）。

**确保可执行**：文件存在后调用 `nodeUtils.fixExecutableMode(binPath)` —— 缺执行位时 `chmod a+x`
（`mode | 0o111`），已可执行时**不动文件**。二进制在仓库里是 `100755`，但执行位会在传递途中丢失：
**打包脚本 `pack_dist_electron.py` 用 `shutil.copyfile` 拷贝，不保留权限**（`755 → 644`），
所以它在 `EXEC_FIX_PATHS` 里也补了一次执行位。`fixExecutableMode` 在 **Windows 上是空操作**
（那里没有执行位），文件系统的失败会抛出，由 worker 记日志后继续 —— 后续 spawn 失败会通过
`result.err` 报出来。

守护进程以 `-d` 启动，模型常驻内存。**目前只启动，不发请求、不处理回复** —— worker 侧只把每行回复打进日志。

启动成功后，renderer 接着开始**逐张查询标签**（见 2.9）。

### 2.9 逐张查询并生成标签

2026-12-08 加的循环，由 `onInitImageTags` 成功分支触发（守护进程起来之后）。
结构照缩略图循环：`Start()` 置 0、`Next()` 递增、`InWorker()` 发一条消息给 worker，**严格串行**。

worker 侧 `generateImageTag(options)` 先查 `imagetag` 表（按 `hash`，`path` 只是补充信息），
**查不到就让守护进程分析并落库**。两种来源给 renderer 的形状完全一样：

| 情况 | `result` |
|---|---|
| 表里有行 | `{tag: {hash, tags[], colors[]}}` —— 不调守护进程 |
| 无行 / 查询出错 / 行读不出 | 交给守护进程 → 落库 → `{tag: {...}}`（同形状） |
| 单张分析失败（回复带 `error`） | `{err}` —— 循环继续下一张 |
| **守护进程没了** | `{err, stopLoop: true}` —— renderer 停止循环 |

**`null` 与空数组是两回事**：`tags: []` 是「分析了但没标签」，无行则会去分析。
所以 `result.tag === null` 实际不会出现。

#### worker 侧的四个函数

| 函数 | 组 | 职责 |
|---|---|---|
| `selectImageTagDb(imageHash, cb)` | DB | 只查，`cb(err, row)`，无行时 `row` 为 `null` |
| `updateImageTagDb(hash, path, tagsJson, colorsJson, cb)` | DB | 先查再 INSERT / UPDATE，存**原始 JSON** |
| `replyImageTagFromDb(result, hash, row)` | DB | 从行构造 `result.tag` 并回消息；**返回 `false` 表示行读不出** |
| `callImageTagsProcess(result, hash, path)` | process | 占用单槽位 `pendingImageTagResult`，`writeLine` 给守护进程 |
| `replyImageTagFromProcess(reply)` | process | 处理回复、落库、回消息 |

`generateImageTag` 只做编排，**不嵌套内部闭包** —— 三种「需要调守护进程」的情况
（无行 / 查询出错 / 行解析失败）汇到同一处：

```js
selectImageTagDb(imageHash, (err, tagRow) => {
    if (err) {
        utils.log('generateImageTag, select db error, ...');   // 仍然去分析
    } else if (tagRow !== null && replyImageTagFromDb(result, imageHash, tagRow)) {
        return;                                                // 已从行回复
    }
    callImageTagsProcess(result, imageHash, imageSrcPath);
});
```

#### 单槽位等回复

守护进程的回复**不带请求 id**，所以同一时刻只能有一张图在飞：

```js
let pendingImageTagResult = null;   // { result, imageHash, imageSrcPath }
```

- `callImageTagsProcess` 占用它并发请求；已有占用时返回 `busy` 错误（严格串行下不会发生）
- 守护进程的**回复回调**与**退出回调**都直接调 `replyImageTagFromProcess(reply)`，
  它读状态、清槽位、处理回复 —— 两个回调都不用自己判断有没有 pending

#### 落库失败不影响结果

`updateImageTagDb` 失败时**只记日志**，仍然把守护进程算出的标签返回给 renderer ——
标签已经算出来了，不该因为缓存写不进去而丢弃；下次启动重算即可。

#### 停止循环

守护进程没了（被 `stopAll` 杀掉 / 崩溃）时，退出回调主动失败 pending：

```js
replyImageTagFromProcess({ 'daemonGone': true, 'code': code });
```

→ `result.err` + `result.stopLoop = true` → renderer 把索引置成 `LOOP_STOPPED_INDEX`，
再调 `Next()` 就被哨兵拦住。**不挂住、不再问下去。**

#### 存原始 JSON，返回简化版

| 用途 | 内容 |
|---|---|
| **落库** | `JSON.stringify(parsed.tags)` —— **原始**，含 `confidence` / `ratio` |
| **返回 renderer** | `parsed.tags.map(item => item.tag)` —— 只要名字数组 |

简化后丢失置信度与占比；数组仍保持降序。要恢复只需改读取逻辑，不用改表。

#### 断点续做

每张图算完就落库，所以**进度跨运行累积**：

| 场景 | 行为 |
|---|---|
| 再次启动 | 已有的行被 `selectImageTagDb` 命中 → 不调守护进程（实测 1571 次查询 ~180ms） |
| 中途退出 app | 已写的行留下；守护进程因 stdin EOF 自己退出；无半行写入（better-sqlite3 同步） |
| 中途点 Refresh | `stopAll` 杀旧守护进程 → 旧循环 `stopLoop` 停 → 新一轮重新开始 |
| 图片内容变了 | hash 变 → 旧行在 `clearImageTagTable` 被清 → 重新分析 |

**不区分小图** —— 标签没有缩略图那条「小图跳过」的规则。代价是小图的标签每轮启动都会被
`clearImageTagTable` 清掉并重算（`thumbnail` 表不收小图），按决定暂不处理。

### 2.10 缩略图数据库

表结构（`js/imageWorker.js`）：

```sql
CREATE TABLE IF NOT EXISTS "thumbnail" (
    "id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "path" varchar(1024) NOT NULL,
    "last_used" INTEGER NOT NULL
);
```

| 语句 | 用途 |
|---|---|
| `SELECT * FROM thumbnail WHERE path = ?` | 按路径查 |
| `INSERT INTO thumbnail (path, last_used) VALUES (?, ?)` | 新增记录 |
| `UPDATE thumbnail SET last_used = ? WHERE id = ?` | 刷新使用时间（**续期**） |
| `DELETE FROM thumbnail WHERE last_used < ?` | 清理过期记录 |

`last_used` 是毫秒时间戳（`utils.getCurTimestamp()`）。

**续期机制**：`fileObj.thumbPath` 非空的图片虽然不重新生成缩略图，**但照样发 `updateImageThumbnailDb`**，把该行的 `last_used` 刷成当前时间。因此每次启动，所有仍在目录里的图都会把 TTL 往后推 7 天；只有**源图片消失**的行没人续期，才会在 7 天后过期。

> **注意：`SqliteDb` 的构造函数签名是 `(dbPath, readonly, printSql)`。**
> 缩略图库必须**可写**，`readonly` 传 `false`；`printSql` 传 `true` 便于调试。
> 若误传 `readonly = true`，建表与增删改都会报
> `attempt to write a readonly database`。

### 2.11 renderer 与 worker 的消息协议

worker 与 renderer 之间**只靠 `postMessage` 通信**，靠 `messageId` 关联请求与响应（没有 requestId）：

| 方向 | `messageId` | 载荷 | 响应 |
|---|---|---|---|
| R→W | `initWorker` | `imageDBPath` | `{messageId:'initWorker', err?}` |
| R→W | `scanImageDir` | `imageDirPath`、`imageExts`、`imageThumbDir`、`imageThumbFormat`、`imageThumbExpire` | `{messageId:'scanImageDir', scanImageList[], err?}` |
| R→W | `generateImageThumbnail` | `imageSrcPath`、`imageThumbPath`、`imageThumbWidth`、`imageThumbHeight`、`imageThumbFormat` | `{messageId:'generateImageThumbnail', imageSrcPath, imageThumbPath, err?}` |
| R→W | `updateImageThumbnailDb` | `imageThumbPath` | `{messageId:'updateImageThumbnailDb', err?}` |
| R→W | `clearImageThumbnail` | — | `{messageId:'clearImageThumbnail', dbChanges, imageThumbDeleted, err?}` |
| R→W | `initImageTags` | — | `{messageId:'initImageTags', binPath, pid}` 或 `{messageId:'initImageTags', binPath?, err}` |
| R→W | `generateImageTag` | `imageHash`、`imageSrcPath` | `{messageId:'generateImageTag', imageSrcPath, tag: {hash, tags[], colors[]}}` 或 `{..., err}` 或 `{..., err, stopLoop: true}` |
| R→W | `stopAllImageTags` | `pids`（`Set`，结构化克隆支持） | **无**（清理走 `imageTagsExited`） |
| W→R | `imageTagsExited` | `pid`、`code` | — |

renderer 侧在 `initWorker()` 里用 `messageHandlerMap` 建立分发（`js/renderer.js`）；worker 侧在 `messageHandlerMap` 里做同样的事（`js/imageWorker.js`），并对返回的 Promise 挂 `.catch()`。

**职责边界：**

| | 独占的东西 |
|---|---|
| **worker** | SQLite（`new sqliteDb(...)`）、`sharp`、`probe-image-size`、扫描与缩略图目录的 `fs` |
| **renderer** | DOM、`IntersectionObserver` 懒加载、配置文件读写 |

renderer 虽然也开着 `nodeIntegration`，但**完全不碰数据库、也不 require sharp** —— 这些重活全在 worker 里，避免阻塞 UI 线程。

**worker 的 TTL 是 renderer 告诉它的**：`imageThumbExpire` 随 `scanImageDir` 消息传过去，worker 存在模块级变量 `scanImageOptions` 里，清理时（`clearImageThumbnail`）才读它。所以消息顺序必须是 `initWorker` → `scanImageDir` → … → `clearImageThumbnail`；若在扫描之前就要求清理，`scanImageOptions` 还是 `null`。

`initImageTags` 排在 `clearImageThumbnail` 之后，且只在它成功时发送。

`stopAllImageTags` **不返回结果** —— 它按 pid 对守护进程发 SIGKILL，守护进程退出时由 worker 回 `imageTagsExited`，renderer 据此清掉自己记的 pid Set。清理只有这一条路径。

**两个小瑕疵**（都不影响功能）：

- `imageThumbDeleted` 在 `fs.unlink` 的回调**之外**递增（`js/imageWorker.js`），所以计的是「已发起删除」而非「已删除」；删除失败的也算进去。
- `clearImageThumbnail` 的 `postMessage(result)` 紧跟在遍历之后，而 `fs.unlink` 是异步的 —— 因此 `onClearImageThumbnail, finished` 这条日志出现时，文件可能**还在删除途中**。

### 2.12 日志

应用所有日志都走 `utils.log()` → `console.log()`，因此**主进程、渲染进程、Worker 的输出都是普通 console 日志**，不会走 `console.error`，也不会抛未捕获异常。测试因此必须**从日志文本里**识别失败，而不能只看 `console.error`。

关键日志行：

| 日志 | 含义 |
|---|---|
| `set-userData-path, arg=[...]` | 渲染进程拿到工作目录（**每轮启动的第一条**） |
| `initWorker.onInitWorker, create table success.` | worker 建表成功 |
| `initWorker.onScanImageDir, scanDuration=...` | 扫描完成 |
| `generateImageThumbnailInWorker, finished, genThumbCount=..., curImageThumbMap=...` | 缩略图生成完毕 |
| `initWorker.onClearImageThumbnail, finished, dbChanges=..., imageThumbDeleted=...` | 清理完毕 |
| `initWorker.onInitImageTags, success, pid=..., binPath=[...]` | ImageTags 守护进程启动成功 |
| `initWorker.onInitImageTags, error, err=...` | 启动失败（非 macOS / 二进制缺失 / spawn 失败） |
| `stopAllImageTags, pids=[...]` | worker 收到停止请求，正在按 pid 杀守护进程 |
| `initImageTagsWorker, chmod a+x, binPath=[...]` | 二进制缺执行位，已补上 |
| `initImageTagsWorker, chmod a+x error, err=..., binPath=[...]` | 补执行位失败（不中断，交给 spawn 报错） |
| `initImageTagsWorker, create table success.` | `imagetag` 表已确保存在 |
| `initImageTagsWorker, create table error, err=...` | 建表失败（不清理、不启动） |
| `initImageTagsWorker, clear table finished, deleted=...` | 清理完成，删了几行 `imagetag` |
| `initImageTagsWorker, clear table error, err=...` | 清理失败（只记日志，仍启动） |
| `clearImageTagTable, delete error, id=..., err=...` | 删某一行 `imagetag` 失败 |
| `generateImageTagInWorker, start...` / `finished, imageCount=..., foundTagCount=..., genTagDuration=...ms` | 标签查询循环开始 / 结束 |
| `generateImageTagInWorker, stop` | 循环被哨兵拦下（重新扫描时） |
| `generateImageTag, parse error, imageHash=[...], err=...` | 某行 `tags`/`colors` 的 JSON 损坏，改由守护进程分析 |
| `generateImageTag, select db error, imageHash=[...], err=...` | 查表失败，仍然交给守护进程分析 |
| `generateImageTag, update db error, imageHash=[...], err=...` | 落库失败，标签照常返回，下次重算 |
| `callImageTagsProcess, write failed, imageSrcPath=[...]` | 守护进程的管道已关，等退出回调收尾 |
| `callImageTagsProcess, busy, imageSrcPath=[...]` | 已有请求在飞（严格串行下不会发生） |
| `initWorker.onGenerateImageTag, stop loop, the daemon is gone` | 守护进程没了，循环被哨兵停下 |
| `initWorker.onGenerateImageTag, error, err=...` | 标签查询出错 |
| `initImageTagsWorker, daemon exited, pid=..., code=...` | 守护进程已退出（被 SIGKILL 时 `code` 为 `null`，属正常） |
| `initWorker.onImageTagsExited, pid=..., code=...` | renderer 收到守护进程退出通知，已从 pid Set 里删掉 |

失败时对应的日志：`init table error`、`onUpdateImageThumbnailDb, error`、`onClearImageThumbnail, error`、`initWorker.webWorkerImage, error`、`onInitImageTags, error`。

> **日志量很大**：缩略图库的 `printSql` 传了 `true`，每条 SQL 都会打出来 —— 一千多张图就是一千多条 `UPDATE`，每条两行。

---

## 3. 交互功能

| 操作 | 实现 | 说明 |
|---|---|---|
| 拖拽目录到窗口 | `onDropFiles` | 写入 `imageDir` 配置并重新扫描；只接受一个目录 |
| 点击图片 | `selectImage` | 状态栏显示尺寸、文件大小、ICC 名称、完整路径 |
| 右键图片 | `copyImagePath` | 复制路径到剪贴板（主进程 `clipboard-write-text`） |
| 双击图片 | `openImage` | 用系统默认程序打开 |
| 工具栏「随机选择」 | `randomSelect` | 在未过滤的图片里随机选一张；状态栏随之更新 |
| 方向键 | `onArrowKeydown` → `nextSelect` | 左右移动一张，上下移动一整行；**跳过被过滤隐藏的图片**；到列表两端即停，不循环 |
| 工具栏「设为壁纸」 | `setOsWallpaper` | `wallpaper.setWallpaper()`，**会修改桌面** |
| 工具栏「在目录中显示」 | `openImageInDirectory` | `remote.shell.showItemInFolder` |
| 工具栏「移到废纸篓」 | `trashSelectedImage` | `remote.shell.trashItem`，**会移动用户图片** |
| 筛选框输入 | `onFilterTextChanged` | 只是显示「清除」按钮 |
| 筛选框回车 | `onFilter` | **真正过滤**：按 Enter 才生效；匹配相对路径、tags、colors（见 4.6） |
| 排序切换 | `sortImageList` | `sortByTime` / `sortByName` |
| `Ctrl+F` / `Cmd+F` | `onFind` | 聚焦并全选筛选框 |

---

## 4. 端到端测试

`test/` 下的测试用 Playwright 通过 **Chrome DevTools Protocol** 驱动真实应用。

### 4.1 为什么不用 Playwright 的 Electron API

Playwright（Python）没有 Electron 原生支持，只能启动应用后用 CDP 附加：

```
electron . --remote-debugging-port=<随机端口>
        ↓
playwright.chromium.connect_over_cdp("http://127.0.0.1:<端口>")
```

好处是测试像操作网页一样操作真实渲染进程：真实 DOM、真实 Web Worker、真实 SQLite 语句。

### 4.2 文件

| 文件 | 作用 |
|---|---|
| `test/base.py` | 测试骨架：启动/关闭应用、收集日志与错误、断言辅助、报告输出 |
| `test/pictures.py` | **只读**地复刻 app 的图片发现与缩略图命名规则；另含格式识别（见 4.9） |
| `test/test_startup.py` | 启动场景的用例 |
| `test/test_filter.py` | 过滤框的用例 |
| `test/test_select.py` | 选中图片与状态栏的用例 |
| `test/verify_replication.py` | 校验 `pictures.py` 的复刻与 app 一致（手动运行，不参与 `run_tests.py`） |
| `test/run_tests.py` | 入口 |
| `test/paths.py` | `test/output/` 目录管理 |
| `test/requirements.txt` | `playwright==1.64.1` |
| `test/.gitignore` | 忽略 `output/` 与 `__pycache__/` |

### 4.3 运行

```bash
cd wallpicker
pip install -r test/requirements.txt   # 只需 playwright，不要 playwright install
python3 test/run_tests.py              # 全部
python3 test/run_tests.py -x           # 首个失败即停
python3 test/run_tests.py startup      # 只跑名字含 "startup" 的用例
python3 test/run_tests.py select       # 只跑 "select" 这个 suite
WALLPICKER_TEST_TIMEOUT=1800 python3 test/run_tests.py   # 大目录时放宽超时
```

产物在 `test/output/`：`run.log`（终端报告）、`report.json`（机器可读）、`electron-stdout.log`、`electron-stderr.log`。

**单跑某个 suite 也可以。** 每个 suite 自己会等图片渲染完成（`wait_for_pictures()`），不依赖前面的 suite 跑过。

### 4.4 harness 的三个关键点

**① 同步 API 必须泵事件。**
Playwright 的同步 API **只在调用 Playwright 方法时**才从 CDP 队列取事件。若在等待循环里只用 `time.sleep()`，事件队列永远不被消费，日志永远不会到达，测试会表现为「卡住」直到超时。正确做法是用 `page.wait_for_timeout()` 等待 —— 它既等待又泵事件。

**② 附加后 reload 一次。**
应用启动的前几条日志可能在调试器附加之前就打印了，那部分**永久丢失**。附加后立刻 `page.reload()`，让应用从头再跑一遍，这次全程有日志。

reload 会产生两轮启动，日志会混在一起。渲染进程每轮启动的第一条日志是 `set-userData-path`，
因此以**最后一次**出现的位置作为分界，只认最后一轮。

**worker 的日志要单独裁剪。** worker 的日志收在另一个列表里（`worker_logs`），它的第一条日志是
`SqliteDb.open`（worker 处理第一条消息时就打开数据库）。两边各自按自己的标记裁剪，
`startup_logs()` 把裁剪后的两份拼起来 —— 若只裁 renderer 那一半，第一轮的 worker 日志会被算进「本轮」。

**③ 三个执行阶段。** 一个 suite 的用例分三类注册，各自需要的 app 状态不同：

| 装饰器 | app 状态 | 用途 |
|---|---|---|
| `@suite.case` | 运行中 | 观察日志与 DOM |
| `@suite.finalize` | **运行中，由用例自己停** | 检查「app 停下时，它启动的东西是否也停下」 |
| `@suite.post` | **已关闭**（`__exit__` 用 `killpg` 杀过） | 读数据库、核对磁盘数据 |

`finalize` 之所以必须单独存在：要测「守护进程会不会随 app 一起退出」，就**不能**用 `killpg`
（它会连带杀掉同组的守护进程，测出来的是 `killpg` 的效果而不是 app 的）。
`finalize` 里用 `stop_app_normally()` —— **只对主进程发 SIGTERM**，守护进程必须自己走。
它跑在所有 `case` 之后、`with app:` 块之内。

### 4.5 用例

`test_startup.py` 共 14 个用例：6 个在应用运行期间执行（只看日志），1 个在**所有用例跑完之后、应用仍运行时**执行（自己停掉 app），7 个在**应用关闭后**执行（读数据）。

**运行期间 —— 观察启动链路：**

| # | 用例 | 验证 |
|---|---|---|
| 1 | the app starts and the worker creates the thumbnail table | 状态栏出现（说明 `init()` 跑过）；DB 与缩略图目录存在；日志有 `create table success.` 且无 `init table error` |
| 2 | the worker scans the configured picture directory | 日志有 `onScanImageDir`；路径栏显示配置的目录；DOM 出现 `.imageBlock` |
| 3 | the worker generates the thumbnails | 日志有 `generateImageThumbnailInWorker, finished`；无 `initWorker.webWorkerImage, error` 与 `onUpdateImageThumbnailDb, error` |
| 4 | the worker cleans up the expired thumbnails | 日志有 `onClearImageThumbnail, finished`；无 `onClearImageThumbnail, error` |
| 5 | the image tags daemon is started | （仅 macOS）日志有 `onInitImageTags, success`；该 pid 的进程活着、命令行含 `MLImageTags` 且带 ` -d`（守护模式） |
| 6 | the tag query loop covers every picture | （仅 macOS）等到 `generateImageTagInWorker, finished`；日志里的 `imageCount` 等于渲染出的图片块数；无 `stop`（未被哨兵打断）、无 `onGenerateImageTag, error`、无 `parse error` |

**所有用例之后、应用仍运行时 —— 停掉 app：**

| # | 用例 | 验证 |
|---|---|---|
| 7 | the image tags daemon exits with the app | （仅 macOS）先确认守护进程活着，再**只对主进程发 SIGTERM**（不发 `killpg`），等它自己退出；断言守护进程全部消失。若有残留先 SIGKILL 清掉再断言，避免失败时泄漏进程 |

**应用关闭后 —— 核对真实数据：**

| # | 用例 | 验证 |
|---|---|---|
| 8 | the thumbnail database was updated during this run | `thumbnail` 表存在且非空；**现存图片对应的**行的 `last_used` 都在本次运行时间内被刷新（只读打开 DB，`mode=ro`） |
| 9 | every thumbnail is on disk and in the database | 缩略图文件集合与 DB 路径集合**完全相等**：既无「有文件无记录」的孤儿，也无「有记录无文件」的缺失 |
| 10 | no expired thumbnail is left behind | DB 中没有超过 7 天的过期行 |
| 11 | every picture of the configured directory is accounted for | **双向核对**：本次运行写入的行都能追溯到配置目录里的真实图片；每张**够大**的图片都有记录（小图与读不出的图片按 app 的规则排除）。另附「实际格式与后缀名不符」的图片清单（见 4.9） |
| 12 | the imagetag table has the designed shape | `imagetag` 表存在；6 列的名称、类型、NOT NULL 与设计一致；**没有索引**（按决定不建） |
| 13 | every imagetag row still has a thumbnail |
| 14 | the tag loop found a row for every picture that has one | （仅 macOS）日志里的 `foundTagCount` 等于「循环走过的图里 hash 在 `imagetag` 表中有行的」张数 —— 左侧取自 app 日志，右侧独立从数据库 + 文件系统算出。表为空时两边都是 0 | `imagetag` 每行的 hash 都能在 `thumbnail` 表里找到 —— 即「缩略图过期的标签行已被清理」。测试不写库，表为空时恒真；标签落库后才是对清理逻辑的真正检查 |

第 8～14 条都**只读**：`mode=ro` 打开 SQLite、只 `SELECT`；缩略图目录只 `os.listdir`；图片目录只 `os.walk` / `lstat` / 读文件头取尺寸。

> **为什么第 5、8 条只核对「本轮写过的行」？**
> 缩略图库是**带 TTL 的缓存**（见 2.7 / 2.10）：键是缩略图名 `md5(路径|大小|mtime)`，**不可反查回源图片**，
> app 也**从不**因为「源图片没了」就删行 —— 它没有这个信息，只能等 7 天过期自然淘汰。
> 因此源图片被删除/改名/改尺寸后，旧行会在 TTL 窗口内**合法留存**。
> 若断言「DB 每一行都对应现存图片」，结果就取决于用户最近 7 天有没有动过图片目录，而非取决于 app 行为。
> 故改为只要求**本轮实际写过的行**满足该性质 —— 断言仍能识别「DB 被以只读方式打开」这类真实缺陷。

### 4.6 过滤框的用例

`test/test_filter.py` 共 5 个用例，全部在应用运行期间执行。

过滤的规则（`js/renderer.js`）：

- **按 Enter 才过滤**，不是每敲一个键就过滤（`inputOnEnter` → `onFilter`）。
- 匹配的是图片路径**相对扫描根目录**的部分（`path.relative`），扫描根目录自身的名字不参与匹配。
- 全部转为小写后比较。
- 过滤词按**空格**分割，**所有词都要匹配**才算命中。
- 命中的图片块去掉 `filterOut` class，未命中的加上；样式表把 `filterOut` 变成 `display: none`。

| # | 用例 | 验证 |
|---|---|---|
| 1 | the filter box narrows the picture list down | 过滤前全部可见；过滤后隐藏了一部分但不是全部；**逐张核对**：可见的确实匹配、被匹配到却没有隐藏的都没有 |
| 2 | a filter that matches nothing hides every picture | 匹配不到任何东西的词让所有图片都隐藏 |
| 3 | clearing the filter brings every picture back | 清空后可见集合与过滤前的完整集合**完全相同** |
| 4 | every filter word has to match | 两个词里有一个匹配不到时，所有图片都隐藏 |
| 5 | the filter matches the relative path only | 用扫描根目录的名字做过滤词，匹配不到任何图片 |

#### 匹配目标：相对路径 + tags + colors（2026-12-08）

`filterImageBlock` 的匹配目标从「只有相对路径」扩展为三个来源：

```js
let filterTargets = [relPath.toLowerCase()];
let fileObj = this.getFileObjectByImagePath(imagePath);
if (fileObj) {
    if (fileObj.tags)   { filterTargets = filterTargets.concat(fileObj.tags); }
    if (fileObj.colors) { filterTargets = filterTargets.concat(fileObj.colors); }
}
```

| 维度 | 语义 |
|---|---|
| **词内** | **OR** —— 一个词只要在 path / 任一 tag / 任一 color 里出现就算命中 |
| **词间** | **AND** —— 保持不变，一个词没命中就整体隐藏（`break` 短路） |
| 匹配方式 | 子串 `includes`，三个来源都转小写后比较 |
| 相对路径 | 仍是 `path.relative`，扫描根目录名不参与 |

`fileObj.tags` / `fileObj.colors` 由 `processImageTagResult` 挂上（见 2.9）。
**标签是后到的**：`renderImageList` 时还没有标签，所以渲染期只按 path 匹配；
标签算出来后不会自动重新过滤 —— 按决定暂不处理。

实测（2026-12-08，1055 行 imagetag）：

| filter | 仅按 path 命中 | 实际可见 | 说明 |
|---|---|---|---|
| `outdoor` | 0 | 857 | 完全来自 tags |
| `liquid` | 0 | 456 | 完全来自 tags |
| `blue` | 26 | 1261 | colors 贡献 1235 |
| `outdoor blue` | 0 | 777 | 跨字段组合（词内 OR） |
| `outdoor zzz-no-such-thing` | — | 0 | 词间 AND 仍然成立 |

期望值是关闭 app 后**从数据库独立算的**（按 hash 反查 `imagetag` 行），与 DOM 可见集合逐张比对，7 项全部一致。

**过滤词是推导出来的，不写死。** 用例从一个真实存在的路径片段里挑词（如子目录名），保证在任何机器上都能选出「匹配一部分但不匹配全部」的词；同时用一个路径里不可能出现的串来构造「匹配不到任何东西」的词。用例 5 用的则是扫描根目录的名字 —— 它不属于任何相对路径，因此必须匹配不到。

因此这些用例**不依赖任何特定的目录名或文件名**，也不会因为用户的图片库不同而失效。

### 4.7 选中图片与状态栏的用例

`test/test_select.py` 共 6 个用例，全部在应用运行期间执行。

**按要求不点击图片**：改用工具栏的「随机选择」按钮（`#btnToolbarRandom`）选中一张，再用方向键移动。

状态的四个字段（`refreshControls()`）：

| 元素 | 内容 | 来源 |
|---|---|---|
| `#divImageSizeInfo` | `宽 x 高` | `fileObj.width` / `fileObj.height` |
| `#divFileSizeInfo` | 如 `1.23MB` | `nodeUtils.convertSizeToShortSize(fileObj.size)` |
| `#divIccInfo` | ICC 名称，无则空串 | `fileObj.iccProfileName` |
| `#divImagePath` | 图片完整路径 | `data-image-path` |

三个细节：

- 路径与 ICC 名称经过 `utils.escapeHtml()`，**空格会被换成 `&nbsp;`**。因此比较的是元素的 `textContent`，并把 `\xa0` 还原成普通空格。
- 文件大小在 macOS 上除以 **1000**，其他平台除以 **1024**（`utils.isMacOS()`）。
- **尺寸与 ICC 需要解码图片**，而测试只解 PNG 与 JPEG（与 app 的扫描范围一致）。选中一张测试读不出的图片时，这两项**跳过不校验**；文件大小与路径仍然校验，因为它们与图片格式无关。

**方向键的语义**（`onArrowKeydown` → `nextSelect`）：

- 左右移动 1 张，上下移动 `imagesPerLine` 张（即一整行）。
- `nextSelect` **跳过**带 `filterOut` class 的图片块。
- 到列表两端即停，不循环。
- **没有选中任何图片时方向键完全无效**（`if (this.selectedImageBlock)`）。
- 焦点在 `INPUT`/`TEXTAREA` 里时方向键被忽略 —— 所以测试每次按键前都要把焦点移开（`blur_focus()`）。

| # | 用例 | 验证 |
|---|---|---|
| 1 | the random button selects a picture and fills the status bar | 随机选择前没有选中任何图片、状态栏为空；点击后恰好选中 1 张；状态栏各项与这张图的实际数据一致 |
| 2 | the right and left arrows move the selection | 右移到下一张、左移回原图；**每次移动后都校验状态栏** |
| 3 | the up and down arrows move the selection by a whole row | 下移到同一列的下一行、上移回原处；**每次移动后都校验状态栏** |
| 4 | the arrow keys do nothing without a selection | 没有选中时按方向键：没有选中任何图片、状态栏仍为空、日志里没有 `nextSelect` |
| 5 | the status bar follows the selection | 连续移动若干次，**每落在一张图上就校验一次**状态栏 |
| 6 | the arrow keys skip the pictures the filter hides | 过滤掉一部分图片后，方向键只在可见图片之间移动，不会选中被隐藏的 |

第 2、3 条用**布局**（`offsetTop`/`offsetLeft`）还原网格，把可见图片块按行分组，从而确定「下一张」「下一行的同一列」到底是哪一张 —— 不依赖具体的窗口大小或图片数量。

第 4 条要清掉已有的选中状态。用的是 app 自己的规则：过滤会把选中的图片隐藏掉，`filterAllImageBlocks()` 随之调用 `clearSelection()`。所以用一个匹配不到任何东西的过滤词即可清空选中，而无需改 app 代码。

### 4.8 `test/pictures.py` 复刻了哪些规则

第 8 条要判断「这张图是否应该有记录」，必须复刻 app 的判定：

| 规则 | app 的位置 | 测试的复刻 |
|---|---|---|
| 扩展名白名单 `jpg/jpeg/png` | `js/imageWorker.js` | `IMAGE_EXTENSIONS` |
| 跳过符号链接（用 `lstat` 而非 `stat`） | `js/imageWorker.js` | `os.lstat` + `S_ISREG` |
| 缩略图命名 `md5(路径\|大小\|mtime)` | `js/imageWorker.js` | `thumbnail_candidates()` |
| 小图判定（宽 ≤ 预览宽×2 且 高 ≤ 预览高×2） | `js/renderer.js` | `is_small()` |
| 预览尺寸换算（最大 200×160，按比例缩放） | `js/renderer.js` | `is_small()` 内部 |
| 图片尺寸（PNG/JPEG） | `js/nodeUtils.js`（sharp） | `picture_size()` |
| 文件大小（macOS 除 1000，其余除 1024） | `js/nodeUtils.js` | `short_size()` |
| ICC 名称（`icc` 包读 `desc`/`text`/`mluc`） | `js/nodeUtils.js` | `icc_profile_name()` |

修改时间在磁盘上是浮点数，app 取整到毫秒；测试同时给出两种取整结果，任一命中即算匹配。

**复刻结果与 app 逐张核对过。** 用 app 自己的 `nodeUtils.js`（同一个 sharp、同一个 `icc` 包）对全部图片跑一遍，再与 Python 复刻的结果逐张比对：尺寸、短大小、ICC 名称三项**全部一致**（1567 张核对通过，0 处不符；另有 3 张跳过，见 4.9）。

这个核对可以随时重跑：

```bash
python3 test/verify_replication.py              # 用 ele-config.json 里的目录
python3 test/verify_replication.py <目录>        # 或指定目录
```

它让 app 的 `js/nodeUtils.js` 与测试的 `pictures.py` 对同一批图片各算一遍，再逐张比对。它**只读**图片，不写任何数据；不属于 `run_tests.py` 的一部分，需要手动运行（它依赖 `node_modules/`）。

比对过程中发现并修正了两处真实差异：

| 差异 | 原因 | 修正 |
|---|---|---|
| JPEG 的 ICC 少 2 字节 / 读不出名称 | APP2 段里 `ICC_PROFILE` 之后还有**段号与段总数**两个字节，之前把它们算进了 profile | `_extract_jpeg_icc()` 跳过这两个字节，并按段号拼接多段 profile |
| `short_size()` 抛 `TypeError` | 循环里拿字符串跟浮点数比较 | 拆成 `short`（显示值）与 `value`（继续除的数），与 app 的写法一致 |

另外 `short_size()` 要复刻 JavaScript 的 `toFixed`：JS 的**进位一半取大**，Python 的 `%f` 是**取偶**，所以 `0.125` 在 JS 里是 `0.13` 而 Python 是 `0.12`。用 `Decimal(ROUND_HALF_UP)` 对齐。

**测试支持的范围与 app 一致。** app 按**扩展名**挑文件（`jpg` / `jpeg` / `png`），再用 sharp 按**内容**读格式。测试同样只按扩展名挑文件，只解 PNG 与 JPEG —— **不额外支持 WebP**。因此一个「扩展名是 `.jpg`、内容其实是 WebP」的文件，app 能正常处理而测试读不出来；这个盲区由 4.9 的报告显式暴露出来，而不是靠给测试加格式支持来掩盖。

### 4.9 格式不符的图片：检测并报告，不判失败

`test/pictures.py` 的 `picture_size()` 只认 **PNG**（`\x89PNG`）与 **JPEG**（`\xff\xd8`）的魔数。
但 app 用 **sharp**，能读 PNG/JPEG/WebP/GIF/BMP/TIFF/AVIF/HEIC 等，**按扩展名挑文件、按内容读格式**。

于是会出现：**扩展名是 `.jpg`、内容其实是 WebP** 的图片。

| 角色 | 行为 |
|---|---|
| **app** | 正常扫描、正常渲染、正常生成缩略图、正常写 DB —— **完全正常，不是 bug** |
| **测试** | `picture_size()` 返回 `None` → 被算作「读不出的图片」而跳过尺寸核对 —— **测试侧盲区** |

**处理方式：不补 WebP 解析，而是把盲区显式暴露出来。**

`test/pictures.py` 新增：

| 函数 | 作用 |
|---|---|
| `file_format(path)` | 按魔数判断真实格式：`png` / `jpeg` / `webp` / `gif` / `bmp` / `tiff` / `avif` / `heic`，未知返回 `None` |
| `format_mismatches(root)` | 遍历目录，返回 `(路径, 后缀, 真实格式)` 列表 |

`test/base.py` 新增**报告通道** `ElectronApp.report(title, lines)`：记录「值得人看一眼、但不构成失败」的发现；
Runner 在用例之后打印，并写进 `report.json` 的 `reports` 字段。

报告挂在**现有用例 8** 内部（不新增用例）。它在**用例跑完、总结之前**打印，带醒目的分隔横幅，
并在最后的总结行旁边再提示一次 —— 免得被一堆 `ok` 淹没：

```
========================================================================
  !!  REPORT: the file extension does not match the real format of 3 picture(s)
========================================================================
  The file extension does NOT match the real format of these 3 picture(s):

      extension .jpg  ->  real format webp
          <图片目录>/ReykjavikSkyline.jpg
      extension .jpg  ->  real format webp
          <图片目录>/Stock/AdobeStock_432184105.jpg
      extension .jpg  ->  real format webp
          <图片目录>/Stock/GettyImages-516987718.jpg

  The app picks a picture by its extension and then reads it with sharp,
  so it handles these correctly. This is NOT an app bug.
  The test only decodes PNG and JPEG - the same range the app scans for -
  so these 3 picture(s) are skipped by the size check above.
========================================================================

all 19 tests passed
!! 1 report(s) to look at - see above
```

每张图单独一行「后缀 → 实际格式」，路径另起一行，避免长路径把格式挤到看不见。

同样的内容写进 `test/output/report.json` 的 `reports` 字段，`test/output/run.log` 里也有一份（去掉了 ANSI 颜色）。

**扫描范围与误报：**

- 只检查 app 实际扫描的后缀（`jpg` / `jpeg` / `png`），结果直接对应「app 会渲染的图」；
- 真实格式未知的文件**不报** —— 那类文件 app 用 sharp 也读不出、同样跳过，两边一致，不是盲区；
- 在 1567 张图上实测：**仅这 3 条命中，零误报**。

**为什么只报告不判失败？** 这对 app 而言是正常行为，判失败会让测试结果依赖用户图片目录的内容。
若要改成硬断言，在用例 8 里把 `app.report(...)` 换成 `expect_true(not mismatches, ...)` 即可。

### 4.10 测试的边界

**只观察，不操作。** 除过滤框外不点任何按钮，不触发「设为壁纸」、不触发「移到废纸篓」，因此**不会修改用户的图片或桌面**。

唯一的例外是**工具栏的「随机选择」按钮**：它只改变界面上的选中状态与状态栏显示，不写任何数据、不碰文件。测试用它在「不点击图片」的前提下选中一张图。

过滤框是唯一被操作的输入框，填字与回车都只影响界面上图片块的显隐，不写任何数据。

**不写用户数据。** 测试脚本对 `thumbnail.sqlite`、`imageThumb/`、图片源目录**只有读操作**，唯一的写操作是 app 自身启动时的正常行为（刷新 `last_used`、清理过期缩略图）。

**复用真实环境。** 测试直接跑真实应用、用真实的 `ele-config.json` 与 `thumbnail.sqlite`，因此会真实扫描用户的图片目录。

**依赖真实配置。** 若 `ele-config.json` 里没有 `imageDir`，用例 2～8 会标记为 `skip` 而非失败（没有目录就没有扫描，也就没有后续步骤）。

**关于「过期行」检查。** 该检查断言「清理跑完后没有过期行残留」。若数据库本来就干净（没有过期行），这条检查是空转的 —— 测试不能自己造过期数据，所以无法在这种库上验证它有鉴别力。

### 4.11 已知的坑

| 坑 | 现象 | 处理 |
|---|---|---|
| 同步 API 不泵事件 | 测试卡在等待日志上直到超时 | 等待循环里用 `page.wait_for_timeout()` |
| reload 后的日志混杂 | 两轮启动的日志混在一起 | renderer 按 `set-userData-path`、worker 按 `SqliteDb.open`（各自每轮第一条）定位分界 |
| 附加前的日志丢失 | 启动前几条日志缺失 | 附加后 reload 一次 |
| Worker 日志不在页面日志里 | 搜不到 Worker 的输出 | 分别收集 page 与 worker 的 console 事件 |
| `SqliteDb` 参数顺序 | 缩略图库只读导致写入失败 | `(dbPath, readonly, printSql)`，缩略图库传 `false, true` |
| 过滤是按 Enter 触发 | 输入后过滤结果没变 | 用 `press('#inputFilter', 'Enter')`，不是只 `fill()` |
| 方向键在输入框里有焦点时被忽略 | 键按了但选中没动 | 按键前 `blur_focus()` 把焦点移开 |
| 过滤会清掉选中状态 | 前一个用例留下的选中断掉了后续用例的假设 | 用一个匹配不到任何东西的过滤词清空选中（app 自己的规则） |
| 单跑某个 suite 时没有等待扫描 | 提示「no picture was rendered」 | suite 自己调用 `wait_for_pictures()` 等待渲染完成 |
| 扩展名与真实格式不符 | 有 `.jpg` 其实是 WebP | **测试只解 PNG/JPEG**（与 app 的扫描范围一致），这类图片由 `format_mismatches()` 报告，不硬判失败（见 4.9） |
| 状态栏的尺寸/ICC 依赖解码 | 选中一张测试读不出的图片时无法比对 | 只跳过读不出的那两项，文件大小与路径仍然校验 |
