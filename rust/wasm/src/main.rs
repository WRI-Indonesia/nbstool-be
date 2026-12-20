//! Browser entry of the v3 analyzer: nbstool-geo compiled to wasm32-unknown-emscripten, run in a
//! Web Worker. Rasters reach GDAL as files of the emscripten FS that `nbs-geo.js` backs with HTTP
//! range reads, under the local root `/bucket` (so `layer_path` gives `/bucket/v3_<layer>`).
//!
//! The exports call the server's runners with the inputs `rust/api` builds for them
//! (`feature.rs` run_inputs / threat / pathway, `geo_write.rs` map_upload_run / polygon_post_run),
//! minus the database: no provided components (the six DB cards fail with NotImplementedError),
//! mapping keys from the request, no retry URL. Every returned string is freed with `nbs_free`.

use std::ffi::{CStr, CString, c_char, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::{Arc, Mutex};

use nbstool_geo::common::{Aoi, prepare_aoi_geojson};
use nbstool_geo::db::{KeyRow, MappingKeys};
use nbstool_geo::settings::Settings;
use nbstool_geo::site_characterisation::general::land_cover::analyze_land_cover;
use nbstool_geo::site_characterisation::run_site_characterisation::{self as rsc, RunInputs};
use nbstool_geo::{Error, Result};
use serde_json::{Value, json};

const ROOT: &str = "/bucket";

fn land_cover(aoi_geojson: &str) -> Result<Value> {
    let aoi = prepare_aoi_geojson(aoi_geojson)?;
    let (results, view) = analyze_land_cover(&Settings::fixed(ROOT, None), &aoi)?;
    Ok(json!([results, view]))
}

fn out(v: Value) -> *mut c_char {
    CString::new(v.to_string()).unwrap_or_default().into_raw()
}

fn err_json(e: &Error) -> Value {
    json!({ "kind": e.kind, "message": e.message })
}

/// `{"ok": value}` or `{"error": {"kind", "message"}}` as a C string the caller frees with `nbs_free`.
fn reply(r: Result<Value>) -> *mut c_char {
    out(match r {
        Ok(v) => json!({ "ok": v }),
        Err(e) => json!({ "error": err_json(&e) }),
    })
}

/// `f()` with a panic turned into a PanicException instead of an abort.
fn guarded<T>(f: impl FnOnce() -> Result<T>) -> Result<T> {
    catch_unwind(AssertUnwindSafe(f))
        .unwrap_or_else(|_| Err(Error::new("PanicException", "the analyzer panicked")))
}

/// # Safety
/// `s` is a NUL-terminated string that outlives the result.
unsafe fn text<'a>(s: *const c_char) -> std::borrow::Cow<'a, str> {
    unsafe { CStr::from_ptr(s) }.to_string_lossy()
}

// ---- request: {"aoi", "aoh_root", "mapping_keys", "process"} ----

struct Request {
    aoi: Aoi,
    settings: Settings,
    keys: MappingKeys,
    process: Option<Vec<String>>,
    provided: rsc::Provided,
}

/// `"provided": {name: {"ok": [results, view]} | {"error": kind}}`: recorded results of the DB
/// components, as `geo/tests/streams.rs` replays them. Only the proof harness sends it.
fn provided(v: &Value) -> rsc::Provided {
    let mut out = rsc::Provided::new();
    for (name, rec) in v.as_object().into_iter().flatten() {
        let f: rsc::ComponentFn = match rec.get("ok") {
            Some(pair) => {
                let pair = (pair[0].clone(), pair[1].clone());
                Arc::new(move |_, _, _| Ok(pair.clone()))
            }
            None => {
                let kind: &'static str = Box::leak(
                    rec["error"].as_str().unwrap_or("Exception").to_string().into_boxed_str(),
                );
                Arc::new(move |_, _, _| Err(Error::new(kind, "recorded")))
            }
        };
        out.insert(name.clone(), f);
    }
    out
}

fn request(json_text: &str) -> Result<Request> {
    let bad = |e: serde_json::Error| Error::new("ValueError", e.to_string());
    let v: Value = serde_json::from_str(json_text)
        .map_err(|e| Error::new("JSONDecodeError", e.to_string()))?;
    let rows: Vec<KeyRow> = match &v["mapping_keys"] {
        Value::Null => Vec::new(),
        rows => serde_json::from_value(rows.clone()).map_err(bad)?,
    };
    Ok(Request {
        aoi: prepare_aoi_geojson(&v["aoi"].to_string())?,
        settings: Settings::fixed(ROOT, v["aoh_root"].as_str()),
        keys: MappingKeys::from_rows(rows),
        process: serde_json::from_value(v["process"].clone()).map_err(bad)?,
        provided: provided(&v["provided"]),
    })
}

// ---- streams ----

