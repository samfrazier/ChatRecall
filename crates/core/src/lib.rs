// SPDX-License-Identifier: AGPL-3.0-only
//! ChatRecall's core, shared by every front end (today the Python package; later the apps).
//!
//! It is ported from Python one module at a time (see ROADMAP, "Porting the core to Rust"). Every
//! connection to the archive is opened here, with the SQLite bundled into this crate: two different
//! SQLite copies in one process release each other's file locks, so nothing else may open the archive.

pub mod archive;
pub mod changes;
pub mod context;
pub mod copies;
pub mod database;
pub mod datafolder;
pub mod export;
pub mod json;
pub mod lock;
pub mod models;
pub mod packages;
pub mod paths;
pub mod recall;
pub mod search;
pub mod settings;
pub mod text;
pub mod tools;

pub use database::Archive;
pub use rusqlite;
