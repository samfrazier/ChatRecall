// SPDX-License-Identifier: AGPL-3.0-only
//! The archive's operations for Python. `chatrecall.core.archive.Archive` is a thin wrapper around these.
//!
//! Each takes the archive's `clock` (a callable returning Unix milliseconds) where the operation records a
//! time, and calls it exactly where the Python version did, so tests with a fake clock see the same times.

use chatrecall_core::archive as core;
use chatrecall_core::models as m;
use pyo3::create_exception;
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyList, PySet};

use crate::models::{self as py_models, ConversationIn, MessageIn};
use crate::{Connection, PyErrLater};

create_exception!(
    _core,
    ForgottenChat,
    PyException,
    "The user deleted this chat from the archive, so it isn't saved again (`chatrecall restore` undoes it)."
);

pub(crate) fn archive_err(py: Python<'_>, e: core::Error) -> PyErr {
    match e {
        core::Error::Forgotten => ForgottenChat::new_err(()),
        core::Error::DuplicateKeys(keys) => match PyList::new(py, keys).and_then(|l| l.repr()) {
            Ok(listed) => {
                PyValueError::new_err(format!("duplicate message keys in one sync: {listed}"))
            }
            Err(e) => e,
        },
        core::Error::BadJson(e) => PyValueError::new_err(format!("stored JSON can't be read: {e}")),
        core::Error::Sqlite(e) => crate::to_py_err(py, e),
    }
}

fn now(clock: &Bound<'_, PyAny>) -> PyResult<i64> {
    clock.call0()?.extract()
}

fn run<T: Send>(
    py: Python<'_>,
    conn: &Connection,
    f: impl FnOnce(&chatrecall_core::rusqlite::Connection) -> core::Result<T> + Send,
) -> PyResult<T> {
    conn.with(py, move |c| f(c).map_err(PyErrLater::Archive))
}

fn convs(
    py: Python<'_>,
    list: Vec<m::StoredConversation>,
) -> PyResult<Vec<Py<py_models::StoredConversation>>> {
    list.into_iter()
        .map(|c| Py::new(py, py_models::StoredConversation::from(c)))
        .collect()
}

fn msgs(
    py: Python<'_>,
    list: Vec<m::StoredMessage>,
) -> PyResult<Vec<Py<py_models::StoredMessage>>> {
    list.into_iter()
        .map(|x| Py::new(py, py_models::StoredMessage::from(x)))
        .collect()
}

#[pyfunction]
pub fn archive_sync_conversation(
    py: Python<'_>,
    conn: &Connection,
    conv: PyRef<'_, ConversationIn>,
    messages: &Bound<'_, PyAny>,
    clock: &Bound<'_, PyAny>,
) -> PyResult<py_models::SyncResult> {
    let conv = conv.to_core(py)?;
    let mut list = Vec::new();
    for item in messages.try_iter()? {
        let item = item?;
        list.push(item.cast::<MessageIn>()?.borrow().to_core(py)?);
    }
    // Same order as before: duplicate keys are refused before the clock is read.
    let mut seen = std::collections::BTreeSet::new();
    let dupes: Vec<String> = list
        .iter()
        .filter(|x| !seen.insert(x.key.clone()))
        .map(|x| x.key.clone())
        .collect();
    if !dupes.is_empty() {
        let unique: std::collections::BTreeSet<String> = dupes.into_iter().collect();
        return Err(archive_err(
            py,
            core::Error::DuplicateKeys(unique.into_iter().collect()),
        ));
    }
    let t = now(clock)?;
    let r = run(py, conn, move |c| {
        core::sync_conversation(c, &conv, &list, t)
    })?;
    Ok(r.into())
}

#[pyfunction]
pub fn archive_mark_source_deleted(
    py: Python<'_>,
    conn: &Connection,
    source: String,
    source_id: String,
    clock: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let t = now(clock)?;
    run(py, conn, move |c| {
        core::mark_source_deleted(c, &source, &source_id, t)
    })
}

