// Static GDAL's own dependencies (gdal-sys links only libgdal.a). NBS_WASM_PREFIX = the emscripten
// prefix that holds them (deploy/wasm-box/02-libs-wasm.sh).
fn main() {
    println!("cargo:rerun-if-env-changed=NBS_WASM_PREFIX");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("emscripten") {
        return;
    }
    let prefix = std::env::var("NBS_WASM_PREFIX").expect("NBS_WASM_PREFIX");
    println!("cargo:rustc-link-search=native={prefix}/lib");
    for lib in ["proj", "geos_c", "geos", "sqlite3"] {
        println!("cargo:rustc-link-lib=static={lib}");
    }
    // LIBKML and its deps (deploy/wasm-box/02b-libkml-wasm.sh), linked only when that script has run
    println!("cargo:rerun-if-changed={prefix}/lib");
    for lib in ["kmlconvenience", "kmlengine", "kmldom", "kmlbase", "minizip", "uriparser", "expat", "z"] {
        if std::path::Path::new(&format!("{prefix}/lib/lib{lib}.a")).exists() {
            println!("cargo:rustc-link-lib=static={lib}");
        }
    }
    // PROJ's database inside the module, found through PROJ_DATA=/proj (set by nbs-geo.js)
    println!("cargo:rustc-link-arg=--embed-file={prefix}/share/proj/proj.db@/proj/proj.db");
}
