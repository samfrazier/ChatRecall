// SPDX-License-Identifier: AGPL-3.0-only
//! `chatrecall._core`: the Rust core as a Python module.
//!
//! [`Connection`] stands in for `sqlite3.Connection`, covering the part of its API ChatRecall uses, so the
//! Python code keeps its SQL while every connection goes through the core's bundled SQLite. Errors are
//! raised as the `sqlite3` module's own exception classes, so `except sqlite3.IntegrityError` still works.

mod archive;
mod datafolder;
mod files;
mod memory;
mod models;
mod search;
mod settings;
mod tools;

use std::sync::{Arc, Mutex};

use chatrecall_core::database;
use chatrecall_core::rusqlite::{
    self, ErrorCode,
    types::{Type, Value, ValueRef},
};
use pyo3::create_exception;
use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyByteArray, PyBytes, PyDict, PyFloat, PyInt, PyList, PyMemoryView, PySlice, PyString,
    PyTuple,
};

create_exception!(
    _core,
    DatabaseError,
    PyRuntimeError,
    "The archive can't be opened as it is."
);

// ---------------------------------------------------------------------------------------------- errors
fn sqlite_error(py: Python<'_>, class: &str, message: String) -> PyErr {
    match py.import("sqlite3").and_then(|m| m.getattr(class)) {
        Ok(cls) => PyErr::from_value(
            cls.call1((message,))
                .unwrap_or_else(|e| e.into_value(py).into_bound(py).into_any()),
        ),
        Err(e) => e,
    }
}

pub(crate) fn to_py_err(py: Python<'_>, e: rusqlite::Error) -> PyErr {
    use rusqlite::Error as E;
    match e {
        E::SqliteFailure(f, msg) => {
            let class = match f.code {
                ErrorCode::ConstraintViolation => "IntegrityError",
                ErrorCode::ApiMisuse => "ProgrammingError",
                ErrorCode::InternalMalfunction => "InternalError",
                ErrorCode::NotADatabase | ErrorCode::DatabaseCorrupt => "DatabaseError",
                _ => "OperationalError",
            };
            sqlite_error(py, class, msg.unwrap_or_else(|| f.to_string()))
        }
        E::MultipleStatement => sqlite_error(
            py,
            "ProgrammingError",
            "You can only execute one statement at a time.".into(),
        ),
        E::InvalidParameterCount(given, wanted) => sqlite_error(
            py,
            "ProgrammingError",
            format!(
                "Incorrect number of bindings supplied. The current statement uses {wanted}, and there are {given} supplied."
            ),
        ),
        E::InvalidParameterName(name) => sqlite_error(
            py,
            "ProgrammingError",
            format!("You did not supply a value for binding parameter {name}."),
        ),
        E::Utf8Error(..) | E::FromSqlConversionFailure(..) => {
            sqlite_error(py, "OperationalError", "Could not decode to UTF-8".into())
        }
        other => sqlite_error(py, "OperationalError", other.to_string()),
    }
}

fn core_err(py: Python<'_>, e: database::Error) -> PyErr {
    match e {
        database::Error::Sqlite(e) => to_py_err(py, e),
        other => DatabaseError::new_err(other.to_string()),
    }
}

fn closed(py: Python<'_>) -> PyErr {
    sqlite_error(
        py,
        "ProgrammingError",
        "Cannot operate on a closed database.".into(),
    )
}

// ---------------------------------------------------------------------------------------------- values
fn to_value(py: Python<'_>, obj: &Bound<'_, PyAny>, index: usize) -> PyResult<Value> {
    if obj.is_none() {
        Ok(Value::Null)
    } else if obj.is_instance_of::<PyBool>() {
        Ok(Value::Integer(obj.extract::<bool>()? as i64))
    } else if obj.is_instance_of::<PyInt>() {
        obj.extract::<i64>().map(Value::Integer).map_err(|_| {
            pyo3::exceptions::PyOverflowError::new_err(
                "Python int too large to convert to SQLite INTEGER",
            )
        })
    } else if obj.is_instance_of::<PyFloat>() {
        Ok(Value::Real(obj.extract()?))
    } else if obj.is_instance_of::<PyString>() {
        Ok(Value::Text(obj.extract()?))
    } else if obj.is_instance_of::<PyBytes>()
        || obj.is_instance_of::<PyByteArray>()
        || obj.is_instance_of::<PyMemoryView>()
    {
        Ok(Value::Blob(
            py.import("builtins")?
                .getattr("bytes")?
                .call1((obj,))?
                .extract()?,
        ))
    } else {
        let type_name = obj.get_type().name()?;
        Err(sqlite_error(
            py,
            "ProgrammingError",
            format!("Error binding parameter {index}: type '{type_name}' is not supported"),
        ))
    }
}

