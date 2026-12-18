// SPDX-License-Identifier: AGPL-3.0-only
//! The core's data types as Python classes, shaped exactly like the dataclasses they replace: same
//! constructor (positional or keyword, same defaults), read-only attributes, equality and hashing over all
//! fields, the same repr, and `metadata` as a real dict (made once per object, as a dataclass holds it).

use std::sync::OnceLock;

use chatrecall_core::json::Json;
use chatrecall_core::models as core;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

// ---------------------------------------------------------------------------------------------- JSON <-> Python
/// A Python value as JSON, the way `json.dumps` sees it.
pub fn to_json(obj: &Bound<'_, PyAny>) -> PyResult<Json> {
    to_json_depth(obj, 0)
}

fn to_json_depth(obj: &Bound<'_, PyAny>, depth: usize) -> PyResult<Json> {
    if depth > 1000 {
        return Err(PyValueError::new_err("Circular reference detected"));
    }
    if obj.is_none() {
        Ok(Json::Null)
    } else if obj.is_instance_of::<PyBool>() {
        Ok(Json::Bool(obj.extract()?))
    } else if obj.is_instance_of::<PyInt>() {
        Ok(match obj.extract::<i64>() {
            Ok(i) => Json::Int(i),
            Err(_) => Json::BigInt(obj.call_method0("__repr__")?.extract()?),
        })
    } else if obj.is_instance_of::<PyFloat>() {
        Ok(Json::Float(obj.extract()?))
    } else if obj.is_instance_of::<PyString>() {
        Ok(Json::Str(obj.extract()?))
    } else if let Ok(d) = obj.cast::<PyDict>() {
        let mut items = Vec::with_capacity(d.len());
        for (k, v) in d.iter() {
            items.push((json_key(&k)?, to_json_depth(&v, depth + 1)?));
        }
        Ok(Json::Object(items))
    } else if obj.is_instance_of::<PyList>() || obj.is_instance_of::<PyTuple>() {
        let mut items = Vec::new();
        for item in obj.try_iter()? {
            items.push(to_json_depth(&item?, depth + 1)?);
        }
        Ok(Json::Array(items))
    } else {
        let name = obj.get_type().name()?;
        Err(PyTypeError::new_err(format!(
            "Object of type {name} is not JSON serializable"
        )))
    }
}

/// Dict keys as `json.dumps` writes them: str as is; bool, None, int and float converted.
fn json_key(k: &Bound<'_, PyAny>) -> PyResult<String> {
    if k.is_instance_of::<PyString>() {
        k.extract()
    } else if k.is_instance_of::<PyBool>() {
        Ok(if k.extract::<bool>()? {
            "true"
        } else {
            "false"
        }
        .into())
    } else if k.is_none() {
        Ok("null".into())
    } else if k.is_instance_of::<PyInt>() {
        k.call_method0("__repr__")?.extract()
    } else if k.is_instance_of::<PyFloat>() {
        Ok(chatrecall_core::json::python_float_repr(k.extract()?))
    } else {
        let name = k.get_type().name()?;
        Err(PyTypeError::new_err(format!(
            "keys must be str, int, float, bool or None, not {name}"
        )))
    }
}

pub fn to_py(py: Python<'_>, v: &Json) -> PyResult<Py<PyAny>> {
    Ok(match v {
        Json::Null => py.None(),
        Json::Bool(b) => PyBool::new(py, *b).to_owned().into_any().unbind(),
        Json::Int(i) => i.into_pyobject(py)?.into_any().unbind(),
        Json::BigInt(digits) => py.get_type::<PyInt>().call1((digits.as_str(),))?.unbind(),
        Json::Float(f) => f.into_pyobject(py)?.into_any().unbind(),
        Json::Str(s) => s.into_pyobject(py)?.into_any().unbind(),
        Json::Array(items) => {
            let list = PyList::empty(py);
            for item in items {
                list.append(to_py(py, item)?)?;
            }
            list.into_any().unbind()
        }
        Json::Object(items) => {
            let d = PyDict::new(py);
            for (k, item) in items {
                d.set_item(k, to_py(py, item)?)?;
            }
            d.into_any().unbind()
        }
    })
}

/// A metadata dict made from JSON the first time it's read, then kept.
pub struct Meta {
    json: Json,
    obj: OnceLock<Py<PyAny>>,
}

