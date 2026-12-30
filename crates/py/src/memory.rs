// SPDX-License-Identifier: AGPL-3.0-only
//! The memory logic for Python: recall ranking, saved packages and memory packages. `chatrecall.recall`,
//! `chatrecall.packages` and `chatrecall.context` are thin wrappers around these.

use std::collections::BTreeSet;
use std::sync::OnceLock;

use chatrecall_core::context as core_context;
use chatrecall_core::json::Json;
use chatrecall_core::packages as core_packages;
use chatrecall_core::recall as core_recall;
use pyo3::IntoPyObjectExt;
use pyo3::create_exception;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyList, PySet, PyString, PyTuple};

use crate::models::{Fields, SearchHit, fields_repr, fields_tuple, to_json, to_py};
use crate::{Connection, PyErrLater};

create_exception!(
    _core,
    PackageError,
    PyException,
    "A problem to report in one line (no package text in the message)."
);

// ---------------------------------------------------------------------------------------------- errors
fn package_err(
    py: Python<'_>,
    e: core_packages::Error,
    reference: Option<&Bound<'_, PyAny>>,
) -> PyErr {
    use core_packages::Error as E;
    let repr = |s: &str| -> String {
        PyString::new(py, s)
            .repr()
            .map(|r| r.to_string())
            .unwrap_or_else(|_| format!("'{s}'"))
    };
    match e {
        E::Exists(name) => PackageError::new_err(format!(
            "A package named {} already exists. Use --force to replace it.",
            repr(&name)
        )),
        E::UserOwns(name) => PackageError::new_err(format!(
            "The user already has a package named {}, and a model can't change it. Pick another name.",
            repr(&name)
        )),
        E::NotFound => {
            let shown = reference
                .and_then(|r| r.repr().ok())
                .map(|r| r.to_string())
                .unwrap_or_else(|| "''".into());
            PackageError::new_err(format!(
                "No saved package matches {shown}. Run `chatrecall package list` to see them."
            ))
        }
        E::BadJson(msg) => {
            pyo3::exceptions::PyValueError::new_err(format!("stored JSON can't be read: {msg}"))
        }
        E::Sqlite(e) => crate::to_py_err(py, e),
        other => PackageError::new_err(other.to_string()),
    }
}

pub(crate) fn context_err(py: Python<'_>, e: core_context::Error) -> PyErr {
    match e {
        core_context::Error::Archive(e) => crate::archive::archive_err(py, e),
        core_context::Error::Packages(e) => package_err(py, e, None),
        core_context::Error::Sqlite(e) => crate::to_py_err(py, e),
    }
}

fn run<T: Send>(
    py: Python<'_>,
    conn: &Connection,
    f: impl FnOnce(&chatrecall_core::rusqlite::Connection) -> Result<T, PyErrLater> + Send,
) -> PyResult<T> {
    conn.with(py, f)
}

fn ids_set(obj: Option<&Bound<'_, PyAny>>) -> PyResult<Option<BTreeSet<i64>>> {
    match obj {
        None => Ok(None),
        Some(o) if o.is_none() => Ok(None),
        Some(o) => {
            let mut set = BTreeSet::new();
            for item in o.try_iter()? {
                set.insert(item?.extract::<i64>()?);
            }
            Ok(Some(set))
        }
    }
}

// ---------------------------------------------------------------------------------------------- recall
/// The result of `rank`: messages best first, and how they were found. Attributes can be changed, as on the
/// dataclass this replaces.
#[pyclass(module = "chatrecall._core")]
pub struct Ranked {
    #[pyo3(get, set)]
    pub hits: Py<PyAny>,
    #[pyo3(get, set, name = "match")]
    pub match_: Option<String>,
    #[pyo3(get, set)]
    pub note: String,
    #[pyo3(get, set)]
    pub app: Option<String>,
    #[pyo3(get, set)]
    pub app_fell_back: bool,
    #[pyo3(get, set)]
    pub lookups: Py<PyAny>,
    #[pyo3(get, set)]
    pub collapsed: Py<PyAny>,
}

