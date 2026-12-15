mod api;
pub mod audio_engine;
pub mod audio_vad;
pub mod ffi;
pub mod hotkey;
mod snapshots;
pub mod telemetry;
pub mod tray;
pub mod win_control;
pub mod ws_hub;

use parking_lot::Mutex;
use pyo3::prelude::*;
use std::collections::HashMap;

pub struct SystemCore {
    pub hotkey_mgr: hotkey::HotkeyManager,
    pub tray_mgr: Option<tray::TrayManager>,
    _sampler: snapshots::Sampler,
    pub default_hotkey_id: Option<i32>,
}

static SYSTEM_CORE: Mutex<Option<SystemCore>> = Mutex::new(None);

pub fn init_system_impl() -> bool {
    let mut lock = SYSTEM_CORE.lock();
    if lock.is_some() {
        return true;
    }

    let hotkey_mgr = match hotkey::HotkeyManager::new() {
        Ok(mgr) => mgr,
        Err(e) => {
            eprintln!("[astra_core] HotkeyManager init failed: {}", e);
            return false;
        }
    };

    let Ok(sampler) = snapshots::Sampler::new() else {
        return false;
    };
    *lock = Some(SystemCore {
        hotkey_mgr,
        tray_mgr: None,
        _sampler: sampler,
        default_hotkey_id: None,
    });

    true
}

pub fn shutdown_system_impl() {
    audio_engine::shutdown();
    ws_hub::stop();
    let mut lock = SYSTEM_CORE.lock();
    if let Some(core) = lock.take() {
        drop(core);
    }
}

pub fn register_hotkey_impl(modifiers: u32, vk_code: u32) -> i32 {
    let lock = SYSTEM_CORE.lock();
    if let Some(ref core) = *lock {
        core.hotkey_mgr.register(modifiers, vk_code).unwrap_or(-1)
    } else {
        -1
    }
}

pub fn unregister_hotkey_impl(hotkey_id: i32) -> bool {
    let lock = SYSTEM_CORE.lock();
    if let Some(ref core) = *lock {
        core.hotkey_mgr.unregister(hotkey_id).unwrap_or(false)
    } else {
        false
    }
}

pub fn poll_hotkey_events_impl() -> Vec<i32> {
    let lock = SYSTEM_CORE.lock();
    if let Some(ref core) = *lock {
        core.hotkey_mgr.poll_events()
    } else {
        Vec::new()
    }
}

pub fn setup_tray_impl(title: &str, icon_path: Option<&str>) -> bool {
    {
        let lock = SYSTEM_CORE.lock();
        if lock.is_none() {
            drop(lock);
            py.allow_threads(init_system_impl);
        }
    }
    let mut lock = SYSTEM_CORE.lock();
    if let Some(ref mut core) = *lock {
        match tray::TrayManager::new(title, icon_path) {
            Ok(mgr) => {
                core.tray_mgr = Some(mgr);
                true
            }
            Err(e) => {
                eprintln!("[astra_core] Tray setup error: {}", e);
                false
            }
        }
    } else {
        false
    }
}

pub fn poll_tray_events_impl() -> Vec<String> {
    let lock = SYSTEM_CORE.lock();
    if let Some(ref core) = *lock {
        if let Some(ref tray) = core.tray_mgr {
            return tray.poll_events();
        }
    }
    Vec::new()
}

pub fn get_hardware_metrics_impl() -> HashMap<String, f64> {
    let metrics = snapshots::read();
    let mut map = HashMap::new();
    map.insert("cpu_percent".to_string(), metrics.cpu_percent as f64);
    map.insert("ram_percent".to_string(), metrics.ram_percent as f64);
    map.insert("gpu_percent".to_string(), metrics.gpu_percent as f64);
    map.insert("cpu".to_string(), metrics.cpu_percent as f64);
    map.insert("ram".to_string(), metrics.ram_percent as f64);
    map.insert("gpu".to_string(), metrics.gpu_percent as f64);
    map.insert("ram_used_mb".to_string(), metrics.ram_used_mb as f64);
    map.insert("ram_total_mb".to_string(), metrics.ram_total_mb as f64);
    map.insert(
        "gpu_memory_used_mb".to_string(),
        metrics.gpu_memory_used_mb as f64,
    );
    map.insert(
        "gpu_memory_total_mb".to_string(),
        metrics.gpu_memory_total_mb as f64,
    );

    map
}

pub fn start_audio_capture_impl() -> bool {
    audio_engine::start().is_ok()
}
pub fn stop_audio_capture_impl() {
    audio_engine::stop()
}
pub fn is_voice_active_impl() -> bool {
    audio_engine::active()
}
pub fn get_audio_level_impl() -> f64 {
    audio_engine::level() as f64
}

// ---------------------------------------------------------------------------
// PyO3 Module Bindings
// ---------------------------------------------------------------------------
#[pyfunction]
fn init_system(py: Python) -> bool {
    py.allow_threads(init_system_impl)
}

#[pyfunction]
fn shutdown_system(py: Python) {
    py.allow_threads(shutdown_system_impl);
}

#[pyfunction]
fn register_hotkey(modifiers: u32, vk_code: u32) -> i32 {
    register_hotkey_impl(modifiers, vk_code)
}

#[pyfunction]
fn unregister_hotkey(hotkey_id: i32) -> bool {
    unregister_hotkey_impl(hotkey_id)
}

#[pyfunction]
fn poll_hotkey_events() -> Vec<i32> {
    poll_hotkey_events_impl()
}

#[pyfunction]
fn setup_tray(title: String, icon_path: Option<String>) -> bool {
    setup_tray_impl(&title, icon_path.as_deref())
}

#[pyfunction]
fn poll_tray_events() -> Vec<String> {
    poll_tray_events_impl()
}

#[pyfunction]
fn get_hardware_metrics() -> HashMap<String, f64> {
    get_hardware_metrics_impl()
}

#[pyfunction]
fn start_audio_capture(py: Python) -> bool {
    py.allow_threads(start_audio_capture_impl)
}

#[pyfunction]
fn stop_audio_capture(py: Python) {
    py.allow_threads(stop_audio_capture_impl);
}

#[pyfunction]
fn is_voice_active() -> bool {
    is_voice_active_impl()
}

#[pyfunction]
fn get_audio_level() -> f64 {
    get_audio_level_impl()
}

#[pymodule]
fn astra_core(_py: Python, m: &PyModule) -> PyResult<()> {
    api::register(m)?;
    m.add_function(wrap_pyfunction!(init_system, m)?)?;
    m.add_function(wrap_pyfunction!(shutdown_system, m)?)?;
    m.add_function(wrap_pyfunction!(register_hotkey, m)?)?;
    m.add_function(wrap_pyfunction!(unregister_hotkey, m)?)?;
    m.add_function(wrap_pyfunction!(poll_hotkey_events, m)?)?;
    m.add_function(wrap_pyfunction!(setup_tray, m)?)?;
    m.add_function(wrap_pyfunction!(poll_tray_events, m)?)?;
    m.add_function(wrap_pyfunction!(get_hardware_metrics, m)?)?;
    m.add_function(wrap_pyfunction!(start_audio_capture, m)?)?;
    m.add_function(wrap_pyfunction!(stop_audio_capture, m)?)?;
    m.add_function(wrap_pyfunction!(is_voice_active, m)?)?;
    m.add_function(wrap_pyfunction!(get_audio_level, m)?)?;
    Ok(())
}
