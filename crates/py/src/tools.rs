// SPDX-License-Identifier: AGPL-3.0-only
//! The recall tools for Python: `chatrecall.mcp.tools` is a thin wrapper that the MCP server offers.

use std::path::PathBuf;

use chatrecall_core::json::Json;
use chatrecall_core::tools as core;
use pyo3::create_exception;
use pyo3::exceptions::{PyException, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::PyTuple;

use crate::Connection;
use crate::models::{to_json, to_py};

create_exception!(
    chatrecall._core,
    ToolError,
    PyException,
    "A problem the model can fix (bad arguments, nothing found): returned as an ``isError`` result."
);

fn tool_err(py: Python<'_>, e: core::Error) -> PyErr {
    match e {
        core::Error::Tool(m) => ToolError::new_err(m),
        core::Error::UnknownTool(name) => PyTypeError::new_err(format!("unknown tool {name}")),
        core::Error::Sqlite(e) => crate::to_py_err(py, e),
        core::Error::Archive(e) => crate::archive::archive_err(py, e),
        core::Error::Context(e) => crate::memory::context_err(py, e),
        core::Error::Packages(e) => crate::memory::PackageError::new_err(e.to_string()),
        core::Error::Io(e) => e.into(),
    }
}

fn context(
    enabled: Vec<String>,
    trust_saves: bool,
    now_ms: i64,
    max_chars: i64,
    db_path: Option<PathBuf>,
    client: Option<String>,
) -> core::Context {
    core::Context {
        enabled,
        now_ms,
        max_chars,
        db_path,
        client,
        trust_saves,
        apps: &core::APPS,
        current_chat: None,
    }
}

/// The tools that are on, each as (name, title, description, input schema, annotations).
#[pyfunction]
#[pyo3(signature = (enabled, *, trust_saves=false))]
fn tool_definitions<'py>(
    py: Python<'py>,
    enabled: Vec<String>,
    trust_saves: bool,
) -> PyResult<Vec<Bound<'py, PyTuple>>> {
    let ctx = context(enabled, trust_saves, 0, core::DEFAULT_MAX_CHARS, None, None);
    core::definitions(&ctx)
        .into_iter()
        .map(|d| {
            PyTuple::new(
                py,
                [
                    d.name.into_pyobject(py)?.into_any().unbind(),
                    d.title.into_pyobject(py)?.into_any().unbind(),
                    d.description.into_pyobject(py)?.into_any().unbind(),
                    to_py(py, &d.input_schema)?,
                    to_py(py, &d.annotations)?,
                ],
            )
        })
        .collect()
}

/// One tool's description, which depends on the other tools that are on.
#[pyfunction]
#[pyo3(signature = (name, *, enabled, trust_saves=false))]
fn tool_description(name: &str, enabled: Vec<String>, trust_saves: bool) -> PyResult<String> {
    let ctx = context(enabled, trust_saves, 0, core::DEFAULT_MAX_CHARS, None, None);
    core::description(name, &ctx)
        .ok_or_else(|| PyTypeError::new_err(format!("unknown tool {name}")))
}

#[pyfunction]
fn tool_schema(py: Python<'_>, name: &str) -> PyResult<Py<PyAny>> {
    let ctx = context(vec![], false, 0, core::DEFAULT_MAX_CHARS, None, None);
    let schema = core::input_schema(name, &ctx)
        .ok_or_else(|| PyTypeError::new_err(format!("unknown tool {name}")))?;
    to_py(py, &schema)
}

fn write_stats(stats: &Bound<'_, PyAny>, s: &core::CallStats) -> PyResult<()> {
    stats.setattr("results", s.results)?;
    stats.setattr("query_chars", s.query_chars)?;
    stats.setattr("match", s.match_.clone())?;
    Ok(())
}

/// Run one tool call: check the arguments, then open the archive with `conn_factory()` and do the work. What the
/// call did goes into `stats` (also when it fails); a problem the model can fix raises ToolError.
#[pyfunction]
#[pyo3(signature = (conn_factory, name, args, stats, *, enabled, now_ms, max_chars=core::DEFAULT_MAX_CHARS, db_path=None, client=None, trust_saves=false))]
#[allow(clippy::too_many_arguments)]
fn tool_call(
    py: Python<'_>,
    conn_factory: &Bound<'_, PyAny>,
    name: &str,
    args: &Bound<'_, PyAny>,
    stats: &Bound<'_, PyAny>,
    enabled: Vec<String>,
    now_ms: i64,
    max_chars: i64,
    db_path: Option<PathBuf>,
    client: Option<String>,
    trust_saves: bool,
) -> PyResult<String> {
    let args = to_json(args)?;
    if !matches!(args, Json::Object(_)) {
        return Err(PyTypeError::new_err("tool arguments must be a dict"));
    }
    let ctx = context(enabled, trust_saves, now_ms, max_chars, db_path, client);
    let mut s = core::CallStats::default();
    let prepared = core::prepare(name, &args, &ctx, &mut s);
    write_stats(stats, &s)?;
    let prepared = prepared.map_err(|e| tool_err(py, e))?;
    let conn = conn_factory.call0()?;
    let guard = conn.cast::<Connection>()?.borrow();
    let conn: &Connection = &guard;
    let outcome = py.detach(|| {
        conn.raw(|c| {
            let result = core::run(c, prepared, &ctx, &mut s);
            (result, s)
        })
    });
    let (result, s) = outcome.map_err(|e| e.into_py(py))?;
    write_stats(stats, &s)?;
    result.map_err(|e| tool_err(py, e))
}

/// Where recall_export writes files (and nowhere else).
#[pyfunction]
fn tool_exports_folder(db_path: PathBuf) -> PathBuf {
    core::exports_folder(&db_path)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add("ToolError", py.get_type::<ToolError>())?;
    m.add("TOOLS_ALL", PyTuple::new(py, core::ALL_TOOLS)?)?;
    m.add("TOOLS_OPT_IN", PyTuple::new(py, core::OPT_IN_TOOLS)?)?;
    m.add("TOOLS_KNOWN", PyTuple::new(py, core::KNOWN_TOOLS)?)?;
    m.add("TOOLS_DEFAULT_MAX_CHARS", core::DEFAULT_MAX_CHARS)?;
    m.add("TOOLS_RECENT_MS", core::RECENT_MS)?;
    m.add("TOOLS_LOOKUP_LABEL", core::LOOKUP_LABEL)?;
    m.add("EXPORTS_FOLDER_NAME", core::EXPORTS_FOLDER_NAME)?;
    m.add_function(wrap_pyfunction!(tool_definitions, m)?)?;
    m.add_function(wrap_pyfunction!(tool_description, m)?)?;
    m.add_function(wrap_pyfunction!(tool_schema, m)?)?;
    m.add_function(wrap_pyfunction!(tool_call, m)?)?;
    m.add_function(wrap_pyfunction!(tool_exports_folder, m)?)?;
    Ok(())
}