enum Params {
    Positional(Vec<Value>),
    Named(Vec<(String, Value)>),
}

fn to_params(py: Python<'_>, params: Option<&Bound<'_, PyAny>>) -> PyResult<Params> {
    let Some(params) = params.filter(|p| !p.is_none()) else {
        return Ok(Params::Positional(Vec::new()));
    };
    if let Ok(d) = params.cast::<PyDict>() {
        let mut out = Vec::new();
        for (k, v) in d.iter() {
            let name: String = k.extract()?;
            out.push((format!(":{name}"), to_value(py, &v, 0)?));
        }
        return Ok(Params::Named(out));
    }
    if params.is_instance_of::<PyString>() || params.is_instance_of::<PyBytes>() {
        return Err(sqlite_error(
            py,
            "ProgrammingError",
            "parameters are of unsupported type".into(),
        ));
    }
    let mut out = Vec::new();
    for (i, item) in params.try_iter()?.enumerate() {
        out.push(to_value(py, &item?, i + 1)?);
    }
    Ok(Params::Positional(out))
}

fn value_to_py(py: Python<'_>, v: Value) -> PyResult<Py<PyAny>> {
    Ok(match v {
        Value::Null => py.None(),
        Value::Integer(i) => i.into_pyobject(py)?.into_any().unbind(),
        Value::Real(f) => f.into_pyobject(py)?.into_any().unbind(),
        Value::Text(s) => s.into_pyobject(py)?.into_any().unbind(),
        Value::Blob(b) => PyBytes::new(py, &b).into_any().unbind(),
    })
}

// ---------------------------------------------------------------------------------------------- rows
/// One result row: by position (`row[0]`), by column name, case-insensitively (`row["title"]`), and as
/// a mapping (`row.keys()`, `dict(row)`), like `sqlite3.Row`.
#[pyclass(module = "chatrecall._core", frozen)]
pub struct Row {
    names: Arc<Vec<String>>,
    values: Vec<Py<PyAny>>,
}

impl Row {
    pub(crate) fn new(names: Arc<Vec<String>>, values: Vec<Py<PyAny>>) -> Self {
        Row { names, values }
    }
}

#[pymethods]
impl Row {
    fn keys(&self) -> Vec<String> {
        self.names.as_ref().clone()
    }

    fn __len__(&self) -> usize {
        self.values.len()
    }

    fn __getitem__(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
        if let Ok(name) = key.extract::<String>() {
            return self
                .names
                .iter()
                .position(|n| n.eq_ignore_ascii_case(&name))
                .map(|i| self.values[i].clone_ref(py))
                .ok_or_else(|| PyIndexError::new_err("No item with that key"));
        }
        if let Ok(slice) = key.cast::<PySlice>() {
            let tuple = PyTuple::new(py, self.values.iter().map(|v| v.clone_ref(py)))?;
            return Ok(tuple.as_any().get_item(slice)?.unbind());
        }
        let index: isize = key
            .extract()
            .map_err(|_| PyTypeError::new_err("Row indices must be integers or strings"))?;
        let len = self.values.len() as isize;
        let i = if index < 0 { index + len } else { index };
        if i < 0 || i >= len {
            return Err(PyIndexError::new_err("Index out of range"));
        }
        Ok(self.values[i as usize].clone_ref(py))
    }

