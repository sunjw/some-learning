const Utils = require('./utils.js');
const ChildProcess = require('child_process');
const StringDecoder = require('string_decoder').StringDecoder;

class ChildProcessHelper {
    constructor(cmd, args) {
        this.cmd = cmd;
        this.args = args;
        this.childProcess = 0;
    }

    /**
     * Run the command asynchronously.
     *
     * @param {function} onStdOutCallback Called with (helper, data) for every
     *        chunk the child writes to stdout or stderr.
     * @param {function} onExitCallback Optional. Called with
     *        (helper, code, err) when the child is gone.
     * @param {function} onLineCallback Optional. Called with (helper, line)
     *        for every complete line the child writes to stdout. A line ends
     *        at a newline; a chunk may hold several lines or only a part of
     *        one, so the output is buffered until a line is complete.
     *
     *        Only stdout is split into lines. stderr keeps going to
     *        onStdOutCallback, exactly as before.
     *
     *        The line does not include the newline itself. A last line that
     *        has no newline at the end is delivered when the child closes.
     */
    run(onStdOutCallback, onExitCallback = 0, onLineCallback = 0) {
        this.childProcess = ChildProcess.spawn(this.cmd, this.args);
        let errToCallback = 0;

        // The tail of a line that was cut off by a chunk boundary. It is
        // kept until the rest of the line arrives.
        let lineBuffer = '';
        // A chunk boundary may fall inside a multi-byte character, so the
        // bytes are decoded through a decoder that keeps the incomplete
        // sequence for the next chunk. Decoding every chunk on its own
        // would turn the split character into replacement characters.
        let lineDecoder = new StringDecoder('utf8');

        this.childProcess.stdout.on('data', (data) => {
            onStdOutCallback(this, data);

            if (onLineCallback != 0) {
                lineBuffer += lineDecoder.write(data);
                let index = lineBuffer.indexOf('\n');
                while (index >= 0) {
                    let line = lineBuffer.slice(0, index);
                    lineBuffer = lineBuffer.slice(index + 1);
                    if (line.length > 0) {
                        this._callOnLine(onLineCallback, line);
                    }
                    index = lineBuffer.indexOf('\n');
                }
            }
        });

        this.childProcess.stderr.on('data', (data) => {
            onStdOutCallback(this, data);
        });

        // A write that was accepted while the child was alive fails as soon
        // as the child is gone. The failure arrives as an 'error' event on
        // stdin, and an 'error' event nobody listens to takes the whole
        // process down. So it is listened to, and only logged.
        this.childProcess.stdin.on('error', (err) => {
            Utils.log('Async [' + this.cmd + ' ' + (this.args.join(' ')) + '] stdin error: ' + err);
        });

        this.childProcess.on('error', (err) => {
            // error happened before close
            errToCallback = err;
            Utils.log('Async [' + this.cmd + ' ' + (this.args.join(' ')) + '] exited with error: ' + err);
        });

        this.childProcess.on('close', (code) => {
            Utils.log('Async [' + this.cmd + ' ' + (this.args.join(' ')) + '] exited with code: ' + code);
            if (onLineCallback != 0 && lineBuffer.length > 0) {
                // The child ended without a newline, so the last line was
                // never delivered.
                let lastLine = lineBuffer + lineDecoder.end();
                lineBuffer = '';
                if (lastLine.length > 0) {
                    this._callOnLine(onLineCallback, lastLine);
                }
            }
            if (onExitCallback != 0) {
                onExitCallback(this, code, errToCallback);
            }
        });
    }

    /**
     * Write raw data to the child's standard input.
     *
     * @return {boolean} True when the data was accepted by the stream, false
     *         when the stream is gone or its buffer is full. A false return
     *         does not always mean the data was lost: it also means the
     *         stream is applying back pressure and the data is queued.
     */
    write(data) {
        if (!this._stdinWritable()) {
            return false;
        }
        return this.childProcess.stdin.write(data);
    }

    /**
     * Write one line to the child's standard input.
     *
     * The newline is appended, so the child gets exactly one line. Use this
     * for a child that reads its input line by line.
     *
     * @return {boolean} Same as write().
     */
    writeLine(text) {
        return this.write(text + '\n');
    }

    /**
     * Close the child's standard input.
     *
     * The child sees the end of the input and may shut down on its own.
     */
    closeStdin() {
        if (!this._stdinWritable()) {
            return;
        }
        try {
            this.childProcess.stdin.end();
        } catch (err) {
            Utils.log('closeStdin, error: ' + err);
        }
    }

    /**
     * The process id of the child.
     *
     * @return {number} The pid, or -1 when the child was never started or
     *         when the spawn failed - a spawn that fails leaves no pid
     *         behind, so this is the way to tell it failed. A pid is never
     *         negative, so -1 cannot be mistaken for a real one.
     */
    pid() {
        if (!this.childProcess || this.childProcess === 0) {
            return -1;
        }
        let childPid = this.childProcess.pid;
        if (!childPid) {
            return -1;
        }
        return childPid;
    }

    stop() {
        if (this.childProcess != 0) {
            this.childProcess.kill('SIGKILL');
        }
    }

    runSync() {
        const childCmdResult = ChildProcess.spawnSync(this.cmd, this.args);
        Utils.log('Sync [' + this.cmd + ' ' + (this.args.join(' ')) + '] exited with code: ' + childCmdResult.status);
        let retCmdResult = {};
        retCmdResult.child = this;
        retCmdResult.exitCode = childCmdResult.status;
        retCmdResult.err = 0;
        if (childCmdResult.error !== undefined) {
            retCmdResult.err = childCmdResult.error;
        }
        retCmdResult.stdout = childCmdResult.stdout.toString();
        retCmdResult.stderr = childCmdResult.stderr.toString();
        return retCmdResult;
    }

    /**
     * Whether the child's standard input can still be written to.
     */
    _stdinWritable() {
        if (!this.childProcess || this.childProcess === 0) {
            return false;
        }
        let stdin = this.childProcess.stdin;
        if (!stdin || stdin.destroyed || !stdin.writable) {
            return false;
        }
        return true;
    }

    /**
     * Hand one line to the line callback.
     *
     * A callback that throws must not break the stream: the lines that
     * follow still have to be delivered, and the raw chunk callback has
     * already run for this chunk.
     */
    _callOnLine(onLineCallback, line) {
        try {
            onLineCallback(this, line);
        } catch (err) {
            Utils.log('onLineCallback, error: ' + err);
        }
    }
}

// exports
exports.ChildProcessHelper = ChildProcessHelper;
