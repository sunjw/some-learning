# MLImageTags 集成方案

本文记录 `MLImageTags` 这个工具的**使用方式**与**集成到 wallpicker 的设计思路**。

`MLImageTags` 的完整说明见同仓库的 `MLImageTags/README.md`（与 `wallpicker/` 同级）；
本文只记录 wallpicker 这边需要知道的部分，以及集成时的取舍。

---

## 1. 工具概览

`assets/bin/MLImageTags` 是一个 macOS 命令行工具，用 Apple 的 Vision 框架给图片打标签，
并统计主色，输出一段 JSON。

| 项 | 值 |
|---|---|
| 二进制 | `assets/bin/MLImageTags` |
| 大小 | 277 KB |
| 架构 | Mach-O universal（x86_64 + arm64） |
| 版本 | `26.12.28` |
| 系统要求 | macOS 26.3 或更高 |
| 依赖 | 无。全部本地运行 —— 不联网、不要 API key、不下载模型 |

它做两件事，**并发执行**，所以总耗时约等于较慢的那一项：

- **tags** —— Vision 分类（`VNClassifyImageRequest`），对全分辨率图片分析
- **colors** —— Core Graphics 直方图，先解出 512×512 缩略图，再按 HSV 归到 9 个色系家族

---

## 2. 使用方式

### 2.1 单张（`-i`）

```bash
./assets/bin/MLImageTags -i <图片路径> [-o <输出文件>]
```

实测输出（`ReykjavikSkyline.jpg`，173ms）：

```json
{"colors":[{"color":"blue","ratio":0.93415505},{"color":"red","ratio":0.023574963},
           {"color":"purple","ratio":0.01982336}],
 "elapsedMs":173,
 "path":"/Users/.../ReykjavikSkyline.jpg",
 "tags":[{"confidence":0.77901816,"tag":"outdoor"},{"confidence":0.7363283,"tag":"land"},
         {"confidence":0.7363281,"tag":"hill"},{"confidence":0.5434698,"tag":"structure"},
         {"confidence":0.5434689,"tag":"building"},{"confidence":0.54345703,"tag":"cityscape"},
         {"confidence":0.3906306,"tag":"liquid"},{"confidence":0.3906306,"tag":"water"},
         {"confidence":0.3906306,"tag":"water_body"},{"confidence":0.390625,"tag":"lake"},
         {"confidence":0.37496334,"tag":"sky"},{"confidence":0.3605957,"tag":"blue_sky"},
         {"confidence":0.22753906,"tag":"cloudy"}]}
```

- 顶层键固定四个，**按字母序**排列：`colors`、`elapsedMs`、`path`、`tags`
- 键顺序固定 ⇒ 输出**字节级可复现**，同一图片 + 同一二进制永远得到同一串
- `-o` 写到文件的内容与 stdout 完全一致
- 退出码：成功 `0`，运行错误 `1`（文件不存在等），用法错误 `2`（未知选项、`-d` 与 `-i`/`-o` 同用）

### 2.2 守护进程（`-d`）—— 批量处理用这个

```bash
./assets/bin/MLImageTags -d
```

协议很简单：**一行路径进，一行 JSON 出**，严格一一对应。

```python
import json
import subprocess

proc = subprocess.Popen(
    ['./assets/bin/MLImageTags', '-d'],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
)

proc.stdin.write('"%s"\n' % path)     # 引号可选
proc.stdin.flush()
reply = json.loads(proc.stdout.readline())

proc.stdin.write('EXIT\n')             # 关闭
proc.stdin.close()
proc.wait()
```

实测确认的协议细节：

| 行为 | 结果 |
|---|---|
| 裸路径 / 单引号 / 双引号 | 三种写法都接受 |
| 空行、只有空白的行 | 忽略，不产生输出 |
| 一行一对应 | 10 次请求得到 10 行回复，无粘连 |
| `~` 开头 | 展开成绝对路径 |
| 单张失败 | 返回带 `error` 字段的**正常 JSON**，`tags`/`colors` 为空数组；守护进程**继续服务** |
| 客户端关闭 stdin | 守护进程干净退出（码 0） |
| `EXIT` 行 | 立即退出，不产生输出（大小写敏感，不允许前后空白） |

失败时的回复形状：

```json
{"colors":[],"elapsedMs":0,"error":"failed to load image: /nope.jpg","path":"/nope.jpg","tags":[]}
```

注意：文件真名叫 `EXIT` 的图片没法用守护进程模式分析（`EXIT` 会被当成退出指令）。

### 2.3 性能

模型常驻内存，**第一次**请求要付模型加载的代价，之后稳定在：

| 场景 | 耗时 |
|---|---|
| 守护进程，首张 | ~160 ms |
| 守护进程，后续每张 | **~135 ms** |
| 4K 大图 / Display P3 宽色域 | 更慢（色彩空间转换占大头，约 600–900 ms） |

逐张 fork 进程的话，每次都要重新加载模型 —— 批量处理务必走守护进程模式。

按 135 ms/张估算，1567 张图单线程约 **3.5 分钟**。

---

## 3. 输出内容详解

### 3.1 `tags`

按 confidence 降序排列，每项含 `tag` 与 `confidence`（0.0–1.0）。
**只报 confidence ≥ 0.2 的**。

词表是 Apple 内置图像分类体系，覆盖常见场景与物体（`outdoor`、`sky`、`water`、
`animal`、`vehicle`、`painting` …），但**对抽象或高度风格化的图可能返回空数组**。

### 3.2 `colors`

9 个色系家族，按占比降序：

| 家族 | 判定 |
|---|---|
| `red` | 色调 < 20° 或 > 345°（含品红） |
| `gold` | 20°–48°（琥珀、赭石、暖金） |
| `yellow` | 48°–70° |
| `green` | 70°–170° |
| `blue` | 170°–250°（含青、蓝靛） |
| `purple` | 250°–320° |
| `black` | 低饱和且亮度 < 0.15（约 #262626 及更暗） |
| `white` | 高亮度**且**低饱和（亮度 ≥ 0.70 且饱和 < 0.15） |
| `gray` | 其余低饱和像素 |

占比 ≥ **5%** 才报；若不足三个颜色，会把最显著的其余颜色补上（下限 1%），
以免「绿水里的橙鱼」这种小而显眼的主体被丢掉。

### 3.3 `elapsedMs`

含解码、Vision 分类、颜色分析的总耗时（毫秒）。

### 3.4 `error`

**只在守护进程模式出现**。图片分析失败时给出人类可读的说明，
此时 `tags` 与 `colors` 都是空数组。

---

## 4. 与 wallpicker 的适配要点

### 4.1 工具支持的格式比 app 宽

| | 支持的格式 |
|---|---|
| **app** | 按扩展名挑文件：`jpg` / `jpeg` / `png`（`js/renderer.js` 的 `imageExts`） |
| **MLImageTags** | 任何 macOS 能解的格式：JPEG、PNG、HEIC/HEIF、TIFF、WebP、BMP、GIF（首帧） |

两个直接后果：

1. 那 3 个「扩展名是 `.jpg`、内容其实是 WebP」的文件，**app 读不出尺寸，但工具能正常分析**
   （见 `Wallpicker.md` 4.9 节）。
2. 工具自己解码图片，不依赖 sharp，所以不受 app 的格式限制影响。

EXIF 方向已被工具处理 —— 竖拍的照片会正立分析。

### 4.2 确定性

同一张图片 + 同一份二进制 ⇒ 输出**字节级相同**。这意味着：

- 结果可以 diff、可以 checksum
- 适合做缓存的键，或者做「图片变了没有」的判据

### 4.3 平台限定

只有 macOS 有这个二进制。Windows 上要集成就得另想办法（或直接不集成）。

### 4.4 耗时不可忽略

