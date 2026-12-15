//! One collector owns NVML/PDH. Consumers only read an immutable Arc.
use crate::telemetry::{HardwareMetrics, TelemetryCollector};
use arc_swap::ArcSwapOption;
use std::{sync::Arc, thread, time::Duration};

static LAST: ArcSwapOption<HardwareMetrics> = ArcSwapOption::const_empty();

pub struct Sampler {
    quit: crossbeam_channel::Sender<()>,
    worker: Option<thread::JoinHandle<()>>,
}
impl Sampler {
    pub fn new() -> Result<Self, std::io::Error> {
        let (quit, stop) = crossbeam_channel::bounded(1);
        let (ready, initialized) = crossbeam_channel::bounded(1);
        let worker = thread::Builder::new()
            .name("astra-telemetry".into())
            .spawn(move || {
                let collector = TelemetryCollector::new();
                loop {
                    let sample = Arc::new(collector.poll_metrics());
                    LAST.store(Some(sample.clone()));
                    let _ = ready.try_send(());
                    crate::ws_hub::broadcast_json(serde_json::json!({"v":1,"type":"telemetry",
                    "cpu":sample.cpu_percent,"ram":sample.ram_percent,"gpu":sample.gpu_percent}));
                    if !matches!(
                        stop.recv_timeout(Duration::from_secs(1)),
                        Err(crossbeam_channel::RecvTimeoutError::Timeout)
                    ) {
                        break;
                    }
                }
            })?;
        initialized.recv().map_err(std::io::Error::other)?;
        Ok(Self {
            quit,
            worker: Some(worker),
        })
    }
}
impl Drop for Sampler {
    fn drop(&mut self) {
        let _ = self.quit.send(());
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
        LAST.store(None);
    }
}
pub fn read() -> Arc<HardwareMetrics> {
    LAST.load_full()
        .unwrap_or_else(|| Arc::new(TelemetryCollector::new().poll_metrics()))
}