/// With `forget`, the clock is read only once the chat is found (as before).
#[pyfunction]
pub fn archive_delete_conversation(
    py: Python<'_>,
    conn: &Connection,
    conversation_id: i64,
    forget: bool,
    clock: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    // Holds the GIL so the clock can be called in the middle; deleting is rare and quick.
    let exists = run(py, conn, move |c| {
        core::get_conversation_by_id(c, conversation_id).map(|x| x.is_some())
    })?;
    let forget_at = if forget && exists {
        Some(now(clock)?)
    } else {
        None
    };
    run(py, conn, move |c| {
        core::delete_conversation(c, conversation_id, forget_at)
    })
}

#[pyfunction]
pub fn archive_is_forgotten(
    py: Python<'_>,
    conn: &Connection,
    source: String,
    source_id: String,
) -> PyResult<bool> {
    run(py, conn, move |c| {
        core::is_forgotten(c, &source, &source_id)
    })
}

/// Rows of `forgotten_chats`, newest first, as `Row` objects (by name or position).
#[pyfunction]
pub fn archive_forgotten(py: Python<'_>, conn: &Connection) -> PyResult<Vec<Py<crate::Row>>> {
    let rows = run(py, conn, core::forgotten)?;
    let names = std::sync::Arc::new(vec![
        "source".into(),
        "source_id".into(),
        "conversation_id".into(),
        "deleted_at".into(),
    ]);
    rows.into_iter()
        .map(|f| {
            let values = vec![
                f.source.into_pyobject(py)?.into_any().unbind(),
                f.source_id.into_pyobject(py)?.into_any().unbind(),
                f.conversation_id.into_pyobject(py)?.into_any().unbind(),
                f.deleted_at.into_pyobject(py)?.into_any().unbind(),
            ];
            Py::new(py, crate::Row::new(names.clone(), values))
        })
        .collect()
}

/// This archive's device ID (made once, kept when the data folder moves).
#[pyfunction]
pub fn archive_device_id(py: Python<'_>, conn: &Connection) -> PyResult<String> {
    run(py, conn, chatrecall_core::changes::device_id)
}

/// The newest change's number in the change log, 0 if none.
#[pyfunction]
pub fn archive_latest_change(py: Python<'_>, conn: &Connection) -> PyResult<i64> {
    run(py, conn, chatrecall_core::changes::latest)
}

/// The change log after number `since`, oldest first, as `Row` objects: id, device, at, kind, uid, chat,
/// action, local_id, chat_id.
#[pyfunction]
#[pyo3(signature = (conn, since = 0, limit = None))]
pub fn archive_changes(
    py: Python<'_>,
    conn: &Connection,
    since: i64,
    limit: Option<i64>,
) -> PyResult<Vec<Py<crate::Row>>> {
    let rows = run(py, conn, move |c| {
        chatrecall_core::changes::since(c, since, limit)
    })?;
    let names = std::sync::Arc::new(
        [
            "id", "device", "at", "kind", "uid", "chat", "action", "local_id", "chat_id",
        ]
        .map(String::from)
        .to_vec(),
    );
    rows.into_iter()
        .map(|x| {
            let values = vec![
                x.id.into_pyobject(py)?.into_any().unbind(),
                x.device.into_pyobject(py)?.into_any().unbind(),
                x.at.into_pyobject(py)?.into_any().unbind(),
                x.kind.into_pyobject(py)?.into_any().unbind(),
                x.uid.into_pyobject(py)?.into_any().unbind(),
                x.chat.into_pyobject(py)?.into_any().unbind(),
                x.action.into_pyobject(py)?.into_any().unbind(),
                x.local_id.into_pyobject(py)?.into_any().unbind(),
                x.chat_id.into_pyobject(py)?.into_any().unbind(),
            ];
            Py::new(py, crate::Row::new(names.clone(), values))
        })
        .collect()
}

#[pyfunction]
pub fn archive_restore(py: Python<'_>, conn: &Connection, conversation_id: i64) -> PyResult<bool> {
    run(py, conn, move |c| core::restore(c, conversation_id))
}

