//! `GET /documents/csv` of `document_apis/routes.py`: one CSV row per filled feasibility tag, from
//! `build_context` of `utils/document_generator/v3/context.py` (its `tags` output, ported in
//! `nbstool-doccontext`), with `load_draft` and `generate_extra_tags` of `document_apis/utils.py`.

use axum::response::Response;
use nbstool_doccontext::v3::{feasibility_prefill, stored_dict};
use nbstool_doccontext::{Analyzer, centroid_words, py_str};
use serde_json::{Map, Value, json};
use sqlx::Row;

use crate::core::{self, Req, arg, ctx};

/// `GET /documents/csv`
pub async fn csv(req: Req) -> Response {
    // datetime.now(): the server's local time
    let today = chrono::Local::now().format("%d %B %Y").to_string();
    handle(&req, &today).await
}

async fn handle(req: &Req, today: &str) -> Response {
    let session_id = arg(req, "session_id");
    // Flask-Login touches the session when `current_user` is read: every answer after that
    // point carries `Vary: Cookie`.
    let mut touched = false;
    match run(req, session_id.as_deref(), today, &mut touched).await {
        Ok(body) => {
            let response = core::respond(200, "text/csv; charset=utf-8", body);
            let response = core::with_header(response, "cache-control", "no-cache");
            let response = core::with_header(
                response,
                "content-disposition",
                "attachment; filename=project_data.csv",
            );
            core::vary_cookie(response)
        }
        Err(e) => {
            let response = match e {
                Fail::App(message) => core::json(400, &core::app_error(&message, None)),
                Fail::Db(e) => core::db_error(e).await,
                Fail::Py(message) => core::json(500, &core::other_error(&message, None).await),
            };
            if touched {
                core::vary_cookie(response)
            } else {
                response
            }
        }
    }
}

enum Fail {
    /// AppMessageException: 400 with the message
    App(String),
    Db(sqlx::Error),
    /// any other Python exception: 500
    Py(String),
}

impl From<String> for Fail {
    fn from(message: String) -> Fail {
        Fail::Py(message)
    }
}

/// `UserSessions.find_by_session_id`: `project_name` of the first active row, if any.
async fn user_session(session_id: Option<&str>) -> Result<Option<Option<String>>, Fail> {
    let pool = &ctx().await.app;
    let row = match session_id {
        Some(id) => {
            crate::pq::query(
                "select project_name from tbl_user_sessions \
                 where session_id = $1 and is_active = 1 limit 1",
            )
            .bind(id)
            .fetch_optional(pool)
            .await
        }
        // filter_by(session_id=None) renders `IS NULL`
        None => {
            crate::pq::query(
                "select project_name from tbl_user_sessions \
                 where session_id is null and is_active = 1 limit 1",
            )
            .fetch_optional(pool)
            .await
        }
    }
    .map_err(Fail::Db)?;
    Ok(row.map(|r| r.get::<Option<String>, _>(0)))
}

/// The route body inside its `try`: the CSV text.
async fn run(
    req: &Req,
    session_id: Option<&str>,
    today: &str,
    touched: &mut bool,
) -> Result<String, Fail> {
    if user_session(session_id).await?.is_none() {
        return Err(Fail::App("invalid project".into()));
    }
    let session_id = session_id.unwrap_or_default();
    let (analyzer, form, user_input) = load_draft(session_id, "FeasibilityV3").await?;
    let Some(analyzer) = analyzer else {
        return Err(Fail::App("data not found [da]".into()));
    };
    let extra = generate_extra_tags(req, session_id, today, touched).await?;
    // the route passes no wildlife catalogue (only `tags` is read)
    let context =
        nbstool_doccontext::build_context(Some(&analyzer), &form, &user_input, &extra, None)?;
    let tags = context["tags"].as_object().cloned().unwrap_or_default();

    let mut out = String::from("category,indicator,value\r\n");
    let mut last_category: Option<String> = None;
    for (tag, value) in &tags {
        let (category, indicator) = match tag.split_once(": ") {
            Some((c, i)) if !i.is_empty() => (c, i),
            _ => ("General", tag.as_str()),
        };
        let shown = if last_category.as_deref() == Some(category) {
            ""
        } else {
            category
        };
        out.push_str(&csv_field(shown));
        out.push(',');
        out.push_str(&csv_field(indicator));
        out.push(',');
        out.push_str(&csv_field(&py_str(value)));
        out.push_str("\r\n");
        last_category = Some(category.to_string());
    }
    Ok(out)
}