impl Meta {
    pub fn from_json(json: Json) -> Self {
        Meta {
            json,
            obj: OnceLock::new(),
        }
    }

    fn from_obj(obj: Py<PyAny>) -> Self {
        let cell = OnceLock::new();
        let _ = cell.set(obj);
        Meta {
            json: Json::Null,
            obj: cell,
        }
    }

    pub fn get(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        if let Some(o) = self.obj.get() {
            return Ok(o.clone_ref(py));
        }
        let made = to_py(py, &self.json)?;
        Ok(self.obj.get_or_init(|| made).clone_ref(py))
    }
}

// ---------------------------------------------------------------------------------------------- shared dunders
/// What each class lists for equality, hashing and repr: its fields in order.
pub trait Fields {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>>;
}

pub fn fields_tuple<'py, T: Fields>(py: Python<'py>, this: &T) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(py, this.fields(py)?.into_iter().map(|(_, v)| v))
}

pub fn fields_repr<T: Fields>(py: Python<'_>, name: &str, this: &T) -> PyResult<String> {
    let mut parts = Vec::new();
    for (k, v) in this.fields(py)? {
        parts.push(format!("{k}={}", v.bind(py).repr()?));
    }
    Ok(format!("{name}({})", parts.join(", ")))
}

macro_rules! dataclass_dunders {
    ($ty:ident) => {
        #[pymethods]
        impl $ty {
            fn __eq__(slf: &Bound<'_, Self>, other: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
                let py = slf.py();
                // Like a dataclass: only the same class compares; otherwise NotImplemented.
                if !other.get_type().is(&slf.get_type()) {
                    return Ok(py.NotImplemented());
                }
                let other = other.cast::<$ty>()?;
                let a = fields_tuple(py, &*slf.borrow())?;
                let b = fields_tuple(py, &*other.borrow())?;
                Ok(PyBool::new(py, a.eq(b)?).to_owned().into_any().unbind())
            }

            fn __hash__(slf: &Bound<'_, Self>) -> PyResult<isize> {
                fields_tuple(slf.py(), &*slf.borrow())?.hash()
            }

            fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
                fields_repr(slf.py(), stringify!($ty), &*slf.borrow())
            }
        }
    };
}

fn obj<'py, T: IntoPyObject<'py>>(py: Python<'py>, v: T) -> PyResult<Py<PyAny>> {
    v.into_py_any(py)
}

// ---------------------------------------------------------------------------------------------- inputs
/// One chat as an importer sees it in the source app.
#[pyclass(module = "chatrecall._core", frozen, get_all)]
pub struct ConversationIn {
    pub source: String,
    pub source_id: String,
    pub title: Option<String>,
    pub model: Option<String>,
    pub system_prompt: Option<String>,
    pub created_at: Option<i64>,
    pub updated_at: Option<i64>,
    pub metadata: Py<PyAny>,
}

#[pymethods]
impl ConversationIn {
    #[new]
    #[pyo3(signature = (source, source_id, title=None, model=None, system_prompt=None, created_at=None, updated_at=None, metadata=None))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        source: String,
        source_id: String,
        title: Option<String>,
        model: Option<String>,
        system_prompt: Option<String>,
        created_at: Option<i64>,
        updated_at: Option<i64>,
        metadata: Option<Py<PyAny>>,
    ) -> Self {
        let metadata = metadata.unwrap_or_else(|| PyDict::new(py).into_any().unbind());
        ConversationIn {
            source,
            source_id,
            title,
            model,
            system_prompt,
            created_at,
            updated_at,
            metadata,
        }
    }
}

impl ConversationIn {
    pub fn to_core(&self, py: Python<'_>) -> PyResult<core::ConversationIn> {
        Ok(core::ConversationIn {
            source: self.source.clone(),
            source_id: self.source_id.clone(),
            title: self.title.clone(),
            model: self.model.clone(),
            system_prompt: self.system_prompt.clone(),
            created_at: self.created_at,
            updated_at: self.updated_at,
            metadata: to_json(self.metadata.bind(py))?,
        })
    }
}

impl Fields for ConversationIn {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>> {
        Ok(vec![
            ("source", obj(py, &self.source)?),
            ("source_id", obj(py, &self.source_id)?),
            ("title", obj(py, &self.title)?),
            ("model", obj(py, &self.model)?),
            ("system_prompt", obj(py, &self.system_prompt)?),
            ("created_at", obj(py, self.created_at)?),
            ("updated_at", obj(py, self.updated_at)?),
            ("metadata", self.metadata.clone_ref(py)),
        ])
    }
}
dataclass_dunders!(ConversationIn);