#[pymethods]
impl Ranked {
    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        Ok(format!(
            "Ranked(hits={}, match={:?}, note={}, app={:?}, app_fell_back={}, lookups={}, collapsed={})",
            self.hits.bind(py).repr()?,
            self.match_,
            PyString::new(py, &self.note).repr()?,
            self.app,
            if self.app_fell_back { "True" } else { "False" },
            self.lookups.bind(py).repr()?,
            self.collapsed.bind(py).repr()?
        ))
    }
}

fn ranked_to_py(py: Python<'_>, r: core_recall::Ranked) -> PyResult<Ranked> {
    let hits = PyList::empty(py);
    for h in r.hits {
        hits.append(Py::new(py, SearchHit::from(h))?)?;
    }
    Ok(Ranked {
        hits: hits.into_any().unbind(),
        match_: r.match_,
        note: r.note,
        app: r.app,
        app_fell_back: r.app_fell_back,
        lookups: PySet::new(py, r.lookups)?.into_any().unbind(),
        collapsed: PyList::new(py, r.collapsed)?.into_any().unbind(),
    })
}

/// Find and order messages for `query` (see `crates/core/src/recall.rs`).
#[pyfunction]
#[pyo3(signature = (conn, query, *, limit, app=None, created_before=None, snippet_words=32, originals_only=false))]
#[allow(clippy::too_many_arguments)]
pub fn rank(
    py: Python<'_>,
    conn: &Connection,
    query: String,
    limit: i64,
    app: Option<String>,
    created_before: Option<i64>,
    snippet_words: i64,
    originals_only: bool,
) -> PyResult<Ranked> {
    let r = run(py, conn, move |c| {
        core_recall::rank(
            c,
            &query,
            limit,
            app.as_deref(),
            created_before.into(),
            snippet_words,
            originals_only,
        )
        .map_err(PyErrLater::Sqlite)
    })?;
    ranked_to_py(py, r)
}

#[pyfunction]
#[pyo3(signature = (conn, ids=None))]
pub fn lookup_chat_ids<'py>(
    py: Python<'py>,
    conn: &Connection,
    ids: Option<&Bound<'_, PyAny>>,
) -> PyResult<Bound<'py, PySet>> {
    let ids = ids_set(ids)?;
    let found = run(py, conn, move |c| {
        core_recall::lookup_chat_ids(c, ids.as_ref()).map_err(PyErrLater::Sqlite)
    })?;
    PySet::new(py, found)
}

#[pyfunction]
pub fn current_chat_ids<'py>(
    py: Python<'py>,
    conn: &Connection,
    since: i64,
) -> PyResult<Bound<'py, PySet>> {
    let found = run(py, conn, move |c| {
        core_recall::current_chat_ids(c, since).map_err(PyErrLater::Sqlite)
    })?;
    PySet::new(py, found)
}

#[pyfunction]
pub fn chat_word_counts<'py>(
    py: Python<'py>,
    conn: &Connection,
    words: Vec<String>,
    chat_ids: &Bound<'_, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let ids = ids_set(Some(chat_ids))?.unwrap_or_default();
    let counts = run(py, conn, move |c| {
        let refs: Vec<&str> = words.iter().map(String::as_str).collect();
        core_recall::chat_word_counts(c, &refs, &ids).map_err(PyErrLater::Sqlite)
    })?;
    let d = PyDict::new(py);
    for (k, v) in counts {
        d.set_item(k, v)?;
    }
    Ok(d)
}

#[pyfunction]
pub fn meaningful_words(text: &str) -> Vec<String> {
    core_recall::meaningful_words(text)
        .into_iter()
        .map(str::to_owned)
        .collect()
}

/// Letters and digits only (Python's `[^\W_]+`): "Garden_Party" is two words.
#[pyfunction]
pub fn letter_words(text: &str) -> Vec<String> {
    core_recall::letter_words(text)
        .into_iter()
        .map(str::to_owned)
        .collect()
}