135 ms/张 × 一千多张 ≈ 3.5 分钟（单线程）。这不是能塞进「启动时顺手做一下」的量级，
必须考虑：

- 走守护进程模式，避免反复加载模型
- 后台慢慢跑，不阻塞界面
- 结果落盘缓存，避免重复计算

---

## 5. 现状

| 文件 | 状态 |
|---|---|
| `assets/bin/MLImageTags` | 已就位（universal binary，可执行位已设） |
| `js/childProcessHelper.js` | 已写好（`ChildProcess.spawn` / `spawnSync` 的薄封装）；2026-12-07 补了 stdin 写入、按行读取、`pid()`（见 5.5）；**现在被 `imageWorker.js` 引用** |
| app 代码 | **已接入启动环节**（2026-12-07）：清理成功后由 renderer 触发 worker 启动守护进程；**尚未发请求、未处理回复**（见 5.6） |

### 5.1 `js/childProcessHelper.js`

一个通用的子进程封装，接口如下：

```js
const { ChildProcessHelper } = require('./childProcessHelper.js');

let helper = new ChildProcessHelper(cmd, args);

// 异步：stdout/stderr 都会回调，close 时再回调一次
helper.run(
    (helper, data) => { /* data 是 Buffer */ },
    (helper, code, err) => { /* 进程退出 */ }
);
helper.stop();          // SIGKILL

// 同步：一次性拿全部输出
let result = helper.runSync();
// result: { child, exitCode, err, stdout, stderr }
```

日志格式：`Async [cmd args] exited with code: N` / `Sync [cmd args] exited with code: N`。

**这个类已在多个项目里使用**，所以 2026-12-07 的改动（见 5.5）刻意保持了 API 兼容：
只**追加**可选参数与新方法，既有方法一个都没改。

### 5.2 它能不能用来跑 MLImageTags

结论：**单张直接可用；守护进程现在也有专门的接口了**（2026-12-07 补的，见 5.5）。

| 用途 | 可行性 | 说明 |
|---|---|---|
| 单张 `-i`（`run()`） | ✅ 直接可用 | 实测：回调 1 次、763 字节、拼起来是合法 JSON、`close` 收到 `code=0` |
| 单张 `-i`（`runSync()`） | ⚠️ 可用但**有 bug** | 命令不存在时**抛异常**而不是返回错误（本次不修，见 5.5） |
| 守护进程 `-d` | ✅ 用 `writeLine()` + `onLineCallback` | 见 5.5 的新接口 |

#### 坑 1：`runSync()` 遇到不存在的命令会抛异常

```js
let h = new ChildProcessHelper('/no/such/binary-xyz', []);
h.runSync();
// → TypeError: Cannot read properties of undefined (reading 'toString')
```

原因：`spawnSync` 在 ENOENT 时 `stdout` 是 `undefined`，而代码无条件调 `.toString()`：

```js
retCmdResult.stdout = childCmdResult.stdout.toString();   // ← 这里炸
```

**影响**：二进制路径写错、或 macOS 版本不够（文件在但跑不起来）时，
app 会崩在启动阶段，而不是记录一条错误继续。

**绕过**：调用前先 `fs.existsSync(cmd)` 判断，或包一层 try/catch。

#### 坑 2：没有 stdin 写入能力 —— 守护进程必须绕路（**已解决**，见 5.5）

`ChildProcessHelper` 只有 `run` / `stop` / `runSync` 三个方法，**没有任何写 stdin 的接口**。
而守护进程模式（`-d`）**必须**写 stdin 才能用。

好在 `this.childProcess` 是公开属性，`run()` 之后可以直接摸到：

```js
let h = new ChildProcessHelper(BIN, ['-d']);
h.run(onData, onExit);
h.childProcess.stdin.write('"' + imgPath + '"\n');   // ← 只能这样绕
```

实测可行（`childProcess` 在 `run()` 之后确实存在，`stdin` 可写）。
但这依赖实现细节 —— helper 没把它设计成正式接口。

#### 坑 3：一次回调 ≠ 一条完整回复，调用方必须自己按 `\n` 拼行（**已解决**，见 5.5）

helper 把 `data` 事件原样透传，**不做任何按行切分**。
Node 的管道读取以 64KB 为高水位，所以一条逻辑上的完整回复**可能**被切成好几块。

实测证据（用一个吐 300KB 单行的子进程）：

```
chunk 数: 6
  chunk[0] 65536 bytes
  chunk[1] 65536 bytes
  chunk[2] 65536 bytes
  chunk[3] 65536 bytes
  chunk[4] 37857 bytes
  chunk[5] 7 bytes          ← 换行符单独一块
```

**对 MLImageTags 的实际影响**：它每条回复只有几百字节，正常情况下一条 = 一个 chunk
（实测 1 条、4 条、30 条、120 条请求都是「块数 == 行数」，全部对齐）。
**但这不是保证** —— 一旦标签特别多、或回复累积超过管道缓冲，就会错位。

**绕过**：调用方自己维护缓冲区，按 `\n` 切行：

```js
let buf = '';
h.run((helper, data) => {
    buf += data.toString();
    let idx;
    while ((idx = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, idx);
        buf = buf.slice(idx + 1);
        if (line.trim()) handleReply(JSON.parse(line));
    }
});
```

### 5.3 其他观察（非阻塞）

| 项 | 说明 |
|---|---|
| **stderr 混入 stdout 回调** | helper 把 stderr 也送进同一个回调。**对 MLImageTags 不成问题**：实测守护进程模式只把 JSON 写 stdout，失败也走 stdout（带 `error` 字段），stderr 全程为空。但对其他工具这是隐患 |
| **`run()` 可重复调用** | 第二次 `run()` 不报错，但 `this.childProcess` 被覆盖，**前一个进程泄漏** |
| **`runSync()` 不能用于守护进程** | 守护进程靠 stdin 喂，spawnSync 没有 stdin 可写，子进程立刻收到 EOF 退出。实测返回 `exitCode=0`、`stdout` 为空 |
| **`onExitCallback` 默认 `0`** | 不传就不回调 close，但 `run()` 内部仍会记日志 |
| **`stop()` 用 SIGKILL** | 守护进程被杀后退出码是 `null`（不是 0）—— 测「是否正常退出」时要注意 |
| **日志里的参数不加引号** | `args.join(' ')`，路径含空格时日志有歧义（只是日志问题，不影响功能） |

### 5.4 给集成的一点建议

1. **单张用 `run()`**，别用 `runSync()` —— 同步会阻塞 UI 线程
2. **批量用守护进程**：`writeLine()` 发请求，`onLineCallback` 收回复，**不用自己拼行**
3. **spawn 前检查二进制存在** —— macOS 版本不够时 `runSync` 会崩，`run` 则是走 `error` 事件
4. `js/childProcessHelper.js` 目前**还没有被任何地方引用**，是为集成预留的

### 5.5 2026-12-07：为守护进程补的 stdin 支持

改动文件：`js/childProcessHelper.js`（**只改这一个文件**）。

**兼容性原则**：这个类已在多个项目里使用，所以改动只做**增量**：

- `run()` 的前两个参数位置与语义**完全不变**
- 不传第三个参数时，行为与改动前**逐字节一致**
- `stop()`、`runSync()`、`exports` **一个字没动**

**代码组织约定**：类里 **public 方法在前、private 方法集中在最后**，两者不要混在一起。
private 方法一律用 `_` 前缀命名。当前顺序：

```js
// public
constructor(cmd, args)
run(onStdOutCallback, onExitCallback = 0, onLineCallback = 0)
write(data)
writeLine(text)
closeStdin()
pid()
stop()
runSync()

// private —— 集中放在类的底部
_stdinWritable()
_callOnLine(onLineCallback, line)
```

以后再加方法时按这个分区放，别把 `_xxx()` 插到两个 public 方法之间。

