use astra_core::audio_vad::AudioPipeline;
use astra_core::ffi::*;
use astra_core::hotkey::{HotkeyManager, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT};
use astra_core::telemetry::TelemetryCollector;

#[test]
fn test_telemetry_metrics() {
    let collector = TelemetryCollector::new();
    let metrics = collector.poll_metrics();

    println!("Hardware Metrics Test Output: {:#?}", metrics);

    assert!(
        metrics.cpu_percent >= 0.0 && metrics.cpu_percent <= 100.0,
        "CPU percentage must be between 0 and 100, got: {}",
        metrics.cpu_percent
    );
    assert!(
        metrics.ram_percent > 0.0 && metrics.ram_percent <= 100.0,
        "RAM percentage must be > 0 and <= 100, got: {}",
        metrics.ram_percent
    );
    assert!(
        metrics.ram_total_mb > 1024.0,
        "Total RAM must be > 1024 MB on modern Windows, got: {}",
        metrics.ram_total_mb
    );
    assert!(
        metrics.ram_used_mb > 0.0 && metrics.ram_used_mb <= metrics.ram_total_mb,
        "Used RAM must be > 0 and <= total, got: {}",
        metrics.ram_used_mb
    );
    assert!(
        metrics.gpu_percent >= 0.0 && metrics.gpu_percent <= 100.0,
        "GPU percentage must be between 0 and 100, got: {}",
        metrics.gpu_percent
    );
    assert!(!metrics.gpu_name.is_empty(), "GPU name should not be empty");
}

#[test]
fn test_hotkey_manager_lifecycle() {
    let manager = HotkeyManager::new().expect("Failed to create HotkeyManager");

    // Register Ctrl+Alt+F11 (0x7A) to test registration
    let id = manager.register(MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x7A);
    match id {
        Ok(id_val) => {
            assert!(id_val > 0, "Registered hotkey ID must be positive");
            let unreg_ok = manager.unregister(id_val);
            assert!(unreg_ok.is_ok(), "Unregister should succeed");
        }
        Err(e) => {
            // If already registered by another test or system app, that's handled
            println!("Hotkey registration note: {}", e);
        }
    }

    let events = manager.poll_events();
    assert!(
        events.is_empty(),
        "Should have no unpolled events initially"
    );
}

#[test]
fn test_audio_vad_pipeline() {
    let pipeline = AudioPipeline::new().expect("Failed to create AudioPipeline");

    assert!(
        !pipeline.is_running(),
        "Audio pipeline should start stopped"
    );
    assert!(
        !pipeline.is_voice_active(),
        "Voice activity should be false initially"
    );

    let level = pipeline.get_audio_level();
    assert!(
        level >= 0.0 && level <= 1.0,
        "Audio volume level must be normalized between 0.0 and 1.0, got: {}",
        level
    );
}

#[test]
fn test_c_ffi_interface() {
    let init_res = astra_init_system();
    assert_eq!(init_res, 1, "astra_init_system must return 1 on success");

    let mut cpu = 0.0f32;
    let mut ram = 0.0f32;
    let mut gpu = 0.0f32;
    let metrics_res = unsafe { astra_get_hardware_metrics(&mut cpu, &mut ram, &mut gpu) };
    assert_eq!(metrics_res, 1, "astra_get_hardware_metrics should return 1");
    assert!(ram > 0.0, "RAM percentage must be > 0");

    let mut hotkey_events = [0i32; 8];
    let hotkey_count = unsafe { astra_poll_hotkey_events(hotkey_events.as_mut_ptr(), 8) };
    assert!(
        hotkey_count >= 0,
        "Polled hotkey count should be non-negative"
    );

    let is_speaking = astra_is_voice_active();
    assert!(
        is_speaking == 0 || is_speaking == 1,
        "is_speaking should be 0 or 1"
    );

    let audio_level = astra_get_audio_level();
    assert!(
        audio_level >= 0.0 && audio_level <= 1.0,
        "audio_level must be in [0, 1]"
    );

    astra_shutdown_system();
}
