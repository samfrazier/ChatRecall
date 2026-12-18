// SPDX-License-Identifier: AGPL-3.0-only
//! The settings file, the saver lock and the data folder for Python: `chatrecall.core.settings`,
//! `chatrecall.core.lock` and `chatrecall.core.paths` are thin wrappers.

use std::collections::HashMap;
use std::path::PathBuf;

use chatrecall_core::json::Json;
use chatrecall_core::lock as core_lock;
use chatrecall_core::paths as core_paths;
use chatrecall_core::settings as core;
use pyo3::create_exception;
use pyo3::exceptions::{PyException, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyString, PyTuple};

use crate::models::{to_json, to_py};

create_exception!(
    chatrecall._core,
    SettingsError,
    PyException,
    "The settings file can't be used as it is. The message says which file and what to do."
);

fn settings_err(e: core::Error) -> PyErr {
    match e {
        core::Error::Io(e) => e.into(),
        other => SettingsError::new_err(other.to_string()),
    }
}

/// An environment as a map: the one given, or `os.environ`.
fn env_map(py: Python<'_>, env: Option<&Bound<'_, PyAny>>) -> PyResult<HashMap<String, String>> {
    let environ;
    let env = match env {
        Some(e) => e,
        None => {
            environ = py.import("os")?.getattr("environ")?;
            &environ
        }
    };
    let mut out = HashMap::new();
    for item in env.call_method0("items")?.try_iter()? {
        let (k, v): (String, String) = item?.extract()?;
        out.insert(k, v);
    }
    Ok(out)
}

fn platform_or_current(platform: Option<String>) -> String {
    platform
        .filter(|p| !p.is_empty())
        .unwrap_or_else(|| core_paths::current_platform().to_string())
}

fn home_or_current(home: Option<PathBuf>) -> PathBuf {
    home.filter(|h| !h.as_os_str().is_empty())
        .unwrap_or_else(core_paths::home_dir)
}

/// Where the settings file lives on this OS. Arguments exist so tests can simulate other OSes.
#[pyfunction]
#[pyo3(signature = (*, platform=None, env=None, home=None))]
fn settings_path(
    py: Python<'_>,
    platform: Option<String>,
    env: Option<&Bound<'_, PyAny>>,
    home: Option<PathBuf>,
) -> PyResult<PathBuf> {
    let env = env_map(py, env)?;
    Ok(core::settings_path(
        &platform_or_current(platform),
        &|k| env.get(k).cloned(),
        &home_or_current(home),
    ))
}

/// Return the per-OS data folder. Arguments exist so tests can simulate other OSes.
#[pyfunction]
#[pyo3(signature = (*, platform=None, env=None, home=None))]
fn default_home(
    py: Python<'_>,
    platform: Option<String>,
    env: Option<&Bound<'_, PyAny>>,
    home: Option<PathBuf>,
) -> PyResult<PathBuf> {
    let env = env_map(py, env)?;
    Ok(core_paths::default_home(
        &platform_or_current(platform),
        &|k| env.get(k).cloned(),
        &home_or_current(home),
    ))
}

// ---------------------------------------------------------------------------------------------- Settings
/// What the file says (None: not set). ``extra`` holds keys this version doesn't know, kept as is.
#[pyclass(module = "chatrecall._core", get_all, set_all)]
pub struct Settings {
    path: PathBuf,
    data_folder: Option<PathBuf>,
    jan_folder: Option<PathBuf>,
    lmstudio_folder: Option<PathBuf>,
    interval: Option<f64>,
    mirror_deletions: Option<bool>,
    version: i64,
    extra: Py<PyAny>,
    exists: bool,
}

impl Settings {
    fn from_core(py: Python<'_>, s: core::Settings) -> PyResult<Self> {
        Ok(Settings {
            path: s.path,
            data_folder: s.data_folder,
            jan_folder: s.jan_folder,
            lmstudio_folder: s.lmstudio_folder,
            interval: s.interval,
            mirror_deletions: s.mirror_deletions,
            version: s.version,
            extra: to_py(py, &Json::Object(s.extra))?,
            exists: s.exists,
        })
    }

