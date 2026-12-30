// SPDX-License-Identifier: AGPL-3.0-only
//! Search for Python: `chatrecall.core.search` is a thin wrapper around these.

use chatrecall_core::search as core;
use pyo3::prelude::*;

use crate::models::SearchHit;
use crate::{Connection, PyErrLater};

impl From<core::SearchHit> for SearchHit {
    fn from(h: core::SearchHit) -> Self {
        SearchHit {
            message_id: h.message_id,
            conversation_id: h.conversation_id,
            source: h.source,
            source_id: h.source_id,
            conversation_title: h.conversation_title,
            key: h.key,
            revision: h.revision,
            position: h.position,
            role: h.role,
            snippet: h.snippet,
            score: h.score,
            is_current: h.is_current,
            created_at: h.created_at,
            chat_time: h.chat_time,
        }
    }
}

/// Turn free text into a safe FTS5 query, or None if it has no searchable words.
#[pyfunction]
#[pyo3(signature = (text, *, any_words = false))]
pub fn build_match_query(text: &str, any_words: bool) -> Option<String> {
    core::build_match_query(text, any_words)
}

/// The words in `text`, as search splits them (letters, numbers and `_`).
#[pyfunction]
pub fn words(text: &str) -> Vec<String> {
    core::words(text).into_iter().map(str::to_owned).collect()
}

/// Find messages matching `text`, best first (see `crates/core/src/search.rs`).
#[pyfunction]
#[pyo3(signature = (conn, text, *, source=None, conversation_id=None, include_superseded=false, include_thinking=false, any_words=false, snippet_words=16, marks=("[".to_string(), "]".to_string()), created_before=None, exclude_incognito=false, limit=20))]
#[allow(clippy::too_many_arguments)]
pub fn search(
    py: Python<'_>,
    conn: &Connection,
    text: String,
    source: Option<String>,
    conversation_id: Option<i64>,
    include_superseded: bool,
    include_thinking: bool,
    any_words: bool,
    snippet_words: i64,
    marks: (String, String),
    created_before: Option<i64>,
    exclude_incognito: bool,
    limit: i64,
) -> PyResult<Vec<Py<SearchHit>>> {
    let options = core::Options {
        source,
        conversation_id,
        include_superseded,
        include_thinking,
        any_words,
        snippet_words,
        marks,
        created_before,
        except_chat: None,
        exclude_incognito,
        exclude_lookup_replies: false,
        limit,
    };
    let hits = conn.with(py, move |c| {
        core::search(c, &text, &options).map_err(PyErrLater::Sqlite)
    })?;
    hits.into_iter()
        .map(|h| Py::new(py, SearchHit::from(h)))
        .collect()
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(build_match_query, m)?)?;
    m.add_function(wrap_pyfunction!(words, m)?)?;
    m.add_function(wrap_pyfunction!(search, m)?)?;
    Ok(())
}
