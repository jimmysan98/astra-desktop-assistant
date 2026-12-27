use crate::{audio_engine as audio, win_control as win, ws_hub as hub};
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::PyBytes,
};

fn fail(e: impl ToString) -> PyErr {
    PyRuntimeError::new_err(e.to_string())
}

#[pyfunction]
fn start_hub(py: Python, token: String) -> PyResult<String> {
    py.allow_threads(|| hub::start(token)).map_err(fail)
}
#[pyfunction]
fn stop_hub(py: Python) {
    py.allow_threads(hub::stop)
}
#[pyfunction]
fn read_event(py: Python) -> (String, PyObject) {
    let (json, data) = py.allow_threads(hub::read);
    (json, PyBytes::new(py, &data).into())
}
#[pyfunction]
fn publish(message: &str) -> PyResult<()> {
    if message.len() > 65536 {
        return Err(PyValueError::new_err("Message exceeds 64 KiB"));
    }
    let v: serde_json::Value =
        serde_json::from_str(message).map_err(|e| PyValueError::new_err(e.to_string()))?;
    if v["v"] != 1 || !v["type"].is_string() {
        return Err(PyValueError::new_err("Expected v1 event"));
    }
    hub::broadcast_json(v);
    Ok(())
}
#[pyfunction]
#[pyo3(signature=(model,wake=None,microphone=None,stream_id=None))]
fn configure_capture(
    py: Python,
    model: String,
    wake: Option<String>,
    microphone: Option<String>,
    stream_id: Option<u64>,
) -> PyResult<()> {
    py.allow_threads(|| audio::configure(model, wake, microphone.unwrap_or_default(), stream_id))
        .map_err(fail)
}
#[pyfunction]
fn audio_inputs(py: Python) -> PyResult<(Vec<String>, String)> {
    py.allow_threads(audio::audio_inputs).map_err(fail)
}
#[pyfunction]
fn audio_input_info(py: Python, name: String) -> PyResult<(String, u32, u16)> {
    py.allow_threads(|| audio::audio_input_info(&name))
        .map_err(fail)
}
#[pyfunction]
fn active_input(py: Python) -> String {
    py.allow_threads(audio::active_input)
}
#[pyfunction]
fn set_speech_pause(milliseconds: u32) -> PyResult<()> {
    audio::set_speech_pause(milliseconds).map_err(fail)
}
#[pyfunction]
fn set_wake_only(enabled: bool) {
    audio::set_wake_only(enabled);
}
#[pyfunction]
fn audio_error() -> String {
    audio::error()
}
#[pyfunction]
fn capture_running() -> bool {
    audio::running()
}
#[pyfunction]
fn begin_playback() -> u64 {
    audio::begin()
}
#[pyfunction]
fn cancel_playback(epoch: u64) -> bool {
    audio::cancel(epoch)
}
#[pyfunction]
fn write_pcm(py: Python, epoch: u64, pcm: &[u8], sample_rate: u32) -> PyResult<bool> {
    if !(8000..=96000).contains(&sample_rate)
        || pcm.is_empty()
        || pcm.len() % 2 != 0
        || pcm.len() > 2 * sample_rate as usize
    {
        return Err(PyValueError::new_err(
            "Expected 1 sample to 1 second of mono s16le PCM",
        ));
    }
    let samples = pcm
        .chunks_exact(2)
        .map(|p| i16::from_le_bytes([p[0], p[1]]))
        .collect();
    py.allow_threads(|| audio::write(epoch, samples, sample_rate))
        .map_err(fail)
}
#[pyfunction]
fn get_volume(py: Python) -> PyResult<f32> {
    py.allow_threads(win::get_volume).map_err(fail)
}
#[pyfunction]
fn set_volume(py: Python, percent: f32) -> PyResult<()> {
    if !(0.0..=100.0).contains(&percent) {
        return Err(PyValueError::new_err("Volume must be 0..100"));
    }
    py.allow_threads(|| win::set_volume(percent)).map_err(fail)
}
#[pyfunction]
fn get_mute(py: Python) -> PyResult<bool> {
    py.allow_threads(win::get_mute).map_err(fail)
}
#[pyfunction]
fn set_mute(py: Python, muted: bool) -> PyResult<()> {
    py.allow_threads(|| win::set_mute(muted)).map_err(fail)
}
#[pyfunction]
fn minimize_all(py: Python) -> PyResult<()> {
    py.allow_threads(win::minimize_all).map_err(fail)
}
#[pyfunction]
fn cursor_position() -> PyResult<(i32, i32)> {
    win::cursor_position().map_err(fail)
}
#[pyfunction]
fn is_fullscreen() -> bool {
    win::is_fullscreen()
}
#[pyfunction]
fn media_control(py: Python, action: &str) -> PyResult<bool> {
    py.allow_threads(|| win::media_control(action))
        .map_err(fail)
}
#[pyfunction]
#[pyo3(signature=(timeout_ms=15))]
fn capture_screen(py: Python, timeout_ms: u32) -> PyResult<(u32, u32, PyObject)> {
    if timeout_ms > 1000 {
        return Err(PyValueError::new_err("Timeout exceeds 1 second"));
    }
    let (w, h, data) = py
        .allow_threads(|| win::capture_screen(timeout_ms))
        .map_err(fail)?;
    Ok((w, h, PyBytes::new(py, &data).into()))
}
pub fn register(m: &PyModule) -> PyResult<()> {
    m.add("API_VERSION", 1)?;
    m.add("LIVE_STT", true)?;
    macro_rules! export {
        ($($name:ident),*) => {$(m.add_function(wrap_pyfunction!($name,m)?)?;)*};
    }
    export!(
        start_hub,
        stop_hub,
        publish,
        read_event,
        configure_capture,
        audio_inputs,
        audio_input_info,
        active_input,
        set_speech_pause,
        set_wake_only,
        audio_error,
        capture_running,
        begin_playback,
        write_pcm,
        cancel_playback,
        get_volume,
        set_volume,
        get_mute,
        set_mute,
        minimize_all,
        cursor_position,
        is_fullscreen,
        media_control,
        capture_screen
    );
    Ok(())
}