    fn __iter__(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        let tuple = PyTuple::new(py, self.values.iter().map(|v| v.clone_ref(py)))?;
        Ok(tuple.try_iter()?.into_any().unbind())
    }

    fn __eq__(&self, py: Python<'_>, other: &Bound<'_, PyAny>) -> PyResult<bool> {
        let Ok(other) = other.cast::<Row>() else {
            return Ok(false);
        };
        let other = other.get();
        if self.names != other.names && self.names.as_ref() != other.names.as_ref() {
            return Ok(false);
        }
        let a = PyTuple::new(py, self.values.iter().map(|v| v.clone_ref(py)))?;
        let b = PyTuple::new(py, other.values.iter().map(|v| v.clone_ref(py)))?;
        a.eq(b)
    }

    fn __hash__(&self, py: Python<'_>) -> PyResult<isize> {
        let names = PyTuple::new(py, self.names.iter())?.hash()?;
        let values = PyTuple::new(py, self.values.iter().map(|v| v.clone_ref(py)))?.hash()?;
        Ok(names ^ values)
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let mut parts = Vec::new();
        for (n, v) in self.names.iter().zip(&self.values) {
            parts.push(format!("{n}={}", v.bind(py).repr()?));
        }
        Ok(format!("<Row {}>", parts.join(", ")))
    }
}

// ---------------------------------------------------------------------------------------------- cursor
/// The result of `Connection.execute`. Rows are read when the statement runs (ChatRecall's queries are
/// small), so the connection is free again at once.
#[pyclass(module = "chatrecall._core")]
pub struct Cursor {
    rows: Vec<Py<Row>>,
    next: usize,
    #[pyo3(get)]
    rowcount: i64,
    #[pyo3(get)]
    lastrowid: Option<i64>,
    #[pyo3(get)]
    description: Option<Py<PyTuple>>,
}

#[pymethods]
impl Cursor {
    fn fetchone(&mut self, py: Python<'_>) -> Option<Py<Row>> {
        let row = self.rows.get(self.next).map(|r| r.clone_ref(py));
        if row.is_some() {
            self.next += 1;
        }
        row
    }

    #[pyo3(signature = (size = 1))]
    fn fetchmany(&mut self, py: Python<'_>, size: usize) -> Vec<Py<Row>> {
        let end = (self.next + size).min(self.rows.len());
        let out = self.rows[self.next..end]
            .iter()
            .map(|r| r.clone_ref(py))
            .collect();
        self.next = end;
        out
    }