type Lines = Box<dyn Iterator<Item = String>>;

static LAST_ERROR: Mutex<Option<Value>> = Mutex::new(None);

fn clear_last_error() {
    *LAST_ERROR.lock().unwrap_or_else(|p| p.into_inner()) = None;
}

fn set_last_error(e: &Error) {
    *LAST_ERROR.lock().unwrap_or_else(|p| p.into_inner()) = Some(err_json(e));
}

fn open_stream(kind: &str, json_text: &str) -> Result<Lines> {
    let known: Vec<String> = match kind {
        "analysis" => nbstool_geo::run_analysis::components()
            .into_iter()
            .map(|c| c.0)
            .collect(),
        "site-characterisation" => rsc::components().into_iter().map(|c| c.0).collect(),
        "threat" => nbstool_geo::threat::run_threat::SECTIONS
            .iter()
            .map(|s| s.to_string())
            .collect(),
        other => {
            return Err(Error::new(
                "ValueError",
                format!("unknown stream kind: {other}"),
            ));
        }
    };
    let r = request(json_text)?;
    // the route's 400 (`stream_pre`), checked before the stream opens
    if let Some(w) = &r.process {
        let unknown: Vec<&str> = w
            .iter()
            .map(String::as_str)
            .filter(|n| !known.iter().any(|k| k == n))
            .collect();
        if !unknown.is_empty() {
            return Err(Error::new(
                "ValueError",
                format!("fail, unknown process: {}", unknown.join(", ")),
            ));
        }
    }
    let inputs = RunInputs {
        settings: Arc::new(r.settings),
        keys: Arc::new(r.keys),
        aoi: Arc::new(r.aoi),
        provided: Arc::new(r.provided),
    };
    // the routes' `?process=` list: absent and empty both mean every component
    let wanted = r.process.as_deref().filter(|w| !w.is_empty());
    Ok(match kind {
        "analysis" => Box::new(nbstool_geo::run_analysis::stream_analysis(
            inputs, wanted, None,
        )?),
        "site-characterisation" => {
            Box::new(rsc::stream_site_characterisation(inputs, wanted, None)?)
        }
        _ => Box::new(nbstool_geo::threat::run_threat::stream_threat(
            inputs.settings,
            inputs.keys,
            inputs.aoi,
            wanted,
            None,
        )?),
    })
}

/// Opens an NDJSON stream; NULL on error, then `nbs_last_error` says why.
///
/// # Safety
/// Both arguments are NUL-terminated UTF-8 strings.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn nbs_stream_open(
    kind: *const c_char,
    request_json: *const c_char,
) -> *mut c_void {
    let (kind, req) = unsafe { (text(kind), text(request_json)) };
    clear_last_error();
    match guarded(|| open_stream(&kind, &req)) {
        Ok(lines) => Box::into_raw(Box::new(lines)).cast(),
        Err(e) => {
            set_last_error(&e);
            std::ptr::null_mut()
        }
    }
}

/// The next line without its trailing newline; NULL after the `end` line (or after a panic, then
/// `nbs_last_error` says so).
///
/// # Safety
/// `h` came from `nbs_stream_open` and is not closed.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn nbs_stream_next(h: *mut c_void) -> *mut c_char {
    let lines = unsafe { &mut *h.cast::<Lines>() };
    clear_last_error();
    match guarded(|| Ok(lines.next())) {
        Ok(Some(line)) => CString::new(line.strip_suffix('\n').unwrap_or(&line))
            .unwrap_or_default()
            .into_raw(),
        Ok(None) => std::ptr::null_mut(),
        Err(e) => {
            set_last_error(&e);
            std::ptr::null_mut()
        }
    }
}

/// Drops a stream (jobs not yet run never run).
///
/// # Safety
/// `h` came from `nbs_stream_open` and is closed once.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn nbs_stream_close(h: *mut c_void) {
    if !h.is_null() {
        let _ = catch_unwind(AssertUnwindSafe(|| {
            drop(unsafe { Box::from_raw(h.cast::<Lines>()) })
        }));
    }
}

/// The last `nbs_stream_open` / `nbs_stream_next` error as `{"kind","message"}`, NULL if none.
#[unsafe(no_mangle)]
pub extern "C" fn nbs_last_error() -> *mut c_char {
    match &*LAST_ERROR.lock().unwrap_or_else(|p| p.into_inner()) {
        Some(e) => out(e.clone()),
        None => std::ptr::null_mut(),
    }
}

// ---- pathway: GET /geos/feature/pathway's `result` ----

/// `{"ok": <the route's result>}` | `{"error": {"kind","message"}}`.
///
/// # Safety
/// `request_json` is a NUL-terminated UTF-8 string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn nbs_pathway(request_json: *const c_char) -> *mut c_char {
    let req = unsafe { text(request_json) };
    reply(guarded(|| {
        let r = request(&req)?;
        nbstool_geo::pathway::run_pathway::run_pathway(&r.settings, &r.aoi)
    }))
}

