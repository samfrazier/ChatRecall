// SPDX-License-Identifier: AGPL-3.0-only
//! Choosing and moving the data folder, for Python: `chatrecall move` and `config set data-folder` call these.

use std::path::PathBuf;

use chatrecall_core::datafolder as core;
use pyo3::create_exception;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

create_exception!(
    chatrecall._core,
    MoveError,
    PyException,
    "The data folder couldn't be moved; the message says why. Nothing was changed unless it says so."
);

fn move_err(e: core::Error) -> PyErr {
    match e {
        core::Error::Io(e) => e.into(),
        other => MoveError::new_err(other.to_string()),
    }
}

fn level(l: core::Level) -> &'static str {
    match l {
        core::Level::Warning => "warning",
        core::Level::Refusal => "refusal",
    }
}

/// What's wrong with moving the data folder `current` to `target`: (level, code, message) for each finding, where
/// level is "warning" (go ahead after confirming) or "refusal".
#[pyfunction]
fn data_folder_check<'py>(
    py: Python<'py>,
    current: PathBuf,
    target: PathBuf,
) -> PyResult<Vec<Bound<'py, PyTuple>>> {
    let findings = py.detach(|| core::check_target(&current, &target));
    findings
        .into_iter()
        .map(|f| PyTuple::new(py, [level(f.level), f.code, f.message.as_str()]))
        .collect()
}

/// Move the data folder `current` to `target` and point the settings file at it. `progress(stage)` is called with
/// "copying archive", "copying files", "checking" and "switching". Returns what moved.
#[pyfunction]
#[pyo3(signature = (current, target, settings_path, *, accept_warnings=false, progress=None))]
fn data_folder_move<'py>(
    py: Python<'py>,
    current: PathBuf,
    target: PathBuf,
    settings_path: PathBuf,
    accept_warnings: bool,
    progress: Option<Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyDict>> {
    let mut report_progress = |stage: core::Stage| {
        if let Some(cb) = &progress {
            let name = match stage {
                core::Stage::CopyingArchive => "copying archive",
                core::Stage::CopyingFiles => "copying files",
                core::Stage::Checking => "checking",
                core::Stage::Switching => "switching",
            };
            let _ = cb.call1((name,));
        }
    };
    let report = core::move_archive(
        &current,
        &target,
        &settings_path,
        accept_warnings,
        &mut report_progress,
    )
    .map_err(move_err)?;
    let d = PyDict::new(py);
    d.set_item("from", report.from)?;
    d.set_item("to", report.to)?;
    d.set_item("chats", report.chats)?;
    d.set_item("files", report.files)?;
    d.set_item("bytes", report.bytes)?;
    d.set_item("data_folder", report.data_folder)?;
    Ok(d)
}

/// Delete the old copy left in `folder` by a move. Returns (files removed, bytes).
#[pyfunction]
fn data_folder_remove_moved(py: Python<'_>, folder: PathBuf) -> PyResult<(i64, u64)> {
    let removed = py
        .detach(|| core::remove_moved(&folder))
        .map_err(move_err)?;
    Ok((removed.files, removed.bytes))
}

/// (moved, where to) for the data folder `folder`; where to is None if it wasn't moved or the marker can't be read.
#[pyfunction]
fn data_folder_moved_to(folder: PathBuf) -> (bool, Option<PathBuf>) {
    match core::moved_to(&folder) {
        None => (false, None),
        Some(to) => (true, to),
    }
}

/// The default data folder on this computer (ignoring CHATRECALL_HOME).
#[pyfunction]
fn data_folder_default() -> PathBuf {
    core::default_folder()
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add("MoveError", py.get_type::<MoveError>())?;
    m.add("IN_USE_FILENAME", core::IN_USE_FILENAME)?;
    m.add("MOVED_FILENAME", core::MOVED_FILENAME)?;
    m.add("DATA_FOLDERS", PyTuple::new(py, core::FOLDERS)?)?;
    m.add_function(wrap_pyfunction!(data_folder_check, m)?)?;
    m.add_function(wrap_pyfunction!(data_folder_move, m)?)?;
    m.add_function(wrap_pyfunction!(data_folder_remove_moved, m)?)?;
    m.add_function(wrap_pyfunction!(data_folder_moved_to, m)?)?;
    m.add_function(wrap_pyfunction!(data_folder_default, m)?)?;
    Ok(())
}