/// csv.DictWriter's QUOTE_MINIMAL field (never the lone-empty-field case: rows have 3 fields).
fn csv_field(s: &str) -> String {
    if s.contains([',', '"', '\r', '\n']) {
        format!("\"{}\"", s.replace('"', "\"\""))
    } else {
        s.to_string()
    }
}

// ---- document_apis/utils.py ----

/// `load_draft(session_id, cert_type)` with no base types: `(analyzer, form, user_input)`.
/// shortcut: the legacy pickle columns SQLAlchemy also loads (and could fail to unpickle) are not
/// read; a session whose pickles do not load answers 500 in the original, 200 here.
async fn load_draft(
    session_id: &str,
    cert_type: &str,
) -> Result<(Option<Analyzer>, Value, Value), Fail> {
    let pool = &ctx().await.app;
    // `DataAnalyzer.find_by_session_id`: filter_by(...).first(), no ORDER BY.
    let analyzer = crate::pq::query(
        "select site_information_json, nature_json, climate_json, people_json, threat_json, \
         intervention_eligibility_json, benefit_json from \"DataAnalyzer\" \
         where session_id = $1 limit 1",
    )
    .bind(session_id)
    .fetch_optional(pool)
    .await
    .map_err(Fail::Db)?
    .map(|row| {
        let col = |i: usize| row.get::<Option<Value>, _>(i).unwrap_or(Value::Null);
        Analyzer {
            site_information_json: col(0),
            nature_json: col(1),
            climate_json: col(2),
            people_json: col(3),
            threat_json: col(4),
            intervention_eligibility_json: col(5),
            benefit_json: col(6),
        }
    });
    let mut form = feasibility_prefill(analyzer.as_ref())?;
    let mut user_input = Map::new();
    // `DocumentData.find_by_session_id_and_type`: filter_by(...).first(), no ORDER BY.
    let row = crate::pq::query(
        "select form, user_input from \"DocumentData\" \
         where session_id = $1 and certification_type = $2 limit 1",
    )
    .bind(session_id)
    .bind(cert_type)
    .fetch_optional(pool)
    .await
    .map_err(Fail::Db)?;
    if let Some(row) = row {
        // merge_form(_stored_dict(row.form), form): stored keys win
        form.extend(stored_dict(row.get(0)));
        user_input.extend(stored_dict(row.get(1)));
    }
    Ok((analyzer, Value::Object(form), Value::Object(user_input)))
}

/// `generate_extra_tags(session_id)`, in its insertion order.
async fn generate_extra_tags(
    req: &Req,
    session_id: &str,
    today: &str,
    touched: &mut bool,
) -> Result<Vec<(String, Value)>, Fail> {
    let session = user_session(Some(session_id)).await?;
    let mut tags = vec![("User input: DD-Month-Year".to_string(), json!(today))];
    if let Some(Some(name)) = session.filter(|n| n.as_ref().is_some_and(|n| !n.is_empty())) {
        tags.push(("PROJECT TITTLE".into(), json!(name)));
        // the 2026-11-30 cover's spelling
        tags.push(("User Input: Project Name".into(), json!(name)));
    }
    *touched = true;
    let user = core::current_user(req).await.map_err(Fail::Db)?;
    if let Some(org) = user.map(|u| u.organization_name).filter(|o| !o.is_empty()) {
        tags.push(("Name of Organisation or Entity".into(), json!(org)));
    }
    if let Some(coordinates) = centroid_text(session_id).await? {
        tags.push((
            "Site Characterisation: Coordinates / Annex Reference".into(),
            json!(coordinates),
        ));
    }
    Ok(tags)
}

/// `generate_extra_tags(session_id)` for the docx generate branch; Err is the 500 text.
pub(crate) async fn generate_extra_tags_for(
    req: &Req,
    session_id: &str,
    today: &str,
) -> Result<Vec<(String, Value)>, String> {
    let mut touched = false;
    generate_extra_tags(req, session_id, today, &mut touched)
        .await
        .map_err(|f| match f {
            Fail::Db(e) => e.to_string(),
            Fail::Py(m) => m,
            #[allow(unreachable_patterns)]
            _ => "generate_extra_tags failed".to_string(),
        })
}

