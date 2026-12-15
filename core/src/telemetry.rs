use libloading::{Library, Symbol};
use parking_lot::Mutex;
use std::ffi::{c_char, c_void, CStr};
use sysinfo::{CpuRefreshKind, RefreshKind, System};
use windows::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct HardwareMetrics {
    pub cpu_percent: f32,
    pub ram_percent: f32,
    pub gpu_percent: f32,
    pub ram_used_mb: f32,
    pub ram_total_mb: f32,
    pub gpu_memory_used_mb: f32,
    pub gpu_memory_total_mb: f32,
    pub gpu_name: String,
}

// ---------------------------------------------------------------------------
// Tier 1: NVIDIA NVML Dynamic Provider
// ---------------------------------------------------------------------------
#[repr(C)]
#[derive(Debug, Copy, Clone, Default)]
pub struct NvmlUtilization {
    pub gpu: u32,
    pub memory: u32,
}

#[repr(C)]
#[derive(Debug, Copy, Clone, Default)]
pub struct NvmlMemory {
    pub total: u64,
    pub free: u64,
    pub used: u64,
}

type NvmlReturn = i32;
type NvmlDevice = *mut c_void;

type NvmlInitFn = unsafe extern "C" fn() -> NvmlReturn;
type NvmlShutdownFn = unsafe extern "C" fn() -> NvmlReturn;
type NvmlDeviceGetCountFn = unsafe extern "C" fn(*mut u32) -> NvmlReturn;
type NvmlDeviceGetHandleByIndexFn = unsafe extern "C" fn(u32, *mut NvmlDevice) -> NvmlReturn;
type NvmlDeviceGetUtilizationRatesFn = unsafe extern "C" fn(NvmlDevice, *mut NvmlUtilization) -> NvmlReturn;
type NvmlDeviceGetMemoryInfoFn = unsafe extern "C" fn(NvmlDevice, *mut NvmlMemory) -> NvmlReturn;
type NvmlDeviceGetNameFn = unsafe extern "C" fn(NvmlDevice, *mut c_char, u32) -> NvmlReturn;

struct NvmlFunctions {
    _lib: Library,
    _init: NvmlInitFn,
    shutdown: NvmlShutdownFn,
    _get_count: NvmlDeviceGetCountFn,
    _get_handle: NvmlDeviceGetHandleByIndexFn,
    get_utilization: NvmlDeviceGetUtilizationRatesFn,
    get_memory: NvmlDeviceGetMemoryInfoFn,
    _get_name: NvmlDeviceGetNameFn,
    device: NvmlDevice,
    pub gpu_name: String,
}

unsafe impl Send for NvmlFunctions {}
unsafe impl Sync for NvmlFunctions {}

impl NvmlFunctions {
    fn try_load() -> Option<Self> {
        let lib_paths = [
            "nvml.dll",
            r"C:\Windows\System32\nvml.dll",
            r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll",
        ];

        let mut loaded_lib = None;
        for path in &lib_paths {
            if let Ok(lib) = unsafe { Library::new(path) } {
                loaded_lib = Some(lib);
                break;
            }
        }

        let lib = loaded_lib?;

        unsafe {
            let init: Symbol<NvmlInitFn> = lib.get(b"nvmlInit_v2").or_else(|_| lib.get(b"nvmlInit")).ok()?;
            let shutdown: Symbol<NvmlShutdownFn> = lib.get(b"nvmlShutdown").ok()?;
            let get_count: Symbol<NvmlDeviceGetCountFn> = lib.get(b"nvmlDeviceGetCount_v2").or_else(|_| lib.get(b"nvmlDeviceGetCount")).ok()?;
            let get_handle: Symbol<NvmlDeviceGetHandleByIndexFn> = lib.get(b"nvmlDeviceGetHandleByIndex_v2").or_else(|_| lib.get(b"nvmlDeviceGetHandleByIndex")).ok()?;
            let get_utilization: Symbol<NvmlDeviceGetUtilizationRatesFn> = lib.get(b"nvmlDeviceGetUtilizationRates").ok()?;
            let get_memory: Symbol<NvmlDeviceGetMemoryInfoFn> = lib.get(b"nvmlDeviceGetMemoryInfo").ok()?;
            let get_name: Symbol<NvmlDeviceGetNameFn> = lib.get(b"nvmlDeviceGetName").ok()?;

            let init_fn = *init;
            let shutdown_fn = *shutdown;
            let get_count_fn = *get_count;
            let get_handle_fn = *get_handle;
            let get_utilization_fn = *get_utilization;
            let get_memory_fn = *get_memory;
            let get_name_fn = *get_name;

            if (init_fn)() != 0 {
                return None;
            }

            let mut count: u32 = 0;
            if (get_count_fn)(&mut count) != 0 || count == 0 {
                let _ = (shutdown_fn)();
                return None;
            }

            let mut device: NvmlDevice = std::ptr::null_mut();
            if (get_handle_fn)(0, &mut device) != 0 {
                let _ = (shutdown_fn)();
                return None;
            }

            let mut name_buf = [0u8; 96];
            let gpu_name = if (get_name_fn)(device, name_buf.as_mut_ptr() as *mut c_char, 96) == 0 {
                CStr::from_ptr(name_buf.as_ptr() as *const c_char)
                    .to_string_lossy()
                    .into_owned()
            } else {
                "NVIDIA GPU".to_string()
            };

            Some(Self {
                _lib: lib,
                _init: init_fn,
                shutdown: shutdown_fn,
                _get_count: get_count_fn,
                _get_handle: get_handle_fn,
                get_utilization: get_utilization_fn,
                get_memory: get_memory_fn,
                _get_name: get_name_fn,
                device,
                gpu_name,
            })
        }
    }

