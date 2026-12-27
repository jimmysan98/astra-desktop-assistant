//! WASAPI via CPAL. Only fixed-size blocks and atomics cross the audio callbacks.
use crate::ws_hub;
use cpal::{
    traits::{DeviceTrait, HostTrait, StreamTrait},
    FromSample, Sample, SampleFormat, SizedSample,
};
use crossbeam_channel::{bounded, Receiver, Sender};
use ort::{session::Session, value::Tensor};
use parking_lot::Mutex;
use ringbuf::{
    traits::{Consumer, Producer, Split},
    HeapCons, HeapProd, HeapRb,
};
use rustpotter::{Rustpotter, RustpotterConfig};
use serde_json::json;
use std::{
    collections::VecDeque,
    sync::{
        atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering::*},
        Arc,
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

type Result<T> = std::result::Result<T, String>;
fn err(e: impl ToString) -> String {
    e.to_string()
}
const RATE: usize = 16000;
const WINDOW: usize = 512;
const PRE: usize = WINDOW * 10;
const PRE_INTERRUPT: usize = WINDOW * 8;
const REF_WINDOWS: usize = 10;
const DEFAULT_PAUSE_MS: u32 = 1200;
const WINDOW_MS: u32 = (WINDOW * 1000 / RATE) as u32;
static END_WINDOWS: AtomicU32 = AtomicU32::new(DEFAULT_PAUSE_MS.div_ceil(WINDOW_MS));

pub fn set_speech_pause(milliseconds: u32) -> Result<()> {
    if !(400..=3000).contains(&milliseconds) {
        return Err("Speech pause must be between 400 and 3000 ms".into());
    }
    END_WINDOWS.store(milliseconds.div_ceil(WINDOW_MS), Relaxed);
    Ok(())
}
const BLOCK: usize = 1920; // 10 ms at up to 192 kHz
static LEVEL: AtomicU32 = AtomicU32::new(0);
static ACTIVE: AtomicBool = AtomicBool::new(false);
static OUTPUT_RMS: AtomicU32 = AtomicU32::new(0);
static DUCK: AtomicBool = AtomicBool::new(false);
static WAKE_ONLY: AtomicBool = AtomicBool::new(false);

pub fn set_wake_only(enabled: bool) {
    WAKE_ONLY.store(enabled, Release);
    if enabled {
        DUCK.store(false, Release);
    }
}
static EPOCH: AtomicU64 = AtomicU64::new(0);
static SPEAKING: AtomicU64 = AtomicU64::new(0);
static ERROR: Mutex<String> = Mutex::new(String::new());
static CAPTURE: Mutex<Option<Worker>> = Mutex::new(None);
static PLAYBACK: Mutex<Option<(Worker, Sender<Write>)>> = Mutex::new(None);
#[derive(Clone)]
struct CaptureSettings {
    model: String,
    wake: Option<String>,
    microphone: String,
    stream_id: Option<u64>,
}
static SETTINGS: Mutex<Option<CaptureSettings>> = Mutex::new(None);
static ACTIVE_INPUT: Mutex<String> = Mutex::new(String::new());

#[derive(Clone, Copy)]
struct Block {
    epoch: u64,
    n: usize,
    samples: [f32; BLOCK],
}
impl Block {
    fn empty(epoch: u64) -> Self {
        Self {
            epoch,
            n: 0,
            samples: [0.; BLOCK],
        }
    }
}

struct Worker {
    stop: Arc<AtomicBool>,
    handle: JoinHandle<()>,
}
fn stop_worker(worker: Worker) {
    worker.stop.store(true, Release);
    worker.handle.thread().unpark();
    let Worker { handle, .. } = worker;
    let _ = handle.join();
}
#[derive(Clone, Copy)]
enum AudioSource {
    Capture(Option<u64>),
    Playback,
}

impl AudioSource {
    fn failure(self, message: &str) -> serde_json::Value {
        let mut meta = json!({"type":"audio.error","message":message});
        match self {
            Self::Capture(id) => {
                meta["source"] = json!("capture");
                if let Some(id) = id {
                    meta["stream_id"] = json!(id);
                }
            }
            Self::Playback => meta["source"] = json!("playback"),
        }
        meta
    }
}

fn launch(
    source: AudioSource,
    work: impl FnOnce(Arc<AtomicBool>, &mut dyn FnMut()) -> Result<()> + Send + 'static,
) -> Result<Worker> {
    let stop = Arc::new(AtomicBool::new(false));
    let quit = stop.clone();
    let (tx, rx) = bounded(1);
    let handle = thread::Builder::new()
        .name(
            match source {
                AudioSource::Capture(_) => "astra-vad",
                AudioSource::Playback => "astra-output",
            }
            .into(),
        )
        .spawn(move || {
            let mut started = false;
            let mut signal = || {
                started = true;
                let _ = tx.send(());
            };
            let result =
                std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| work(quit, &mut signal)))
                    .unwrap_or_else(|_| {
                        Err(format!(
                            "{name_owned} worker failed",
                            name_owned = thread::current().name().unwrap_or("audio")
                        ))
                    });
            if let Err(message) = result {
                *ERROR.lock() = message.clone();
                // Capture startup failures are already returned synchronously.
                // A queued error could otherwise disable the restored device.
                if started || matches!(source, AudioSource::Playback) {
                    ws_hub::event(source.failure(&message), Vec::new());
                }
            }
            drop(tx);
        })
        .map_err(err)?;
    if rx.recv().is_err() {
        let _ = handle.join();
        return Err(error());
    }
    Ok(Worker { stop, handle })
}