#### 新增：`run()` 的第三个可选参数

```js
run(onStdOutCallback, onExitCallback = 0, onLineCallback = 0)
```

`onLineCallback` 收到 `(helper, line)`，**每个完整行一次**，行内不含换行符。
只在**不传**时才有新行为 —— 传了就启用按行切分。

关键实现：chunk 边界会切在行中间（实测一条 300KB 的行被切成 6 块：
`65536, 65536, 65536, 65536, 37857, 13`），所以必须先缓冲再切：

```js
let lineBuffer = '';
// stdout 的 data 回调里：
lineBuffer += data.toString();
let index = lineBuffer.indexOf('\n');
while (index >= 0) {
    const line = lineBuffer.slice(0, index);
    lineBuffer = lineBuffer.slice(index + 1);
    if (line.length > 0) onLineCallback(this, line);
    index = lineBuffer.indexOf('\n');
}
```

实测：那个 300KB 的场景下，`onLineCallback` 收到的 3 行**内容完全正确**。

**只有 stdout 被按行切分**；stderr 仍然走 `onStdOutCallback`，与改动前一致。

#### 新增：`write()` / `writeLine()` / `closeStdin()`

```js
write(data)          // 写原始数据
writeLine(text)      // 写一行，自动补 '\n'
closeStdin()         // 关闭 stdin，子进程收到 EOF
```

返回值是 Node `stream.write()` 的原样返回：

| 返回 | 含义 |
|---|---|
| `true` | 数据已被流接受 |
| `false` | 流已关闭（数据**丢失**）**或**流在施加背压（数据**仍在排队**） |

对守护进程这种「发一行、等一行」的用法，背压实际不会发生（每次只写一行）。
但 `false` 有两种含义，调用方若要严格区分，得自己看 `helper.childProcess.stdin.destroyed`。

**流已关闭时不会抛异常** —— 实测对已退出的子进程狂写 10000 次，
0 次同步抛出、0 次未捕获异常，`write()` 一律返回 `false`。
`write()` / `closeStdin()` 都会先检查 `stdin.destroyed` 与 `stdin.writable`，
关掉了就直接返回 `false` 并记一条日志。

#### 典型用法

```js
const { ChildProcessHelper } = require('./childProcessHelper.js');
const path = require('path');

const BIN = path.join(__dirname, '..', 'assets', 'bin', 'MLImageTags');
const helper = new ChildProcessHelper(BIN, ['-d']);

helper.run(
    (h, data) => { /* 原始 chunk，可选 */ },
    (h, code, err) => { /* 守护进程退出 */ },
    (h, line) => {
        const reply = JSON.parse(line);   // 每行一个完整 JSON
        handleReply(reply);
    }
);

// 发请求：路径含空格时必须加引号（MLImageTags 的协议要求）
helper.writeLine('"' + imagePath + '"');

// 收完所有回复后
helper.writeLine('EXIT');     // 或 helper.closeStdin();
```

> ⚠️ **路径的引号由调用方决定**，helper 不管 —— 它是通用封装，不知道 MLImageTags 的协议。
> MLImageTags 允许裸写或用配对的单/双引号包裹，**含空格的路径必须加引号**。

#### 实测结果

| 场景 | 结果 |
|---|---|
| 不传 `onLineCallback`（旧用法） | 回调 1 次、`data` 仍是 `Buffer`、拼接后是合法 JSON、`code=0` —— **与改动前一致** |
| 守护进程 3 个请求 | `onLineCallback` 收到 3 行，每行都能单独 `JSON.parse` |
| `closeStdin()` | 子进程收到 EOF 后**自己干净退出**，`code=0` |
| 子进程已退出后 `writeLine()` | 不抛异常，返回 `false` |
| 未 `run()` 就 `writeLine()` | 不抛异常，返回 `false` |
| 300KB 单行跨 6 个 chunk | 3 行内容全部正确 |
| 1571 张真实图片（156 KB）+ `stop()` | 不再崩溃（见下面的「同日修复」） |
| chunk 边界切在多字节 UTF-8 中间 | 字符完好，无 U+FFFD |
| 末行没有换行符 | `close` 时补发 |
| `onLineCallback` 抛异常 | 被隔离，后续行与退出回调都正常 |

#### 同日修复：review 发现的 4 个缺陷

首版实现之后做了一轮 review，实测发现 4 个问题，均已修复。

| # | 问题 | 复现 | 修法 |
|---|---|---|---|
| 1 | **`stdin` 的 `error` 没人监听 → 进程崩溃** | 1571 张真实图片（156 KB）写入后立刻 `stop()` → `EPIPE - write EPIPE` 未捕获异常 | `run()` 里加 `stdin.on('error')`，只记日志 |
| 2 | **chunk 边界切在多字节 UTF-8 中间 → 内容损坏** | `OneDrive-个人` 变成 `OneDrive-���人` | 改用 `StringDecoder('utf8')`，它会缓存不完整的字节序列 |
| 3 | 末行没有换行符时被静默丢弃 | 输出 `a\nNO trailing newline` 只收到 1 行 | `close` 时若 `lineBuffer` 非空就补发 |
| 4 | `onLineCallback` 抛异常会打断一切 | 3 行只送达 2 行，且 `onStdOutCallback` 一个 chunk 都没收到 | 抽 `_callOnLine()` 包 try/catch；并把 `onStdOutCallback` 挪到行切分**之前** |

**问题 1 最严重**，是这次改动**引入**的：改动前 helper 没有 stdin API，调用方自己写
`childProcess.stdin` 时不得不自己处理 EPIPE；现在 helper 提供了 `write()`，返回值看起来安全
（关闭时返回 `false`），但**异步仍然会崩**。

`_stdinWritable()` 只在**同步**层面把关。数据一旦进了流的队列，子进程随后死掉，这次写入就会
**异步**失败。小数据量（低于管道缓冲）会立刻冲刷进管道，所以 500 行（50 KB）、173 张（16 KB）
都不崩；**超过管道缓冲就会崩**。

> ⚠️ 这也说明首版文档里「实测对已退出的子进程狂写 10000 次，0 次异常」这句是**错的** ——
> 它只覆盖了「流已销毁后写入」，没覆盖「数据排队后子进程死亡」这个真正的风险窗口。

**问题 2 对本项目是实际风险**：图片路径含 CJK 与带重音的字符（`OneDrive-个人`、
`AerynOS-frýdlant`），而 MLImageTags 把 `path` **原样**写进 JSON（不是 `\uXXXX` 转义），
边界一切中，`reply.path` 就是坏的。

**问题 4 的顺序改动**顺带修掉一个隐患：原先行切分在 `onStdOutCallback` 之前执行，
`onLineCallback` 一抛异常，连原始 chunk 回调也收不到。现在**先调 chunk 回调、再切行**。

#### 刻意没做的事

| 项 | 原因 |
|---|---|
| **没修** `runSync()` 的 ENOENT 崩溃 | 与 stdin 无关；按要求保持改动面最小。`runSync` 在命令不存在时 `stdout` 是 `undefined`，无条件 `.toString()` 会抛 `TypeError`。要用 `runSync` 就先 `fs.existsSync()` 判断 |
| **没改** stderr 混入 stdout 回调 | 改这个会破坏 `run()` 的既有语义。**实测 MLImageTags 守护进程只往 stdout 写 JSON，stderr 全程为空**，对本工具不构成问题 |
| **没加** flush 回调 / 队列 | 守护进程是「发一行等一行」，Node 的 `write()` 已经保证顺序，不需要额外的排队机制 |
| **没动** `stop()` 的 SIGKILL | 退出码 `null` 是 SIGKILL 的正常表现，不是 bug。调用方若要判断「是否正常退出」需注意 |

### 5.6 2026-12-07：接入启动环节

