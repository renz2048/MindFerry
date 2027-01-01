#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod download;
use serde_json::Value;
use std::io::Write;
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::process::{Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;
use tauri_plugin_updater::{Update, UpdaterExt};

static IMPORT: Mutex<()> = Mutex::new(());
static STAGED: Mutex<Option<Update>> = Mutex::new(None);
static DOWNLOADED: Mutex<Option<(Update, Vec<u8>)>> = Mutex::new(None);

#[tauri::command]
async fn check_update(app: tauri::AppHandle) -> Result<Option<String>, String> {
    let updater = app
        .updater_builder()
        .timeout(Duration::from_secs(18))
        .build()
        .map_err(|e| e.to_string())?;
    let update = updater.check().await.map_err(|e| match e {
        tauri_plugin_updater::Error::ReleaseNotFound => {
            "暂未找到可用的正式版本，请稍后再试。".to_string()
        }
        _ => format!("检查失败，请检查网络后重试。{e}"),
    })?;
    let version = update.as_ref().map(|u| u.version.clone());
    *STAGED.lock().map_err(|e| e.to_string())? = update;
    Ok(version)
}

#[tauri::command]
async fn download_update(
    version: String,
    progress: tauri::ipc::Channel<Value>,
) -> Result<(), String> {
    let update = STAGED
        .lock()
        .map_err(|e| e.to_string())?
        .take()
        .filter(|u| u.version == version)
        .ok_or("请重新检查更新")?;
    let data = download::verified(&update, |received, total, retry| {
        let _ = progress
            .send(serde_json::json!({ "received": received, "total": total, "retry": retry }));
    })
    .await?;
    *DOWNLOADED.lock().map_err(|e| e.to_string())? = Some((update, data));
    Ok(())
}

#[tauri::command]
fn finish_update(install: bool) -> Result<(), String> {
    let pending = DOWNLOADED.lock().map_err(|e| e.to_string())?.take();
    if !install {
        return Ok(());
    }
    let (update, data) = pending.ok_or("请重新检查更新")?;
    let _guard = IMPORT
        .try_lock()
        .map_err(|_| "正在同步，请稍后重新检查更新")?;
    update.install(data).map_err(|e| format!("安装失败。{e}"))
}

fn invoke_adapter(request: Value) -> Result<Value, String> {
    let action = request["action"].as_str().ok_or("缺少操作")?;
    if !matches!(
        action,
        "projects" | "inspect" | "preview" | "confirm" | "groups"
    ) {
        return Err("不支持的操作".into());
    }
    let group_write = action == "groups"
        && matches!(
            request["op"].as_str(),
            Some(
                "save"
                    | "confirm"
                    | "delete"
                    | "wslConfirm"
                    | "wslContinue"
                    | "hubConfigure"
                    | "hubSave"
                    | "hubImport"
                    | "nativeConfirm"
                    | "extensionConfirm"
                    | "extensions"
            )
        );
    let _guard = if action == "confirm" || group_write {
        Some(IMPORT.try_lock().map_err(|_| "已有导入任务进行中")?)
    } else {
        None
    };
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let sidecar = exe.with_file_name(format!("mindferry-adapter{}", std::env::consts::EXE_SUFFIX));
    let mut cmd = if !cfg!(feature = "dev-adapter") && sidecar.is_file() {
        Command::new(sidecar)
    } else {
        let adapter = exe.with_file_name("MindFerry.pyz");
        if !adapter.is_file() {
            return Err("缺少 MindFerry 数据适配器，请重新安装。".into());
        }
        let mut dev = Command::new(if cfg!(windows) {
            "python.exe"
        } else {
            "python3"
        });
        dev.args(["-I", "-X", "utf8"]).arg(adapter);
        dev
    };
    #[cfg(windows)]
    cmd.creation_flags(0x08000000);
    let mut proc = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("无法启动数据适配器。{e}"))?;
    let written = proc
        .stdin
        .take()
        .unwrap()
        .write_all(request.to_string().as_bytes());
    let output = proc.wait_with_output().map_err(|e| e.to_string())?;
    written.map_err(|e| e.to_string())?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).into_owned());
    }
    let mut response: Value = serde_json::from_slice(&output.stdout).map_err(|e| e.to_string())?;
    if let Some(error) = response["error"].as_str() {
        return Err(error.to_owned());
    }
    Ok(response["result"].take())
}

#[tauri::command]
async fn exchange(request: Value) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || invoke_adapter(request))
        .await
        .map_err(|e| e.to_string())?
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .invoke_handler(tauri::generate_handler![
            exchange,
            check_update,
            download_update,
            finish_update
        ])
        .run(tauri::generate_context!())
        .expect("MindFerry");
}
