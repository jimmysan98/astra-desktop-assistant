#![windows_subsystem = "windows"]

use std::env;
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::Command;

const CREATE_NO_WINDOW: u32 = 0x08000000;

#[link(name = "user32")]
extern "system" {
    fn MessageBoxW(
        hwnd: *mut std::ffi::c_void,
        text: *const u16,
        caption: *const u16,
        type_: u32,
    ) -> i32;
}

fn show_error(message: &str) {
    let caption_wide: Vec<u16> = "Astra Assistant\0".encode_utf16().collect();
    let text_wide: Vec<u16> = format!("{}\0", message).encode_utf16().collect();
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            text_wide.as_ptr(),
            caption_wide.as_ptr(),
            0x00000010, // MB_ICONERROR | MB_OK
        );
    }
}

fn main() {
    let mut exe_path = env::current_exe().unwrap_or_else(|_| PathBuf::from("."));
    exe_path.pop();

    let project_root = if exe_path.join("run_astra.py").exists() {
        exe_path.clone()
    } else if exe_path.join("astra_assistant").join("run_astra.py").exists() {
        exe_path.join("astra_assistant")
    } else {
        exe_path.clone()
    };

    let script_path = project_root.join("run_astra.py");

    let args: Vec<String> = env::args().skip(1).collect();
    let is_diag = args.iter().any(|a| a == "--check" || a == "--test");

    let candidates = if is_diag {
        vec!["python", "python3", "py"]
    } else {
        vec!["pythonw", "python", "python3", "py"]
    };

    let mut launched = false;
    for py in &candidates {
        let mut cmd = Command::new(py);
        cmd.current_dir(&project_root);
        if !is_diag {
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        cmd.arg(&script_path);
        for arg in &args {
            cmd.arg(arg);
        }

        match cmd.spawn() {
            Ok(mut child) => {
                launched = true;
                if is_diag {
                    let _ = child.wait();
                }
                break;
            }
            Err(_) => continue,
        }
    }

    if !launched {
        show_error(
            "Не удалось запустить Astra Assistant.\n\
             Убедитесь, что Python 3 установлен в системе и доступен в PATH.\n\
             Также можно запускать через скрипт scripts\\run.ps1",
        );
    }
}