/// One message as an importer sees it. `key` identifies the message slot within its chat across syncs.
#[pyclass(module = "chatrecall._core", frozen, get_all)]
pub struct MessageIn {
    pub key: String,
    pub position: i64,
    pub role: String,
    pub content: String,
    pub thinking: Option<String>,
    pub model: Option<String>,
    pub created_at: Option<i64>,
    pub metadata: Py<PyAny>,
}

#[pymethods]
impl MessageIn {
    #[new]
    #[pyo3(signature = (key, position, role, content, thinking=None, model=None, created_at=None, metadata=None))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        key: String,
        position: i64,
        role: Bound<'_, PyAny>,
        content: String,
        thinking: Option<String>,
        model: Option<String>,
        created_at: Option<i64>,
        metadata: Option<Py<PyAny>>,
    ) -> PyResult<Self> {
        let role_str = role
            .extract::<String>()
            .ok()
            .filter(|r| core::check_role(r));
        let Some(role) = role_str else {
            let roles = PyTuple::new(py, core::ROLES)?;
            return Err(PyValueError::new_err(format!(
                "unknown role {}; expected one of {}",
                role.repr()?,
                roles.repr()?
            )));
        };
        let metadata = metadata.unwrap_or_else(|| PyDict::new(py).into_any().unbind());
        Ok(MessageIn {
            key,
            position,
            role,
            content,
            thinking,
            model,
            created_at,
            metadata,
        })
    }

    /// Fingerprint of what the message *says*. Metadata changes don't create revisions.
    #[getter]
    fn content_hash(&self) -> String {
        core::content_hash(&self.role, &self.content, self.thinking.as_deref())
    }
}

impl MessageIn {
    pub fn to_core(&self, py: Python<'_>) -> PyResult<core::MessageIn> {
        Ok(core::MessageIn {
            key: self.key.clone(),
            position: self.position,
            role: self.role.clone(),
            content: self.content.clone(),
            thinking: self.thinking.clone(),
            model: self.model.clone(),
            created_at: self.created_at,
            metadata: to_json(self.metadata.bind(py))?,
        })
    }
}

impl Fields for MessageIn {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>> {
        Ok(vec![
            ("key", obj(py, &self.key)?),
            ("position", obj(py, self.position)?),
            ("role", obj(py, &self.role)?),
            ("content", obj(py, &self.content)?),
            ("thinking", obj(py, &self.thinking)?),
            ("model", obj(py, &self.model)?),
            ("created_at", obj(py, self.created_at)?),
            ("metadata", self.metadata.clone_ref(py)),
        ])
    }
}
dataclass_dunders!(MessageIn);

// ---------------------------------------------------------------------------------------------- stored
#[pyclass(module = "chatrecall._core", frozen)]
pub struct StoredConversation {
    #[pyo3(get)]
    pub id: i64,
    #[pyo3(get)]
    pub source: String,
    #[pyo3(get)]
    pub source_id: String,
    #[pyo3(get)]
    pub title: Option<String>,
    #[pyo3(get)]
    pub model: Option<String>,
    #[pyo3(get)]
    pub system_prompt: Option<String>,
    #[pyo3(get)]
    pub created_at: Option<i64>,
    #[pyo3(get)]
    pub updated_at: Option<i64>,
    #[pyo3(get)]
    pub first_seen_at: i64,
    #[pyo3(get)]
    pub last_synced_at: i64,
    #[pyo3(get)]
    pub source_deleted_at: Option<i64>,
    pub meta: Meta,
}

#[pymethods]
impl StoredConversation {
    #[new]
    #[pyo3(signature = (id, source, source_id, title, model, system_prompt, created_at, updated_at, first_seen_at, last_synced_at, source_deleted_at, metadata))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        id: i64,
        source: String,
        source_id: String,
        title: Option<String>,
        model: Option<String>,
        system_prompt: Option<String>,
        created_at: Option<i64>,
        updated_at: Option<i64>,
        first_seen_at: i64,
        last_synced_at: i64,
        source_deleted_at: Option<i64>,
        metadata: Py<PyAny>,
    ) -> Self {
        StoredConversation {
            id,
            source,
            source_id,
            title,
            model,
            system_prompt,
            created_at,
            updated_at,
            first_seen_at,
            last_synced_at,
            source_deleted_at,
            meta: Meta::from_obj(metadata),
        }
    }

    #[getter]
    fn metadata(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        self.meta.get(py)
    }
}