#[pyfunction]
pub fn strip_markup(text: &str) -> (String, usize) {
    core_recall::strip_markup(text)
}

#[pyfunction]
pub fn tokens(text: &str) -> i64 {
    core_packages::tokens(text)
}

// ---------------------------------------------------------------------------------------------- saved packages
#[pyclass(module = "chatrecall._core", frozen)]
pub struct SavedPackage {
    inner: core_packages::SavedPackage,
    sources: OnceLock<Py<PyAny>>,
    saved_by: OnceLock<Py<PyAny>>,
}

impl SavedPackage {
    fn new(p: core_packages::SavedPackage) -> Self {
        SavedPackage {
            inner: p,
            sources: OnceLock::new(),
            saved_by: OnceLock::new(),
        }
    }
}

#[pymethods]
impl SavedPackage {
    #[getter]
    fn id(&self) -> i64 {
        self.inner.id
    }
    #[getter]
    fn name(&self) -> &str {
        &self.inner.name
    }
    #[getter]
    fn key(&self) -> &str {
        &self.inner.key
    }
    #[getter]
    fn body(&self) -> &str {
        &self.inner.body
    }
    #[getter]
    fn topic(&self) -> Option<&str> {
        self.inner.topic.as_deref()
    }
    #[getter]
    fn origin(&self) -> &str {
        &self.inner.origin
    }
    #[getter]
    fn created_at(&self) -> i64 {
        self.inner.created_at
    }
    #[getter]
    fn updated_at(&self) -> i64 {
        self.inner.updated_at
    }
    #[getter]
    fn approved_at(&self) -> Option<i64> {
        self.inner.approved_at
    }
    #[getter]
    fn sources(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        if let Some(o) = self.sources.get() {
            return Ok(o.clone_ref(py));
        }
        let made = to_py(py, &Json::Array(self.inner.sources.clone()))?;
        Ok(self.sources.get_or_init(|| made).clone_ref(py))
    }
    #[getter]
    fn saved_by(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        if let Some(o) = self.saved_by.get() {
            return Ok(o.clone_ref(py));
        }
        let made = to_py(py, &self.inner.saved_by)?;
        Ok(self.saved_by.get_or_init(|| made).clone_ref(py))
    }
    #[getter]
    fn approved_in_app(&self) -> bool {
        self.inner.approved_in_app
    }
    #[getter]
    fn trusted(&self) -> bool {
        self.inner.trusted()
    }
    /// Who saved it, for headings shown to people and models.
    fn label(&self) -> String {
        self.inner.label()
    }
}

impl Fields for SavedPackage {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>> {
        let p = &self.inner;
        Ok(vec![
            ("id", p.id.into_py_any(py)?),
            ("name", p.name.clone().into_py_any(py)?),
            ("key", p.key.clone().into_py_any(py)?),
            ("body", p.body.clone().into_py_any(py)?),
            ("topic", p.topic.clone().into_py_any(py)?),
            ("origin", p.origin.clone().into_py_any(py)?),
            ("created_at", p.created_at.into_py_any(py)?),
            ("updated_at", p.updated_at.into_py_any(py)?),
            ("approved_at", p.approved_at.into_py_any(py)?),
            ("sources", self.sources(py)?),
            ("saved_by", self.saved_by(py)?),
            ("approved_in_app", p.approved_in_app.into_py_any(py)?),
        ])
    }
}

#[pymethods]
impl SavedPackage {
    fn __eq__(slf: &Bound<'_, Self>, other: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
        let py = slf.py();
        let Ok(other) = other.cast::<SavedPackage>() else {
            return Ok(py.NotImplemented());
        };
        let a = fields_tuple(py, slf.get())?;
        let b = fields_tuple(py, other.get())?;
        a.eq(b)?.into_py_any(py)
    }
    fn __hash__(slf: &Bound<'_, Self>) -> PyResult<isize> {
        fields_tuple(slf.py(), slf.get())?.hash()
    }
    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        fields_repr(slf.py(), "SavedPackage", slf.get())
    }
}