    fn query(&self) -> Option<(f32, f32, f32)> {
        unsafe {
            let mut util = NvmlUtilization::default();
            let mut mem = NvmlMemory::default();

            if (self.get_utilization)(self.device, &mut util) != 0 {
                return None;
            }

            let _ = (self.get_memory)(self.device, &mut mem);

            let gpu_pct = util.gpu as f32;
            let mem_used_mb = (mem.used as f64 / 1_048_576.0) as f32;
            let mem_total_mb = (mem.total as f64 / 1_048_576.0) as f32;

            Some((gpu_pct, mem_used_mb, mem_total_mb))
        }
    }
}

impl Drop for NvmlFunctions {
    fn drop(&mut self) {
        unsafe {
            let _ = (self.shutdown)();
        }
    }
}

// ---------------------------------------------------------------------------
// Tier 2: Windows PDH (Performance Data Helper) Dynamic Provider
// ---------------------------------------------------------------------------
#[repr(C)]
#[derive(Debug, Copy, Clone, Default)]
struct PdhFmtCounterValue {
    c_status: u32,
    double_val: f64,
}

type PdhHQuery = *mut c_void;
type PdhHCounter = *mut c_void;

type PdhOpenQueryFn = unsafe extern "system" fn(*const u16, usize, *mut PdhHQuery) -> u32;
type PdhAddCounterFn = unsafe extern "system" fn(PdhHQuery, *const u16, usize, *mut PdhHCounter) -> u32;
type PdhCollectFn = unsafe extern "system" fn(PdhHQuery) -> u32;
type PdhGetFormattedFn = unsafe extern "system" fn(PdhHCounter, u32, *mut u32, *mut PdhFmtCounterValue) -> u32;
type PdhCloseQueryFn = unsafe extern "system" fn(PdhHQuery) -> u32;

struct PdhProvider {
    _lib: Library,
    _open_query: PdhOpenQueryFn,
    _add_counter: PdhAddCounterFn,
    collect: PdhCollectFn,
    get_formatted: PdhGetFormattedFn,
    close_query: PdhCloseQueryFn,
    query: PdhHQuery,
    counters: Vec<PdhHCounter>,
}

unsafe impl Send for PdhProvider {}
unsafe impl Sync for PdhProvider {}

impl PdhProvider {
    fn try_load() -> Option<Self> {
        let lib = unsafe { Library::new("pdh.dll").ok()? };
        unsafe {
            let open_query: Symbol<PdhOpenQueryFn> = lib.get(b"PdhOpenQueryW").ok()?;
            let add_counter: Symbol<PdhAddCounterFn> = lib.get(b"PdhAddEnglishCounterW").or_else(|_| lib.get(b"PdhAddCounterW")).ok()?;
            let collect: Symbol<PdhCollectFn> = lib.get(b"PdhCollectQueryData").ok()?;
            let get_formatted: Symbol<PdhGetFormattedFn> = lib.get(b"PdhGetFormattedCounterValue").ok()?;
            let close_query: Symbol<PdhCloseQueryFn> = lib.get(b"PdhCloseQuery").ok()?;

            let open_query_fn = *open_query;
            let add_counter_fn = *add_counter;
            let collect_fn = *collect;
            let get_formatted_fn = *get_formatted;
            let close_query_fn = *close_query;

            let mut query: PdhHQuery = std::ptr::null_mut();
            if (open_query_fn)(std::ptr::null(), 0, &mut query) != 0 {
                return None;
            }

            // GPU Engine Utilization Counter
            let counter_paths = [
                r"\GPU Engine(*engtype_3D)\Utilization Percentage",
                r"\GPU Engine(*)\Utilization Percentage",
            ];

            let mut counters = Vec::new();
            for path in &counter_paths {
                let wide: Vec<u16> = path.encode_utf16().chain(Some(0)).collect();
                let mut counter: PdhHCounter = std::ptr::null_mut();
                if (add_counter_fn)(query, wide.as_ptr(), 0, &mut counter) == 0 {
                    counters.push(counter);
                    break;
                }
            }

            if counters.is_empty() {
                let _ = (close_query_fn)(query);
                return None;
            }

            // Prime the query
            let _ = (collect_fn)(query);

            Some(Self {
                _lib: lib,
                _open_query: open_query_fn,
                _add_counter: add_counter_fn,
                collect: collect_fn,
                get_formatted: get_formatted_fn,
                close_query: close_query_fn,
                query,
                counters,
            })
        }
    }