impl StoredConversation {
    pub fn to_core(&self, py: Python<'_>) -> PyResult<core::StoredConversation> {
        Ok(core::StoredConversation {
            id: self.id,
            source: self.source.clone(),
            source_id: self.source_id.clone(),
            title: self.title.clone(),
            model: self.model.clone(),
            system_prompt: self.system_prompt.clone(),
            created_at: self.created_at,
            updated_at: self.updated_at,
            first_seen_at: self.first_seen_at,
            last_synced_at: self.last_synced_at,
            source_deleted_at: self.source_deleted_at,
            metadata: to_json(self.meta.get(py)?.bind(py))?,
        })
    }
}

impl From<core::StoredConversation> for StoredConversation {
    fn from(c: core::StoredConversation) -> Self {
        StoredConversation {
            id: c.id,
            source: c.source,
            source_id: c.source_id,
            title: c.title,
            model: c.model,
            system_prompt: c.system_prompt,
            created_at: c.created_at,
            updated_at: c.updated_at,
            first_seen_at: c.first_seen_at,
            last_synced_at: c.last_synced_at,
            source_deleted_at: c.source_deleted_at,
            meta: Meta::from_json(c.metadata),
        }
    }
}

impl Fields for StoredConversation {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>> {
        Ok(vec![
            ("id", obj(py, self.id)?),
            ("source", obj(py, &self.source)?),
            ("source_id", obj(py, &self.source_id)?),
            ("title", obj(py, &self.title)?),
            ("model", obj(py, &self.model)?),
            ("system_prompt", obj(py, &self.system_prompt)?),
            ("created_at", obj(py, self.created_at)?),
            ("updated_at", obj(py, self.updated_at)?),
            ("first_seen_at", obj(py, self.first_seen_at)?),
            ("last_synced_at", obj(py, self.last_synced_at)?),
            ("source_deleted_at", obj(py, self.source_deleted_at)?),
            ("metadata", self.meta.get(py)?),
        ])
    }
}
dataclass_dunders!(StoredConversation);

#[pyclass(module = "chatrecall._core", frozen)]
pub struct StoredMessage {
    #[pyo3(get)]
    pub id: i64,
    #[pyo3(get)]
    pub conversation_id: i64,
    #[pyo3(get)]
    pub key: String,
    #[pyo3(get)]
    pub revision: i64,
    #[pyo3(get)]
    pub position: i64,
    #[pyo3(get)]
    pub role: String,
    #[pyo3(get)]
    pub content: String,
    #[pyo3(get)]
    pub thinking: Option<String>,
    #[pyo3(get)]
    pub model: Option<String>,
    #[pyo3(get)]
    pub created_at: Option<i64>,
    #[pyo3(get)]
    pub first_seen_at: i64,
    #[pyo3(get)]
    pub superseded_at: Option<i64>,
    pub meta: Meta,
}

#[pymethods]
impl StoredMessage {
    #[new]
    #[pyo3(signature = (id, conversation_id, key, revision, position, role, content, thinking, model, created_at, first_seen_at, superseded_at, metadata))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        id: i64,
        conversation_id: i64,
        key: String,
        revision: i64,
        position: i64,
        role: String,
        content: String,
        thinking: Option<String>,
        model: Option<String>,
        created_at: Option<i64>,
        first_seen_at: i64,
        superseded_at: Option<i64>,
        metadata: Py<PyAny>,
    ) -> Self {
        StoredMessage {
            id,
            conversation_id,
            key,
            revision,
            position,
            role,
            content,
            thinking,
            model,
            created_at,
            first_seen_at,
            superseded_at,
            meta: Meta::from_obj(metadata),
        }
    }

    #[getter]
    fn metadata(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        self.meta.get(py)
    }

    #[getter]
    fn is_current(&self) -> bool {
        self.superseded_at.is_none()
    }
}

