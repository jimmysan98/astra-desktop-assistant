use std::collections::HashSet;
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::thread::{self, JoinHandle};
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::System::Threading::GetCurrentThreadId;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    RegisterHotKey, UnregisterHotKey, HOT_KEY_MODIFIERS,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GetMessageW, PeekMessageW, PostThreadMessageW, MSG, PM_NOREMOVE, WM_HOTKEY, WM_QUIT, WM_USER,
};

pub const MOD_ALT: u32 = 0x0001;
pub const MOD_CONTROL: u32 = 0x0002;
pub const MOD_SHIFT: u32 = 0x0004;
pub const MOD_WIN: u32 = 0x0008;
pub const MOD_NOREPEAT: u32 = 0x4000;

pub const VK_A: u32 = 0x41;

const WM_COMMAND: u32 = WM_USER + 1;

enum HotkeyCmd {
    Register {
        id: i32,
        modifiers: u32,
        vk_code: u32,
        resp: Sender<bool>,
    },
    Unregister {
        id: i32,
        resp: Sender<bool>,
    },
    Shutdown,
}

pub struct HotkeyManager {
    cmd_tx: Sender<HotkeyCmd>,
    event_rx: Receiver<i32>,
    thread_handle: Option<JoinHandle<()>>,
    thread_id: u32,
    next_id: AtomicI32,
}

impl HotkeyManager {
    pub fn new() -> Result<Self, String> {
        let (cmd_tx, cmd_rx) = channel::<HotkeyCmd>();
        let (event_tx, event_rx) = channel::<i32>();
        let (init_tx, init_rx) = channel::<u32>();

        let handle = thread::Builder::new()
            .name("astra_hotkey_thread".to_string())
            .spawn(move || {
                unsafe {
                    // Force OS to create message queue for this thread
                    let mut dummy_msg = MSG::default();
                    let _ = PeekMessageW(&mut dummy_msg, HWND(0 as _), WM_USER, WM_USER, PM_NOREMOVE);
                    let _desktop_events = crate::win_control::DesktopEvents::install();
                    let tid = GetCurrentThreadId();
                    let _ = init_tx.send(tid);

                    let mut registered_ids = HashSet::new();
                    let mut msg = MSG::default();

                    while GetMessageW(&mut msg, HWND(0 as _), 0, 0).as_bool() {
                        if msg.message == WM_HOTKEY {
                            let id = msg.wParam.0 as i32;
                            let _ = event_tx.send(id);
                            crate::ws_hub::signal("hotkey");
                        } else if msg.message == WM_COMMAND {
                            while let Ok(cmd) = cmd_rx.try_recv() {
                                match cmd {
                                    HotkeyCmd::Register { id, modifiers, vk_code, resp } => {
                                        let success = RegisterHotKey(
                                            HWND(0 as _),
                                            id,
                                            HOT_KEY_MODIFIERS(modifiers),
                                            vk_code,
                                        )
                                        .is_ok();
                                        if success {
                                            registered_ids.insert(id);
                                        }
                                        let _ = resp.send(success);
                                    }
                                    HotkeyCmd::Unregister { id, resp } => {
                                        let success = UnregisterHotKey(HWND(0 as _), id).is_ok();
                                        registered_ids.remove(&id);
                                        let _ = resp.send(success);
                                    }
                                    HotkeyCmd::Shutdown => {
                                        for &id in &registered_ids {
                                            let _ = UnregisterHotKey(HWND(0 as _), id);
                                        }
                                        registered_ids.clear();
                                        return;
                                    }
                                }
                            }
                        } else if msg.message == WM_QUIT {
                            break;
                        }
                    }

                    // Cleanup on exit
                    for &id in &registered_ids {
                        let _ = UnregisterHotKey(HWND(0 as _), id);
                    }
                }
            })
            .map_err(|e| format!("Failed to spawn hotkey thread: {}", e))?;

        let thread_id = init_rx
            .recv()
            .map_err(|e| format!("Failed to initialize hotkey thread: {}", e))?;

        Ok(Self {
            cmd_tx,
            event_rx,
            thread_handle: Some(handle),
            thread_id,
            next_id: AtomicI32::new(1),
        })
    }

    pub fn register(&self, modifiers: u32, vk_code: u32) -> Result<i32, String> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (resp_tx, resp_rx) = channel();

        self.cmd_tx
            .send(HotkeyCmd::Register {
                id,
                modifiers,
                vk_code,
                resp: resp_tx,
            })
            .map_err(|e| format!("Failed to send register command: {}", e))?;

        unsafe {
            let _ = PostThreadMessageW(self.thread_id, WM_COMMAND, WPARAM(0), LPARAM(0));
        }

        match resp_rx.recv() {
            Ok(true) => Ok(id),
            Ok(false) => Err(format!(
                "Failed to register hotkey (mod: 0x{:X}, vk: 0x{:X}). Already registered by another app?",
                modifiers, vk_code
            )),
            Err(e) => Err(format!("Worker response error: {}", e)),
        }
    }

    pub fn unregister(&self, id: i32) -> Result<bool, String> {
        let (resp_tx, resp_rx) = channel();

        self.cmd_tx
            .send(HotkeyCmd::Unregister { id, resp: resp_tx })
            .map_err(|e| format!("Failed to send unregister command: {}", e))?;

        unsafe {
            let _ = PostThreadMessageW(self.thread_id, WM_COMMAND, WPARAM(0), LPARAM(0));
        }

        match resp_rx.recv() {
            Ok(success) => Ok(success),
            Err(e) => Err(format!("Worker response error: {}", e)),
        }
    }

    pub fn poll_events(&self) -> Vec<i32> {
        let mut events = Vec::new();
        while let Ok(id) = self.event_rx.try_recv() {
            events.push(id);
        }
        events
    }
}

impl Drop for HotkeyManager {
    fn drop(&mut self) {
        let _ = self.cmd_tx.send(HotkeyCmd::Shutdown);
        unsafe {
            let _ = PostThreadMessageW(self.thread_id, WM_QUIT, WPARAM(0), LPARAM(0));
        }
        if let Some(handle) = self.thread_handle.take() {
            let _ = handle.join();
        }
    }
}