    fn fetchall(&mut self, py: Python<'_>) -> Vec<Py<Row>> {
        let out = self.rows[self.next..]
            .iter()
            .map(|r| r.clone_ref(py))
            .collect();
        self.next = self.rows.len();
        out
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__(&mut self, py: Python<'_>) -> Option<Py<Row>> {
        self.fetchone(py)
    }

    fn close(&mut self) {
        self.rows.clear();
        self.next = 0;
    }
}

// ---------------------------------------------------------------------------------------------- connection
struct Ran {
    names: Vec<String>,
    rows: Vec<Vec<Value>>,
    rowcount: i64,
    lastrowid: Option<i64>,
}

fn run(conn: &rusqlite::Connection, sql: &str, params: Params) -> rusqlite::Result<Ran> {
    let mut stmt = conn.prepare_cached(sql)?;
    match &params {
        Params::Positional(values) => {
            let wanted = stmt.parameter_count();
            if values.len() != wanted {
                return Err(rusqlite::Error::InvalidParameterCount(values.len(), wanted));
            }
            for (i, v) in values.iter().enumerate() {
                stmt.raw_bind_parameter(i + 1, v)?;
            }
        }
        Params::Named(values) => {
            for (name, v) in values {
                if let Some(i) = stmt.parameter_index(name)? {
                    stmt.raw_bind_parameter(i, v)?;
                }
            }
        }
    }
    let names: Vec<String> = stmt.column_names().map(|s| s.to_string()).collect();
    let width = names.len();
    let readonly = stmt.readonly();
    let mut rows = Vec::new();
    {
        let mut it = stmt.raw_query();
        while let Some(row) = it.next()? {
            let mut values = Vec::with_capacity(width);
            for i in 0..width {
                values.push(match row.get_ref(i)? {
                    ValueRef::Null => Value::Null,
                    ValueRef::Integer(n) => Value::Integer(n),
                    ValueRef::Real(f) => Value::Real(f),
                    ValueRef::Text(t) => Value::Text(
                        std::str::from_utf8(t)
                            .map_err(|e| {
                                rusqlite::Error::FromSqlConversionFailure(
                                    i,
                                    Type::Text,
                                    Box::new(e),
                                )
                            })?
                            .to_owned(),
                    ),
                    ValueRef::Blob(b) => Value::Blob(b.to_vec()),
                });
            }
            rows.push(values);
        }
    }
    // Like sqlite3: rowcount counts changed rows for INSERT/UPDATE/DELETE/REPLACE and is -1 otherwise;
    // lastrowid is set by INSERT/REPLACE.
    let first = sql
        .split_whitespace()
        .next()
        .unwrap_or("")
        .to_ascii_uppercase();
    let dml = matches!(first.as_str(), "INSERT" | "UPDATE" | "DELETE" | "REPLACE");
    let rowcount = if dml && !readonly {
        conn.changes() as i64
    } else {
        -1
    };
    let lastrowid =
        matches!(first.as_str(), "INSERT" | "REPLACE").then(|| conn.last_insert_rowid());
    Ok(Ran {
        names,
        rows,
        rowcount,
        lastrowid,
    })
}

/// A connection to the archive, through the core's own SQLite. Stands in for `sqlite3.Connection`
/// (autocommit; transactions are explicit `BEGIN` / `COMMIT`). Safe to share between threads: one
/// statement runs at a time, and the GIL is released while SQLite works.
#[pyclass(module = "chatrecall._core")]
pub struct Connection {
    inner: Mutex<Option<rusqlite::Connection>>,
    /// The data folder's in-use lock, held until the connection closes (archives opened with `open_database`).
    in_use: Mutex<Option<chatrecall_core::datafolder::InUse>>,
    #[pyo3(get)]
    path: String,
}

impl Connection {
    fn wrap(conn: rusqlite::Connection, path: String) -> Self {
        Connection {
            inner: Mutex::new(Some(conn)),
            in_use: Mutex::new(None),
            path,
        }
    }

    fn wrap_in_use(
        conn: rusqlite::Connection,
        in_use: Option<chatrecall_core::datafolder::InUse>,
        path: String,
    ) -> Self {
        Connection {
            inner: Mutex::new(Some(conn)),
            in_use: Mutex::new(in_use),
            path,
        }
    }

    /// Run `f` on the open connection, or report that it's closed. No GIL handling: call inside `py.detach`.
    pub(crate) fn raw<T>(
        &self,
        f: impl FnOnce(&rusqlite::Connection) -> T,
    ) -> Result<T, PyErrLater> {
        let guard = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        match guard.as_ref() {
            Some(conn) => Ok(f(conn)),
            None => Err(PyErrLater::Closed),
        }
    }