**架构选择**：完全沿用现有架构 —— **renderer 触发、worker 干活**。
`onClearImageThumbnail` 是 renderer 的回调，worker 无从感知，所以由 renderer 发消息触发。

#### 改动清单

| 文件 | 改动 |
|---|---|
| `js/renderer.js` | `onClearImageThumbnail` **成功分支**末尾加 `that.initImageTagsInWorker()` |
| `js/renderer.js` | 新增 `initImageTagsInWorker()`：只发 `initImageTags` 消息 |
| `js/renderer.js` | 新增 `onInitImageTags` 回调并注册进 `messageHandlerMap` |
| `js/imageWorker.js` | 顶部 `require('./childProcessHelper')` |
| `js/imageWorker.js` | 模块级 `let imageTagsChildProcess = null;` |
| `js/imageWorker.js` | 新增 `initImageTagsWorker(options)`，`messageHandlerMap` 注册 `'initImageTags'` |
| `js/nodeUtils.js` | 顺带修了 ICC 名称的 NUL 填充（见 5.7） |
| `test/pictures.py` | 同步 ICC 名称的 NUL 剥离（见 5.7） |
| `js/imageWorker.js` | `imageTagsChildProcess` 单变量 → `imageTagsProcessMap`（pid → helper） |
| `js/imageWorker.js` | 退出回调：清 map + `postMessage({messageId:'imageTagsExited', pid, code})` |
| `js/imageWorker.js` | 新增 `stopAllImageTags(options)`，`messageHandlerMap` 注册 |
| `js/renderer.js` | 新增 `this.imageTagsPidSet`（Set）、`onImageTagsExited`、`stopAllImageTagsInWorker()` |
| `js/nodeUtils.js` | 新增 `fixExecutableMode(filePath)`：缺执行位时 `chmod a+x`（`mode | 0o111`），Windows 上空操作，返回是否改动，文件系统错误抛出 |
| `js/imageWorker.js` | 文件存在后调用 `nodeUtils.fixExecutableMode(binPath)`，成功改动时记日志 |
| `pack_dist_electron.py` | `EXEC_FIX_PATHS` 加入 `./assets/bin/MLImageTags` —— 打包用 `shutil.copyfile` 不保留权限（`755 → 644`），脚本在 macOS/Linux 上补执行位 |

#### 路径解析放在 worker

最初由 renderer 算好 `binPath` 传过去，后来改为 **worker 自己解析**：

```js
let binPath = path.join(__dirname, '..', 'assets', 'bin', 'MLImageTags');
```

worker 脚本在 `js/`，与 `assets/` 同级；`pack_dist_electron.py` 的 `APP_DIRS` 保持这个布局，
所以开发与打包后都成立。前置检查（平台、文件存在）也一并移到了 worker，规则只有一处。

#### 结果契约

`initImageTagsWorker` 用 `postMessage` 回结果，沿用 `initWorker` 的 `result.err` 约定：

| 情况 | `result` |
|---|---|
| 非 macOS | `{err: Error('not macOS')}` |
| 二进制不存在 | `{binPath, err: Error('binary not found, binPath=[...]')}` |
| spawn 失败（无 pid） | `{binPath, err: Error('spawn failed, binPath=[...]')}` |
| 成功 | `{binPath, pid}` |

renderer 侧：

```js
let onInitImageTags = function (result) {
    if (result.err) {
        utils.log('initWorker.onInitImageTags, error, err=\n%s', result.err.message);
    } else {
        utils.log('initWorker.onInitImageTags, success, pid=%d, binPath=[%s]',
            result.pid, result.binPath);
    }
};
```

**`result.err` 非空时不启动守护进程** —— 清理失败就不继续。

#### `ChildProcessHelper.pid()`

拿 pid 用公开方法，不直接摸 `childProcess.pid`：

```js
let pid = imageTagsChildProcess.pid();
if (pid < 0) { /* spawn 失败 */ }
```

命名从 `getPid()` 改为 `pid()`、失败值从 `0` 改为 `-1`：pid 永远是正数，`-1` 不会被误认成真实 pid。
代价是 `-1` 是 truthy，调用方必须显式写 `pid < 0`（`if (!pid)` 检测不到失败）。

| 状态 | `pid()` 返回 |
|---|---|
| 未 `run()` | `-1` |
| `run()` 之后 | 正整数 |
| `stop()` 之后 | 原 pid（不抛异常） |
| spawn 失败 | `-1` |
| `runSync()` 之后 | `-1`（`runSync` 不设 `childProcess`） |

顺带解决了「spawn 失败是异步的」这个边界：spawn 失败时 `ChildProcess.pid` 是 `undefined`，
所以能**同步**检测并作为 `result.err` 返回。仍走异步退出回调的只剩「spawn 成功但守护进程随后自己死掉」。

#### 实测

| 场景 | 结果 |
|---|---|
| 正常启动 | `onInitImageTags, success, pid=72775, binPath=[...]`，`pgrep` 到的守护进程 PID 一致 |
| 二进制改名后 | `onInitImageTags, error, err= binary not found, binPath=[...]`，无守护进程 |
| 1571 张图 + `stop()` | 不崩溃（stdin EPIPE 已监听） |

#### 进程管理：pid Set / pid Map 与 stopAll

**数据分布**：

| 位置 | 结构 | 内容 |
|---|---|---|
| renderer | `this.imageTagsPidSet`（`Set`） | worker 正在跑的守护进程 pid |
| worker | `imageTagsProcessMap`（`Map`） | pid → `ChildProcessHelper` 实例（要留引用才能 `stop()`） |

**新增两条消息**：

| 方向 | `messageId` | 载荷 | 响应 |
|---|---|---|---|
| R→W | `stopAllImageTags` | `pids`（`Set`，结构化克隆支持，可直接传） | **无** |
| W→R | `imageTagsExited` | `pid`、`code` | — |

**清理只有一条路径** —— `stopAll` 自己不删 map、不发结果：

```
stop() → SIGKILL → close 回调 → 删 map + postMessage(imageTagsExited) → renderer 从 Set 删除
```

实测 `close` 在 SIGKILL 后**一定触发**（`code === null`），所以不会出现「Set 里留着已死进程」。

**`pid` 作为键是安全的**：`pid()` 在进程死后仍返回原值，退出回调里能拿到正确的键；
对已退出的进程重复 `stop()` 不抛异常，`stopAll` 可以放心遍历、不在 map 里的 pid 直接跳过。

**`-1` 不进 map 也不进 Set**：`pid() < 0` 时 worker 直接返回 `err`、不 `set`；
退出回调里也用 `if (exitedPid > 0)` 守卫。renderer 只在无 `err` 时才 `add`。

**退出日志按普通格式**（被 SIGKILL 是 `stopAll` 的正常结果）：

```js
utils.log('initImageTagsWorker, daemon exited, pid=%d, code=%s', exitedPid, code);
```

**实测**（直接驱动 worker 模块，shim `postMessage` / `onmessage`）：

| 场景 | 结果 |
|---|---|
| 起 1 个 → `stopAll` | 不回结果；收到 1 条 `imageTagsExited`，pid 一致，`code === null`，进程已死 |
| 重复 `stopAll` 同一 pid | 不抛异常，不再产生退出消息（map 已清） |
| `pids` 缺失 / 含不存在的 pid | 都不抛异常 |
| 起 3 个 → 一次 `stopAll(Set(3))` | 收到 3 条 `imageTagsExited`，pid 集合一致，全部已死 |

#### app 退出时的清理：决定不调用 `stopAll`

**决定**：**不在 app 退出时调用 `stopAllImageTagsInWorker()`**（2026-12-07）。

**理由**：正常退出路径下守护进程本来就会死，调用是冗余的；而唯一会残留的场景里钩子根本跑不了。