/// `_centroid_text`: `prepare_aoi_from_session` (the polygon's 9-digit GeoJSON, reprojected to
/// ESRI:54034, dissolved) and its centroid back in EPSG:4326, done by PostGIS instead of
/// geopandas. None when the session has no polygon or the area is not positive (ValueError).
async fn centroid_text(session_id: &str) -> Result<Option<String>, Fail> {
    let pool = &ctx().await.app;
    // Polygons.find_by_session_id, then get_geometry(...).first(): both unordered firsts
    let row =
        crate::pq::query("select ST_AsGeoJSON(geom) from polygons where session_id = $1 limit 1")
            .bind(session_id)
            .fetch_optional(pool)
            .await
            .map_err(Fail::Db)?;
    let Some(row) = row else {
        return Ok(None);
    };
    let Some(geojson) = row.get::<Option<String>, _>(0) else {
        return Err(Fail::Py(
            "the JSON object must be str, bytes or bytearray, not NoneType".into(),
        ));
    };
    let row = crate::pq::query(
        "select ST_Area(u), ST_Y(c), ST_X(c) from (select u, ST_Transform(ST_Centroid(u), 4326) c \
         from (select ST_UnaryUnion(ST_Transform(ST_SetSRID(ST_GeomFromGeoJSON($1), 4326), 54034)) u) a) b",
    )
    .bind(geojson)
    .fetch_one(pool)
    .await
    .map_err(Fail::Db)?;
    let area: Option<f64> = row.get(0);
    #[expect(
        clippy::neg_cmp_op_on_partial_ord,
        reason = "Python's `not (area > 0)`: NaN must take this branch"
    )]
    if !(area.unwrap_or(0.0) > 0.0) {
        return Ok(None);
    }
    let (Some(y), Some(x)) = (row.get::<Option<f64>, _>(1), row.get::<Option<f64>, _>(2)) else {
        return Ok(None);
    };
    Ok(Some(centroid_words(y, x)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn req(path: &str) -> Req {
        let (parts, _) = axum::http::Request::builder()
            .uri(path)
            .body(())
            .unwrap()
            .into_parts();
        Req {
            parts,
            body: Default::default(),
        }
    }

    #[test]
    fn csv_fields_quote_minimally() {
        assert_eq!(csv_field("a,b"), "\"a,b\"");
        assert_eq!(csv_field("q\"x"), "\"q\"\"x\"");
        assert_eq!(csv_field("r\rx"), "\"r\rx\"");
        assert_eq!(csv_field(" sp\t"), " sp\t");
        assert_eq!(py_str(&json!([1, "a"])), "[1, 'a']");
        assert_eq!(py_str(&json!(1e16)), "1e+16");
    }

    /// Every recorded csv case, run against staging (read-only). The recordings were made on
    /// 27 November 2026, so the date tag is pinned to that.
    #[tokio::test]
    #[ignore]
    async fn matches_recordings() {
        let dir = concat!(env!("CARGO_MANIFEST_DIR"), "/../app-cases/http");
        let mut cases = vec!["csv-missing".to_string(), "csv-unknown".to_string()];
        cases.extend((0..8).map(|i| format!("csv-{i}")));
        let mut failed = Vec::new();
        for case in &cases {
            let toml = std::fs::read_to_string(format!("{dir}/{case}.toml")).unwrap();
            let path = toml
                .lines()
                .find_map(|l| l.strip_prefix("path = \""))
                .unwrap()
                .trim_end_matches('"');
            let status: u16 = toml
                .lines()
                .find_map(|l| l.strip_prefix("status = "))
                .unwrap()
                .parse()
                .unwrap();
            let resp = handle(&req(path), "27 November 2026").await;
            assert_eq!(resp.status(), status, "{case}");
            let mut expected_headers = vec![];
            for line in toml.split("[response.headers]").nth(1).unwrap().lines() {
                let Some((k, v)) = line.split_once(" = ") else {
                    continue;
                };
                let v = v.trim_matches('"');
                expected_headers.push(k.to_string());
                if v != "[..]" {
                    assert_eq!(
                        resp.headers().get(k).unwrap().to_str().unwrap(),
                        v,
                        "{case} {k}"
                    );
                }
            }
            for k in resp.headers().keys() {
                assert!(
                    expected_headers.iter().any(|e| e == k.as_str()),
                    "{case} extra header {k}"
                );
            }
            let body = axum::body::to_bytes(resp.into_body(), usize::MAX)
                .await
                .unwrap();
            let recorded = std::fs::read(format!("{dir}/{case}.body")).unwrap();
            if body.as_ref() != recorded.as_slice() {
                eprintln!("--- {case} got:\n{}", String::from_utf8_lossy(&body));
                failed.push(case.clone());
            }
        }
        assert!(failed.is_empty(), "bodies differ: {failed:?}");
    }
}
