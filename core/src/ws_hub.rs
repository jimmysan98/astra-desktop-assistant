//! One loopback process, one Python consumer. No IPC work on the WASAPI threads.
use crossbeam_channel::{bounded, Receiver, Sender};
use futures_util::{SinkExt, StreamExt};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    sync::{Arc, LazyLock},
    thread,
    time::Duration,
};
use tokio::{
    net::{TcpListener, TcpStream},
    sync::{broadcast, oneshot, Notify, Semaphore},
    time::timeout,
};
use tokio_tungstenite::{
    accept_hdr_async_with_config,
    tungstenite::{
        handshake::server::{ErrorResponse, Request, Response},
        protocol::WebSocketConfig,
        Message,
    },
};

pub type Event = (String, Vec<u8>);
static HUB: Mutex<Option<Hub>> = Mutex::new(None);
static DESKTOP: LazyLock<Notify> = LazyLock::new(Notify::new);

struct Hub {
    tx: Sender<Event>,
    rx: Receiver<Event>,
    stop: oneshot::Sender<()>,
    messages: broadcast::Sender<Message>,
    worker: thread::JoinHandle<()>,
}

pub fn signal(kind: &str) {
    event(json!({"type":kind}), Vec::new());
}
pub fn event(meta: Value, pcm: Vec<u8>) -> bool {
    let hub = HUB.lock();
    hub.as_ref()
        .is_some_and(|h| h.tx.try_send((meta.to_string(), pcm)).is_ok())
}
pub fn read() -> Event {
    let rx = HUB.lock().as_ref().map(|h| h.rx.clone());
    rx.and_then(|r| r.recv().ok())
        .unwrap_or_else(|| (r#"{"type":"shutdown"}"#.into(), Vec::new()))
}
pub fn broadcast_json(value: Value) {
    send(Message::Text(value.to_string()));
}
fn send(message: Message) {
    if let Some(h) = HUB.lock().as_ref() {
        let _ = h.messages.send(message);
    }
}
pub fn send_lips(seq: u32, levels: [f32; 6]) {
    send(Message::Binary(lip_frame(seq, levels).to_vec()));
}
fn lip_frame(seq: u32, levels: [f32; 6]) -> [u8; 32] {
    let mut out = [0u8; 32];
    out[0] = 1;
    out[1] = 1;
    out[2] = u8::from(levels[0] > 0.0001);
    out[4..8].copy_from_slice(&seq.to_le_bytes());
    for (dst, x) in out[8..].chunks_exact_mut(4).zip(levels) {
        dst.copy_from_slice(&x.clamp(0., 1.).to_le_bytes());
    }
    out
}

pub fn start(token: String) -> Result<String, String> {
    if token.len() < 32 || token.len() > 128 {
        return Err("Invalid session token length".into());
    }
    let mut slot = HUB.lock();
    if slot.is_some() {
        return Err("Hub already running".into());
    }
    let socket = std::net::TcpListener::bind(("127.0.0.1", 0)).map_err(|e| e.to_string())?;
    socket.set_nonblocking(true).map_err(|e| e.to_string())?;
    let url = format!(
        "ws://{}/v1",
        socket.local_addr().map_err(|e| e.to_string())?
    );
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| e.to_string())?;
    let (stop, mut done) = oneshot::channel();
    let (tx, rx) = bounded(64);
    let (messages, _) = broadcast::channel(256);
    let sender = messages.clone();
    let (ready, wait) = bounded(1);
    let worker = thread::Builder::new()
        .name("astra-ws".into())
        .spawn(move || {
            runtime.block_on(async move {
                let listener = match TcpListener::from_std(socket) {
                    Ok(x) => x,
                    Err(e) => {
                        let _ = ready.send(Err(e.to_string()));
                        return;
                    }
                };
                let limit = Arc::new(Semaphore::new(8));
                let token = Arc::new(token);
                let _ = ready.send(Ok(()));
                tokio::spawn(desktop_updates());
                loop {
                    tokio::select! {
                        _=&mut done=>break,
                        stream=listener.accept()=>{
                            let Ok((socket,_))=stream else {break};
                            let Ok(permit)=limit.clone().try_acquire_owned() else {continue};
                            let auth=token.clone();
                            let feed=sender.clone();
                            tokio::spawn(async move {
                                let _permit=permit;
                                let _=client(socket,auth,feed).await;
                            });
                        }
                    }
                }
            })
        })
        .map_err(|e| e.to_string())?;
    wait.recv().map_err(|e| e.to_string())??;
    *slot = Some(Hub {
        tx,
        rx,
        stop,
        messages,
        worker,
    });
    Ok(url)
}
pub fn stop() {
    let hub = HUB.lock().take();
    if let Some(h) = hub {
        drop(h.tx); // wake the GIL-free read even if no client ever connected
        let _ = h.stop.send(());
        let _ = h.worker.join();
    }
}

pub fn desktop_changed() {
    DESKTOP.notify_one();
}
fn desktop_state() -> Value {
    let (x, y) = crate::win_control::cursor_position().unwrap_or_default();
    json!({"v":1,"type":"avatar.state","x":x,"y":y,"fullscreen":crate::win_control::is_fullscreen()})
}
async fn desktop_updates() {
    let mut previous = Value::Null;
    loop {
        DESKTOP.notified().await;
        // Coalesce high-DPI mouse events, with no timer running while stationary.
        tokio::time::sleep(Duration::from_millis(16)).await;
        let state = desktop_state();
        if state != previous {
            broadcast_json(state.clone());
            previous = state;
        }
    }
}

fn handshake(req: &Request, response: Response) -> Result<Response, ErrorResponse> {
    let origin_ok = req.headers().get("Origin").map_or(true, |o| {
        o.to_str().ok().is_some_and(|s| {
            ["http://127.0.0.1:", "http://localhost:"]
                .iter()
                .any(|prefix| {
                    s.strip_prefix(*prefix)
                        .is_some_and(|p| p.parse::<u16>().is_ok())
                })
        })
    });
    if req.uri().to_string() != "/v1" || !origin_ok {
        return Err(tokio_tungstenite::tungstenite::http::Response::builder()
            .status(403)
            .body(None)
            .unwrap());
    }
    Ok(response)
}
fn authenticated(v: &Value, token: &str) -> Option<bool> {
    if v["v"] != 1 || v["type"] != "auth" || v["token"].as_str() != Some(token) {
        return None;
    }
    match v["role"].as_str()? {
        "avatar" => Some(true),
        "dashboard" => Some(false),
        _ => None,
    }
}
fn command(v: &Value) -> bool {
    let Some(id) = v["id"].as_str() else {
        return false;
    };
    if v["v"] != 1
        || id.is_empty()
        || id.len() > 64
        || !id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    {
        return false;
    }
    match v["type"].as_str() {
        Some("turn.cancel") => v.as_object().is_some_and(|obj| obj.len() == 3),
        Some("chat.send") => {
            v.as_object().is_some_and(|obj| obj.len() == 5)
                && matches!(v["mode"].as_str(), Some("chat" | "task" | "code" | "game"))
                && v["text"]
                    .as_str()
                    .is_some_and(|s| !s.trim().is_empty() && s.len() <= 8192)
        }
        _ => false,
    }
}
async fn client(
    socket: TcpStream,
    token: Arc<String>,
    messages: broadcast::Sender<Message>,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    socket.set_nodelay(true)?;
    let cfg = WebSocketConfig {
        max_frame_size: Some(65536),
        max_message_size: Some(65536),
        ..Default::default()
    };
    let deadline = Duration::from_secs(5);
    let mut ws = timeout(
        deadline,
        accept_hdr_async_with_config(socket, handshake, Some(cfg)),
    )
    .await??;
    let Some(Ok(Message::Text(data))) = timeout(deadline, ws.next()).await? else {
        return Ok(());
    };
    let Some(avatar) = authenticated(&serde_json::from_str(&data)?, token.as_str()) else {
        return Ok(());
    };
    let mut feed = messages.subscribe();
    ws.send(Message::Text(r#"{"v":1,"type":"ready"}"#.into()))
        .await?;
    if avatar {
        ws.send(Message::Text(desktop_state().to_string())).await?;
    }
    loop {
        tokio::select! {
            incoming=ws.next()=>match incoming {
                Some(Ok(Message::Text(text))) if !avatar=>{
                    let value:Value=serde_json::from_str(&text)?;
                    if !command(&value) || !event(value,Vec::new()) { break; }
                }
                Some(Ok(Message::Ping(_)))=>ws.flush().await?,
                Some(Ok(Message::Pong(_)))=>{},
                _=>break,
            },
            result=feed.recv()=>{
                let Ok(msg)=result else {break};
                if matches!(msg,Message::Binary(_)) && !avatar {continue;}
                if let Message::Text(ref s)=msg {
                    let kind:Value=serde_json::from_str(s)?;
                    if avatar!=matches!(kind["type"].as_str(),Some("avatar.state"|"avatar.cue"|"avatar.overlay")) {continue;}
                }
                timeout(deadline,ws.send(msg)).await??;
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn binary_layout() {
        let b = lip_frame(0x04030201, [0.5, 1., 0., 0., 0., 0.]);
        assert_eq!(&b[..8], &[1, 1, 1, 0, 1, 2, 3, 4]);
        assert_eq!(&b[8..12], &0.5f32.to_le_bytes());
    }
    #[test]
    fn validate() {
        let mut msg = json!({"v":1,"type":"chat.send","id":"q1","mode":"game","text":"да"});
        assert!(command(&msg));
        msg["mode"] = json!("shell");
        assert!(!command(&msg));
        assert!(!command(&json!({"v":1,"type":"turn.cancel","id":""})));
        assert_eq!(
            authenticated(
                &json!({"v":1,"type":"auth","token":"test","role":"connect"}),
                "test"
            ),
            None
        );
    }
}