pub fn error() -> String {
    ERROR.lock().clone()
}
pub fn level() -> f32 {
    f32::from_bits(LEVEL.load(Relaxed))
}
pub fn active() -> bool {
    ACTIVE.load(Relaxed)
}
pub fn running() -> bool {
    CAPTURE
        .lock()
        .as_ref()
        .is_some_and(|w| !w.handle.is_finished())
}
pub fn audio_inputs() -> Result<(Vec<String>, String)> {
    let host = cpal::default_host();
    let default = host
        .default_input_device()
        .and_then(|d| d.name().ok())
        .unwrap_or_default();
    let mut names = Vec::new();
    for device in host.input_devices().map_err(err)? {
        if let Ok(name) = device.name() {
            if !name.is_empty() && !names.contains(&name) {
                names.push(name);
            }
        }
    }
    Ok((names, default))
}

fn input_device(name: &str) -> Result<(cpal::Device, cpal::SupportedStreamConfig)> {
    let host = cpal::default_host();
    let device = if name.is_empty() {
        host.default_input_device()
            .ok_or("В Windows нет микрофона по умолчанию.")?
    } else {
        // A disconnected explicit input must not silently become a different mic.
        let mut devices = host
            .input_devices()
            .map_err(err)?
            .filter(|d| d.name().ok().as_deref() == Some(name));
        let selected = devices.next().ok_or("Выбранный микрофон не найден.")?;
        if devices.next().is_some() {
            return Err("Несколько микрофонов с таким именем. Уточните имя в Windows.".into());
        }
        selected
    };
    let config = device.default_input_config().map_err(err)?;
    if !(16000..=192000).contains(&config.sample_rate().0) {
        return Err("Неподдерживаемая частота микрофона.".into());
    }
    if !matches!(
        config.sample_format(),
        SampleFormat::F32 | SampleFormat::I16 | SampleFormat::I32 | SampleFormat::U16
    ) {
        return Err("Неподдерживаемый формат микрофона.".into());
    }
    Ok((device, config))
}

/// Validate the endpoint before stopping a working stream. No stream is opened.
pub fn audio_input_info(name: &str) -> Result<(String, u32, u16)> {
    let (device, config) = input_device(name)?;
    Ok((
        device.name().map_err(err)?,
        config.sample_rate().0,
        config.channels(),
    ))
}

pub fn active_input() -> String {
    if running() {
        ACTIVE_INPUT.lock().clone()
    } else {
        String::new()
    }
}

pub fn configure(
    model: String,
    wake: Option<String>,
    microphone: String,
    stream_id: Option<u64>,
) -> Result<()> {
    let slot = CAPTURE.lock();
    if slot.as_ref().is_some_and(|w| !w.handle.is_finished()) {
        return Err("Stop capture before changing models".into());
    }
    *SETTINGS.lock() = Some(CaptureSettings {
        model,
        wake,
        microphone,
        stream_id,
    });
    Ok(())
}
pub fn start() -> Result<()> {
    let mut slot = CAPTURE.lock();
    if slot.as_ref().is_some_and(|w| !w.handle.is_finished()) {
        return Ok(());
    }
    if let Some(old) = slot.take() {
        stop_worker(old);
    }
    let Some(settings) = SETTINGS.lock().clone() else {
        *ERROR.lock() = "Call configure_capture with a Silero ONNX file first".into();
        return Err(error());
    };
    ERROR.lock().clear();
    ACTIVE_INPUT.lock().clear();
    *slot = Some(launch(
        AudioSource::Capture(settings.stream_id),
        move |stop, ready| capture(stop, ready, &settings),
    )?);
    Ok(())
}
pub fn stop() {
    let mut slot = CAPTURE.lock();
    if let Some(worker) = slot.take() {
        stop_worker(worker);
    }
    ACTIVE_INPUT.lock().clear();
    ACTIVE.store(false, Release);
    LEVEL.store(0, Release);
    DUCK.store(false, Release);
}