**实测的退出路径**：

| 退出方式 | 守护进程 | 机制 |
|---|---|---|
| 正常退出（关窗 / Cmd+Q） | ✅ 死 | renderer 拆除 → 管道写端关闭 → 守护进程读到 EOF 按协议退出 |
| SIGTERM 主进程 | ✅ 死 | 同上 |
| `page.reload()` | ✅ 死 | worker 销毁 → 旧守护进程随之结束（实测旧 pid 不再存活） |
| SIGKILL 主进程 | ❌ 残留 | renderer 是独立进程，主进程被 SIGKILL 后**不跟着退出**（实测 2s、8s 都还在），管道不关，无 EOF |

SIGKILL 那一项的进程树实测：守护进程 `PPID` 指向一个 renderer 进程，主进程被 SIGKILL 后该 renderer 仍存活。

**为什么钩子帮不上忙**：

1. 正常退出 / SIGTERM —— 已被 EOF 覆盖，冗余
2. SIGKILL —— 钩子不会执行（SIGKILL 不跑任何清理），**唯一存在漏洞的场景正是钩子无法运行的场景**
3. 就算钩子能跑，`postMessage` 到正在销毁的 worker 是竞态，不保证被处理

**SIGKILL 场景不处理**：不属于正常使用（Activity Monitor 的「强制退出」会杀掉整个 app，测试框架用 `killpg` 也会连带杀掉），
只有手工 `kill -9 <主进程 pid>` 或主进程崩溃才会命中，残留进程可以接受。

**EOF 依赖要注意的边界**（这才是真正的风险点）：

| 情形 | 后果 |
|---|---|
| `ChildProcessHelper.run()` 默认 `stdio: 'pipe'` | ✅ 父进程死 → EOF → 守护进程退出 |
| 若改成 `stdio: 'ignore'` | ⚠️ stdin 接 /dev/null，守护进程**一启动就 EOF 退出** |
| 若 stdin 继承终端/文件 | ⚠️ 父进程死后写端不关闭，守护进程**永远不退出** |

所以批量发请求时不要改 stdio 模式。

#### 现在还没做的

| 项 | 说明 |
|---|---|
| **发请求 / 处理回复** | worker 目前只把每行回复打进日志 |
| **停止守护进程** | `stopAllImageTags` **已实现但未接线** —— `stopAllImageTagsInWorker()` 没有任何地方调用。另外实测 app 退出时守护进程会**自己退出**：父进程死后 stdin 管道写端关闭，守护进程读到 EOF 按协议退出（不是 Electron 或 Node 的清理行为） |
| **完全幂等** | `stopAll` 已接线到 `loadImageDir()`，能保证「上一轮」的守护进程被清掉。但它杀不到「还没出生」的守护进程：两次操作间隔极短时，前一轮的 `clearImageThumbnail` 可能在 `stopAll` 之后才完成，于是并存。按人工操作节奏不会发生；要严格保证得在 `initImageTagsInWorker()` 里加 `imageTagsPidSet.size > 0` 的守卫 |
| **stderr 分离** | 仍与 stdout 走同一回调（实测该守护进程 stderr 全程为空） |
| **同步异常保护** | `ChildProcess.spawn()` 参数非法时会同步抛异常，而 worker 的 `onmessage` 只捕获 Promise 拒绝、不捕获同步异常 |

### 5.7 过程中发现并修复：ICC 名称的 NUL 填充

**不是集成改动**，是集成期间跑测试暴露出来的 app 缺陷，一并记录。

**现象**：`test_select.py` 偶发失败 ——

```
the ICC profile name in the status bar is wrong
(expected 'sRGB\x00\x00…\x00', got 'sRGB')
```

**根因**：`node_modules/icc/index.js` 对两种标签类型的处理不一致：

```js
// desc —— 不去 NUL
profile[...] = buffer.slice(tagOffset + 12, tagOffset + tagValueSize + 11).toString();

// text —— 去掉尾部 NUL
profile[...] = buffer.slice(...).toString().replace(/\0+$/, '');
```

ICC 的 `desc` 标签是「NUL 结尾的字符串 + 按 4 字节对齐的 NUL 填充」，`desc` 分支缺了 `text` 分支已有的那个 replace。
实测 `BlueFlag2021_*.jpg`：`description` 长度 44 = `sRGB` + **40 个 NUL**。

**为什么之前没暴露**：状态栏用 `.html()` 写入，**浏览器的 HTML 解析器会丢弃 NUL**
（实测 `textContent` 长度 4，字符码只有 s/R/G/B）。所以用户看到的一直是正常的 `sRGB`。
但这是隐式依赖 —— 存 DB / JSON 会带进 40 个 NUL，JS 侧 `===` 比较会失败。

**修复**（方案 B，改根因）：[js/nodeUtils.js](js/nodeUtils.js) 的 `readImageMeta()`：

```js
iccProfileName = profile.description.replace(/\0+$/, '');
```

用 `/$/` 而非 `/g`：实测 13 张带 NUL 的图**全部只有尾部 NUL，内部没有**，
且与 `icc` 包 `text` 分支的写法一致。

[test/pictures.py](test/pictures.py) 的 `icc_profile_name()` 同步加 `.rstrip('\x00')`，
否则 `verify_replication.py` 会报 13 处不符。

**验证**：

| 项 | 结果 |
|---|---|
| 13 张图 Python 侧 | 干净：`'sRGB'` / `'sRGB IEC61966-2.1'` |
| 全量 1571 张 | 仍含 NUL 的 = 0 |
| `verify_replication.py` | 1571 张核对通过，0 处不符 |
| 13 张逐张核对 DOM 状态栏 | 不符 0 张 |
| 完整测试套件 | 19 个全过 |

> 随机选图只有 0.8% 概率落到这 13 张，所以不能靠跑一次测试确认 —— 逐张核对过。

---

---

## 6. `imagetag` 表设计（已全部实现）

2026-12-07 确认的设计，存 MLImageTags 返回的 `tags` / `colors` JSON。

**已实现**：建表 + 一次性清理（`initImageTagsWorker` 里，spawn 之前，见 6.9）；
逐张「查表 → 没有就交给守护进程分析 → 落库」的循环（`generateImageTagStart`，见 6.10）。
**已验证**：正常跑、中途点 Refresh、中途退出 app 三条路径都干净（见 6.11）。

### 6.1 表结构

```sql
CREATE TABLE IF NOT EXISTS "imagetag" (
    "id"           INTEGER PRIMARY KEY AUTOINCREMENT,
    "hash"         varchar(1024) NOT NULL,
    "path"         varchar(1024) NOT NULL,
    "tags"         TEXT          NOT NULL,
    "colors"       TEXT          NOT NULL,
    "last_updated" INTEGER       NOT NULL
);
```

`hash` 实际是 32 位十六进制（md5），类型写成 `varchar(1024)` 是为了与 `path` 保持一致的宽松度
（SQLite 不强制长度）；要严格对齐可写 `varchar(32)`。

### 6.2 逐列说明

| 列 | 类型 | 内容 | 来源 |
|---|---|---|---|
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | 自增主键 | 与 `thumbnail` 一致 |
| `hash` | `varchar(1024) NOT NULL` | `fileObj.hash` = `md5(路径\|大小\|mtime)` | **与 `thumbnail` 表用的同一个值** |
| `path` | `varchar(1024) NOT NULL` | **原图**绝对路径 | —— |
| `tags` | `TEXT NOT NULL` | 工具返回的 `tags` 数组**原样** JSON | `JSON.stringify(reply.tags)` |
| `colors` | `TEXT NOT NULL` | 工具返回的 `colors` 数组**原样** JSON | `JSON.stringify(reply.colors)` |
| `last_updated` | `INTEGER NOT NULL` | 分析完成时刻，毫秒（`utils.getCurTimestamp()`） | **只在写入时设，读取不刷新** |