#[pyfunction]
pub fn archive_erase_leftovers(py: Python<'_>, conn: &Connection) -> PyResult<bool> {
    run(py, conn, core::erase_leftovers)
}

#[pyfunction]
pub fn archive_get_conversation(
    py: Python<'_>,
    conn: &Connection,
    source: String,
    source_id: String,
) -> PyResult<Option<Py<py_models::StoredConversation>>> {
    let c = run(py, conn, move |c| {
        core::get_conversation(c, &source, &source_id)
    })?;
    c.map(|c| Py::new(py, py_models::StoredConversation::from(c)))
        .transpose()
}

#[pyfunction]
pub fn archive_get_conversation_by_id(
    py: Python<'_>,
    conn: &Connection,
    conversation_id: i64,
) -> PyResult<Option<Py<py_models::StoredConversation>>> {
    let c = run(py, conn, move |c| {
        core::get_conversation_by_id(c, conversation_id)
    })?;
    c.map(|c| Py::new(py, py_models::StoredConversation::from(c)))
        .transpose()
}

#[pyfunction]
#[pyo3(signature = (conn, source=None))]
pub fn archive_list_conversations(
    py: Python<'_>,
    conn: &Connection,
    source: Option<String>,
) -> PyResult<Vec<Py<py_models::StoredConversation>>> {
    let list = run(py, conn, move |c| {
        core::list_conversations(c, source.as_deref())
    })?;
    convs(py, list)
}

#[pyfunction]
pub fn archive_messages(
    py: Python<'_>,
    conn: &Connection,
    conversation_id: i64,
    include_superseded: bool,
) -> PyResult<Vec<Py<py_models::StoredMessage>>> {
    let list = run(py, conn, move |c| {
        core::messages(c, conversation_id, include_superseded)
    })?;
    msgs(py, list)
}

#[pyfunction]
pub fn archive_history(
    py: Python<'_>,
    conn: &Connection,
    conversation_id: i64,
    key: String,
) -> PyResult<Vec<Py<py_models::StoredMessage>>> {
    let list = run(py, conn, move |c| core::history(c, conversation_id, &key))?;
    msgs(py, list)
}

#[pyfunction]
pub fn archive_stats<'py>(
    py: Python<'py>,
    conn: &Connection,
) -> PyResult<Bound<'py, pyo3::types::PyDict>> {
    let s = run(py, conn, core::stats)?;
    let d = pyo3::types::PyDict::new(py);
    d.set_item("conversations", s.conversations)?;
    d.set_item("messages", s.messages)?;
    d.set_item("superseded_messages", s.superseded_messages)?;
    d.set_item(
        "source_deleted_conversations",
        s.source_deleted_conversations,
    )?;
    Ok(d)
}

#[pyfunction]
#[pyo3(signature = (conn, source=None, deleted_only=false))]
pub fn archive_summaries(
    py: Python<'_>,
    conn: &Connection,
    source: Option<String>,
    deleted_only: bool,
) -> PyResult<Vec<Py<py_models::ConversationSummary>>> {
    let list = run(py, conn, move |c| {
        core::summaries(c, source.as_deref(), deleted_only)
    })?;
    list.into_iter()
        .map(|s| {
            let conversation = Py::new(py, py_models::StoredConversation::from(s.conversation))?;
            Py::new(
                py,
                py_models::ConversationSummary {
                    conversation,
                    message_count: s.message_count,
                },
            )
        })
        .collect()
}

#[pyfunction]
pub fn archive_find_conversations(
    py: Python<'_>,
    conn: &Connection,
    reference: String,
) -> PyResult<Vec<Py<py_models::StoredConversation>>> {
    let list = run(py, conn, move |c| core::find_conversations(c, &reference))?;
    convs(py, list)
}

#[pyfunction]
pub fn archive_active_source_ids<'py>(
    py: Python<'py>,
    conn: &Connection,
    source: String,
    include_deleted: bool,
) -> PyResult<Bound<'py, PySet>> {
    let ids = run(py, conn, move |c| {
        core::active_source_ids(c, &source, include_deleted)
    })?;
    PySet::new(py, ids)
}