impl From<core::StoredMessage> for StoredMessage {
    fn from(m: core::StoredMessage) -> Self {
        StoredMessage {
            id: m.id,
            conversation_id: m.conversation_id,
            key: m.key,
            revision: m.revision,
            position: m.position,
            role: m.role,
            content: m.content,
            thinking: m.thinking,
            model: m.model,
            created_at: m.created_at,
            first_seen_at: m.first_seen_at,
            superseded_at: m.superseded_at,
            meta: Meta::from_json(m.metadata),
        }
    }
}

impl Fields for StoredMessage {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>> {
        Ok(vec![
            ("id", obj(py, self.id)?),
            ("conversation_id", obj(py, self.conversation_id)?),
            ("key", obj(py, &self.key)?),
            ("revision", obj(py, self.revision)?),
            ("position", obj(py, self.position)?),
            ("role", obj(py, &self.role)?),
            ("content", obj(py, &self.content)?),
            ("thinking", obj(py, &self.thinking)?),
            ("model", obj(py, &self.model)?),
            ("created_at", obj(py, self.created_at)?),
            ("first_seen_at", obj(py, self.first_seen_at)?),
            ("superseded_at", obj(py, self.superseded_at)?),
            ("metadata", self.meta.get(py)?),
        ])
    }
}
dataclass_dunders!(StoredMessage);

// ---------------------------------------------------------------------------------------------- results
#[pyclass(module = "chatrecall._core", frozen, get_all)]
pub struct SyncResult {
    pub conversation_id: i64,
    pub created: bool,
    pub added: i64,
    pub revised: i64,
    pub restored: i64,
    pub updated: i64,
    pub superseded: i64,
    pub unchanged: i64,
    pub details_changed: bool,
}

#[pymethods]
impl SyncResult {
    #[new]
    #[pyo3(signature = (conversation_id, created, added=0, revised=0, restored=0, updated=0, superseded=0, unchanged=0, details_changed=false))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        conversation_id: i64,
        created: bool,
        added: i64,
        revised: i64,
        restored: i64,
        updated: i64,
        superseded: i64,
        unchanged: i64,
        details_changed: bool,
    ) -> Self {
        SyncResult {
            conversation_id,
            created,
            added,
            revised,
            restored,
            updated,
            superseded,
            unchanged,
            details_changed,
        }
    }

    #[getter]
    fn changed(&self) -> bool {
        self.to_core().changed()
    }
}

impl SyncResult {
    fn to_core(&self) -> core::SyncResult {
        core::SyncResult {
            conversation_id: self.conversation_id,
            created: self.created,
            added: self.added,
            revised: self.revised,
            restored: self.restored,
            updated: self.updated,
            superseded: self.superseded,
            unchanged: self.unchanged,
            details_changed: self.details_changed,
        }
    }
}

impl From<core::SyncResult> for SyncResult {
    fn from(r: core::SyncResult) -> Self {
        SyncResult {
            conversation_id: r.conversation_id,
            created: r.created,
            added: r.added,
            revised: r.revised,
            restored: r.restored,
            updated: r.updated,
            superseded: r.superseded,
            unchanged: r.unchanged,
            details_changed: r.details_changed,
        }
    }
}

impl Fields for SyncResult {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>> {
        Ok(vec![
            ("conversation_id", obj(py, self.conversation_id)?),
            ("created", obj(py, self.created)?),
            ("added", obj(py, self.added)?),
            ("revised", obj(py, self.revised)?),
            ("restored", obj(py, self.restored)?),
            ("updated", obj(py, self.updated)?),
            ("superseded", obj(py, self.superseded)?),
            ("unchanged", obj(py, self.unchanged)?),
            ("details_changed", obj(py, self.details_changed)?),
        ])
    }
}
dataclass_dunders!(SyncResult);

#[pyclass(module = "chatrecall._core", frozen, get_all)]
pub struct ConversationSummary {
    pub conversation: Py<StoredConversation>,
    pub message_count: i64,
}

#[pymethods]
impl ConversationSummary {
    #[new]
    fn new(conversation: Py<StoredConversation>, message_count: i64) -> Self {
        ConversationSummary {
            conversation,
            message_count,
        }
    }
}

impl Fields for ConversationSummary {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>> {
        Ok(vec![
            ("conversation", self.conversation.clone_ref(py).into_any()),
            ("message_count", obj(py, self.message_count)?),
        ])
    }
}
dataclass_dunders!(ConversationSummary);