// ---- area creation: POST /geos/map/upload and POST /geos/polygon without the database ----

fn reply_status(r: std::result::Result<Value, (&'static str, String, u16)>) -> *mut c_char {
    out(match r {
        Ok(v) => json!({ "ok": v }),
        Err((kind, message, status)) => {
            json!({ "error": { "kind": kind, "message": message, "status": status } })
        }
    })
}

fn panicked<T>(
    r: std::thread::Result<std::result::Result<T, (&'static str, String, u16)>>,
) -> std::result::Result<T, (&'static str, String, u16)> {
    r.unwrap_or_else(|_| Err(("PanicException", "the analyzer panicked".into(), 500)))
}

/// `nbstool_vector::parse_upload` as `map_upload_run` calls it; errors carry the route's status.
///
/// # Safety
/// `filename` is a NUL-terminated UTF-8 string; `data` points to `len` readable bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn nbs_upload(
    filename: *const c_char,
    data: *const u8,
    len: usize,
) -> *mut c_char {
    let name = unsafe { text(filename) };
    let bytes: &[u8] = if len == 0 {
        &[]
    } else {
        unsafe { std::slice::from_raw_parts(data, len) }
    };
    // the session id only shapes `Uploaded-File/<id>/` paths inside GDAL error messages
    reply_status(panicked(catch_unwind(AssertUnwindSafe(|| {
        nbstool_vector::parse_upload(&name, bytes, "").map_err(|e| {
            let kind = if e.status == 400 {
                "AppMessageException"
            } else {
                "Exception"
            };
            (kind, e.message, e.status)
        })
    }))))
}

/// `polygon_post_run`'s validation and rewrite, then the equal-area size.
///
/// # Safety
/// `geometry_json` is a NUL-terminated UTF-8 string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn nbs_polygon(geometry_json: *const c_char) -> *mut c_char {
    let text = unsafe { text(geometry_json) };
    reply_status(panicked(catch_unwind(AssertUnwindSafe(|| {
        let fail = |m: String| ("ValueError", m, 500u16);
        let g: Value = serde_json::from_str(&text).map_err(|e| fail(e.to_string()))?;
        let mut geometry = polygon::rewrite(&g).map_err(fail)?;
        // the server analyses the stored polygon read back with ST_AsGeoJSON (9 decimals)
        // shortcut: Python-style decimal rounding, not PostGIS's own printer; equal except at ties
        round_coordinates(&mut geometry["coordinates"]);
        let aoi =
            prepare_aoi_geojson(&geometry.to_string()).map_err(|e| (e.kind, e.message, 500u16))?;
        Ok(json!({
            "geometry": geometry,
            "area_size": nbstool_geo::py::round_ndigits(aoi.area_ha, 2),
        }))
    }))))
}

fn round_coordinates(v: &mut Value) {
    match v {
        Value::Array(items) => items.iter_mut().for_each(round_coordinates),
        Value::Number(n) => {
            if let Some(x) = n.as_f64() {
                *v = json!(nbstool_geo::py::round_ndigits(x, 9));
            }
        }
        _ => {}
    }
}

/// Frees a string returned by an `nbs_*` call.
///
/// # Safety
/// `s` came from an `nbs_*` call and is freed once.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn nbs_free(s: *mut c_char) {
    if !s.is_null() {
        drop(unsafe { CString::from_raw(s) });
    }
}

/// Land cover 1.8 of a GeoJSON geometry (EPSG:4326).
///
/// # Safety
/// `aoi_geojson` is a NUL-terminated UTF-8 string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn nbs_land_cover(aoi_geojson: *const c_char) -> *mut c_char {
    let aoi = unsafe { text(aoi_geojson) };
    reply(guarded(|| land_cover(&aoi)))
}

/// POST /geos/polygon's geometry checks and rewrite on GeoJSON values.
// Copied, not shared: the originals (`rust/api/src/geo_write.rs` linear_ring :768,
// polygon_wkt :907, multipolygon_wkt :917, construct_gdf :951) work on the api's Python value
// model (`Py`) and emit WKT; moving them would drag that model out of the api.
// shortcut: JSON input only (the api also models Python strings-as-sequences and odd types);
// malformed coordinates get one generic message, not shapely's. Share the code if the api's
// copy changes.
mod polygon {
    use serde_json::{Value, json};

    type Ring = Vec<Vec<f64>>;

    /// shapely's `_is_coordinates_empty`
    fn coordinates_empty(v: &Value) -> bool {
        match v {
            Value::Null => true,
            Value::Array(items) => items.iter().all(coordinates_empty),
            _ => false,
        }
    }