`tags` / `colors` 保留 `confidence` / `ratio`，不做精简：

```json
tags   -> [{"confidence":0.77901816,"tag":"outdoor"},{"confidence":0.7363283,"tag":"land"}, ...]
colors -> [{"color":"blue","ratio":0.93415505},{"color":"red","ratio":0.023574963}, ...]
```

工具输出的键是字母序，序列化后文本稳定（可 diff / checksum）。

### 6.3 索引

**目前不建任何索引**（2026-12-07 决定）。

`thumbnail` 表也没有索引，`WHERE path = ?` 是全表扫描 —— 1574 行量级下无差别。
将来若行数增长或查询变频繁，再考虑加索引。

> ⚠️ **不建唯一索引会约束写入方式**：见 6.4。

### 6.4 SQL 常量（沿用现有命名）

**已实现**（建表 + 清理）：

```js
const DB_CREATE_IMAGETAG_TABLE = 'CREATE TABLE IF NOT EXISTS "imagetag" (...)';
const DB_SELECT_ALL_THUMBNAIL_PATH = 'SELECT path FROM thumbnail';
const DB_SELECT_ALL_IMAGETAG = 'SELECT id, hash FROM imagetag';
const DB_DELETE_IMAGETAG_BY_ID = 'DELETE FROM imagetag WHERE id = ?';
```

写入相关（**已实现**）：

```js
const DB_SELECT_IMAGETAG_BY_HASH = 'SELECT * FROM imagetag WHERE hash = ?';
const DB_INSERT_IMAGETAG = 'INSERT INTO imagetag (hash, path, tags, colors, last_updated) ' +
    'VALUES (?, ?, ?, ?, ?)';
const DB_UPDATE_IMAGETAG_BY_ID = 'UPDATE imagetag SET hash = ?, tags = ?, colors = ?, ' +
    'last_updated = ? WHERE id = ?';
```

**没有建索引的语句** —— 见 6.3。

#### 查询按 `hash`，不按 `path`

`path` 只是补充信息（表结构不易修改，所以尽量把信息都存下来）。查询一律用 `hash`：

```sql
SELECT * FROM imagetag WHERE hash = ?
```

#### 写入方式：先查再决定 INSERT / UPDATE

因为**没有唯一索引**，不能用 upsert。实测（内存库）：

| 写法 | 无唯一索引时的结果 |
|---|---|
| `ON CONFLICT(path) DO UPDATE` | ❌ 报错 `ON CONFLICT clause does not match any PRIMARY KEY or UNIQUE constraint` |
| `INSERT OR REPLACE` | ❌ 不冲突，同一 path 插两次得到 **2 行** |

所以沿用 `thumbnail` 表 `updateImageThumbnailDb()` 的做法 —— 先查，有行就 `UPDATE`（按 `id`），
没行就 `INSERT`：

```js
imageDB.query(DB_SELECT_IMAGETAG_BY_HASH, [hash], (err, rows) => {
    if (rows.length == 0) {
        imageDB.exec(DB_INSERT_IMAGETAG, [hash, imagePath, tags, colors, now], cb);
    } else {
        imageDB.exec(DB_UPDATE_IMAGETAG_BY_ID,
            [hash, tags, colors, now, rows[0].id], cb);
    }
});
```

这样 `id` 稳定（`UPDATE` 原地改），语义仍是「一行一个原图」。

### 6.5 读写流程

```
扫描阶段（worker，已有）
  fileObj.hash = md5(path|size|mtime)

启动时（已实现）
  CREATE TABLE IF NOT EXISTS imagetag
  清理：删掉 hash 不在 thumbnail 表里的行

逐张处理（已实现，严格串行）
  selectImageTagDb(hash)
    ├─ 有行 -> replyImageTagFromDb()  直接回复，不调守护进程
    └─ 无行 / 查询出错 / 行读不出 -> callImageTagsProcess()
           writeLine('"<path>"') -> 守护进程分析
           replyImageTagFromProcess()
             ├─ 回复带 error -> {err}，循环继续
             ├─ 守护进程没了  -> {err, stopLoop}，renderer 停循环
             └─ 成功 -> updateImageTagDb() 落库 -> 回复 {tag: {...}}
```

落库（`updateImageTagDb`，无唯一索引所以先查再决定）
  SELECT * FROM imagetag WHERE hash = ?
    ├─ 无行 -> INSERT (hash, path, tags, colors, now)
    └─ 有行 -> UPDATE ... WHERE id = ?   （按查到的 id）
