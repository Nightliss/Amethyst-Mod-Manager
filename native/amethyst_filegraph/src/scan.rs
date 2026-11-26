//! Parallel discovery of per-mod Vortex instruction files, equivalent to the
//! `os.walk` in `Utils.deployment.vortex.metadata_paths`.

use std::ffi::OsString;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::sync::atomic::{AtomicUsize, Ordering};

const INSTRUCTIONS: &str = "vortex_override_instructions.json";

fn is_instructions(name: &OsString) -> bool {
    String::from_utf8_lossy(name.as_bytes()).to_lowercase() == INSTRUCTIONS
}

fn is_directory(path: &Path, file_type: &std::fs::FileType) -> bool {
    if file_type.is_symlink() {
        std::fs::metadata(path)
            .map(|meta| meta.is_dir())
            .unwrap_or(false)
    } else {
        file_type.is_dir()
    }
}

fn discover(root: &Path) -> Vec<Vec<u8>> {
    if !root.is_dir() {
        return Vec::new();
    }
    let mut found: Vec<Vec<u8>> = Vec::new();
    let mut stack: Vec<PathBuf> = vec![root.to_path_buf()];
    while let Some(directory) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&directory) else {
            continue;
        };
        let mut matches: Vec<Vec<u8>> = Vec::new();
        for entry in entries.flatten() {
            let Ok(file_type) = entry.file_type() else {
                continue;
            };
            let path = entry.path();
            let name = entry.file_name();
            if is_directory(&path, &file_type) {
                if !name.as_bytes().starts_with(b".") && !file_type.is_symlink() {
                    stack.push(path);
                }
            } else if is_instructions(&name) {
                matches.push(path.into_os_string().into_vec());
            }
        }
        if directory == root && !matches.is_empty() {
            return matches;
        }
        found.extend(matches);
    }
    found
}

pub fn metadata_paths(roots: &[PathBuf]) -> Vec<Vec<Vec<u8>>> {
    let next = AtomicUsize::new(0);
    let results: Mutex<Vec<Vec<Vec<u8>>>> = Mutex::new(vec![Vec::new(); roots.len()]);
    let threads = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4)
        .min(roots.len().max(1));
    std::thread::scope(|scope| {
        for _ in 0..threads {
            scope.spawn(|| {
                loop {
                    let index = next.fetch_add(1, Ordering::Relaxed);
                    let Some(root) = roots.get(index) else { break };
                    let found = discover(root);
                    results.lock().expect("scan results")[index] = found;
                }
            });
        }
    });
    results.into_inner().expect("scan results")
}