#[pyfunction]
pub fn archive_sync_fingerprint(
    py: Python<'_>,
    conn: &Connection,
    source: String,
    source_id: String,
) -> PyResult<Option<String>> {
    run(py, conn, move |c| {
        core::sync_fingerprint(c, &source, &source_id)
    })
}

#[pyfunction]
pub fn archive_set_sync_fingerprint(
    py: Python<'_>,
    conn: &Connection,
    source: String,
    source_id: String,
    fingerprint: String,
    clock: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let t = now(clock)?;
    run(py, conn, move |c| {
        core::set_sync_fingerprint(c, &source, &source_id, &fingerprint, t)
    })
}

#[pyfunction]
pub fn archive_clear_sync_fingerprint(
    py: Python<'_>,
    conn: &Connection,
    source: String,
    source_id: String,
) -> PyResult<()> {
    run(py, conn, move |c| {
        core::clear_sync_fingerprint(c, &source, &source_id)
    })
}

#[pyfunction]
pub fn archive_record_sync_run(
    py: Python<'_>,
    conn: &Connection,
    source: String,
    started_at: i64,
    finished_at: i64,
    summary: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let summary = py_models::to_json(summary)?;
    run(py, conn, move |c| {
        core::record_sync_run(c, &source, started_at, finished_at, &summary)
    })
}

#[pyfunction]
pub fn archive_last_sync_runs<'py>(
    py: Python<'py>,
    conn: &Connection,
) -> PyResult<Bound<'py, pyo3::types::PyDict>> {
    let runs = run(py, conn, core::last_sync_runs)?;
    let d = pyo3::types::PyDict::new(py);
    for (source, r) in runs {
        d.set_item(source, Py::new(py, py_models::SyncRun::from(r))?)?;
    }
    Ok(d)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add("ForgottenChat", py.get_type::<ForgottenChat>())?;
    m.add_function(wrap_pyfunction!(archive_sync_conversation, m)?)?;
    m.add_function(wrap_pyfunction!(archive_mark_source_deleted, m)?)?;
    m.add_function(wrap_pyfunction!(archive_delete_conversation, m)?)?;
    m.add_function(wrap_pyfunction!(archive_is_forgotten, m)?)?;
    m.add_function(wrap_pyfunction!(archive_forgotten, m)?)?;
    m.add_function(wrap_pyfunction!(archive_restore, m)?)?;
    m.add_function(wrap_pyfunction!(archive_device_id, m)?)?;
    m.add_function(wrap_pyfunction!(archive_latest_change, m)?)?;
    m.add_function(wrap_pyfunction!(archive_changes, m)?)?;
    m.add_function(wrap_pyfunction!(archive_erase_leftovers, m)?)?;
    m.add_function(wrap_pyfunction!(archive_get_conversation, m)?)?;
    m.add_function(wrap_pyfunction!(archive_get_conversation_by_id, m)?)?;
    m.add_function(wrap_pyfunction!(archive_list_conversations, m)?)?;
    m.add_function(wrap_pyfunction!(archive_messages, m)?)?;
    m.add_function(wrap_pyfunction!(archive_history, m)?)?;
    m.add_function(wrap_pyfunction!(archive_stats, m)?)?;
    m.add_function(wrap_pyfunction!(archive_summaries, m)?)?;
    m.add_function(wrap_pyfunction!(archive_find_conversations, m)?)?;
    m.add_function(wrap_pyfunction!(archive_active_source_ids, m)?)?;
    m.add_function(wrap_pyfunction!(archive_sync_fingerprint, m)?)?;
    m.add_function(wrap_pyfunction!(archive_set_sync_fingerprint, m)?)?;
    m.add_function(wrap_pyfunction!(archive_clear_sync_fingerprint, m)?)?;
    m.add_function(wrap_pyfunction!(archive_record_sync_run, m)?)?;
    m.add_function(wrap_pyfunction!(archive_last_sync_runs, m)?)?;
    Ok(())
}