    fn to_core(&self, py: Python<'_>) -> PyResult<core::Settings> {
        let Json::Object(extra) = to_json(self.extra.bind(py))? else {
            return Err(PyTypeError::new_err("Settings.extra must be a dict"));
        };
        Ok(core::Settings {
            path: self.path.clone(),
            data_folder: self.data_folder.clone(),
            jan_folder: self.jan_folder.clone(),
            lmstudio_folder: self.lmstudio_folder.clone(),
            interval: self.interval,
            mirror_deletions: self.mirror_deletions,
            version: self.version,
            extra,
            exists: self.exists,
        })
    }

    fn fields<'py>(&self, py: Python<'py>) -> PyResult<Vec<(&'static str, Bound<'py, PyAny>)>> {
        Ok(vec![
            ("path", self.path.clone().into_pyobject(py)?.into_any()),
            ("data_folder", self.data_folder.clone().into_pyobject(py)?),
            ("jan_folder", self.jan_folder.clone().into_pyobject(py)?),
            (
                "lmstudio_folder",
                self.lmstudio_folder.clone().into_pyobject(py)?,
            ),
            ("interval", self.interval.into_pyobject(py)?),
            (
                "mirror_deletions",
                self.mirror_deletions.into_pyobject(py)?.into_any(),
            ),
            ("version", self.version.into_pyobject(py)?.into_any()),
            ("extra", self.extra.bind(py).clone()),
            ("exists", PyBool::new(py, self.exists).to_owned().into_any()),
        ])
    }
}

fn repr_of(name: &str, fields: Vec<(&'static str, Bound<'_, PyAny>)>) -> PyResult<String> {
    let mut parts = Vec::new();
    for (k, v) in fields {
        parts.push(format!("{k}={}", v.repr()?));
    }
    Ok(format!("{name}({})", parts.join(", ")))
}

fn values<'py>(
    py: Python<'py>,
    fields: Vec<(&'static str, Bound<'py, PyAny>)>,
) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(py, fields.into_iter().map(|(_, v)| v))
}

#[pymethods]
impl Settings {
    #[new]
    #[pyo3(signature = (path, data_folder=None, jan_folder=None, lmstudio_folder=None, interval=None, mirror_deletions=None, version=core::SETTINGS_VERSION, extra=None, exists=false))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        path: PathBuf,
        data_folder: Option<PathBuf>,
        jan_folder: Option<PathBuf>,
        lmstudio_folder: Option<PathBuf>,
        interval: Option<f64>,
        mirror_deletions: Option<bool>,
        version: i64,
        extra: Option<Py<PyAny>>,
        exists: bool,
    ) -> Self {
        Settings {
            path,
            data_folder,
            jan_folder,
            lmstudio_folder,
            interval,
            mirror_deletions,
            version,
            extra: extra.unwrap_or_else(|| PyDict::new(py).into_any().unbind()),
            exists,
        }
    }

    #[getter]
    fn unknown_keys(&self, py: Python<'_>) -> PyResult<Vec<String>> {
        let mut keys: Vec<String> = self
            .extra
            .bind(py)
            .try_iter()?
            .map(|k| k?.extract::<String>())
            .collect::<PyResult<_>>()?;
        keys.sort();
        Ok(keys)
    }

    /// Written by a newer ChatRecall: readable, but this version won't rewrite it.
    #[getter]
    fn newer(&self) -> bool {
        self.version > core::SETTINGS_VERSION
    }

    fn get<'py>(slf: &Bound<'py, Self>, key: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyAny>> {
        slf.getattr(key)
    }

    fn as_json(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        to_py(py, &self.to_core(py)?.as_json())
    }

    fn __eq__(slf: &Bound<'_, Self>, other: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
        let py = slf.py();
        if !other.get_type().is(slf.get_type()) {
            return Ok(py.NotImplemented());
        }
        let other = other.cast::<Settings>()?;
        let a = values(py, slf.borrow().fields(py)?)?;
        let b = values(py, other.borrow().fields(py)?)?;
        Ok(PyBool::new(py, a.eq(b)?).to_owned().into_any().unbind())
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        repr_of("Settings", slf.borrow().fields(slf.py())?)
    }

    /// Like a dataclass with ``eq``: a mutable value has no hash.
    #[classattr]
    fn __hash__(py: Python<'_>) -> Py<PyAny> {
        py.None()
    }
}

/// Read the settings file. A missing file is not an error: every value is then the default.
#[pyfunction]
#[pyo3(signature = (path=None))]
fn settings_load(py: Python<'_>, path: Option<PathBuf>) -> PyResult<Settings> {
    let path = path
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(core::default_settings_path);
    let loaded = py.detach(move || core::load(&path)).map_err(settings_err)?;
    Settings::from_core(py, loaded)
}

