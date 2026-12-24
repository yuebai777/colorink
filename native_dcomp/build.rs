// Offline HLSL -> DXBC compilation so dcomp_filter.dll has zero runtime D3DCompile dependency.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

const SHADERS: &[(&str, &str, &str, &str)] = &[
    ("src/filter.hlsl", "VS", "vs_5_0", "filter_vs.cso"),
    ("src/filter.hlsl", "PS_OKLCh", "ps_5_0", "filter_ps_oklch.cso"),
    ("src/filter.hlsl", "PS_Luma", "ps_5_0", "filter_ps_luma.cso"),
    ("src/filter.hlsl", "PS_Posterize3", "ps_5_0", "filter_ps_posterize3.cso"),
    ("src/filter.hlsl", "PS_Posterize5", "ps_5_0", "filter_ps_posterize5.cso"),
    ("src/filter.hlsl", "PS_Posterize7", "ps_5_0", "filter_ps_posterize7.cso"),
    ("src/filter.hlsl", "PS_ChromaHeatmap", "ps_5_0", "filter_ps_chroma_heatmap.cso"),
    ("src/filter.hlsl", "PS_CvdProtan", "ps_5_0", "filter_ps_cvd_protan.cso"),
    ("src/filter.hlsl", "PS_CvdDeutan", "ps_5_0", "filter_ps_cvd_deutan.cso"),
    ("src/filter.hlsl", "PS_CvdTritan", "ps_5_0", "filter_ps_cvd_tritan.cso"),
    ("src/filter.hlsl", "PS_MirrorH", "ps_5_0", "filter_ps_mirror_h.cso"),
    ("src/picker.hlsl", "CS", "cs_5_0", "picker_cs.cso"),
];

fn parse_sdk_version(name: &str) -> Vec<u32> {
    name.split('.')
        .map(|part| part.parse::<u32>().unwrap_or(0))
        .collect()
}

fn find_fxc() -> PathBuf {
    if let Ok(explicit) = env::var("FXC_EXE") {
        let p = PathBuf::from(explicit);
        if p.is_file() {
            return p;
        }
        panic!("FXC_EXE is set to '{}', but that file does not exist.", p.display());
    }

    if let Ok(path_var) = env::var("PATH") {
        for dir in env::split_paths(&path_var) {
            let cand = dir.join("fxc.exe");
            if cand.is_file() {
                return cand;
            }
        }
    }

    let pf86 = env::var("ProgramFiles(x86)").unwrap_or_else(|_| r"C:\Program Files (x86)".to_string());
    let win10_bin = Path::new(&pf86).join(r"Windows Kits\10\bin");
    if let Ok(entries) = fs::read_dir(&win10_bin) {
        let mut versions: Vec<(Vec<u32>, PathBuf)> = entries
            .flatten()
            .filter_map(|entry| {
                let path = entry.path();
                let cand = path.join(r"x64\fxc.exe");
                if cand.is_file() {
                    let ver = entry
                        .file_name()
                        .to_string_lossy()
                        .into_owned();
                    Some((parse_sdk_version(&ver), cand))
                } else {
                    None
                }
            })
            .collect();
        versions.sort_by(|a, b| b.0.cmp(&a.0));
        if let Some((_, best)) = versions.into_iter().next() {
            return best;
        }
    }

    let kit81 = Path::new(&pf86).join(r"Windows Kits\8.1\bin\x64\fxc.exe");
    if kit81.is_file() {
        return kit81;
    }

    panic!(
        "Could not locate fxc.exe. Install the Windows 10/11 SDK or set the FXC_EXE environment variable to the full path of fxc.exe."
    );
}

fn main() {
    println!("cargo:rerun-if-changed=src/filter.hlsl");
    println!("cargo:rerun-if-changed=src/picker.hlsl");
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-env-changed=FXC_EXE");

    let fxc = find_fxc();
    let out_dir = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR not set"));
    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR not set"));

    for &(src_rel, entry, target, out_name) in SHADERS {
        let src_path = manifest_dir.join(src_rel);
        let out_path = out_dir.join(out_name);
        let output = Command::new(&fxc)
            .arg("/nologo")
            .arg("/O3")
            .arg("/T")
            .arg(target)
            .arg("/E")
            .arg(entry)
            .arg("/Fo")
            .arg(&out_path)
            .arg(&src_path)
            .output()
            .unwrap_or_else(|e| panic!("Failed to launch fxc.exe ({}): {}", fxc.display(), e));

        if !output.status.success() {
            let stdout = String::from_utf8_lossy(&output.stdout);
            let stderr = String::from_utf8_lossy(&output.stderr);
            panic!(
                "fxc failed for {} ({} {}):\n{}\n{}",
                src_rel, entry, target, stdout, stderr
            );
        }

        let bytes = fs::read(&out_path)
            .unwrap_or_else(|e| panic!("Missing compiled shader {}: {}", out_path.display(), e));
        if bytes.len() < 4 || &bytes[..4] != b"DXBC" {
            panic!(
                "Compiled shader {} does not have a valid DXBC header ({} bytes)",
                out_path.display(),
                bytes.len()
            );
        }
    }
}