#[pyclass(module = "chatrecall._core", frozen)]
pub struct SyncRun {
    #[pyo3(get)]
    pub source: String,
    #[pyo3(get)]
    pub started_at: i64,
    #[pyo3(get)]
    pub finished_at: i64,
    pub meta: Meta,
}

#[pymethods]
impl SyncRun {
    #[new]
    fn new(source: String, started_at: i64, finished_at: i64, summary: Py<PyAny>) -> Self {
        SyncRun {
            source,
            started_at,
            finished_at,
            meta: Meta::from_obj(summary),
        }
    }

    #[getter]
    fn summary(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        self.meta.get(py)
    }
}

impl From<core::SyncRun> for SyncRun {
    fn from(r: core::SyncRun) -> Self {
        SyncRun {
            source: r.source,
            started_at: r.started_at,
            finished_at: r.finished_at,
            meta: Meta::from_json(r.summary),
        }
    }
}

impl Fields for SyncRun {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>> {
        Ok(vec![
            ("source", obj(py, &self.source)?),
            ("started_at", obj(py, self.started_at)?),
            ("finished_at", obj(py, self.finished_at)?),
            ("summary", self.meta.get(py)?),
        ])
    }
}
dataclass_dunders!(SyncRun);

/// One search result. Built by search (ported in R3); here so every data type lives in the core.
#[pyclass(module = "chatrecall._core", frozen, get_all)]
pub struct SearchHit {
    pub message_id: i64,
    pub conversation_id: i64,
    pub source: String,
    pub source_id: String,
    pub conversation_title: Option<String>,
    pub key: String,
    pub revision: i64,
    pub position: i64,
    pub role: String,
    pub snippet: String,
    pub score: f64,
    pub is_current: bool,
    pub created_at: Option<i64>,
    pub chat_time: Option<i64>,
}

#[pymethods]
impl SearchHit {
    #[new]
    #[pyo3(signature = (message_id, conversation_id, source, source_id, conversation_title, key, revision, position, role, snippet, score, is_current, created_at, chat_time=None))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        message_id: i64,
        conversation_id: i64,
        source: String,
        source_id: String,
        conversation_title: Option<String>,
        key: String,
        revision: i64,
        position: i64,
        role: String,
        snippet: String,
        score: f64,
        is_current: bool,
        created_at: Option<i64>,
        chat_time: Option<i64>,
    ) -> Self {
        SearchHit {
            message_id,
            conversation_id,
            source,
            source_id,
            conversation_title,
            key,
            revision,
            position,
            role,
            snippet,
            score,
            is_current,
            created_at,
            chat_time,
        }
    }
}

impl Fields for SearchHit {
    fn fields(&self, py: Python<'_>) -> PyResult<Vec<(&'static str, Py<PyAny>)>> {
        Ok(vec![
            ("message_id", obj(py, self.message_id)?),
            ("conversation_id", obj(py, self.conversation_id)?),
            ("source", obj(py, &self.source)?),
            ("source_id", obj(py, &self.source_id)?),
            ("conversation_title", obj(py, &self.conversation_title)?),
            ("key", obj(py, &self.key)?),
            ("revision", obj(py, self.revision)?),
            ("position", obj(py, self.position)?),
            ("role", obj(py, &self.role)?),
            ("snippet", obj(py, &self.snippet)?),
            ("score", obj(py, self.score)?),
            ("is_current", obj(py, self.is_current)?),
            ("created_at", obj(py, self.created_at)?),
            ("chat_time", obj(py, self.chat_time)?),
        ])
    }
}
dataclass_dunders!(SearchHit);

// ---------------------------------------------------------------------------------------------- functions
#[pyfunction]
#[pyo3(signature = (title, /))]
pub fn is_incognito(title: Option<&str>) -> bool {
    core::is_incognito(title)
}

/// `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`, as the archive stores it.
#[pyfunction]
pub fn json_dumps(value: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(chatrecall_core::json::dump(&to_json(value)?))
}

/// `json.loads`, as the archive reads what it stored.
#[pyfunction]
pub fn json_loads(py: Python<'_>, text: &str) -> PyResult<Py<PyAny>> {
    let v = chatrecall_core::json::parse(text).map_err(|e| PyValueError::new_err(e.to_string()))?;
    to_py(py, &v)
}

#[pyfunction]
pub fn content_hash(role: &str, content: &str, thinking: Option<&str>) -> String {
    core::content_hash(role, content, thinking)
}
