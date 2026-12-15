//! Desktop operations. All interfaces stay on the thread that acquired them.
use windows::Win32::Foundation::HWND;
use windows::Win32::UI::Accessibility::{SetWinEventHook, UnhookWinEvent, HWINEVENTHOOK};
use windows::{
    core::{ComInterface, Error, Result},
    Media::Control::GlobalSystemMediaTransportControlsSessionManager as Sessions,
    Win32::{
        Foundation::{E_FAIL, HMODULE, POINT, RECT, RPC_E_CHANGED_MODE},
        Graphics::{Direct3D::D3D_DRIVER_TYPE_HARDWARE, Direct3D11::*, Dxgi::*, Gdi::*},
        Media::Audio::{Endpoints::IAudioEndpointVolume, *},
        System::{
            Com::*,
            WinRT::{RoInitialize, RoUninitialize, RO_INIT_MULTITHREADED},
        },
        UI::{Shell::*, WindowsAndMessaging::*},
    },
};

pub struct DesktopEvents([HWINEVENTHOOK; 2]);
impl DesktopEvents {
    pub unsafe fn install() -> Self {
        unsafe extern "system" fn changed(
            _: HWINEVENTHOOK,
            event: u32,
            win: HWND,
            id: i32,
            _: i32,
            _: u32,
            _: u32,
        ) {
            if event == EVENT_SYSTEM_FOREGROUND
                || id == OBJID_CURSOR.0
                || (id == OBJID_WINDOW.0 && win == GetForegroundWindow())
            {
                crate::ws_hub::desktop_changed();
            }
        }
        Self(
            [EVENT_SYSTEM_FOREGROUND, EVENT_OBJECT_LOCATIONCHANGE].map(|evt| {
                SetWinEventHook(
                    evt,
                    evt,
                    HMODULE(0),
                    Some(changed),
                    0,
                    0,
                    WINEVENT_OUTOFCONTEXT,
                )
            }),
        )
    }
}
impl Drop for DesktopEvents {
    fn drop(&mut self) {
        for hook in self.0 {
            if hook.0 != 0 {
                unsafe {
                    let _ = UnhookWinEvent(hook);
                }
            }
        }
    }
}

fn apartment<T>(work: impl FnOnce() -> Result<T>) -> Result<T> {
    unsafe {
        let initialized = match RoInitialize(RO_INIT_MULTITHREADED) {
            Ok(()) => true,
            Err(e) if e.code() == RPC_E_CHANGED_MODE => false,
            Err(e) => return Err(e),
        };
        let result = work();
        if initialized {
            RoUninitialize();
        }
        result
    }
}

// Re-resolve the default endpoint after headset changes.
fn volume<T>(work: impl FnOnce(&IAudioEndpointVolume) -> Result<T>) -> Result<T> {
    apartment(|| unsafe {
        let devices: IMMDeviceEnumerator = CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)?;
        let device = devices.GetDefaultAudioEndpoint(eRender, eMultimedia)?;
        let control: IAudioEndpointVolume = device.Activate(CLSCTX_ALL, None)?;
        work(&control)
    })
}

pub fn get_volume() -> Result<f32> {
    volume(|v| unsafe { Ok(100.0 * v.GetMasterVolumeLevelScalar()?) })
}
pub fn set_volume(pct: f32) -> Result<()> {
    volume(|v| unsafe { v.SetMasterVolumeLevelScalar(pct / 100.0, std::ptr::null()) })
}
pub fn set_mute(value: bool) -> Result<()> {
    volume(|v| unsafe { v.SetMute(value, std::ptr::null()) })
}
pub fn get_mute() -> Result<bool> {
    volume(|v| unsafe { Ok(v.GetMute()?.as_bool()) })
}
pub fn minimize_all() -> Result<()> {
    apartment(|| unsafe {
        let shell: IShellDispatch = CoCreateInstance(&Shell, None, CLSCTX_ALL)?;
        shell.MinimizeAll()
    })
}
pub fn media_control(action: &str) -> Result<bool> {
    apartment(|| {
        let session = Sessions::RequestAsync()?.get()?.GetCurrentSession()?;
        match action {
            "play" => session.TryPlayAsync()?,
            "pause" => session.TryPauseAsync()?,
            "next" => session.TrySkipNextAsync()?,
            "previous" => session.TrySkipPreviousAsync()?,
            "toggle" => session.TryTogglePlayPauseAsync()?,
            _ => return Err(windows::Win32::Foundation::E_INVALIDARG.into()),
        }
        .get()
    })
}
pub fn cursor_position() -> Result<(i32, i32)> {
    let mut p = POINT::default();
    unsafe {
        GetCursorPos(&mut p)?;
    }
    Ok((p.x, p.y))
}