struct Silero {
    model: Session,
    state: Vec<f32>,
    context: [f32; 64],
}
impl Silero {
    fn load(path: &str) -> Result<Self> {
        if !std::path::Path::new(path).is_file() {
            return Err("Silero VAD ONNX file missing".into());
        }
        let model = Session::builder()
            .map_err(err)?
            .with_intra_threads(1)
            .map_err(err)?
            .with_inter_threads(1)
            .map_err(err)?
            .commit_from_file(path)
            .map_err(err)?;
        Ok(Self {
            model,
            state: vec![0.; 256],
            context: [0.; 64],
        })
    }
    fn score(&mut self, x: &[f32]) -> Result<f32> {
        let mut input = Vec::with_capacity(576);
        input.extend_from_slice(&self.context);
        input.extend_from_slice(x);
        self.context.copy_from_slice(&x[WINDOW - 64..]);
        let outputs = self
            .model
            .run(ort::inputs![
                Tensor::from_array(([1, 576], input)).map_err(err)?,
                Tensor::from_array(([2, 1, 128], self.state.clone())).map_err(err)?,
                Tensor::from_array(((), vec![16000i64])).map_err(err)?
            ])
            .map_err(err)?;
        let (_, state) = outputs["stateN"].try_extract_tensor::<f32>().map_err(err)?;
        if state.len() != 256 {
            return Err("Silero returned invalid recurrent state".into());
        }
        self.state.copy_from_slice(state);
        let (_, p) = outputs["output"].try_extract_tensor::<f32>().map_err(err)?;
        p.first()
            .copied()
            .filter(|v| v.is_finite())
            .ok_or_else(|| "Invalid Silero probability".into())
    }
}

/// Hold the recent speaker peak over short pauses, device latency and ducking.
/// Only an independent speech onset can cut off a playing reply. In name
/// mode recognition decides whether to interrupt, never the VAD alone.
#[derive(Default)]
struct PlaybackGate {
    recent: [f32; REF_WINDOWS],
    next: usize,
}

impl PlaybackGate {
    fn observe(
        &mut self,
        reference: f32,
        playing: bool,
        rms: f32,
        candidate: bool,
        speaking: bool,
        wake_only: bool,
    ) -> (bool, bool, bool) {
        self.recent[self.next] = if playing { reference } else { 0. };
        self.next = (self.next + 1) % REF_WINDOWS;
        let peak = self.recent.iter().copied().fold(0.0f32, f32::max);
        let playback = playing || peak > 0.0025;
        let voiced = candidate && (speaking || !playback || rms > (peak * 0.35).max(0.012));
        let duck = candidate && playing && !wake_only;
        // Synthesis can start after speech onset. Cancel that late playback
        // as soon as speech is detected, still respecting wake-only mode.
        (voiced, duck, voiced && duck)
    }
}

/// Condition only the Silero input. The echo gate, meter and recognizer must
/// keep the measured level and original samples. Limit gain on quiet speech
/// and drop it immediately on a loud consonant.
#[derive(Default)]
struct VadLevel {
    peak: f32,
}

impl VadLevel {
    fn prepare(&mut self, raw: &[f32], out: &mut [f32; WINDOW]) {
        let peak = raw.iter().map(|s| s.abs()).fold(0.0f32, f32::max);
        self.peak = peak.max(self.peak * 0.90);
        // A hard gain step modulates a steady noise floor into false speech.
        // Use the instantaneous peak for the fade, so residual playback does
        // not keep amplifying the quiet tail after the speaker falls silent.
        let t = ((peak * 32768.0 - 64.0) / 192.0).clamp(0.0, 1.0);
        let limit = (1600.0 / (32768.0 * self.peak).max(1.0)).clamp(1.0, 4.0);
        let gain = 1.0 + (limit - 1.0) * t * t * (3.0 - 2.0 * t);
        for (dst, src) in out.iter_mut().zip(raw) {
            *dst = src * gain;
        }
    }
}

#[derive(Default)]
struct Segmenter {
    pre: VecDeque<i16>,
    speech: Vec<i16>,
    silence: usize,
    last_voice: Option<Instant>,
}
impl Segmenter {
    fn trim_echo(&mut self) {
        let excess = self.pre.len().saturating_sub(PRE_INTERRUPT);
        self.pre.drain(..excess);
    }

    // Keep the VAD buffer authoritative. The Python decoder may use this
    // aligned prefix speculatively. Missing chunks cannot change the final PCM.
    fn pending_pcm(&self, sent: &mut usize) -> Vec<u8> {
        let end = self.speech.len() / WINDOW * WINDOW;
        if end <= *sent {
            return Vec::new();
        }
        let mut bytes = Vec::with_capacity((end - *sent) * 2);
        for sample in &self.speech[*sent..end] {
            bytes.extend_from_slice(&sample.to_le_bytes());
        }
        *sent = end;
        bytes
    }

