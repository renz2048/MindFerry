use std::{env, path::PathBuf, process::Command};

fn main() {
    tauri_build::build();
    println!("cargo:rerun-if-changed=../mindferry");
    println!("cargo:rerun-if-changed=../tools/package.py");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let dest = out.ancestors().nth(3).unwrap().join("MindFerry.pyz");
    let status = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .args(["-I", "../tools/package.py"])
        .arg(dest)
        .status()
        .expect("Python 3.11+ required");
    assert!(status.success());
}
