// SPDX-License-Identifier: AGPL-3.0-only
//! JSON exactly as ChatRecall's Python code wrote it, so archives stay byte-identical across the port.
//!
//! Metadata is stored as `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`, and
//! the archive decides "did this change?" by comparing those strings. So [`dump`] reproduces that output
//! byte for byte (including Python's float formatting and `NaN` / `Infinity`), and [`parse`] reads what
//! Python's `json.loads` reads (including `NaN`, `Infinity`, big integers, and "last duplicate key wins").

use std::fmt::Write;

#[derive(Debug, Clone, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    Int(i64),
    /// An integer too big for i64, as its decimal digits (Python ints have no limit).
    BigInt(String),
    Float(f64),
    Str(String),
    Array(Vec<Json>),
    /// Keys in insertion order (as Python dicts keep them); unique.
    Object(Vec<(String, Json)>),
}

impl Json {
    pub fn empty_object() -> Json {
        Json::Object(Vec::new())
    }

    pub fn get(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Object(items) => items.iter().find(|(k, _)| k == key).map(|(_, v)| v),
            _ => None,
        }
    }
}

// ---------------------------------------------------------------------------------------------- dump
/// How `json.dumps` was called: the archive, saved packages and exports each used different arguments.
#[derive(Debug, Clone, Copy)]
pub struct Style {
    pub sort_keys: bool,
    pub ensure_ascii: bool,
    /// `indent=N`: items on their own lines, and "," between them (Python's default with an indent).
    pub indent: Option<usize>,
    /// Between items and between a key and its value, when not indented.
    pub item_sep: &'static str,
    pub key_sep: &'static str,
}

/// `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`: how the archive stores JSON.
pub const ARCHIVE: Style = Style {
    sort_keys: true,
    ensure_ascii: false,
    indent: None,
    item_sep: ",",
    key_sep: ":",
};
/// Plain `json.dumps(value)`: saved packages' metadata.
pub const PLAIN: Style = Style {
    sort_keys: false,
    ensure_ascii: true,
    indent: None,
    item_sep: ", ",
    key_sep: ": ",
};
/// `json.dumps(value, ensure_ascii=False)`: JSONL exports.
pub const UNICODE: Style = Style {
    sort_keys: false,
    ensure_ascii: false,
    indent: None,
    item_sep: ", ",
    key_sep: ": ",
};
/// `json.dumps(value, ensure_ascii=False, indent=2)`: JSON exports.
pub const PRETTY: Style = Style {
    sort_keys: false,
    ensure_ascii: false,
    indent: Some(2),
    item_sep: ",",
    key_sep: ": ",
};

/// `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`, as the archive stores it.
pub fn dump(value: &Json) -> String {
    dump_with(value, &ARCHIVE)
}

/// Plain `json.dumps(value)`: keys in their own order, `", "` and `": "` between items, and every character
/// outside printable ASCII escaped (`\u00e9`, surrogate pairs above U+FFFF). Saved packages store metadata so.
pub fn dump_plain(value: &Json) -> String {
    dump_with(value, &PLAIN)
}

pub fn dump_with(value: &Json, style: &Style) -> String {
    let mut out = String::new();
    write_styled(&mut out, value, style, 0);
    out
}

fn newline(out: &mut String, style: &Style, level: usize) {
    if let Some(n) = style.indent {
        out.push('\n');
        out.extend(std::iter::repeat_n(' ', n * level));
    }
}

fn write_styled(out: &mut String, value: &Json, style: &Style, level: usize) {
    let item_sep = if style.indent.is_some() {
        ","
    } else {
        style.item_sep
    };
    match value {
        Json::Null => out.push_str("null"),
        Json::Bool(true) => out.push_str("true"),
        Json::Bool(false) => out.push_str("false"),
        Json::Int(i) => {
            let _ = write!(out, "{i}");
        }
        Json::BigInt(digits) => out.push_str(digits),
        Json::Float(f) => out.push_str(&python_float_repr(*f)),
        Json::Str(s) => write_string(out, s, style.ensure_ascii),
        Json::Array(items) => {
            if items.is_empty() {
                out.push_str("[]");
                return;
            }
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(item_sep);
                }
                newline(out, style, level + 1);
                write_styled(out, item, style, level + 1);
            }
            newline(out, style, level);
            out.push(']');
        }
        Json::Object(items) => {
            if items.is_empty() {
                out.push_str("{}");
                return;
            }
            let mut ordered: Vec<&(String, Json)> = items.iter().collect();
            if style.sort_keys {
                // Python sorts str keys by code point; UTF-8 byte order is the same order.
                ordered.sort_by(|a, b| a.0.as_bytes().cmp(b.0.as_bytes()));
            }
            out.push('{');
            for (i, (k, v)) in ordered.into_iter().enumerate() {
                if i > 0 {
                    out.push_str(item_sep);
                }
                newline(out, style, level + 1);
                write_string(out, k, style.ensure_ascii);
                out.push_str(style.key_sep);
                write_styled(out, v, style, level + 1);
            }
            newline(out, style, level);
            out.push('}');
        }
    }
}