    /// `LinearRing(coords)`: None when empty, else the closed ring (2 or 3 ordinates each).
    fn linear_ring(v: &Value) -> Result<Option<Ring>, String> {
        if v.is_null() {
            return Ok(None);
        }
        let malformed = || "malformed GeoJSON coordinates".to_string();
        let mut coords: Ring = v
            .as_array()
            .ok_or_else(malformed)?
            .iter()
            .map(|p| {
                p.as_array()
                    .ok_or_else(malformed)?
                    .iter()
                    .map(|x| x.as_f64().ok_or_else(malformed))
                    .collect()
            })
            .collect::<Result<_, _>>()?;
        let Some(first) = coords.first().cloned() else {
            return Ok(None);
        };
        let dim = first.len();
        if coords.iter().any(|c| c.len() != dim) {
            return Err(format!(
                "setting an array element with a sequence. The requested array has an \
                 inhomogeneous shape after 1 dimensions. The detected shape was ({},) + \
                 inhomogeneous part.",
                coords.len()
            ));
        }
        if dim != 2 && dim != 3 {
            return Err(format!(
                "The ordinate (last) dimension should be 2 or 3, got {dim}"
            ));
        }
        if coords.len() == 3 || coords.last().is_some_and(|last| *last != first) {
            coords.push(first);
        }
        if coords.len() < 4 {
            return Err("A linearring requires at least 4 coordinates.".into());
        }
        Ok(Some(coords))
    }

    fn first(v: &Value) -> Result<&Value, String> {
        v.as_array()
            .and_then(|a| a.first())
            .ok_or_else(|| "list index out of range".to_string())
    }

    /// The geometry `polygon_post_run` stores: a Polygon keeps its shell only, a MultiPolygon
    /// turns every ring (holes included) into its own polygon; empty rings are dropped.
    pub fn rewrite(g: &Value) -> Result<Value, String> {
        let geom_type = g["type"]
            .as_str()
            .ok_or_else(|| "'type'".to_string())?
            .to_lowercase();
        let coordinates = &g["coordinates"];
        match geom_type.as_str() {
            "polygon" => {
                let shell = linear_ring(first(coordinates)?)?;
                Ok(json!({"type": "Polygon", "coordinates": shell.map_or(vec![], |r| vec![r])}))
            }
            "multipolygon" => {
                let polygons = coordinates.as_array().cloned().unwrap_or_default();
                // construct_gdf: c[0] of every polygon, unless all coordinates are empty
                if !coordinates_empty(coordinates) {
                    for c in &polygons {
                        first(c)?;
                    }
                }
                let mut parts = Vec::new();
                for polygon in &polygons {
                    for ring in polygon.as_array().map_or(&[][..], Vec::as_slice) {
                        if let Some(r) = linear_ring(ring)? {
                            parts.push(vec![r]);
                        }
                    }
                }
                Ok(json!({"type": "MultiPolygon", "coordinates": parts}))
            }
            "point" | "linestring" | "linearring" | "multipoint" | "multilinestring"
            | "geometrycollection" | "feature" => Err(
                "cannot access local variable 'geom' where it is not associated with a value"
                    .into(),
            ),
            other => Err(format!("Unknown geometry type: '{other}'")),
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[test]
        fn rewrites_like_the_route() {
            let sq = json!([[0, 0], [1, 0], [1, 1], [0, 1]]);
            let hole = json!([[0.2, 0.2], [0.4, 0.2], [0.4, 0.4], [0.2, 0.2]]);
            // polygon: closed, hole dropped
            let p = rewrite(&json!({"type": "Polygon", "coordinates": [sq, hole]})).unwrap();
            assert_eq!(
                p,
                json!({"type": "Polygon", "coordinates": [[[0.0,0.0],[1.0,0.0],[1.0,1.0],[0.0,1.0],[0.0,0.0]]]})
            );
            // multipolygon: the hole becomes its own polygon
            let m = rewrite(&json!({"type": "MultiPolygon", "coordinates": [[sq, hole]]})).unwrap();
            assert_eq!(m["coordinates"].as_array().unwrap().len(), 2);
            assert_eq!(
                rewrite(&json!({"type": "Polygon", "coordinates": [[[0, 0], [1, 1]]]})),
                Err("A linearring requires at least 4 coordinates.".into())
            );
            assert!(rewrite(&json!({"type": "Point", "coordinates": [0, 0]})).is_err());
        }
    }
}

fn main() {
    // shortcut: a fixed 64 MB block cache for the browser heap; tune once real AOIs are profiled
    let _ = gdal::config::set_config_option("GDAL_CACHEMAX", "64");
    nbstool_geo::init_gdal(); // drivers register on the first open (gdal crate)
}
