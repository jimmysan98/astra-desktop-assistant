use parking_lot::Mutex;
use std::ffi::{c_char, CStr, CString};
use std::ptr;

use crate::{
    get_audio_level_impl, get_hardware_metrics_impl, init_system_impl, is_voice_active_impl,
    poll_hotkey_events_impl, poll_tray_events_impl, register_hotkey_impl, setup_tray_impl,
    shutdown_system_impl, start_audio_capture_impl, stop_audio_capture_impl,
    unregister_hotkey_impl,
};

static PENDING_HOTKEY_EVENTS: Mutex<Vec<i32>> = Mutex::new(Vec::new());

#[no_mangle]
pub extern "C" fn astra_init_system() -> i32 {
    if init_system_impl() {
        1
    } else {
        0
    }
}

#[no_mangle]
pub extern "C" fn astra_shutdown_system() {
    PENDING_HOTKEY_EVENTS.lock().clear();
    shutdown_system_impl();
}

#[no_mangle]
pub extern "C" fn astra_register_hotkey(modifiers: u32, vk_code: u32) -> i32 {
    register_hotkey_impl(modifiers, vk_code)
}

#[no_mangle]
pub extern "C" fn astra_unregister_hotkey(hotkey_id: i32) -> i32 {
    if unregister_hotkey_impl(hotkey_id) {
        1
    } else {
        0
    }
}

/// # Safety
/// `out_buffer` must point to valid memory writable for at least `max_len` i32 elements.
#[no_mangle]
pub unsafe extern "C" fn astra_poll_hotkey_events(out_buffer: *mut i32, max_len: u32) -> i32 {
    if out_buffer.is_null() || max_len == 0 {
        return 0;
    }
    let new_events = poll_hotkey_events_impl();
    let mut pending = PENDING_HOTKEY_EVENTS.lock();
    pending.extend(new_events);

    let count = pending.len().min(max_len as usize);
    let to_send: Vec<i32> = pending.drain(..count).collect();
    for (i, &id) in to_send.iter().enumerate() {
        *out_buffer.add(i) = id;
    }
    count as i32
}

/// # Safety
/// If non-null, `title` and `icon_path` must be null-terminated valid C strings.
#[no_mangle]
pub unsafe extern "C" fn astra_setup_tray(title: *const c_char, icon_path: *const c_char) -> i32 {
    let title_str = if !title.is_null() {
        CStr::from_ptr(title).to_string_lossy().into_owned()
    } else {
        "Astra Assistant".to_string()
    };

    let icon_str = if !icon_path.is_null() {
        let s = CStr::from_ptr(icon_path).to_string_lossy().into_owned();
        if s.is_empty() {
            None
        } else {
            Some(s)
        }
    } else {
        None
    };

    if setup_tray_impl(&title_str, icon_str.as_deref()) {
        1
    } else {
        0
    }
}

/// # Safety
/// `out_buffer` must point to a valid writable buffer of at least `max_len` bytes.
#[no_mangle]
pub unsafe extern "C" fn astra_poll_tray_events(out_buffer: *mut c_char, max_len: u32) -> i32 {
    if out_buffer.is_null() || max_len == 0 {
        return 0;
    }
    let events = poll_tray_events_impl();
    if events.is_empty() {
        *out_buffer = 0;
        return 0;
    }

    let joined = events.join(",");
    let c_str = match CString::new(joined) {
        Ok(s) => s,
        Err(_) => return 0,
    };
    let bytes = c_str.as_bytes_with_nul();
    let copy_len = bytes.len().min(max_len as usize);

    ptr::copy_nonoverlapping(bytes.as_ptr() as *const c_char, out_buffer, copy_len);
    *out_buffer.add(copy_len - 1) = 0;

    events.len() as i32
}

/// # Safety
/// `out_cpu`, `out_ram`, and `out_gpu` must either be null or point to valid writable f32 memory.
#[no_mangle]
pub unsafe extern "C" fn astra_get_hardware_metrics(
    out_cpu: *mut f32,
    out_ram: *mut f32,
    out_gpu: *mut f32,
) -> i32 {
    let metrics = get_hardware_metrics_impl();
    if !out_cpu.is_null() {
        *out_cpu = metrics.get("cpu_percent").copied().unwrap_or(0.0) as f32;
    }
    if !out_ram.is_null() {
        *out_ram = metrics.get("ram_percent").copied().unwrap_or(0.0) as f32;
    }
    if !out_gpu.is_null() {
        *out_gpu = metrics.get("gpu_percent").copied().unwrap_or(0.0) as f32;
    }
    1
}

/// # Safety
/// All non-null pointers must point to valid writable f32 memory.
#[no_mangle]
pub unsafe extern "C" fn astra_get_hardware_metrics_full(
    out_cpu: *mut f32,
    out_ram: *mut f32,
    out_gpu: *mut f32,
    out_ram_used_mb: *mut f32,
    out_ram_total_mb: *mut f32,
    out_gpu_mem_used_mb: *mut f32,
    out_gpu_mem_total_mb: *mut f32,
) -> i32 {
    let metrics = get_hardware_metrics_impl();
    if !out_cpu.is_null() {
        *out_cpu = metrics.get("cpu_percent").copied().unwrap_or(0.0) as f32;
    }
    if !out_ram.is_null() {
        *out_ram = metrics.get("ram_percent").copied().unwrap_or(0.0) as f32;
    }
    if !out_gpu.is_null() {
        *out_gpu = metrics.get("gpu_percent").copied().unwrap_or(0.0) as f32;
    }
    if !out_ram_used_mb.is_null() {
        *out_ram_used_mb = metrics.get("ram_used_mb").copied().unwrap_or(0.0) as f32;
    }
    if !out_ram_total_mb.is_null() {
        *out_ram_total_mb = metrics.get("ram_total_mb").copied().unwrap_or(0.0) as f32;
    }
    if !out_gpu_mem_used_mb.is_null() {
        *out_gpu_mem_used_mb = metrics.get("gpu_memory_used_mb").copied().unwrap_or(0.0) as f32;
    }
    if !out_gpu_mem_total_mb.is_null() {
        *out_gpu_mem_total_mb = metrics.get("gpu_memory_total_mb").copied().unwrap_or(0.0) as f32;
    }
    1
}

#[no_mangle]
pub extern "C" fn astra_start_audio_capture() -> i32 {
    if start_audio_capture_impl() {
        1
    } else {
        0
    }
}

#[no_mangle]
pub extern "C" fn astra_stop_audio_capture() {
    stop_audio_capture_impl();
}

#[no_mangle]
pub extern "C" fn astra_is_voice_active() -> i32 {
    if is_voice_active_impl() {
        1
    } else {
        0
    }
}

#[no_mangle]
pub extern "C" fn astra_get_audio_level() -> f32 {
    get_audio_level_impl() as f32
}