fn write_string(out: &mut String, s: &str, ensure_ascii: bool) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => {
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c if ensure_ascii && !(' '..='~').contains(&c) => {
                let mut units = [0u16; 2];
                for u in c.encode_utf16(&mut units) {
                    let _ = write!(out, "\\u{:04x}", u);
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

impl Json {
    /// Python's `bool(value)`.
    pub fn truthy(&self) -> bool {
        match self {
            Json::Null => false,
            Json::Bool(b) => *b,
            Json::Int(i) => *i != 0,
            Json::BigInt(_) => true,
            Json::Float(f) => *f != 0.0,
            Json::Str(s) => !s.is_empty(),
            Json::Array(a) => !a.is_empty(),
            Json::Object(o) => !o.is_empty(),
        }
    }

    /// Python's `str(value)` for the scalars an f-string shows (`None`, `True`, numbers, text).
    pub fn py_str(&self) -> String {
        match self {
            Json::Null => "None".into(),
            Json::Bool(true) => "True".into(),
            Json::Bool(false) => "False".into(),
            Json::Int(i) => i.to_string(),
            Json::BigInt(d) => d.clone(),
            Json::Float(f) => python_float_repr(*f)
                .replace("Infinity", "inf")
                .replace("NaN", "nan"),
            Json::Str(s) => s.clone(),
            other => dump_with(other, &UNICODE),
        }
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            Json::Str(s) => Some(s),
            _ => None,
        }
    }
}

/// Python's `repr(float)` (and so `json.dumps`): the shortest digits that read back as the same number,
/// in fixed notation from 1e-4 up to 1e16, otherwise like `1e-05` / `1.5e+16`.
pub fn python_float_repr(f: f64) -> String {
    if f.is_nan() {
        return "NaN".into();
    }
    if f.is_infinite() {
        return if f > 0.0 {
            "Infinity".into()
        } else {
            "-Infinity".into()
        };
    }
    // Rust's `{:e}` gives the shortest digit count that reads back as `f`. When two spellings of that length
    // both read back (a tie), Python picks the one nearest the exact value, rounding half to even; Rust's
    // exactly rounded `{:.N e}` does the same, so it chooses the digits.
    let shortest = format!("{f:e}");
    let n_digits = shortest
        .split('e')
        .next()
        .unwrap_or("")
        .chars()
        .filter(|c| c.is_ascii_digit())
        .count();
    let sci = format!("{f:.prec$e}", prec = n_digits.saturating_sub(1));
    let (mantissa, exp) = sci
        .split_once('e')
        .expect("float formatted with an exponent");
    let negative = mantissa.starts_with('-');
    let digits: String = mantissa.chars().filter(|c| c.is_ascii_digit()).collect();
    let exp: i32 = exp.parse().expect("exponent is a number");
    let decpt = exp + 1; // the value is 0.DIGITS x 10^decpt
    let n = digits.len() as i32;
    let mut out = String::new();
    if negative {
        out.push('-');
    }
    if -4 < decpt && decpt <= 16 {
        if decpt <= 0 {
            out.push_str("0.");
            out.extend(std::iter::repeat_n('0', (-decpt) as usize));
            out.push_str(&digits);
        } else if decpt >= n {
            out.push_str(&digits);
            out.extend(std::iter::repeat_n('0', (decpt - n) as usize));
            out.push_str(".0");
        } else {
            out.push_str(&digits[..decpt as usize]);
            out.push('.');
            out.push_str(&digits[decpt as usize..]);
        }
    } else {
        out.push_str(&digits[..1]);
        if n > 1 {
            out.push('.');
            out.push_str(&digits[1..]);
        }
        let e = decpt - 1;
        let _ = write!(out, "e{}{:02}", if e < 0 { '-' } else { '+' }, e.abs());
    }
    out
}

// ---------------------------------------------------------------------------------------------- serde
/// With the `serde` feature, [`Json`] is written as the JSON value it holds (objects keep their key order). A
/// `BigInt` is written as its digits in a string, so no digit is lost; it is read back as a string. `NaN` and
/// infinities follow the serializer (serde_json writes `null`). This is for showing values in an app; the archive
/// itself still stores exactly what [`dump`] writes.
#[cfg(feature = "serde")]
mod serde_impl {
    use super::Json;
    use serde::de::{self, MapAccess, SeqAccess, Visitor};
    use serde::ser::{SerializeMap, SerializeSeq};
    use serde::{Deserialize, Deserializer, Serialize, Serializer};
    use std::fmt;

    impl Serialize for Json {
        fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
            match self {
                Json::Null => s.serialize_unit(),
                Json::Bool(b) => s.serialize_bool(*b),
                Json::Int(n) => s.serialize_i64(*n),
                Json::BigInt(digits) => s.serialize_str(digits),
                Json::Float(f) => s.serialize_f64(*f),
                Json::Str(text) => s.serialize_str(text),
                Json::Array(items) => {
                    let mut seq = s.serialize_seq(Some(items.len()))?;
                    for item in items {
                        seq.serialize_element(item)?;
                    }
                    seq.end()
                }
                Json::Object(items) => {
                    let mut map = s.serialize_map(Some(items.len()))?;
                    for (k, v) in items {
                        map.serialize_entry(k, v)?;
                    }
                    map.end()
                }
            }
        }
    }

    struct JsonVisitor;

    impl<'de> Visitor<'de> for JsonVisitor {
        type Value = Json;

        fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
            f.write_str("a JSON value")
        }
        fn visit_unit<E>(self) -> Result<Json, E> {
            Ok(Json::Null)
        }
        fn visit_none<E>(self) -> Result<Json, E> {
            Ok(Json::Null)
        }
        fn visit_some<D: Deserializer<'de>>(self, d: D) -> Result<Json, D::Error> {
            Json::deserialize(d)
        }
        fn visit_bool<E>(self, b: bool) -> Result<Json, E> {
            Ok(Json::Bool(b))
        }
        fn visit_i64<E>(self, n: i64) -> Result<Json, E> {
            Ok(Json::Int(n))
        }
        fn visit_u64<E>(self, n: u64) -> Result<Json, E> {
            Ok(i64::try_from(n).map_or_else(|_| Json::BigInt(n.to_string()), Json::Int))
        }
        fn visit_i128<E>(self, n: i128) -> Result<Json, E> {
            Ok(i64::try_from(n).map_or_else(|_| Json::BigInt(n.to_string()), Json::Int))
        }
        fn visit_u128<E>(self, n: u128) -> Result<Json, E> {
            Ok(i64::try_from(n).map_or_else(|_| Json::BigInt(n.to_string()), Json::Int))
        }
        fn visit_f64<E>(self, f: f64) -> Result<Json, E> {
            Ok(Json::Float(f))
        }
        fn visit_str<E: de::Error>(self, s: &str) -> Result<Json, E> {
            Ok(Json::Str(s.to_owned()))
        }
        fn visit_string<E>(self, s: String) -> Result<Json, E> {
            Ok(Json::Str(s))
        }
        fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Json, A::Error> {
            let mut items = Vec::new();
            while let Some(item) = seq.next_element()? {
                items.push(item);
            }
            Ok(Json::Array(items))
        }
        fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Json, A::Error> {
            // As json.loads and [`parse`](super::parse) do: a repeated key keeps its first place, last value wins.
            let mut items: Vec<(String, Json)> = Vec::new();
            while let Some((k, v)) = map.next_entry::<String, Json>()? {
                match items.iter_mut().find(|(key, _)| *key == k) {
                    Some(slot) => slot.1 = v,
                    None => items.push((k, v)),
                }
            }
            Ok(Json::Object(items))
        }
    }

    impl<'de> Deserialize<'de> for Json {
        fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Json, D::Error> {
            d.deserialize_any(JsonVisitor)
        }
    }
}