    pub(crate) fn with<T: Send>(
        &self,
        py: Python<'_>,
        f: impl FnOnce(&rusqlite::Connection) -> Result<T, PyErrLater> + Send,
    ) -> PyResult<T> {
        let result = py.detach(|| {
            let guard = self.inner.lock().unwrap_or_else(|p| p.into_inner());
            match guard.as_ref() {
                Some(conn) => f(conn),
                None => Err(PyErrLater::Closed),
            }
        });
        result.map_err(|e| e.into_py(py))
    }
}

pub(crate) enum PyErrLater {
    Closed,
    Sqlite(rusqlite::Error),
    Core(database::Error),
    Archive(chatrecall_core::archive::Error),
    Packages(chatrecall_core::packages::Error),
}

impl PyErrLater {
    pub(crate) fn into_py(self, py: Python<'_>) -> PyErr {
        match self {
            PyErrLater::Closed => closed(py),
            PyErrLater::Sqlite(e) => to_py_err(py, e),
            PyErrLater::Core(e) => core_err(py, e),
            PyErrLater::Archive(e) => archive::archive_err(py, e),
            PyErrLater::Packages(e) => match e {
                chatrecall_core::packages::Error::Sqlite(e) => to_py_err(py, e),
                other => memory::PackageError::new_err(other.to_string()),
            },
        }
    }
}

#[pymethods]
impl Connection {
    #[pyo3(signature = (sql, parameters = None, /))]
    fn execute(
        &self,
        py: Python<'_>,
        sql: String,
        parameters: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Cursor> {
        let params = to_params(py, parameters)?;
        let ran = self.with(py, move |c| {
            run(c, &sql, params).map_err(PyErrLater::Sqlite)
        })?;
        let names = Arc::new(ran.names);
        let mut rows = Vec::with_capacity(ran.rows.len());
        for values in ran.rows {
            let values = values
                .into_iter()
                .map(|v| value_to_py(py, v))
                .collect::<PyResult<Vec<_>>>()?;
            rows.push(Py::new(
                py,
                Row {
                    names: names.clone(),
                    values,
                },
            )?);
        }
        let description = if names.is_empty() {
            None
        } else {
            let cols = names
                .iter()
                .map(|n| {
                    PyTuple::new(
                        py,
                        [
                            n.into_pyobject(py)?.into_any(),
                            py.None().into_bound(py),
                            py.None().into_bound(py),
                            py.None().into_bound(py),
                            py.None().into_bound(py),
                            py.None().into_bound(py),
                            py.None().into_bound(py),
                        ],
                    )
                })
                .collect::<PyResult<Vec<_>>>()?;
            Some(PyTuple::new(py, cols)?.unbind())
        };
        Ok(Cursor {
            rows,
            next: 0,
            rowcount: ran.rowcount,
            lastrowid: ran.lastrowid,
            description,
        })
    }

    /// Run several statements. No implicit COMMIT first (like sqlite3 in autocommit mode).
    fn executescript(&self, py: Python<'_>, sql: String) -> PyResult<()> {
        self.with(py, move |c| {
            c.execute_batch(&sql).map_err(PyErrLater::Sqlite)
        })
    }

    #[getter]
    fn in_transaction(&self, py: Python<'_>) -> PyResult<bool> {
        self.with(py, |c| Ok(!c.is_autocommit()))
    }

    #[getter]
    fn total_changes(&self, py: Python<'_>) -> PyResult<u64> {
        self.with(py, |c| Ok(c.total_changes()))
    }

    /// Close the connection. Closing twice is fine; using it afterwards raises ProgrammingError.
    fn close(&self, py: Python<'_>) -> PyResult<()> {
        let taken = py.detach(|| self.inner.lock().unwrap_or_else(|p| p.into_inner()).take());
        let closed = match taken {
            Some(conn) => conn.close().map_err(|(_, e)| to_py_err(py, e)),
            None => Ok(()),
        };
        // Let go of the data folder once the connection is closed, so a move can run.
        self.in_use.lock().unwrap_or_else(|p| p.into_inner()).take();
        closed
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    /// Like sqlite3: commits on success and rolls back on an exception, if a transaction is open.
    fn __exit__(
        &self,
        py: Python<'_>,
        exc_type: &Bound<'_, PyAny>,
        _v: &Bound<'_, PyAny>,
        _tb: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        let rollback = !exc_type.is_none();
        self.with(py, move |c| {
            if !c.is_autocommit() {
                c.execute_batch(if rollback { "ROLLBACK" } else { "COMMIT" })
                    .map_err(PyErrLater::Sqlite)?;
            }
            Ok(())
        })?;
        Ok(false)
    }

    fn __repr__(&self) -> String {
        format!("<chatrecall._core.Connection {:?}>", self.path)
    }
}

fn scripts(migrations: Option<Vec<String>>) -> Vec<String> {
    migrations.unwrap_or_else(|| database::MIGRATIONS.iter().map(|s| s.to_string()).collect())
}

// ---------------------------------------------------------------------------------------------- module
/// Open (creating if needed) the archive, with its settings and any upgrades. `migrations` defaults to
/// the built-in schema; tests pass shorter lists to make older archives.
#[pyfunction]
#[pyo3(signature = (path, migrations = None))]
fn open_database(
    py: Python<'_>,
    path: String,
    migrations: Option<Vec<String>>,
) -> PyResult<Connection> {
    let scripts = scripts(migrations);
    let p = path.clone();
    let (conn, in_use) = py
        .detach(move || database::open_archive_with(&p, &scripts))
        .map_err(|e| core_err(py, e))?;
    Ok(Connection::wrap_in_use(conn, in_use, path))
}

/// A bare connection with no settings or upgrades: for tests and for looking without changing anything.
#[pyfunction]
fn connect(py: Python<'_>, path: String) -> PyResult<Connection> {
    let p = path.clone();
    let conn = py
        .detach(move || database::connect(&p))
        .map_err(|e| to_py_err(py, e))?;
    Ok(Connection::wrap(conn, path))
}

/// Bring `conn`'s schema up to date. Returns the version before.
#[pyfunction]
#[pyo3(signature = (conn, migrations = None))]
fn migrate(py: Python<'_>, conn: &Connection, migrations: Option<Vec<String>>) -> PyResult<i64> {
    let scripts = scripts(migrations);
    conn.with(py, move |c| {
        database::migrate_with(c, &scripts).map_err(PyErrLater::Core)
    })
}

/// How an app is named for people ("jan" is "Jan").
#[pyfunction]
fn app_name(source: &str) -> String {
    chatrecall_core::text::app_name(source).to_string()
}

#[pyfunction]
fn sqlite_version() -> &'static str {
    rusqlite::version()
}

#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add("SCHEMA_VERSION", database::SCHEMA_VERSION)?;
    m.add("MIGRATIONS", PyList::new(py, database::MIGRATIONS)?)?;
    m.add("DatabaseError", py.get_type::<DatabaseError>())?;
    m.add_class::<Connection>()?;
    m.add_class::<Cursor>()?;
    m.add_class::<Row>()?;
    m.add_function(wrap_pyfunction!(open_database, m)?)?;
    m.add_function(wrap_pyfunction!(connect, m)?)?;
    m.add_function(wrap_pyfunction!(migrate, m)?)?;
    m.add_function(wrap_pyfunction!(sqlite_version, m)?)?;
    // Data types (R2)
    m.add_class::<models::ConversationIn>()?;
    m.add_class::<models::MessageIn>()?;
    m.add_class::<models::StoredConversation>()?;
    m.add_class::<models::StoredMessage>()?;
    m.add_class::<models::SyncResult>()?;
    m.add_class::<models::ConversationSummary>()?;
    m.add_class::<models::SyncRun>()?;
    m.add_class::<models::SearchHit>()?;
    m.add("ROLES", PyTuple::new(py, chatrecall_core::models::ROLES)?)?;
    m.add(
        "INCOGNITO_PREFIX",
        chatrecall_core::models::INCOGNITO_PREFIX,
    )?;
    m.add("INCOGNITO_TAG", chatrecall_core::models::INCOGNITO_TAG)?;
    m.add(
        "INCOGNITO_SQL",
        chatrecall_core::models::incognito_sql_template(),
    )?;
    m.add_function(wrap_pyfunction!(models::is_incognito, m)?)?;
    m.add_function(wrap_pyfunction!(models::json_dumps, m)?)?;
    m.add_function(wrap_pyfunction!(models::json_loads, m)?)?;
    m.add_function(wrap_pyfunction!(models::content_hash, m)?)?;
    // The archive (R2)
    archive::register(m)?;
    // Search (R3)
    search::register(m)?;
    // Memory logic (R4)
    memory::register(m)?;
    // Files (R5)
    files::register(m)?;
    // Settings, the saver lock and the data folder (R6)
    settings::register(m)?;
    // The recall tools (R7)
    tools::register(m)?;
    // Choosing and moving the data folder (Phase 6 Step E)
    datafolder::register(m)?;
    m.add_function(wrap_pyfunction!(app_name, m)?)?;
    Ok(())
}
