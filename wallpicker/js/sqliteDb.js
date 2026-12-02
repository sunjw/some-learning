const betterSqlite3 = require('better-sqlite3');

const utils = require('./utils');

class SqliteDb {

    constructor(dbPath, readonly = false, printSql = false) {
        this.dbPath = dbPath;
        this.db = null;
        this.readonly = readonly;
        this.printSql = printSql;
    }

    open() {
        if (this.db) {
            return;
        }

        utils.log('SqliteDb.open, dbPath=[%s], readonly=%s', this.dbPath, this.readonly);
        this.db = new betterSqlite3(this.dbPath, {
            readonly: this.readonly
        });
    }

    close() {
        if (!this.db) {
            return;
        }

        utils.log('SqliteDb.close');
        this.db.close();
        this.db = null;
    }

    prepare(sql) {
        let stmt = this.db.prepare(sql);
        return stmt;
    }

    query(sql, params, callback) {
        if (!this.db) {
            callback(new Error('No db opened.'), []);
            return;
        }

        if (this.printSql) {
            utils.log('SqliteDb.query:\n[' + sql + ']\n@[' + params + ']');
        }
        try {
            let stmt = this.prepare(sql);
            // better-sqlite3 v13 builds rows with Function(), which the renderer
            // CSP blocks. Read raw arrays and assemble the row objects here.
            let columns = stmt.columns().map((column) => column.name);
            let rawRows = stmt.raw().all(params);
            let rows = [];
            for (let rawRow of rawRows) {
                let row = {};
                for (let i = 0; i < columns.length; ++i) {
                    row[columns[i]] = rawRow[i];
                }
                rows.push(row);
            }
            callback(null, rows);
        } catch (err) {
            callback(err);
        }
    }

    exec(sql, params, callback) {
        if (!this.db) {
            callback(new Error('No db opened.'), []);
            return;
        }

        if (this.printSql) {
            utils.log('SqliteDb.exec:\n[' + sql + ']\n@[' + params + ']');
        }
        try {
            let stmt = this.prepare(sql);
            let info = stmt.run(params);
            callback(null, info);
        } catch (err) {
            callback(err);
        }
    }
}

// exports
module.exports = SqliteDb;