pub fn is_fullscreen() -> bool {
    unsafe {
        if matches!(
            SHQueryUserNotificationState(),
            Ok(QUNS_RUNNING_D3D_FULL_SCREEN | QUNS_PRESENTATION_MODE)
        ) {
            return true;
        }
        let win = GetForegroundWindow();
        if win.0 == 0
            || win == GetDesktopWindow()
            || win == GetShellWindow()
            || IsIconic(win).as_bool()
        {
            return false;
        }
        let mut rect = RECT::default();
        let mut info = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        if GetWindowRect(win, &mut rect).is_err()
            || !GetMonitorInfoW(MonitorFromWindow(win, MONITOR_DEFAULTTONEAREST), &mut info)
                .as_bool()
        {
            return false;
        }
        let m = info.rcMonitor;
        // Maximized decorated windows extend past the monitor by their resize border.
        rect.left == m.left && rect.top == m.top && rect.right == m.right && rect.bottom == m.bottom
    }
}

struct Frame<'a>(&'a IDXGIOutputDuplication);
impl Drop for Frame<'_> {
    fn drop(&mut self) {
        unsafe {
            let _ = self.0.ReleaseFrame();
        }
    }
}

struct Desktop {
    device: ID3D11Device,
    context: ID3D11DeviceContext,
    output: IDXGIOutputDuplication,
    staging: Option<ID3D11Texture2D>,
}

impl Desktop {
    unsafe fn open() -> Result<Self> {
        let mut dev = None;
        let mut ctx = None;
        D3D11CreateDevice(
            None,
            D3D_DRIVER_TYPE_HARDWARE,
            HMODULE(0),
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            None,
            D3D11_SDK_VERSION,
            Some(&mut dev),
            None,
            Some(&mut ctx),
        )?;
        let device = dev.ok_or_else(|| Error::from(E_FAIL))?;
        let context = ctx.ok_or_else(|| Error::from(E_FAIL))?;
        let adapter = device.cast::<IDXGIDevice>()?.GetAdapter()?;
        let output = adapter
            .EnumOutputs(0)?
            .cast::<IDXGIOutput1>()?
            .DuplicateOutput(&device)?;
        Ok(Self {
            device,
            context,
            output,
            staging: None,
        })
    }

    unsafe fn grab(&mut self, timeout: u32) -> Result<(u32, u32, Vec<u8>)> {
        let mut frame = None;
        self.output.AcquireNextFrame(
            timeout,
            &mut DXGI_OUTDUPL_FRAME_INFO::default(),
            &mut frame,
        )?;
        let _release = Frame(&self.output);
        let src = frame
            .ok_or_else(|| Error::from(E_FAIL))?
            .cast::<ID3D11Texture2D>()?;
        let mut desc = D3D11_TEXTURE2D_DESC::default();
        src.GetDesc(&mut desc);
        if desc.Format != Common::DXGI_FORMAT_B8G8R8A8_UNORM {
            return Err(E_FAIL.into());
        }
        if self.staging.is_none() {
            desc.Usage = D3D11_USAGE_STAGING;
            desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ.0 as u32;
            desc.MiscFlags = 0;
            desc.BindFlags = 0;
            self.device
                .CreateTexture2D(&desc, None, Some(&mut self.staging))?;
        }
        let dst = self.staging.as_ref().ok_or_else(|| Error::from(E_FAIL))?;
        let row = desc.Width as usize * 4;
        let mut bytes = Vec::with_capacity(row * desc.Height as usize);
        self.context.CopyResource(dst, &src);
        let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
        self.context
            .Map(dst, 0, D3D11_MAP_READ, 0, Some(&mut mapped))?;
        if mapped.pData.is_null() || (mapped.RowPitch as usize) < row {
            self.context.Unmap(dst, 0);
            return Err(E_FAIL.into());
        }
        for y in 0..desc.Height as usize {
            let p = mapped.pData.cast::<u8>().add(y * mapped.RowPitch as usize);
            bytes.extend_from_slice(std::slice::from_raw_parts(p, row));
        }
        self.context.Unmap(dst, 0);
        Ok((desc.Width, desc.Height, bytes))
    }
}

thread_local! {
    static SCREEN: std::cell::RefCell<Option<Desktop>> = const { std::cell::RefCell::new(None) };
}

// Capture only on explicit request. No disk or network output.
pub fn capture_screen(timeout: u32) -> Result<(u32, u32, Vec<u8>)> {
    SCREEN.with(|slot| unsafe {
        let mut slot = slot.borrow_mut();
        if slot.is_none() {
            *slot = Some(Desktop::open()?);
        }
        let result = slot.as_mut().unwrap().grab(timeout);
        if matches!(&result, Err(e) if e.code() != DXGI_ERROR_WAIT_TIMEOUT) {
            *slot = None;
        }
        result
    })
}