    fn activity(
        &self,
        voiced: bool,
        rms: f32,
        now: Instant,
        meter_at: &mut Instant,
    ) -> (bool, Option<f32>) {
        let started = voiced && self.speech.is_empty();
        // A speech onset must get through even between two volume updates.
        if now < *meter_at {
            return (started, None);
        }
        *meter_at = now + Duration::from_millis(125);
        (started, Some((rms * 10.0).clamp(0.0, 1.0)))
    }

    fn ingest(&mut self, x: &[f32], voice: bool) -> Option<(Vec<u8>, f64)> {
        if voice {
            if self.speech.is_empty() {
                self.speech.extend(self.pre.drain(..));
            }
            self.silence = 0;
            self.last_voice = Some(Instant::now());
        } else if self.speech.is_empty() {
            for &sample in x {
                if self.pre.len() == PRE {
                    self.pre.pop_front();
                }
                self.pre.push_back(i16::from_sample(sample));
            }
            return None;
        } else {
            self.silence += 1;
        }
        self.speech.extend(x.iter().map(|&v| i16::from_sample(v)));
        if self.silence >= END_WINDOWS.load(Relaxed) as usize || self.speech.len() >= RATE * 20 {
            let delay = self
                .last_voice
                .take()
                .map_or(0., |t| t.elapsed().as_secs_f64() * 1000.);
            let mut pcm = Vec::with_capacity(self.speech.len() * 2);
            for s in self.speech.drain(..) {
                pcm.extend_from_slice(&s.to_le_bytes());
            }
            self.silence = 0;
            return Some((pcm, delay));
        }
        None
    }
}

// Fractional box integration, preserving phase over callbacks (including 44.1 kHz).
#[derive(Default)]
struct Downsample {
    sum: f32,
    phase: u32,
}
impl Downsample {
    fn feed(&mut self, sample: f32, hz: u32) -> Option<f32> {
        let time = RATE as u32;
        let first = time.min(hz - self.phase);
        self.sum += first as f32 * sample;
        self.phase += first;
        if self.phase < hz {
            return None;
        }
        let y = self.sum / hz as f32;
        self.phase = time - first;
        self.sum = sample * self.phase as f32;
        Some(y.clamp(-1., 1.))
    }
}

fn input_stream<T: SizedSample>(
    device: &cpal::Device,
    cfg: &cpal::StreamConfig,
    mut producer: HeapProd<Block>,
    failure: Arc<AtomicBool>,
) -> Result<cpal::Stream>
where
    f32: FromSample<T>,
{
    let channels = cfg.channels as usize;
    let length = cfg.sample_rate.0 as usize / 100;
    let mut block = Block::empty(0);
    let consumer = thread::current();
    let onerr = consumer.clone();
    let overrun = failure.clone();
    device
        .build_input_stream(
            cfg,
            move |data: &[T], _| {
                for frame in data.chunks_exact(channels) {
                    block.samples[block.n] =
                        frame.iter().map(|s| s.to_sample::<f32>()).sum::<f32>() / channels as f32;
                    block.n += 1;
                    if block.n == length {
                        if producer.try_push(block).is_err() {
                            overrun.store(true, Release);
                        }
                        block.n = 0;
                        consumer.unpark();
                    }
                }
            },
            move |_| {
                failure.store(true, Release);
                onerr.unpark();
            },
            None,
        )
        .map_err(err)
}

