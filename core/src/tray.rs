use parking_lot::Mutex;
use std::ffi::OsStr;
use std::os::windows::ffi::OsStrExt;
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Shell::{
    Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE,
    NOTIFYICONDATAW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    AppendMenuW, CreatePopupMenu, CreateWindowExW, DefWindowProcW, DestroyMenu, DestroyWindow,
    DispatchMessageW, GetCursorPos, GetMessageW, LoadIconW, LoadImageW, PostMessageW,
    PostQuitMessage, RegisterClassW, RegisterWindowMessageW, SetForegroundWindow, TrackPopupMenuEx,
    TranslateMessage, HICON, HMENU, IDI_APPLICATION, IMAGE_ICON, LR_DEFAULTSIZE, LR_LOADFROMFILE,
    MF_SEPARATOR, MF_STRING, MSG, TPM_BOTTOMALIGN, TPM_LEFTBUTTON, TPM_RIGHTALIGN,
    WM_APP, WM_CLOSE, WM_COMMAND, WM_CONTEXTMENU, WM_DESTROY, WM_LBUTTONDBLCLK, WM_LBUTTONUP,
    WM_NULL, WM_RBUTTONUP, WNDCLASSW, WS_POPUP,
};

const WM_TRAY_CALLBACK: u32 = WM_APP + 101;
const ID_TRAY_TOGGLE: usize = 1001;
const ID_TRAY_DASHBOARD: usize = 1002;
const ID_TRAY_PERSONA: usize = 1003;
const ID_TRAY_MUTE: usize = 1004;
const ID_TRAY_QUIT: usize = 1005;

static EVENT_SENDER: Mutex<Option<Sender<String>>> = Mutex::new(None);
static TASKBAR_CREATED_MSG: AtomicU32 = AtomicU32::new(0);
static TRAY_NID: Mutex<Option<NOTIFYICONDATAW>> = Mutex::new(None);

