use anyhow::anyhow;
use std::env;
use std::path::PathBuf;
use std::process::Command;

fn main() -> anyhow::Result<()> {
    let manifest_dir = env::var("CARGO_MANIFEST_DIR")?;
    let ebpf_c_dir = PathBuf::from(&manifest_dir).join("../ioflame-ebpf");
    let out_dir = PathBuf::from(env::var("OUT_DIR")?);

    println!("cargo:rerun-if-changed=../ioflame-ebpf/ebpf_probes.c");
    println!("cargo:rerun-if-changed=../ioflame-ebpf/common_types.h");
    println!("cargo:rerun-if-changed=../ioflame-ebpf/Makefile");

    // will be release or debug according to https://doc.rust-lang.org/cargo/reference/environment-variables.html#environment-variables-cargo-sets-for-build-scripts,
    // which matches our makefile expectation
    let make_target = env::var("PROFILE")?;
    let status = Command::new("make")
        .arg(make_target)
        .current_dir(&ebpf_c_dir)
        .status()?;

    if !status.success() {
        return Err(anyhow!("Failed to build C eBPF program"));
    }

    let bindings = bindgen::Builder::default()
        .header(ebpf_c_dir.join("common_types.h").to_str().unwrap())
        .clang_arg(format!("-I{}", ebpf_c_dir.to_str().unwrap()))
        .parse_callbacks(Box::new(bindgen::CargoCallbacks::new()))
        .generate()?;

    bindings.write_to_file(out_dir.join("ioflame_bindings.rs"))?;

    Ok(())
}