fn capture(
    stop: Arc<AtomicBool>,
    ready: &mut dyn FnMut(),
    settings: &CaptureSettings,
) -> Result<()> {
    let (device, supported) = input_device(&settings.microphone)?;
    let mut vad = Silero::load(&settings.model)?;
    let mut wake = if let Some(path) = settings.wake.as_deref() {
        let mut w = Rustpotter::new(&RustpotterConfig::default())?;
        w.add_wakeword_from_file("assistant", path)?;
        Some(w)
    } else {
        None
    };
    let mut wake_frame = Vec::new();
    let mut armed_until = Instant::now();
    let cfg = supported.config();
    let hz = cfg.sample_rate.0;
    let (prod, mut cons) = HeapRb::<Block>::new(64).split();
    let failed = Arc::new(AtomicBool::new(false));
    let stream = match supported.sample_format() {
        SampleFormat::F32 => input_stream::<f32>(&device, &cfg, prod, failed.clone())?,
        SampleFormat::I16 => input_stream::<i16>(&device, &cfg, prod, failed.clone())?,
        SampleFormat::I32 => input_stream::<i32>(&device, &cfg, prod, failed.clone())?,
        SampleFormat::U16 => input_stream::<u16>(&device, &cfg, prod, failed.clone())?,
        _ => return Err("Unsupported microphone sample type".into()),
    };
    let mut down = Downsample::default();
    let mut window = Vec::with_capacity(WINDOW);
    let mut segment = Segmenter::default();
    let mut gate = PlaybackGate::default();
    let mut vad_level = VadLevel::default();
    let mut vad_window = [0f32; WINDOW];
    let mut streamed = 0;
    let mut meter_at = Instant::now();
    stream.play().map_err(err)?;
    *ACTIVE_INPUT.lock() = device
        .name()
        .unwrap_or_else(|_| settings.microphone.clone());
    ready();
    while !stop.load(Acquire) {
        if failed.load(Acquire) {
            return Err("Microphone disconnected or input overrun".into());
        }
        let Some(block) = cons.try_pop() else {
            thread::park();
            continue;
        };
        for &sample in &block.samples[..block.n] {
            let Some(x) = down.feed(sample, hz) else {
                continue;
            };
            if let Some(w) = wake.as_mut() {
                wake_frame.push(x);
                if wake_frame.len() == w.get_samples_per_frame()
                    && w.process_samples(std::mem::take(&mut wake_frame)).is_some()
                {
                    armed_until = Instant::now() + Duration::from_secs(5);
                }
            }
            window.push(x);
            if window.len() != WINDOW {
                continue;
            }
            let rms = (window.iter().map(|x| x * x).sum::<f32>() / WINDOW as f32).sqrt();
            LEVEL.store(rms.to_bits(), Relaxed);
            vad_level.prepare(&window, &mut vad_window);
            let p = vad.score(&vad_window)?;
            let epoch = SPEAKING.load(Acquire);
            let reference = f32::from_bits(OUTPUT_RMS.load(Relaxed));
            let armed =
                wake.is_none() || Instant::now() < armed_until || !segment.speech.is_empty();
            let candidate = armed
                && p >= if segment.speech.is_empty() {
                    0.60
                } else {
                    0.35
                };
            let (voiced, duck, interrupt) = gate.observe(
                reference,
                epoch != 0,
                rms,
                candidate,
                !segment.speech.is_empty(),
                WAKE_ONLY.load(Acquire),
            );
            DUCK.store(duck, Release);
            let (started, level) = segment.activity(voiced, rms, Instant::now(), &mut meter_at);
            if started {
                if epoch != 0 {
                    segment.trim_echo();
                }
                if let Some(id) = settings.stream_id {
                    ws_hub::event(json!({"type":"speech.start","stream_id":id}), Vec::new());
                } else {
                    ws_hub::signal("speech.start");
                }
            }
            if interrupt && cancel(epoch) {
                gate = PlaybackGate::default();
                let mut meta = json!({"type":"barge_in","epoch":epoch});
                if let Some(id) = settings.stream_id {
                    meta["stream_id"] = json!(id);
                }
                ws_hub::event(meta, Vec::new());
            }
            ACTIVE.store(voiced, Relaxed);
            let completed = segment.ingest(&window, voiced);
            if let Some(level) = level {
                let mut meta = json!({"type":"mic.level","level":level,"speech":voiced});
                // This queue is internal to read_event(), never broadcast over
                // WebSocket. Reuse meter events to avoid extra queue pressure.
                let bytes = if let Some(id) = settings.stream_id {
                    meta["stream_id"] = json!(id);
                    meta["offset"] = json!(streamed * 2);
                    segment.pending_pcm(&mut streamed)
                } else {
                    Vec::new()
                };
                ws_hub::event(meta, bytes);
            }
            if let Some((pcm, ms)) = completed {
                streamed = 0;
                let mut meta = json!({"type":"speech","vad_ms":ms});
                if let Some(id) = settings.stream_id {
                    meta["stream_id"] = json!(id);
                }
                if !ws_hub::event(meta, pcm) {
                    return Err("Voice event queue unavailable or full".into());
                }
                armed_until = Instant::now();
            }
            window.clear();
        }
    }
    Ok(())
}

pub fn begin() -> u64 {
    DUCK.store(false, Release);
    EPOCH.fetch_add(1, AcqRel) + 1
}
pub fn cancel(epoch: u64) -> bool {
    let ok = EPOCH
        .compare_exchange(epoch, epoch.wrapping_add(1), AcqRel, Acquire)
        .is_ok();
    if ok {
        SPEAKING.store(0, Release);
        DUCK.store(false, Release);
    }
    ok
}
struct Write {
    epoch: u64,
    pcm: Vec<i16>,
    rate: u32,
    ack: Sender<bool>,
}
pub fn write(epoch: u64, pcm: Vec<i16>, rate: u32) -> Result<bool> {
    if epoch == 0 || epoch != EPOCH.load(Acquire) {
        return Ok(false);
    }
    let (ack, wait) = bounded(1);
    {
        let mut slot = PLAYBACK.lock();
        if slot.as_ref().is_none_or(|(w, _)| w.handle.is_finished()) {
            if let Some((worker, _)) = slot.take() {
                stop_worker(worker);
            }
            let (tx, rx) = bounded(4);
            let worker = launch(AudioSource::Playback, move |stop, ready| {
                play(stop, ready, rx)
            })?;
            *slot = Some((worker, tx));
        }
        let (worker, tx) = slot.as_ref().unwrap();
        tx.try_send(Write {
            epoch,
            pcm,
            rate,
            ack,
        })
        .map_err(|_| "Concurrent PCM writers")?;
        worker.handle.thread().unpark();
    }
    wait.recv_timeout(Duration::from_secs(3))
        .map_err(|_| "Audio output stopped or timed out".into())
}
pub fn shutdown() {
    stop();
    begin();
    let mut slot = PLAYBACK.lock();
    if let Some((worker, _)) = slot.take() {
        stop_worker(worker);
    }
    OUTPUT_RMS.store(0, Release);
    SPEAKING.store(0, Release);
}