fn pkg_py(py: Python<'_>, p: core_packages::SavedPackage) -> PyResult<Py<SavedPackage>> {
    Py::new(py, SavedPackage::new(p))
}

fn str_of(obj: &Bound<'_, PyAny>) -> PyResult<String> {
    obj.str()?.extract()
}

fn opt_json(obj: Option<&Bound<'_, PyAny>>) -> PyResult<Option<Json>> {
    obj.filter(|o| !o.is_none()).map(to_json).transpose()
}

/// By name (any capitalization or spacing) or by number.
#[pyfunction]
pub fn package_get(
    py: Python<'_>,
    conn: &Connection,
    reference: &Bound<'_, PyAny>,
) -> PyResult<Option<Py<SavedPackage>>> {
    let r = str_of(reference)?;
    let found = run(py, conn, move |c| {
        core_packages::get(c, &r).map_err(PyErrLater::Packages)
    })?;
    found.map(|p| pkg_py(py, p)).transpose()
}

#[pyfunction]
pub fn package_all(py: Python<'_>, conn: &Connection) -> PyResult<Vec<Py<SavedPackage>>> {
    let all = run(py, conn, |c| {
        core_packages::all_packages(c).map_err(PyErrLater::Packages)
    })?;
    all.into_iter().map(|p| pkg_py(py, p)).collect()
}

fn not_str_name(name: &Bound<'_, PyAny>) -> Option<PyErr> {
    (!name.is_instance_of::<PyString>())
        .then(|| PackageError::new_err(core_packages::Error::NoName.to_string()))
}

#[pyfunction]
#[pyo3(signature = (conn, name, body, *, topic=None, sources=None, replace=false, now=None))]
#[allow(clippy::too_many_arguments)]
pub fn package_save_user(
    py: Python<'_>,
    conn: &Connection,
    name: &Bound<'_, PyAny>,
    body: String,
    topic: Option<String>,
    sources: Option<&Bound<'_, PyAny>>,
    replace: bool,
    now: Option<i64>,
) -> PyResult<Py<SavedPackage>> {
    if let Some(e) = not_str_name(name) {
        return Err(e);
    }
    let name: String = name.extract()?;
    let sources = opt_json(sources)?;
    let result = py.detach(|| {
        conn.raw(move |c| {
            core_packages::save_user(
                c,
                &name,
                &body,
                topic.as_deref(),
                sources.as_ref(),
                replace,
                now,
            )
        })
    });
    match result {
        Ok(Ok(p)) => pkg_py(py, p),
        Ok(Err(e)) => Err(package_err(py, e, None)),
        Err(e) => Err(e.into_py(py)),
    }
}

#[pyfunction]
#[pyo3(signature = (conn, name, body, *, saved_by=None, sources=None, approved_in_app=false, now=None))]
#[allow(clippy::too_many_arguments)]
pub fn package_save_model(
    py: Python<'_>,
    conn: &Connection,
    name: &Bound<'_, PyAny>,
    body: &Bound<'_, PyAny>,
    saved_by: Option<String>,
    sources: Option<&Bound<'_, PyAny>>,
    approved_in_app: bool,
    now: Option<i64>,
) -> PyResult<(Py<SavedPackage>, bool)> {
    if let Some(e) = not_str_name(name) {
        return Err(e);
    }
    let name: String = name.extract()?;
    if !body.is_instance_of::<PyString>() {
        return Err(PackageError::new_err(
            core_packages::Error::ModelEmpty.to_string(),
        ));
    }
    let body: String = body.extract()?;
    let sources = opt_json(sources)?;
    let result = py.detach(|| {
        conn.raw(move |c| {
            core_packages::save_model(
                c,
                &name,
                &body,
                saved_by.as_deref(),
                sources.as_ref(),
                approved_in_app,
                now,
            )
        })
    });
    match result {
        Ok(Ok((p, updated))) => Ok((pkg_py(py, p)?, updated)),
        Ok(Err(e)) => Err(package_err(py, e, None)),
        Err(e) => Err(e.into_py(py)),
    }
}

