// SPDX-License-Identifier: AGPL-3.0-only
//! Export and readable copies for Python: `chatrecall.export` and `chatrecall.copies` are thin wrappers.

use std::path::PathBuf;

use chatrecall_core::copies as core_copies;
use chatrecall_core::export as core_export;
use chatrecall_core::json::Json;
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

use crate::models::{StoredConversation, to_json, to_py};
use crate::{Connection, PyErrLater};

fn export_err(py: Python<'_>, e: core_export::Error) -> PyErr {
    match e {
        core_export::Error::UnknownFormat(fmt) => {
            let shown = PyString::new(py, &fmt)
                .repr()
                .map(|r| r.to_string())
                .unwrap_or(fmt);
            PyValueError::new_err(format!("unknown export format {shown}"))
        }
        core_export::Error::MissingKey(k) => PyKeyError::new_err(k),
    }
}

fn copies_err(py: Python<'_>, e: core_copies::Error) -> PyErr {
    match e {
        core_copies::Error::Io(e) => e.into(),
        core_copies::Error::Archive(e) => crate::archive::archive_err(py, e),
        core_copies::Error::Sqlite(e) => crate::to_py_err(py, e),
    }
}

fn records(list: &Bound<'_, PyAny>) -> PyResult<Vec<Json>> {
    list.try_iter()?.map(|r| to_json(&r?)).collect()
}

// ---------------------------------------------------------------------------------------------- export
#[pyfunction]
pub fn export_iso(ms: Option<i64>) -> Option<String> {
    core_export::iso(ms)
}

/// One chat as an export record (a dict).
#[pyfunction]
#[pyo3(signature = (conn, conv, *, include_revisions=false))]
pub fn export_conversation_record(
    py: Python<'_>,
    conn: &Connection,
    conv: PyRef<'_, StoredConversation>,
    include_revisions: bool,
) -> PyResult<Py<PyAny>> {
    let c = conv.to_core(py)?;
    let rec = conn.with(py, move |db| {
        core_export::conversation_record(db, &c, include_revisions).map_err(PyErrLater::Archive)
    })?;
    to_py(py, &rec)
}

#[pyfunction]
#[pyo3(signature = (records, fmt, *, exported_at))]
pub fn export_render(
    py: Python<'_>,
    records: &Bound<'_, PyAny>,
    fmt: String,
    exported_at: i64,
) -> PyResult<String> {
    let recs = self::records(records)?;
    py.detach(move || core_export::render(&recs, &fmt, exported_at))
        .map_err(|e| export_err(py, e))
}

#[pyfunction]
pub fn export_filename(py: Python<'_>, rec: &Bound<'_, PyAny>, fmt: String) -> PyResult<String> {
    if core_export::extension(&fmt).is_none() {
        return Err(PyKeyError::new_err(fmt)); // EXTENSIONS[fmt] in Python
    }
    core_export::filename(&to_json(rec)?, &fmt).map_err(|e| export_err(py, e))
}

// ---------------------------------------------------------------------------------------------- copies
/// What one refresh of the readable copies did. Attributes can be changed, as on the dataclass this replaces.
#[pyclass(module = "chatrecall._core")]
pub struct Refresh {
    #[pyo3(get, set)]
    pub written: i64,
    #[pyo3(get, set)]
    pub removed: i64,
    #[pyo3(get, set)]
    pub failed: i64,
    #[pyo3(get, set)]
    pub total: i64,
}

#[pymethods]
impl Refresh {
    #[new]
    #[pyo3(signature = (written=0, removed=0, failed=0, total=0))]
    fn new(written: i64, removed: i64, failed: i64, total: i64) -> Self {
        Refresh {
            written,
            removed,
            failed,
            total,
        }
    }

    fn __eq__(&self, other: &Bound<'_, PyAny>) -> bool {
        other.cast::<Refresh>().is_ok_and(|o| {
            let o = o.borrow();
            (o.written, o.removed, o.failed, o.total)
                == (self.written, self.removed, self.failed, self.total)
        })
    }

    fn __repr__(&self) -> String {
        format!(
            "Refresh(written={}, removed={}, failed={}, total={})",
            self.written, self.removed, self.failed, self.total
        )
    }
}

impl From<core_copies::Refresh> for Refresh {
    fn from(r: core_copies::Refresh) -> Self {
        Refresh {
            written: r.written,
            removed: r.removed,
            failed: r.failed,
            total: r.total,
        }
    }
}