unsafe extern "system" fn tray_wnd_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    let taskbar_msg = TASKBAR_CREATED_MSG.load(Ordering::SeqCst);
    if taskbar_msg != 0 && msg == taskbar_msg {
        // Explorer restarted, re-add tray icon
        let lock = TRAY_NID.lock();
        if let Some(mut nid) = *lock {
            nid.hWnd = hwnd;
            let _ = Shell_NotifyIconW(NIM_ADD, &nid);
        }
        return LRESULT(0);
    }

    match msg {
        WM_TRAY_CALLBACK => {
            let event = (lparam.0 & 0xFFFF) as u32;
            match event {
                WM_RBUTTONUP | WM_CONTEXTMENU => {
                    let mut pt = POINT::default();
                    let _ = GetCursorPos(&mut pt);

                    if let Ok(hmenu) = CreatePopupMenu() {
                        let toggle_text: Vec<u16> = OsStr::new("Показать / Скрыть (Overlay)")
                            .encode_wide()
                            .chain(Some(0))
                            .collect();
                        let dash_text: Vec<u16> = OsStr::new("Панель управления (Dashboard)")
                            .encode_wide()
                            .chain(Some(0))
                            .collect();
                        let persona_text: Vec<u16> = OsStr::new("Сменить режим (Astra / Jarvis)")
                            .encode_wide()
                            .chain(Some(0))
                            .collect();
                        let mute_text: Vec<u16> = OsStr::new("Без звука (Mute)")
                            .encode_wide()
                            .chain(Some(0))
                            .collect();
                        let quit_text: Vec<u16> = OsStr::new("Выход (Quit)")
                            .encode_wide()
                            .chain(Some(0))
                            .collect();

                        let _ = AppendMenuW(
                            hmenu,
                            MF_STRING,
                            ID_TRAY_TOGGLE,
                            PCWSTR(toggle_text.as_ptr()),
                        );
                        let _ = AppendMenuW(
                            hmenu,
                            MF_STRING,
                            ID_TRAY_DASHBOARD,
                            PCWSTR(dash_text.as_ptr()),
                        );
                        let _ = AppendMenuW(
                            hmenu,
                            MF_STRING,
                            ID_TRAY_PERSONA,
                            PCWSTR(persona_text.as_ptr()),
                        );
                        let _ = AppendMenuW(
                            hmenu,
                            MF_STRING,
                            ID_TRAY_MUTE,
                            PCWSTR(mute_text.as_ptr()),
                        );
                        let _ = AppendMenuW(hmenu, MF_SEPARATOR, 0, PCWSTR::null());
                        let _ = AppendMenuW(
                            hmenu,
                            MF_STRING,
                            ID_TRAY_QUIT,
                            PCWSTR(quit_text.as_ptr()),
                        );

                        // Win32 KB135788 fix: Ensure popup menu closes when clicking outside
                        let _ = SetForegroundWindow(hwnd);
                        let _ = TrackPopupMenuEx(
                            hmenu,
                            TPM_RIGHTALIGN.0 | TPM_BOTTOMALIGN.0 | TPM_LEFTBUTTON.0,
                            pt.x,
                            pt.y,
                            hwnd,
                            None,
                        );
                        let _ = PostMessageW(hwnd, WM_NULL, WPARAM(0), LPARAM(0));
                        let _ = DestroyMenu(hmenu);
                    }
                }
                WM_LBUTTONUP | WM_LBUTTONDBLCLK => {
                    let lock = EVENT_SENDER.lock();
                    if let Some(ref tx) = *lock {
                        let _ = tx.send("toggle_overlay".to_string());
                        crate::ws_hub::signal("tray");
                    }
                }
                _ => {}
            }
            LRESULT(0)
        }
        WM_COMMAND => {
            let cmd_id = wparam.0 & 0xFFFF;
            let lock = EVENT_SENDER.lock();
            if let Some(ref tx) = *lock {
                match cmd_id {
                    ID_TRAY_TOGGLE => {
                        let _ = tx.send("toggle_overlay".to_string());
                    }
                    ID_TRAY_DASHBOARD => {
                        let _ = tx.send("toggle_dashboard".to_string());
                    }
                    ID_TRAY_PERSONA => {
                        let _ = tx.send("toggle_persona".to_string());
                    }
                    ID_TRAY_MUTE => {
                        let _ = tx.send("toggle_mute".to_string());
                    }
                    ID_TRAY_QUIT => {
                        let _ = tx.send("quit".to_string());
                    }
                    _ => {}
                }
                crate::ws_hub::signal("tray");
            }
            LRESULT(0)
        }
        WM_CLOSE => {
            let mut lock = TRAY_NID.lock();
            if let Some(nid) = lock.take() {
                let _ = Shell_NotifyIconW(NIM_DELETE, &nid);
            }
            let _ = DestroyWindow(hwnd);
            LRESULT(0)
        }
        WM_DESTROY => {
            PostQuitMessage(0);
            LRESULT(0)
        }
        _ => DefWindowProcW(hwnd, msg, wparam, lparam),
    }
}

pub struct TrayManager {
    event_rx: Receiver<String>,
    thread_handle: Option<JoinHandle<()>>,
    hwnd: HWND,
    is_active: Arc<AtomicBool>,
}