#[derive(Default)]
struct Envelope {
    energy: f32,
    delta: f32,
    last: f32,
    count: u32,
    phase: u32,
    open: bool,
}
impl Envelope {
    fn push(&mut self, x: f32, hz: u32) -> Option<[f32; 6]> {
        self.energy += x * x;
        self.delta += (x - self.last).abs();
        self.last = x;
        self.count += 1;
        self.phase += 60;
        if self.phase < hz {
            return None;
        }
        self.phase -= hz;
        let rms = (self.energy / self.count as f32).sqrt().min(1.);
        let bright = (self.delta / self.count as f32 / (rms + 0.001) * 3.).min(1.);
        self.energy = 0.;
        self.delta = 0.;
        self.count = 0;
        OUTPUT_RMS.store(rms.to_bits(), Relaxed);
        if rms < 0.0001 {
            if !self.open {
                return None;
            }
            self.open = false;
            return Some([0.; 6]);
        }
        self.open = true;
        let open = (rms * 5.).min(1.);
        let round = open * (1. - bright);
        let wide = open * bright;
        Some([
            rms,
            open * 0.66,
            wide * 0.6,
            round * 0.45,
            wide * 0.4,
            round * 0.55,
        ])
    }
}
fn output_stream<T: SizedSample + FromSample<f32>>(
    device: &cpal::Device,
    cfg: &cpal::StreamConfig,
    mut cons: HeapCons<Block>,
    mut metrics: HeapProd<[f32; 6]>,
    failed: Arc<AtomicBool>,
) -> Result<cpal::Stream> {
    let channels = cfg.channels as usize;
    let hz = cfg.sample_rate.0;
    let mut current = Block::empty(0);
    let mut pos = 0;
    let worker = thread::current();
    let onerr = worker.clone();
    let mut envelope = Envelope::default();
    device
        .build_output_stream(
            cfg,
            move |data: &mut [T], _| {
                let epoch = EPOCH.load(Acquire);
                let gain = if DUCK.load(Acquire) { 0.22 } else { 1. };
                let mut needs_wake = false;
                let mut empty = false;
                for frame in data.chunks_exact_mut(channels) {
                    while !empty && (current.epoch != epoch || pos == current.n) {
                        if let Some(next) = cons.try_pop() {
                            current = next;
                            pos = 0;
                            needs_wake = true;
                        } else {
                            empty = true;
                            SPEAKING.store(0, Release);
                        }
                    }
                    let x = if empty {
                        0.
                    } else {
                        if pos == 0 {
                            SPEAKING.store(epoch, Release);
                        }
                        let s = current.samples[pos] * gain;
                        pos += 1;
                        s
                    };
                    frame.fill(T::from_sample(x));
                    if let Some(values) = envelope.push(x, hz) {
                        let _ = metrics.try_push(values);
                        needs_wake = true;
                    }
                }
                if needs_wake {
                    worker.unpark();
                }
            },
            move |_| {
                failed.store(true, Release);
                onerr.unpark();
            },
            None,
        )
        .map_err(err)
}