// ---------------------------------------------------------------------------------------------- parse
#[derive(Debug, Clone, PartialEq)]
pub struct ParseError(pub String);

impl std::fmt::Display for ParseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for ParseError {}

/// Read JSON the way Python's `json.loads` does.
pub fn parse(text: &str) -> Result<Json, ParseError> {
    let mut p = Parser {
        s: text.as_bytes(),
        text,
        i: 0,
    };
    p.ws();
    let v = p.value()?;
    p.ws();
    if p.i != p.s.len() {
        return Err(p.err("Extra data"));
    }
    Ok(v)
}

struct Parser<'a> {
    s: &'a [u8],
    text: &'a str,
    i: usize,
}

impl Parser<'_> {
    fn err(&self, what: &str) -> ParseError {
        ParseError(format!(
            "{what} at char {}",
            self.text[..self.i.min(self.text.len())].chars().count()
        ))
    }

    fn ws(&mut self) {
        while self.i < self.s.len() && matches!(self.s[self.i], b' ' | b'\t' | b'\n' | b'\r') {
            self.i += 1;
        }
    }

    fn eat(&mut self, lit: &str) -> bool {
        if self.s[self.i..].starts_with(lit.as_bytes()) {
            self.i += lit.len();
            true
        } else {
            false
        }
    }

    fn value(&mut self) -> Result<Json, ParseError> {
        match self.s.get(self.i) {
            None => Err(self.err("Expecting value")),
            Some(b'{') => self.object(),
            Some(b'[') => self.array(),
            Some(b'"') => Ok(Json::Str(self.string()?)),
            Some(b'n') if self.eat("null") => Ok(Json::Null),
            Some(b't') if self.eat("true") => Ok(Json::Bool(true)),
            Some(b'f') if self.eat("false") => Ok(Json::Bool(false)),
            Some(b'N') if self.eat("NaN") => Ok(Json::Float(f64::NAN)),
            Some(b'I') if self.eat("Infinity") => Ok(Json::Float(f64::INFINITY)),
            Some(b'-') if self.s[self.i..].starts_with(b"-Infinity") => {
                self.i += "-Infinity".len();
                Ok(Json::Float(f64::NEG_INFINITY))
            }
            Some(b'-' | b'0'..=b'9') => self.number(),
            Some(_) => Err(self.err("Expecting value")),
        }
    }

    fn number(&mut self) -> Result<Json, ParseError> {
        let start = self.i;
        if self.s[self.i] == b'-' {
            self.i += 1;
        }
        let int_start = self.i;
        match self.s.get(self.i) {
            Some(b'0') => self.i += 1,
            Some(b'1'..=b'9') => {
                while matches!(self.s.get(self.i), Some(b'0'..=b'9')) {
                    self.i += 1;
                }
            }
            _ => {
                self.i = start;
                return Err(self.err("Expecting value"));
            }
        }
        let _ = int_start;
        let mut float = false;
        if self.s.get(self.i) == Some(&b'.') && matches!(self.s.get(self.i + 1), Some(b'0'..=b'9'))
        {
            float = true;
            self.i += 1;
            while matches!(self.s.get(self.i), Some(b'0'..=b'9')) {
                self.i += 1;
            }
        }
        if matches!(self.s.get(self.i), Some(b'e' | b'E')) {
            let mut j = self.i + 1;
            if matches!(self.s.get(j), Some(b'+' | b'-')) {
                j += 1;
            }
            if matches!(self.s.get(j), Some(b'0'..=b'9')) {
                float = true;
                while matches!(self.s.get(j), Some(b'0'..=b'9')) {
                    j += 1;
                }
                self.i = j;
            }
        }
        let text = &self.text[start..self.i];
        if float {
            return text
                .parse::<f64>()
                .map(Json::Float)
                .map_err(|_| self.err("Bad number"));
        }
        Ok(match text.parse::<i64>() {
            Ok(i) => Json::Int(i),
            // Python reads any size; "-0" reads as 0.
            Err(_) => Json::BigInt(text.to_string()),
        })
    }

    fn string(&mut self) -> Result<String, ParseError> {
        self.i += 1; // opening quote
        let mut out = String::new();
        loop {
            let Some(&b) = self.s.get(self.i) else {
                return Err(self.err("Unterminated string"));
            };
            match b {
                b'"' => {
                    self.i += 1;
                    return Ok(out);
                }
                b'\\' => {
                    self.i += 1;
                    let Some(&e) = self.s.get(self.i) else {
                        return Err(self.err("Unterminated string"));
                    };
                    self.i += 1;
                    match e {
                        b'"' => out.push('"'),
                        b'\\' => out.push('\\'),
                        b'/' => out.push('/'),
                        b'b' => out.push('\u{8}'),
                        b'f' => out.push('\u{c}'),
                        b'n' => out.push('\n'),
                        b'r' => out.push('\r'),
                        b't' => out.push('\t'),
                        b'u' => {
                            let hi = self.hex4()?;
                            let code = if (0xD800..0xDC00).contains(&hi)
                                && self.s[self.i..].starts_with(b"\\u")
                            {
                                let save = self.i;
                                self.i += 2;
                                let lo = self.hex4()?;
                                if (0xDC00..0xE000).contains(&lo) {
                                    0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00)
                                } else {
                                    self.i = save;
                                    hi
                                }
                            } else {
                                hi
                            };
                            match char::from_u32(code) {
                                Some(c) => out.push(c),
                                // Python keeps a lone surrogate; it can't be stored as UTF-8 anyway.
                                None => return Err(self.err("Unpaired surrogate")),
                            }
                        }
                        _ => return Err(self.err("Invalid \\escape")),
                    }
                }
                0..=0x1f => return Err(self.err("Invalid control character")),
                _ => {
                    // Copy one whole UTF-8 character.
                    let ch = self.text[self.i..].chars().next().expect("valid UTF-8");
                    out.push(ch);
                    self.i += ch.len_utf8();
                }
            }
        }
    }

    fn hex4(&mut self) -> Result<u32, ParseError> {
        let h = self
            .text
            .get(self.i..self.i + 4)
            .ok_or_else(|| self.err("Invalid \\uXXXX escape"))?;
        let v = u32::from_str_radix(h, 16).map_err(|_| self.err("Invalid \\uXXXX escape"))?;
        if !h.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(self.err("Invalid \\uXXXX escape"));
        }
        self.i += 4;
        Ok(v)
    }

    fn array(&mut self) -> Result<Json, ParseError> {
        self.i += 1;
        let mut items = Vec::new();
        self.ws();
        if self.eat("]") {
            return Ok(Json::Array(items));
        }
        loop {
            self.ws();
            items.push(self.value()?);
            self.ws();
            if self.eat(",") {
                continue;
            }
            if self.eat("]") {
                return Ok(Json::Array(items));
            }
            return Err(self.err("Expecting ',' delimiter"));
        }
    }

    fn object(&mut self) -> Result<Json, ParseError> {
        self.i += 1;
        let mut items: Vec<(String, Json)> = Vec::new();
        self.ws();
        if self.eat("}") {
            return Ok(Json::Object(items));
        }
        loop {
            self.ws();
            if self.s.get(self.i) != Some(&b'"') {
                return Err(self.err("Expecting property name enclosed in double quotes"));
            }
            let key = self.string()?;
            self.ws();
            if !self.eat(":") {
                return Err(self.err("Expecting ':' delimiter"));
            }
            self.ws();
            let value = self.value()?;
            // Like a Python dict: a repeated key keeps its first position and takes the last value.
            match items.iter_mut().find(|(k, _)| *k == key) {
                Some(slot) => slot.1 = value,
                None => items.push((key, value)),
            }
            self.ws();
            if self.eat(",") {
                continue;
            }
            if self.eat("}") {
                return Ok(Json::Object(items));
            }
            return Err(self.err("Expecting ',' delimiter"));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn floats_like_python() {
        for (f, want) in [
            (0.0, "0.0"),
            (-0.0, "-0.0"),
            (1.0, "1.0"),
            (0.1, "0.1"),
            (1e-4, "0.0001"),
            (1e-5, "1e-05"),
            (1.5e-7, "1.5e-07"),
            (1e15, "1000000000000000.0"),
            (1e16, "1e+16"),
            (1.2345e20, "1.2345e+20"),
            (123456789.125, "123456789.125"),
            (1e300, "1e+300"),
            // A tie: exactly halfway between ...197.2 and ...197.3; Python rounds half to even.
            (3513457449144789.0 / 4.0, "878364362286197.2"),
            (f64::NAN, "NaN"),
            (f64::NEG_INFINITY, "-Infinity"),
        ] {
            assert_eq!(python_float_repr(f), want, "{f}");
        }
    }

    #[test]
    fn dump_sorts_keys_and_escapes_like_python() {
        let v = parse(r#"{"b":[1,2.5,null,true],"a":"x\"\\\n\u0001é😀","a":"last"}"#).unwrap();
        assert_eq!(dump(&v), r#"{"a":"last","b":[1,2.5,null,true]}"#);
        let v = parse(r#"{"s":"\u0001\b\f\t\r é 😀 \ud83d\ude00"}"#).unwrap();
        assert_eq!(dump(&v), "{\"s\":\"\\u0001\\b\\f\\t\\r é 😀 😀\"}");
        assert_eq!(
            dump(&parse("123456789012345678901234567890").unwrap()),
            "123456789012345678901234567890"
        );
        assert!(
            parse("[1,]").is_err() && parse("{\"a\":1} x").is_err() && parse("\"a\u{1}\"").is_err()
        );
    }
}