```

与缩略图流程的差别：缩略图靠「文件是否存在」判断复用，标签靠「DB 里的 hash 是否与当前一致」。
另外标签**没有「小图跳过」规则** —— 只要图片能读就该有标签（哪怕是空数组）。

### 6.6 存储量估算

用实测样本（`ReykjavikSkyline.jpg`，13 个 tag + 3 个 color）：

| 部分 | 字节 |
|---|---|
| `tags` JSON | ~560 |
| `colors` JSON | ~116 |
| **单行合计** | **~680** |

× 1574 张 ≈ **1.07 MB**，SQLite 无压力。

### 6.7 两个注意点

**① `path` 语义与 `thumbnail` 表不同**

| 表 | `path` 存的是 |
|---|---|
| `thumbnail` | **缩略图文件**路径（`<thumbDir>/<hash>.png`） |
| `imagetag` | **原图**路径 |

两列同名不同义，**不能互相 JOIN**；要关联得靠 `hash`（两表用的是同一个 `fileObj.hash`）。

**② DB 文件名会变成误称**

DB 文件仍叫 `thumbnail.sqlite`（已决定不改名），但它现在存两张表（`thumbnail` + `imagetag`）。
代码里的名字已经是 `imageDB` / `imageDBPath`，只有磁盘文件名还是旧的 —— 这是已知的、决定保留的状态。

### 6.8 确认过的决策

| 项 | 决定 |
|---|---|
| `hash` | 与 `thumbnail` 相同的 `md5(path\|size\|mtime)`，**不考虑改名失效** |
| 清理 | **暂不考虑**（无 `DELETE`） |
| `tags` / `colors` | **原样**存 JSON 数组，保留 `confidence` / `ratio` |
| `elapsedMs` | **不存** |
| 表名 | `imagetag` |
| 索引 | **不建**（`thumbnail` 表也没有，1574 行量级无差别） |
| 写入方式 | **先查再 INSERT / UPDATE**（无唯一索引，不能用 `ON CONFLICT` / `INSERT OR REPLACE`） |
| 查询键 | **按 `hash`**，`path` 只是补充信息 |
| 清理判据 | **用 `thumbnail` 表**（不是 `scanImageList`）—— 切走目录再切回时，thumbnail 与 imagetag 都不丢、不用重算 |
| 清理时机 | `initImageTagsWorker` 里、spawn 之前，一次性 |
| DB 文件名 | 不改名，仍是 `thumbnail.sqlite` |

### 6.9 2026-12-07 实现：建表与清理（已运行验证）

**函数**（`js/imageWorker.js`）：

| 函数 | 作用 |
|---|---|
| `createImageTagTable(callback)` | `CREATE TABLE IF NOT EXISTS imagetag` |
| `clearImageTagTable(callback)` | 读 thumbnail 的 path → 反解 hash 建 Set → 删掉 `imagetag` 中 hash 不在 Set 里的行 |
| `startImageTagsProcess(result)` | 查 binPath、补执行位、spawn、填 `result.pid` / `result.err` |
| `stopAllImageTagsProcess(options)` | 按 pid Set 杀守护进程（由 `stopAllImageTags` 改名） |

**`initImageTagsWorker` 的顺序**（create → clear → start 显式串在一个函数里）：

```
isMacOS 检查          -> 失败：回 err，不建表不清理不启动
createImageTagTable   -> 失败：回 err，不清理不启动
clearImageTagTable    -> 失败：只记日志，仍启动
startImageTagsProcess -> 填 result.binPath + result.pid / result.err
postMessage(result)   <- 统一在入口函数回，不在被调函数里
```

**hash 反解**：`path.basename(thumbRow.path, path.extname(thumbRow.path))` —— 扩展名从路径本身取，
不依赖 `imageThumbFormat` 配置（格式若改了也不失效）。实测 1574 行全部反解为 32 位小写十六进制。

**清理语义**：imagetag 的生命周期绑定 thumbnail。临时切到别的目录再切回，thumbnail 与 imagetag
都还在、不用重算；thumbnail 行过期被 `clearImageThumbnail` 删掉后，下次启动清掉对应的 imagetag 行。

**小图**：`thumbnail` 表不收小图，所以小图的 imagetag 行会被清掉、下次重算 —— 按决定先不处理。

**测试覆盖**（`test/test_startup.py`，2026-12-07 加）：

| 用例 | 阶段 | 验证 |
|---|---|---|
| `the image tags daemon is started` | `case`（运行期间） | 日志有 `onInitImageTags, success`；该 pid 的进程活着、命令行含 `MLImageTags` 且带 ` -d` |
| `the image tags daemon exits with the app` | **`finalize`**（所有用例之后、app 仍运行） | 先确认守护进程活着，再**只对主进程发 SIGTERM**（不发 `killpg`），等它自己退出；断言全部消失 |
| `the imagetag table has the designed shape` | `post` | 表存在；6 列的名称/类型/NOT NULL 与设计一致；无索引 |
| `every imagetag row still has a thumbnail` | `post` | 每行 hash 都能在 `thumbnail` 表里找到（表为空时恒真，落库后才是对清理的真正检查） |

两个守护进程用例都**仅 macOS**（非 macOS 走 skip）。pid 取自 app 日志
（`onInitImageTags, success` 减去 `onImageTagsExited`），不用 `pgrep`，避免误匹配。

**为什么需要新的 `finalize` 阶段**：要测「守护进程会不会随 app 退出」，就不能用 `killpg`
—— 它会连带杀掉同组的守护进程，测出来的是 `killpg` 的效果。`finalize` 用
`stop_app_normally()` 只杀主进程，守护进程必须自己走（靠 stdin EOF）。
它跑在所有 `case` 之后、`with app:` 块之内；`post` 阶段 app 已被 `killpg` 杀过，测不了这个。

失败时若有残留守护进程，用例会先 SIGKILL 清掉再断言 —— 避免一次失败的运行泄漏进程。

**运行验证**（2026-12-07 17:09）：

| 项 | 运行前 | 运行后 |
|---|---|---|
| 表 | `sqlite_sequence`, `thumbnail` | `imagetag`, `sqlite_sequence`, `thumbnail` |
| `thumbnail` 行数 | 1574 | 1574 |
| `imagetag` | 不存在 | 已创建，**0 行** |
| 索引 | 无 | 无 ✅ |
| 测试套件 | — | 19 个全过 |

`imagetag` 表结构与 6.1 一致（6 列）。**清理逻辑本身尚未被真正验证** —— 表刚建是空的，
读到 0 行所以删了 0 行；要验证得先往表里塞数据（写入逻辑还没实现）。

---

### 6.10 2026-12-08 实现：逐张查表、分析、落库

**触发点**：`onInitImageTags` 成功分支末尾（守护进程起来之后）。

**renderer**（`js/renderer.js`，照缩略图循环的骨架）：

```js
generateImageTagStart()   // curGenTagIndex = 0 → generateImageTagInWorker()
generateImageTagNext()    // 负数 return（哨兵）→ 递增 → InWorker()
async generateImageTagInWorker()  // 哨兵 / 结束判断 / 发一条 generateImageTag
```

**严格串行** —— 一张做完（`onGenerateImageTag` 回调里）才发下一张。
**不区分小图** —— 标签没有缩略图那条「小图跳过」的规则。
**结束时只打日志**：`finished, imageCount=[%d], foundTagCount=[%d], genTagDuration=%dms`。

**worker**（`js/imageWorker.js`）：`generateImageTag(options)` 先查表，没有就交给守护进程：

| 情况 | `result` |
|---|---|
| 表里有行 | `{tag: {hash, tags[], colors[]}}` —— **不调守护进程** |
| 无行 / 查询出错 / 行读不出 | 交给守护进程 → 落库 → `{tag: {...}}`（同形状） |
| 单张分析失败（回复带 `error`） | `{err}` —— 循环继续下一张 |
| **守护进程没了** | `{err, stopLoop: true}` —— renderer 停止循环 |

**`null` 与空数组是两回事**：`tags: []` 是「分析了但没标签」，无行则会去分析。
所以 `result.tag === null` 实际不会出现。

#### 五个函数，两组

| 函数 | 组 | 职责 |
|---|---|---|
| `selectImageTagDb(imageHash, cb)` | DB | 只查，`cb(err, row)`，无行时 `row` 为 `null` |
| `updateImageTagDb(hash, path, tagsJson, colorsJson, cb)` | DB | 先查再 INSERT / UPDATE，存**原始 JSON** |
| `replyImageTagFromDb(result, hash, row)` | DB | 从行构造 `result.tag` 并回消息；**返回 `false` 表示行读不出** |
| `callImageTagsProcess(result, hash, path)` | process | 占用单槽位并发请求给守护进程 |
| `replyImageTagFromProcess(reply)` | process | 处理回复、落库、回消息 |

`generateImageTag` **只做编排，不嵌套内部闭包** —— 三种「需要调守护进程」的情况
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

`result` 对象交给 reply 函数自己处理（包括 `postMessage`），`callImageTagsProcess` 不收 callback。

#### 单槽位等回复

守护进程的回复**不带请求 id**，所以同一时刻只能有一张图在飞：

```js
let pendingImageTagResult = null;   // { result, imageHash, imageSrcPath }
```

- `callImageTagsProcess` 占用它并发请求；已有占用时返回 `busy` 错误（严格串行下不会发生）
- 守护进程的**回复回调**与**退出回调**都直接调 `replyImageTagFromProcess(reply)`，
  它读状态、清槽位、处理回复 —— 两个回调都不用自己判断有没有 pending

#### 存原始 JSON，返回简化版

| 用途 | 内容 |
|---|---|
| **落库** | `JSON.stringify(parsed.tags)` —— **原始**，含 `confidence` / `ratio` |
| **返回 renderer** | `parsed.tags.map(item => item.tag)` —— 只要名字数组 |

简化后丢失置信度与占比；数组仍保持降序。要恢复只需改读取逻辑，不用改表。

#### 落库失败不影响结果

`updateImageTagDb` 失败时**只记日志**，仍然把守护进程算出的标签返回给 renderer ——
标签已经算出来了，不该因为缓存写不进去而丢弃；下次启动重算即可。

#### 停止循环：守护进程没了

退出回调主动失败 pending（否则 renderer 会永久等一个永不到来的回复）：

```js
replyImageTagFromProcess({ 'daemonGone': true, 'code': code });
```

→ `result.err` + `result.stopLoop = true` → renderer 把索引置成 `LOOP_STOPPED_INDEX`，
再照常调 `Next()` 由哨兵拦住。**不挂住、不再问下去。**

#### 标签可用于过滤（2026-12-08）

`fileObj.tags` / `fileObj.colors` 挂上之后，`filterImageBlock` 的匹配目标从「只有相对路径」
扩展为三个来源（详见 `Wallpicker.md` 4.6）：

| 维度 | 语义 |
|---|---|
| **词内** | **OR** —— 一个词在 path / 任一 tag / 任一 color 里出现即命中 |
| **词间** | **AND** —— 保持不变 |
| 匹配方式 | 子串 `includes`，全部转小写 |

所以 `outdoor blue` 能匹配「tags 有 outdoor、colors 有 blue」的图。

**已知局限（按决定暂不处理）**：

1. **性能** —— `getFileObjectByImagePath` 是线性扫描，1571 block × 1571 fileObj ≈ 247 万次比较
2. **标签后到** —— `renderImageList` 时还没有标签，渲染期只按 path 匹配；标签算出来后不会自动重新过滤

#### 断点续做

每张图算完就落库，所以**进度跨运行累积**：

| 场景 | 行为 |
|---|---|
| 再次启动 | 已有的行被 `selectImageTagDb` 命中 → 不调守护进程（实测 1571 次查询 ~180ms） |
| 中途退出 app | 已写的行留下；守护进程因 stdin EOF 自己退出；无半行写入（better-sqlite3 同步） |
| 中途点 Refresh | `stopAll` 杀旧守护进程 → 旧循环 `stopLoop` 停 → 新一轮重新开始 |
| 图片内容变了 | hash 变 → 旧行在 `clearImageTagTable` 被清 → 重新分析 |

**小图的代价**：`thumbnail` 表不收小图，所以小图的 imagetag 行每轮启动都会被
`clearImageTagTable` 清掉并重算。按决定暂不处理（当前图片库小图数量为 0）。

### 6.11 2026-12-08 验证：三条路径都干净

实测（探针脚本，已删除）：

| 场景 | 守护进程 | 数据 | 循环 |
|---|---|---|---|
| 正常跑 | 1 个 | 累积（25 → 82 → 114 行，分多次运行） | 完成 |
| **中途点 Refresh** | 旧的被杀，新的起来 | 无损 | 旧的 `stop loop` 停，新的继续 |
| **中途退出 app** | 自己走掉（stdin EOF） | 无半行写入，行数不回退 | 下次续做 |

数据层检查（114 行时）：hash / path 重复 0 / 0、非合法 JSON 0、
`last_updated` 为 0 的 0、hash 全在 `thumbnail` 表里（114 / 114）。
`tags` 为空数组的行 19 条 —— 「分析了但没标签」与「无行」区分正确。

## 7. 待决问题

集成前需要先定下来的几件事：

1. **结果存哪儿** —— 缩略图数据库加表？独立 JSON 文件？还是与缩略图同目录放一个 `.tags.json`？
   （守护进程已在启动时拉起，接下来就是发请求与落盘）
2. **何时算** —— 启动时全量算？后台增量？只在用户点某张图时算？
3. **失效判定** —— 用图片的什么属性当键？（mtime？size？还是工具输出的 checksum？）
4. **与 app 的格式范围如何对齐** —— app 只扫 `jpg/jpeg/png`，但工具能读更多
5. **过滤框怎么用标签** —— 现有的 `onFilter` 只匹配相对路径（见 `Wallpicker.md` 4.6 节），
   标签能不能参与过滤？匹配的是路径还是标签？
6. **状态栏要不要显示** —— 现在状态栏显示尺寸/大小/ICC/路径（见 `Wallpicker.md` 4.7 节）
7. **非 macOS 怎么办** —— 直接不集成，还是留个可替换的接口？
8. ~~**要不要改 `ChildProcessHelper`**~~ —— 已解决：加了 stdin 写入、按行切分、`pid()`（见 5.5）。
   **剩下的**是：调用方要不要自己做 stderr 分离（目前 stderr 与 stdout 仍走同一个回调，
   对 MLImageTags 不成问题）
9. **守护进程的停止与幂等** —— 已解决基本场景：`stopAllImageTags`（传 pid Set，按 pid SIGKILL，
   不回结果；进程退出时由 worker 回 `imageTagsExited` 让 renderer 清 Set）已接线到 `loadImageDir()`，
   重新扫描时先停掉上一轮的守护进程。**剩下的**是重叠扫描的极端场景（见 5.6「完全幂等」）

---

## 8. 变更记录

| 日期 | 内容 |
|---|---|
| 2026-12-07 | 初稿：记录工具的使用方式与集成思路，尚未集成 |
| 2026-12-07 | 补充 `js/childProcessHelper.js` 的可行性评估：3 个坑、绕行办法与集成建议（5.2–5.4） |
| 2026-12-07 | `js/childProcessHelper.js` 增加 stdin 支持（`write` / `writeLine` / `closeStdin` / `run` 的第三个参数），坑 2、坑 3 随之解决（5.5） |
| 2026-12-07 | review 发现并修复 4 个缺陷（stdin EPIPE 崩溃、UTF-8 跨 chunk 损坏、末行丢失、行回调异常隔离）；约定 public / private 方法分区摆放（5.5） |
| 2026-12-07 | 接入启动环节：renderer 触发、worker 启动 `-d` 守护进程，返回 `{binPath, pid}` 或 `err`；路径解析移到 worker；新增 `ChildProcessHelper.pid()`（5.6） |
| 2026-12-07 | 顺带修复 ICC 名称的 NUL 填充（`icc` 包 `desc` 分支的疏漏），`pictures.py` 同步（5.7） |
| 2026-12-07 | 进程管理：renderer 用 `Set` 记 pid、worker 用 `Map` 记 pid → helper；新增 `stopAllImageTags`（不回结果）与 `imageTagsExited`（W→R）两条消息；`stopAll` 暂不接线（5.6） |
| 2026-12-07 | `stopAllImageTagsInWorker()` 接线到 `loadImageDir()`（扫描前），保证基本的幂等；`onImageTagsExited` 补日志（5.6） |
| 2026-12-07 | 分析后决定**不在 app 退出时调用 `stopAll`**：正常退出已由 stdin EOF 覆盖，SIGKILL 场景下钩子跑不了；实测了 4 条退出路径（5.6） |
| 2026-12-07 | `chmod a+x` 保护抽成 `nodeUtils.fixExecutableMode()`（仅非 Windows 执行），worker 调用并记日志；日志统一为「短参数在前、path 在后」（5.6） |
| 2026-12-07 | 打包脚本 `EXEC_FIX_PATHS` 加入 `./assets/bin/MLImageTags`（5.6） |
| 2026-12-07 | `initImageTagsWorker` 实现建表 + 一次性清理（判据用 thumbnail 表），已运行验证：`imagetag` 表建成、0 行（6.9） |
| 2026-12-07 | 新增 `Suite.finalize` 阶段与 `stop_app_normally()`（只杀主进程）；加 4 个用例覆盖守护进程启动/随 app 退出、`imagetag` 表结构与不变式，23 个用例全过（6.9） |
| 2026-12-08 | 实现逐张查询标签的循环（`generateImageTagStart` / worker 的 `generateImageTag`）：按 hash 查、读取时简化、parse 失败当无行；两条链的哨兵都加 `Next()` 入口保护（6.10） |
| 2026-12-08 | `generateImageTag` 改为「查表 → 无行则交给守护进程分析 → 落库」；拆成 5 个平级函数（DB 组 / process 组），单槽位 `pendingImageTagResult` 等回复；守护进程没了返回 `stopLoop` 让 renderer 停循环；`stopLoop` 走哨兵、`-100` 统一为 `LOOP_STOPPED_INDEX`（6.10） |
| 2026-12-08 | 验证三条路径：正常跑 / 中途 Refresh / 中途退出，均无残留守护进程、无半行写入、行数不回退（6.11） |
| 2026-12-08 | 过滤框支持 tags / colors：词内 OR、词间 AND；实测 7 项与数据库独立算出的期望值一致（6.10） |
| 2026-12-07 | 确认 `imagetag` 表设计（id / hash / path / tags / colors / last_updated，不建索引，先查再 INSERT/UPDATE，不清理），记录待实现（6） |