#[pyfunction]
#[pyo3(signature = (conn, reference, *, now=None))]
pub fn package_approve(
    py: Python<'_>,
    conn: &Connection,
    reference: &Bound<'_, PyAny>,
    now: Option<i64>,
) -> PyResult<Py<SavedPackage>> {
    let r = str_of(reference)?;
    let result = py.detach(|| conn.raw(move |c| core_packages::approve(c, &r, now)));
    match result {
        Ok(Ok(p)) => pkg_py(py, p),
        Ok(Err(e)) => Err(package_err(py, e, Some(reference))),
        Err(e) => Err(e.into_py(py)),
    }
}

#[pyfunction]
pub fn package_delete(
    py: Python<'_>,
    conn: &Connection,
    reference: &Bound<'_, PyAny>,
) -> PyResult<Py<SavedPackage>> {
    let r = str_of(reference)?;
    let result = py.detach(|| conn.raw(move |c| core_packages::delete(c, &r)));
    match result {
        Ok(Ok(p)) => pkg_py(py, p),
        Ok(Err(e)) => Err(package_err(py, e, Some(reference))),
        Err(e) => Err(e.into_py(py)),
    }
}

#[pyfunction]
pub fn package_for_topic(
    py: Python<'_>,
    conn: &Connection,
    topic: String,
) -> PyResult<Vec<Py<SavedPackage>>> {
    let found = run(py, conn, move |c| {
        core_packages::for_topic(c, &topic).map_err(PyErrLater::Packages)
    })?;
    found.into_iter().map(|p| pkg_py(py, p)).collect()
}

#[pyfunction]
pub fn package_normalize(name: &str) -> String {
    core_packages::normalize(name)
}

#[pyfunction]
pub fn package_as_dict<'py>(
    py: Python<'py>,
    pkg: PyRef<'_, SavedPackage>,
) -> PyResult<Bound<'py, PyDict>> {
    let p = &pkg.inner;
    let d = PyDict::new(py);
    d.set_item("name", &p.name)?;
    d.set_item("topic", &p.topic)?;
    d.set_item("origin", &p.origin)?;
    d.set_item("approved", p.trusted())?;
    d.set_item("saved_by", pkg.saved_by(py)?)?;
    d.set_item("created_at", p.created_at)?;
    d.set_item("updated_at", p.updated_at)?;
    d.set_item("approved_at", p.approved_at)?;
    d.set_item("tokens", core_packages::tokens(&p.body))?;
    d.set_item("sources", pkg.sources(py)?)?;
    Ok(d)
}

// ---------------------------------------------------------------------------------------------- memory packages
/// A memory package: text to give a model, and what went into it. Attributes can be changed, as on the dataclass
/// this replaces.
#[pyclass(module = "chatrecall._core")]
pub struct Package {
    #[pyo3(get, set)]
    pub topic: String,
    #[pyo3(get, set)]
    pub budget: i64,
    #[pyo3(get, set)]
    pub text: String,
    #[pyo3(get, set)]
    pub tokens: i64,
    #[pyo3(get, set)]
    pub chats: Py<PyAny>,
    #[pyo3(get, set)]
    pub messages: i64,
    #[pyo3(get, set)]
    pub left_out: Py<PyAny>,
    #[pyo3(get, set)]
    pub lookups_left_out: i64,
    #[pyo3(get, set)]
    pub saved: Py<PyAny>,
}

#[pymethods]
impl Package {
    #[getter]
    fn empty(&self, py: Python<'_>) -> PyResult<bool> {
        Ok(!self.chats.bind(py).is_truthy()? && !self.saved.bind(py).is_truthy()?)
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        Ok(format!(
            "Package(topic={}, budget={}, tokens={}, chats={}, messages={}, left_out={}, lookups_left_out={}, saved={})",
            PyString::new(py, &self.topic).repr()?,
            self.budget,
            self.tokens,
            self.chats.bind(py).repr()?,
            self.messages,
            self.left_out.bind(py).repr()?,
            self.lookups_left_out,
            self.saved.bind(py).repr()?
        ))
    }
}