    fn query(&self) -> Option<f32> {
        unsafe {
            if (self.collect)(self.query) != 0 {
                return None;
            }

            let mut total_pct = 0.0f64;
            let pdh_fmt_double = 0x00000200; // PDH_FMT_DOUBLE

            for &counter in &self.counters {
                let mut fmt_val = PdhFmtCounterValue::default();
                let mut val_type = 0u32;
                if (self.get_formatted)(counter, pdh_fmt_double, &mut val_type, &mut fmt_val) == 0
                    && fmt_val.c_status == 0
                {
                    total_pct += fmt_val.double_val;
                }
            }

            Some(total_pct.min(100.0) as f32)
        }
    }
}

impl Drop for PdhProvider {
    fn drop(&mut self) {
        unsafe {
            let _ = (self.close_query)(self.query);
        }
    }
}

// ---------------------------------------------------------------------------
// TelemetryCollector Struct
// ---------------------------------------------------------------------------
pub struct TelemetryCollector {
    sys: Mutex<System>,
    nvml: Option<NvmlFunctions>,
    pdh: Option<PdhProvider>,
}

unsafe impl Send for TelemetryCollector {}
unsafe impl Sync for TelemetryCollector {}

impl TelemetryCollector {
    pub fn new() -> Self {
        let mut sys = System::new_with_specifics(
            RefreshKind::new().with_cpu(CpuRefreshKind::everything()),
        );
        sys.refresh_cpu_usage();

        let nvml = NvmlFunctions::try_load();
        let pdh = if nvml.is_none() {
            PdhProvider::try_load()
        } else {
            None
        };

        Self {
            sys: Mutex::new(sys),
            nvml,
            pdh,
        }
    }

    pub fn poll_metrics(&self) -> HardwareMetrics {
        // 1. CPU Usage
        let mut sys = self.sys.lock();
        sys.refresh_cpu_usage();
        let cpu_percent = sys.global_cpu_info().cpu_usage();

        // 2. RAM Usage via Win32 GlobalMemoryStatusEx
        let (ram_percent, ram_used_mb, ram_total_mb) = unsafe {
            let mut mem = MEMORYSTATUSEX {
                dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32,
                ..Default::default()
            };
            if GlobalMemoryStatusEx(&mut mem).is_ok() {
                let total_mb = (mem.ullTotalPhys as f64 / 1_048_576.0) as f32;
                let used_mb = ((mem.ullTotalPhys - mem.ullAvailPhys) as f64 / 1_048_576.0) as f32;
                let pct = mem.dwMemoryLoad as f32;
                (pct, used_mb, total_mb)
            } else {
                (0.0, 0.0, 0.0)
            }
        };

        // 3. Multi-tier GPU Usage
        let mut gpu_percent = 0.0f32;
        let mut gpu_memory_used_mb = 0.0f32;
        let mut gpu_memory_total_mb = 0.0f32;
        let mut gpu_name = "Generic GPU".to_string();

        if let Some(ref nvml) = self.nvml {
            gpu_name = nvml.gpu_name.clone();
            if let Some((pct, used, total)) = nvml.query() {
                gpu_percent = pct;
                gpu_memory_used_mb = used;
                gpu_memory_total_mb = total;
            }
        } else if let Some(ref pdh) = self.pdh {
            gpu_name = "Direct3D GPU".to_string();
            if let Some(pct) = pdh.query() {
                gpu_percent = pct;
            }
        }

        HardwareMetrics {
            cpu_percent,
            ram_percent,
            gpu_percent,
            ram_used_mb,
            ram_total_mb,
            gpu_memory_used_mb,
            gpu_memory_total_mb,
            gpu_name,
        }
    }
}

impl Default for TelemetryCollector {
    fn default() -> Self {
        Self::new()
    }
}
