use std::env;
use std::path::PathBuf;

#[derive(Debug)]
struct SerdeCallbacks;

impl bindgen::callbacks::ParseCallbacks for SerdeCallbacks {
    fn add_derives(&self, info: &bindgen::callbacks::DeriveInfo<'_>) -> Vec<String> {
        if info.name == "inode_key" || info.name == "inode_io_stats" {
            vec!["serde::Serialize".to_string()]
        } else {
            vec![]
        }
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let manifest_dir = env::var("CARGO_MANIFEST_DIR")?;
    let ebpf_dir = PathBuf::from(&manifest_dir).join("../ioflame-ebpf");
    let out_dir = PathBuf::from(env::var("OUT_DIR")?);

    println!("cargo:rerun-if-changed=../ioflame-ebpf/common_types.h");

    let bindings = bindgen::Builder::default()
        .header(ebpf_dir.join("common_types.h").to_str().unwrap())
        .clang_arg(format!("-I{}", ebpf_dir.to_str().unwrap()))
        .parse_callbacks(Box::new(SerdeCallbacks))
        .allowlist_type("inode_key")
        .allowlist_type("inode_io_stats")
        .allowlist_type("fd_install_event")
        .use_core()
        .ctypes_prefix("::core::ffi")
        .derive_debug(true)
        .derive_default(true)
        .derive_copy(true)
        .derive_hash(true)
        .derive_eq(true)
        .derive_partialeq(true)
        .generate()?;

    bindings.write_to_file(out_dir.join("ioflame_bindings.rs"))?;

    Ok(())
}