/// Assemble a package for `topic` within `budget` tokens (see `crates/core/src/context.rs`).
#[pyfunction]
#[pyo3(signature = (conn, topic, *, budget=None, app=None, created_before=None, include_saved=true))]
pub fn build_package(
    py: Python<'_>,
    conn: &Connection,
    topic: String,
    budget: Option<&Bound<'_, PyAny>>,
    app: Option<String>,
    created_before: Option<i64>,
    include_saved: bool,
) -> PyResult<Package> {
    // Like `int(budget)` in Python: a float or a numeric string works too.
    let budget = match budget {
        None => core_context::DEFAULT_BUDGET,
        Some(b) => py.get_type::<pyo3::types::PyInt>().call1((b,))?.extract()?,
    };
    let result = py.detach(|| {
        conn.raw(move |c| {
            core_context::build_package(
                c,
                &topic,
                budget,
                app.as_deref(),
                created_before.into(),
                include_saved,
            )
        })
    });
    let p = match result {
        Ok(Ok(p)) => p,
        Ok(Err(e)) => return Err(context_err(py, e)),
        Err(e) => return Err(e.into_py(py)),
    };
    Ok(Package {
        topic: p.topic,
        budget: p.budget,
        text: p.text,
        tokens: p.tokens,
        chats: PyList::new(py, p.chats)?.into_any().unbind(),
        messages: p.messages,
        left_out: PyList::new(py, p.left_out)?.into_any().unbind(),
        lookups_left_out: p.lookups_left_out,
        saved: PyList::new(py, p.saved)?.into_any().unbind(),
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add("PackageError", py.get_type::<PackageError>())?;
    m.add_class::<Ranked>()?;
    m.add_class::<SavedPackage>()?;
    m.add_class::<Package>()?;
    m.add("LOOKUP_TOOLS", PyTuple::new(py, core_recall::LOOKUP_TOOLS)?)?;
    m.add("STOPWORDS", PyFrozenSet::new(py, core_recall::stopwords())?)?;
    m.add("PACKAGE_HEADER", core_recall::PACKAGE_HEADER)?;
    m.add("DEFAULT_BUDGET", core_context::DEFAULT_BUDGET)?;
    m.add("MIN_BUDGET", core_context::MIN_BUDGET)?;
    m.add("MAX_BUDGET", core_context::MAX_BUDGET)?;
    let labels = PyDict::new(py);
    for (role, label) in core_context::ROLE_LABELS {
        labels.set_item(role, label)?;
    }
    m.add("ROLE_LABELS", labels)?;
    m.add("MAX_NAME_CHARS", core_packages::MAX_NAME_CHARS)?;
    m.add("MODEL_MAX_TOKENS", core_packages::MODEL_MAX_TOKENS)?;
    for f in [
        wrap_pyfunction!(rank, m)?,
        wrap_pyfunction!(lookup_chat_ids, m)?,
        wrap_pyfunction!(current_chat_ids, m)?,
        wrap_pyfunction!(chat_word_counts, m)?,
        wrap_pyfunction!(meaningful_words, m)?,
        wrap_pyfunction!(letter_words, m)?,
        wrap_pyfunction!(strip_markup, m)?,
        wrap_pyfunction!(tokens, m)?,
        wrap_pyfunction!(package_get, m)?,
        wrap_pyfunction!(package_all, m)?,
        wrap_pyfunction!(package_save_user, m)?,
        wrap_pyfunction!(package_save_model, m)?,
        wrap_pyfunction!(package_approve, m)?,
        wrap_pyfunction!(package_delete, m)?,
        wrap_pyfunction!(package_for_topic, m)?,
        wrap_pyfunction!(package_normalize, m)?,
        wrap_pyfunction!(package_as_dict, m)?,
        wrap_pyfunction!(build_package, m)?,
    ] {
        m.add_function(f)?;
    }
    Ok(())
}