/// Write the settings atomically. Refuses a file made by a newer ChatRecall.
#[pyfunction]
fn settings_save(py: Python<'_>, settings: &Bound<'_, Settings>) -> PyResult<()> {
    let mut s = settings.borrow().to_core(py)?;
    py.detach(|| core::save(&mut s)).map_err(settings_err)?;
    settings.borrow_mut().exists = true;
    Ok(())
}

/// Seconds between checks for new chats: a number, at least 1. Raises ValueError otherwise.
#[pyfunction]
fn parse_interval(value: &Bound<'_, PyAny>) -> PyResult<f64> {
    if value.is_instance_of::<PyBool>() {
        return Err(PyValueError::new_err("not a number"));
    }
    let number = if let Ok(text) = value.cast::<PyString>() {
        let text = text.to_str()?;
        core::parse_float(text).ok_or_else(|| {
            let shown = PyString::new(value.py(), text)
                .repr()
                .map(|r| r.to_string());
            PyValueError::new_err(format!(
                "could not convert string to float: {}",
                shown.unwrap_or_default()
            ))
        })?
    } else {
        // Anything else as Python's float() takes it (numbers, bytes, objects with __float__).
        value
            .py()
            .get_type::<PyFloat>()
            .call1((value,))?
            .extract::<f64>()?
    };
    core::check_interval(number).map_err(|e| PyValueError::new_err(e.to_string()))
}

// ---------------------------------------------------------------------------------------------- resolving
/// The values in effect, each with where it came from (for ``chatrecall config show``).
#[pyclass(module = "chatrecall._core", frozen, get_all)]
pub struct Resolved {
    db_path: PathBuf,
    db_from: String,
    jan_folder: Option<PathBuf>,
    lmstudio_folder: Option<PathBuf>,
    interval: f64,
    interval_from: String,
    mirror_deletions: bool,
    mirror_from: String,
    settings: Py<Settings>,
}

impl Resolved {
    fn fields<'py>(&self, py: Python<'py>) -> PyResult<Vec<(&'static str, Bound<'py, PyAny>)>> {
        Ok(vec![
            (
                "db_path",
                self.db_path.clone().into_pyobject(py)?.into_any(),
            ),
            ("db_from", PyString::new(py, &self.db_from).into_any()),
            ("jan_folder", self.jan_folder.clone().into_pyobject(py)?),
            (
                "lmstudio_folder",
                self.lmstudio_folder.clone().into_pyobject(py)?,
            ),
            ("interval", self.interval.into_pyobject(py)?.into_any()),
            (
                "interval_from",
                PyString::new(py, &self.interval_from).into_any(),
            ),
            (
                "mirror_deletions",
                PyBool::new(py, self.mirror_deletions).to_owned().into_any(),
            ),
            (
                "mirror_from",
                PyString::new(py, &self.mirror_from).into_any(),
            ),
            ("settings", self.settings.bind(py).clone().into_any()),
        ])
    }
}

#[pymethods]
impl Resolved {
    /// Per-app folder overrides, in the shape ``importers.apps.locate`` takes.
    #[getter]
    fn overrides<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("jan", self.jan_folder.clone())?;
        d.set_item("lmstudio", self.lmstudio_folder.clone())?;
        Ok(d)
    }

    fn __eq__(slf: &Bound<'_, Self>, other: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
        let py = slf.py();
        if !other.get_type().is(slf.get_type()) {
            return Ok(py.NotImplemented());
        }
        let other = other.cast::<Resolved>()?;
        let a = values(py, slf.get().fields(py)?)?;
        let b = values(py, other.get().fields(py)?)?;
        Ok(PyBool::new(py, a.eq(b)?).to_owned().into_any().unbind())
    }

    fn __hash__(slf: &Bound<'_, Self>) -> PyResult<isize> {
        values(slf.py(), slf.get().fields(slf.py())?)?.hash()
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        repr_of("Resolved", slf.get().fields(slf.py())?)
    }
}

/// A folder option: None if not given; an empty path if given but false (Python's ``if jan``).
fn option_path(value: Option<&Bound<'_, PyAny>>) -> PyResult<Option<PathBuf>> {
    match value {
        None => Ok(None),
        Some(v) if v.is_none() => Ok(None),
        Some(v) if !v.is_truthy()? => Ok(Some(PathBuf::new())),
        Some(v) => Ok(Some(v.extract()?)),
    }
}