fn on_db<T: Send>(
    py: Python<'_>,
    conn: &Connection,
    f: impl FnOnce(&chatrecall_core::rusqlite::Connection) -> core_copies::Result<T> + Send,
) -> PyResult<T> {
    match py.detach(|| conn.raw(f)) {
        Ok(Ok(v)) => Ok(v),
        Ok(Err(e)) => Err(copies_err(py, e)),
        Err(e) => Err(e.into_py(py)),
    }
}

#[pyfunction]
pub fn copies_folder_for(db_path: PathBuf) -> PathBuf {
    core_copies::folder_for(&db_path)
}

#[pyfunction]
pub fn copies_is_on(py: Python<'_>, conn: &Connection) -> PyResult<bool> {
    on_db(py, conn, core_copies::is_on)
}

#[pyfunction]
#[pyo3(signature = (title, *, limit=core_copies::MAX_TITLE_CHARS))]
pub fn copies_safe_name(title: Option<&str>, limit: usize) -> String {
    core_copies::safe_name(title, limit)
}

#[pyfunction]
pub fn copies_file_name(conv_id: i64, title: Option<&str>, when_ms: Option<i64>) -> String {
    core_copies::file_name(conv_id, title, when_ms)
}

#[pyfunction]
pub fn copies_prune(py: Python<'_>, conn: &Connection, folder: PathBuf) -> PyResult<(i64, i64)> {
    on_db(py, conn, move |c| core_copies::prune(c, &folder))
}

#[pyfunction]
pub fn copies_refresh(py: Python<'_>, conn: &Connection, folder: PathBuf) -> PyResult<Refresh> {
    on_db(py, conn, move |c| core_copies::refresh(c, &folder)).map(Refresh::from)
}

#[pyfunction]
pub fn copies_turn_on(py: Python<'_>, conn: &Connection, folder: PathBuf) -> PyResult<Refresh> {
    on_db(py, conn, move |c| core_copies::turn_on(c, &folder)).map(Refresh::from)
}

#[pyfunction]
#[pyo3(signature = (conn, folder, *, remove=false))]
pub fn copies_turn_off(
    py: Python<'_>,
    conn: &Connection,
    folder: PathBuf,
    remove: bool,
) -> PyResult<i64> {
    on_db(py, conn, move |c| core_copies::turn_off(c, &folder, remove))
}

#[pyfunction]
pub fn copies_count_ours(py: Python<'_>, conn: &Connection, folder: PathBuf) -> PyResult<i64> {
    on_db(py, conn, move |c| core_copies::count_ours(c, &folder))
}

#[pyfunction]
pub fn copies_count_files(folder: PathBuf) -> i64 {
    core_copies::count_files(&folder)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add("FORMATS", PyTuple::new(py, core_export::FORMATS)?)?;
    let ext = PyDict::new(py);
    for f in core_export::FORMATS {
        ext.set_item(f, core_export::extension(f))?;
    }
    m.add("EXTENSIONS", ext)?;
    m.add("EXPORT_VERSION", core_export::EXPORT_VERSION)?;
    let roles = PyDict::new(py);
    for (r, n) in core_export::ROLE_NAMES {
        roles.set_item(r, n)?;
    }
    m.add("ROLE_NAMES", roles)?;
    m.add("COPIES_FOLDER_NAME", core_copies::FOLDER_NAME)?;
    m.add("COPIES_SETTING", core_copies::SETTING)?;
    m.add("COPIES_FORMAT_VERSION", core_copies::FORMAT_VERSION)?;
    m.add("COPIES_MAX_TITLE_CHARS", core_copies::MAX_TITLE_CHARS)?;
    m.add_class::<Refresh>()?;
    for f in [
        wrap_pyfunction!(export_iso, m)?,
        wrap_pyfunction!(export_conversation_record, m)?,
        wrap_pyfunction!(export_render, m)?,
        wrap_pyfunction!(export_filename, m)?,
        wrap_pyfunction!(copies_folder_for, m)?,
        wrap_pyfunction!(copies_is_on, m)?,
        wrap_pyfunction!(copies_safe_name, m)?,
        wrap_pyfunction!(copies_file_name, m)?,
        wrap_pyfunction!(copies_prune, m)?,
        wrap_pyfunction!(copies_refresh, m)?,
        wrap_pyfunction!(copies_turn_on, m)?,
        wrap_pyfunction!(copies_turn_off, m)?,
        wrap_pyfunction!(copies_count_ours, m)?,
        wrap_pyfunction!(copies_count_files, m)?,
    ] {
        m.add_function(f)?;
    }
    Ok(())
}