impl TrayManager {
    pub fn new(title: &str, icon_path: Option<&str>) -> Result<Self, String> {
        let (event_tx, event_rx) = channel::<String>();
        let (init_tx, init_rx) = channel::<Result<HWND, String>>();

        let title_owned = title.to_string();
        let icon_path_owned = icon_path.map(|s| s.to_string());
        let is_active = Arc::new(AtomicBool::new(true));
        let is_active_clone = is_active.clone();

        let thread_handle = thread::Builder::new()
            .name("astra_tray_thread".to_string())
            .spawn(move || {
                unsafe {
                    {
                        let mut sender_lock = EVENT_SENDER.lock();
                        *sender_lock = Some(event_tx);
                    }

                    let h_instance = match GetModuleHandleW(None) {
                        Ok(h) => h,
                        Err(e) => {
                            let _ = init_tx.send(Err(format!("GetModuleHandleW failed: {}", e)));
                            return;
                        }
                    };

                    let class_name: Vec<u16> = OsStr::new("AstraAssistantTrayClass")
                        .encode_wide()
                        .chain(Some(0))
                        .collect();

                    let wnd_class = WNDCLASSW {
                        lpfnWndProc: Some(tray_wnd_proc),
                        hInstance: h_instance.into(),
                        lpszClassName: PCWSTR(class_name.as_ptr()),
                        ..Default::default()
                    };

                    RegisterClassW(&wnd_class);

                    // Create hidden top-level window for TaskbarCreated broadcast messages
                    let hwnd = CreateWindowExW(
                        Default::default(),
                        PCWSTR(class_name.as_ptr()),
                        w!("AstraTrayWindow"),
                        WS_POPUP,
                        0,
                        0,
                        0,
                        0,
                        HWND(0 as _),
                        HMENU(0 as _),
                        h_instance,
                        None,
                    );

                    if hwnd.0 == 0 {
                        let _ = init_tx.send(Err("CreateWindowExW failed for tray window".to_string()));
                        return;
                    }

                    // Register TaskbarCreated message to survive explorer restarts
                    let taskbar_msg = RegisterWindowMessageW(w!("TaskbarCreated"));
                    TASKBAR_CREATED_MSG.store(taskbar_msg, Ordering::SeqCst);

                    // Load icon
                    let mut h_icon: HICON = HICON(0 as _);
                    if let Some(ref path) = icon_path_owned {
                        if Path::new(path).exists() {
                            let path_wide: Vec<u16> =
                                OsStr::new(path).encode_wide().chain(Some(0)).collect();
                            if let Ok(handle) = LoadImageW(
                                None,
                                PCWSTR(path_wide.as_ptr()),
                                IMAGE_ICON,
                                0,
                                0,
                                LR_LOADFROMFILE | LR_DEFAULTSIZE,
                            ) {
                                h_icon = HICON(handle.0);
                            }
                        }
                    }

                    if h_icon.0 == 0 {
                        if let Ok(icon) = LoadIconW(None, IDI_APPLICATION) {
                            h_icon = icon;
                        }
                    }

                    // Prepare NOTIFYICONDATAW
                    let mut nid = NOTIFYICONDATAW {
                        cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
                        hWnd: hwnd,
                        uID: 1,
                        uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
                        uCallbackMessage: WM_TRAY_CALLBACK,
                        hIcon: h_icon,
                        szTip: [0; 128],
                        ..Default::default()
                    };

                    // Fill tooltip
                    let tip_wide: Vec<u16> = OsStr::new(&title_owned).encode_wide().collect();
                    let len = tip_wide.len().min(127);
                    nid.szTip[..len].copy_from_slice(&tip_wide[..len]);

                    let add_ok = Shell_NotifyIconW(NIM_ADD, &nid).as_bool();
                    if !add_ok {
                        println!("[astra_core] Shell_TrayWnd not yet active or headless; tray will attach on TaskbarCreated broadcast.");
                    }

                    {
                        let mut nid_lock = TRAY_NID.lock();
                        *nid_lock = Some(nid);
                    }

                    let _ = init_tx.send(Ok(hwnd));

                    let mut msg = MSG::default();
                    while GetMessageW(&mut msg, HWND(0 as _), 0, 0).as_bool() {
                        TranslateMessage(&msg);
                        DispatchMessageW(&msg);
                    }

                    // Delete notify icon on exit
                    {
                        let mut nid_lock = TRAY_NID.lock();
                        if let Some(nid) = nid_lock.take() {
                            let _ = Shell_NotifyIconW(NIM_DELETE, &nid);
                        }
                    }

                    is_active_clone.store(false, Ordering::SeqCst);
                }
            })
            .map_err(|e| format!("Failed to spawn tray thread: {}", e))?;

        let hwnd = init_rx
            .recv()
            .map_err(|e| format!("Failed to get tray thread response: {}", e))??;

        Ok(Self {
            event_rx,
            thread_handle: Some(thread_handle),
            hwnd,
            is_active,
        })
    }

    pub fn poll_events(&self) -> Vec<String> {
        let mut events = Vec::new();
        while let Ok(evt) = self.event_rx.try_recv() {
            events.push(evt);
        }
        events
    }

    pub fn is_active(&self) -> bool {
        self.is_active.load(Ordering::SeqCst)
    }
}

impl Drop for TrayManager {
    fn drop(&mut self) {
        if self.hwnd.0 != 0 {
            unsafe {
                let _ = PostMessageW(self.hwnd, WM_CLOSE, WPARAM(0), LPARAM(0));
            }
        }
        if let Some(handle) = self.thread_handle.take() {
            let _ = handle.join();
        }
    }
}