/// Apply the order: command-line option, CHATRECALL_HOME (data folder only), settings file, default.
#[pyfunction]
#[pyo3(signature = (settings, *, db=None, jan_dir=None, lmstudio_dir=None, interval=None, mirror_deletions=None, env=None))]
#[allow(clippy::too_many_arguments)]
fn settings_resolve(
    py: Python<'_>,
    settings: Bound<'_, Settings>,
    db: Option<&Bound<'_, PyAny>>,
    jan_dir: Option<&Bound<'_, PyAny>>,
    lmstudio_dir: Option<&Bound<'_, PyAny>>,
    interval: Option<f64>,
    mirror_deletions: Option<&Bound<'_, PyAny>>,
    env: Option<&Bound<'_, PyAny>>,
) -> PyResult<Resolved> {
    let env = env_map(py, env)?;
    let options = core::Options {
        db: option_path(db)?,
        jan_dir: option_path(jan_dir)?,
        lmstudio_dir: option_path(lmstudio_dir)?,
        interval,
        mirror_deletions: match mirror_deletions {
            Some(v) => v.is_truthy()?,
            None => false,
        },
    };
    let r = core::resolve(
        &settings.borrow().to_core(py)?,
        &options,
        &|k| env.get(k).cloned(),
        core_paths::current_platform(),
        &core_paths::home_dir(),
    );
    Ok(Resolved {
        db_path: r.db_path,
        db_from: r.db_from.to_string(),
        jan_folder: r.jan_folder,
        lmstudio_folder: r.lmstudio_folder,
        interval: r.interval,
        interval_from: r.interval_from.to_string(),
        mirror_deletions: r.mirror_deletions,
        mirror_from: r.mirror_from.to_string(),
        settings: settings.unbind(),
    })
}

// ---------------------------------------------------------------------------------------------- lock
/// A non-blocking, per-process lock. ``try_acquire`` never waits.
#[pyclass(module = "chatrecall._core")]
pub struct SaverLock {
    inner: core_lock::SaverLock,
}

#[pymethods]
impl SaverLock {
    #[new]
    fn new(path: PathBuf) -> Self {
        SaverLock {
            inner: core_lock::SaverLock::new(path),
        }
    }

    #[getter]
    fn path(&self) -> PathBuf {
        self.inner.path().to_path_buf()
    }

    #[getter]
    fn held(&self) -> bool {
        self.inner.held()
    }

    fn try_acquire(&mut self) -> PyResult<bool> {
        Ok(self.inner.try_acquire()?)
    }

    fn release(&mut self) {
        self.inner.release();
    }
}

#[pyfunction]
fn lock_path(db_path: PathBuf) -> PathBuf {
    core_lock::lock_path(&db_path)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add("SettingsError", py.get_type::<SettingsError>())?;
    m.add("SETTINGS_FILENAME", core::SETTINGS_FILENAME)?;
    m.add("SETTINGS_VERSION", core::SETTINGS_VERSION)?;
    m.add("DEFAULT_INTERVAL", core::DEFAULT_INTERVAL)?;
    m.add("MIN_INTERVAL", core::MIN_INTERVAL)?;
    m.add("FOLDER_KEYS", PyTuple::new(py, core::FOLDER_KEYS)?)?;
    m.add("KNOWN_KEYS", PyTuple::new(py, core::KNOWN_KEYS)?)?;
    m.add("APP_DIR_NAME", core_paths::APP_DIR_NAME)?;
    m.add("DATABASE_FILENAME", core_paths::DATABASE_FILENAME)?;
    m.add("LOCK_FILENAME", core_lock::LOCK_FILENAME)?;
    m.add_class::<Settings>()?;
    m.add_class::<Resolved>()?;
    m.add_class::<SaverLock>()?;
    m.add_function(wrap_pyfunction!(settings_path, m)?)?;
    m.add_function(wrap_pyfunction!(default_home, m)?)?;
    m.add_function(wrap_pyfunction!(settings_load, m)?)?;
    m.add_function(wrap_pyfunction!(settings_save, m)?)?;
    m.add_function(wrap_pyfunction!(parse_interval, m)?)?;
    m.add_function(wrap_pyfunction!(settings_resolve, m)?)?;
    m.add_function(wrap_pyfunction!(lock_path, m)?)?;
    Ok(())
}