#[derive(Default)]
struct Converter {
    epoch: u64,
    rate: u32,
    phase: u32,
    previous: f32,
}
impl Converter {
    fn convert(&mut self, req: &Write, hz: u32) -> Vec<f32> {
        if (self.epoch, self.rate) != (req.epoch, req.rate) {
            *self = Self {
                epoch: req.epoch,
                rate: req.rate,
                phase: 0,
                previous: f32::from_sample(req.pcm[0]),
            };
        }
        let mut out = Vec::with_capacity(req.pcm.len() * hz as usize / req.rate as usize + 1);
        for &s in &req.pcm {
            let x = f32::from_sample(s);
            while self.phase < hz {
                out.push(self.previous + (x - self.previous) * (self.phase as f32 / hz as f32));
                self.phase += req.rate;
            }
            self.phase -= hz;
            self.previous = x;
        }
        out
    }
}
fn play(stop: Arc<AtomicBool>, ready: &mut dyn FnMut(), rx: Receiver<Write>) -> Result<()> {
    let device = cpal::default_host()
        .default_output_device()
        .ok_or("No default output")?;
    let supported = device.default_output_config().map_err(err)?;
    let cfg = supported.config();
    let hz = cfg.sample_rate.0;
    if !(8000..=192000).contains(&hz) {
        return Err("Unsupported speaker rate".into());
    }
    let (mut prod, cons) = HeapRb::<Block>::new(8).split();
    let (metrics, mut levels) = HeapRb::<[f32; 6]>::new(32).split();
    let failed = Arc::new(AtomicBool::new(false));
    let stream = match supported.sample_format() {
        SampleFormat::F32 => output_stream::<f32>(&device, &cfg, cons, metrics, failed.clone())?,
        SampleFormat::I16 => output_stream::<i16>(&device, &cfg, cons, metrics, failed.clone())?,
        SampleFormat::I32 => output_stream::<i32>(&device, &cfg, cons, metrics, failed.clone())?,
        SampleFormat::U16 => output_stream::<u16>(&device, &cfg, cons, metrics, failed.clone())?,
        _ => return Err("Unsupported speaker format".into()),
    };
    stream.play().map_err(err)?;
    ready();
    let mut seq = 0u32;
    let mut converter = Converter::default();
    let mut flush = || {
        while let Some(frame) = levels.try_pop() {
            ws_hub::send_lips(seq, frame);
            seq = seq.wrapping_add(1);
        }
    };
    while !stop.load(Acquire) {
        flush();
        if failed.load(Acquire) {
            return Err("Output device disconnected".into());
        }
        let Ok(req) = rx.try_recv() else {
            thread::park();
            continue;
        };
        let audio = converter.convert(&req, hz);
        'blocks: for chunk in audio.chunks(hz as usize / 100) {
            let mut block = Block::empty(req.epoch);
            block.n = chunk.len();
            block.samples[..chunk.len()].copy_from_slice(chunk);
            loop {
                if stop.load(Acquire) || failed.load(Acquire) || EPOCH.load(Acquire) != req.epoch {
                    break 'blocks;
                }
                if prod.try_push(block).is_ok() {
                    break;
                }
                thread::park();
                flush();
            }
        }
        let _ = req
            .ack
            .send(!failed.load(Acquire) && req.epoch == EPOCH.load(Acquire));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn output_failure_is_distinct_from_the_current_capture() {
        assert_eq!(
            AudioSource::Capture(Some(17)).failure("lost input"),
            json!({"type":"audio.error","source":"capture","stream_id":17,"message":"lost input"})
        );
        assert_eq!(
            AudioSource::Playback.failure("lost output"),
            json!({"type":"audio.error","source":"playback","message":"lost output"})
        );
        assert!(AudioSource::Capture(None)
            .failure("")
            .get("stream_id")
            .is_none());
    }

    #[test]
    fn live_prefix_includes_preroll_without_duplicate_or_partial_frames() {
        let mut s = Segmenter::default();
        let mut sent = 0;
        for _ in 0..12 {
            s.ingest(&[0.02; WINDOW], false);
        }
        assert!(s.pending_pcm(&mut sent).is_empty());
        s.ingest(&[0.3; WINDOW], true);
        let mut prefix = s.pending_pcm(&mut sent);
        assert_eq!(prefix.len() % (2 * WINDOW), 0);
        assert!(s.pending_pcm(&mut sent).is_empty());
        for _ in 0..7 {
            s.ingest(&[0.4; WINDOW], true);
        }
        let extra = s.pending_pcm(&mut sent);
        assert_eq!(extra.len(), 14 * WINDOW);
        prefix.extend(extra);
        let final_pcm = loop {
            if let Some((pcm, _)) = s.ingest(&[0.; WINDOW], false) {
                break pcm;
            }
        };
        assert!(final_pcm.starts_with(&prefix));
        assert!(s.pending_pcm(&mut sent).is_empty());
    }
    #[test]
    fn avatar_meter_does_not_delay_voice_takeover() {
        let mut s = Segmenter::default();
        let now = Instant::now();
        let mut next = now;
        assert_eq!(s.activity(false, 0.0, now, &mut next), (false, Some(0.0)));
        assert_eq!(s.activity(true, 0.4, now, &mut next), (true, None));
        s.ingest(&[0.4; WINDOW], true);
        assert_eq!(s.activity(true, 0.4, now, &mut next), (false, None));
        assert_eq!(
            s.activity(true, 0.4, now + Duration::from_millis(125), &mut next),
            (false, Some(1.0))
        );
    }

    #[test]
    fn preroll_and_endpoint() {
        let mut s = Segmenter::default();
        let windows = DEFAULT_PAUSE_MS.div_ceil(WINDOW_MS) as usize;
        assert!(set_speech_pause(399).is_err());
        assert!(set_speech_pause(3001).is_err());
        assert_eq!(END_WINDOWS.load(Relaxed) as usize, windows);
        for _ in 0..20 {
            s.ingest(&[0.1; WINDOW], false);
        }
        assert_eq!(s.pre.len(), PRE);
        s.ingest(&[0.4; WINDOW], true);
        for _ in 1..windows {
            assert!(s.ingest(&[0.; WINDOW], false).is_none());
        }
        assert!(s.ingest(&[0.4; WINDOW], true).is_none());
        for _ in 1..windows {
            assert!(s.ingest(&[0.; WINDOW], false).is_none());
        }
        let (data, _) = s.ingest(&[0.; WINDOW], false).unwrap();
        assert_eq!(data.len(), 2 * (PRE + WINDOW * (2 * windows + 1)));
    }
    #[test]
    fn delayed_echo_is_blocked_but_quiet_speech_resumes_after_tail() {
        let mut gate = PlaybackGate::default();
        assert_eq!(
            gate.observe(0.16, true, 0., false, false, false),
            (false, false, false)
        );
        for i in 1..REF_WINDOWS {
            let playing = i < 5;
            assert_eq!(
                gate.observe(0., playing, 0.045, true, false, false),
                (false, playing, false)
            );
        }
        assert_eq!(
            gate.observe(0., false, 0.006, true, false, false),
            (true, false, false)
        );
    }
    #[test]
    fn vad_level_preserves_quiet_floor_original_pcm_and_loud_onsets() {
        let mut level = VadLevel::default();
        let mut input = [0.001; WINDOW];
        let mut out = [0.0; WINDOW];
        level.prepare(&input, &mut out);
        assert_eq!(input, out);
        input[0] = -0.008;
        level.prepare(&input, &mut out);
        assert_eq!(input[0], -0.008);
        assert!(out[0] < -0.01 && out[0] >= -0.032);
        input[0] = 0.001;
        level.prepare(&input, &mut out);
        assert_eq!(input, out);
        input[0] = 0.9;
        level.prepare(&input, &mut out);
        assert_eq!(input, out);
    }

    #[test]
    fn vad_has_no_gain_jump_at_the_noise_floor() {
        let mut last = 1.0;
        for x in 1..=300 {
            let mut level = VadLevel::default();
            let mut out = [0.0; WINDOW];
            let peak = x as f32 / 32768.0;
            level.prepare(&[peak; WINDOW], &mut out);
            let gain = out[0] / peak;
            assert!((gain - last).abs() < 0.025);
            last = gain;
        }
    }

    #[test]
    fn speech_already_underway_interrupts_late_tts_only_in_hands_free_mode() {
        let mut gate = PlaybackGate::default();
        assert_eq!(gate.observe(0., false, 0.03, true, false, false), (true, false, false));
        assert_eq!(gate.observe(0.1, true, 0.03, true, true, false), (true, true, true));
        assert_eq!(gate.observe(0.1, true, 0.03, true, true, true), (true, false, false));
    }

    #[test]
    fn interrupt_requires_speech_and_respects_wake_only() {
        let mut gate = PlaybackGate::default();
        assert_eq!(
            gate.observe(0.02, true, 0.015, true, false, false),
            (true, true, true)
        );
        assert_eq!(
            gate.observe(0.02, true, 0.06, true, false, true),
            (true, false, false)
        );
        assert_eq!(
            gate.observe(0.02, true, 0.09, false, false, false),
            (false, false, false)
        );
        assert_eq!(
            gate.observe(0.02, true, 0.001, true, true, true),
            (true, false, false)
        );
        let mut segment = Segmenter::default();
        for _ in 0..10 {
            segment.ingest(&[0.2; WINDOW], false);
        }
        segment.trim_echo();
        segment.ingest(&[0.1; WINDOW], true);
        assert_eq!(segment.speech.len(), PRE_INTERRUPT + WINDOW);
        assert_eq!(
            segment.pending_pcm(&mut 0).len(),
            2 * (PRE_INTERRUPT + WINDOW)
        );
    }
    #[test]
    fn downsample_counts() {
        for hz in [16000, 44100, 48000, 96000] {
            let mut d = Downsample::default();
            assert_eq!((0..hz).filter(|_| d.feed(0.5, hz).is_some()).count(), 16000);
        }
    }
    #[test]
    fn exactly_sixty_mouth_frames() {
        let mut e = Envelope::default();
        assert_eq!(
            (0..44100).filter(|_| e.push(0.5, 44100).is_some()).count(),
            60
        );
    }
    #[test]
    fn stale_cancel_cannot_kill_successor() {
        let a = begin();
        let b = begin();
        assert!(!cancel(a));
        assert!(cancel(b));
    }
}
