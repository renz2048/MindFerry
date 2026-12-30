use reqwest::{header, Client, StatusCode, Url};
use std::time::Duration;

const PART: usize = 1024 * 1024;
const MAX_BYTES: usize = 512 * 1024 * 1024;
const RETRIES: usize = 3;

// The updater's check initializes the TLS provider. Keep its Update as the
// authority for both the URL and signature, including the signed version.
pub async fn verified(
    update: &tauri_plugin_updater::Update,
    progress: impl FnMut(usize, Option<usize>, usize),
) -> Result<Vec<u8>, String> {
    let client = Client::builder()
        .user_agent(concat!("MindFerry/", env!("CARGO_PKG_VERSION")))
        .https_only(true)
        .connect_timeout(Duration::from_secs(15))
        .read_timeout(Duration::from_secs(45))
        .build()
        .map_err(|_| "无法初始化更新下载，请稍后重试。")?;
    let bytes = fetch(&client, &update.download_url, progress).await?;
    update
        .verify(&bytes)
        .map_err(|_| "更新包签名或版本校验失败，已阻止安装。请重新检查更新。")?;
    Ok(bytes)
}

#[derive(Default)]
struct Transfer {
    bytes: Vec<u8>,
    total: Option<usize>,
    etag: Option<header::HeaderValue>,
}

enum Failure {
    Retry,
    Stop(String),
}

impl Transfer {
    async fn part(
        &mut self,
        client: &Client,
        url: &Url,
        progress: &mut impl FnMut(usize, Option<usize>, usize),
    ) -> Result<bool, Failure> {
        let start = self.bytes.len();
        let end = (start + PART).min(self.total.unwrap_or(MAX_BYTES)) - 1;
        let mut request = client
            .get(url.clone())
            .header(header::ACCEPT, "application/octet-stream")
            .header(header::ACCEPT_ENCODING, "identity")
            .header(header::RANGE, format!("bytes={start}-{end}"));
        if let Some(tag) = &self.etag {
            request = request.header(header::IF_RANGE, tag);
        }
        let mut response = request.send().await.map_err(|_| Failure::Retry)?;
        let etag = response
            .headers()
            .get(header::ETAG)
            .filter(|value| value.as_bytes().starts_with(b"\""))
            .cloned();
        let expected = match response.status() {
            StatusCode::OK => {
                // Range ignored or If-Range missed. This is a new complete body.
                self.bytes.clear();
                self.etag = etag;
                self.total = response
                    .content_length()
                    .map(|n| n.min(MAX_BYTES as u64 + 1) as usize);
                self.total
            }
            StatusCode::PARTIAL_CONTENT => {
                let invalid =
                    || Failure::Stop("更新包下载范围不一致，已停止下载。请重新检查更新。".into());
                let (range, size) = response
                    .headers()
                    .get(header::CONTENT_RANGE)
                    .and_then(|v| v.to_str().ok())
                    .and_then(|v| v.strip_prefix("bytes "))
                    .and_then(|v| v.split_once('/'))
                    .ok_or_else(invalid)?;
                let total = size.parse::<usize>().map_err(|_| invalid())?;
                let next = (end + 1).min(total);
                if next <= start
                    || range != format!("{start}-{}", next - 1)
                    || self.total.is_some_and(|n| n != total)
                    || response
                        .content_length()
                        .is_some_and(|n| n != (next - start) as u64)
                    || matches!((&self.etag, &etag), (Some(a), Some(b)) if a != b)
                {
                    return Err(invalid());
                }
                if start == 0 {
                    self.etag = etag;
                }
                self.total = Some(total);
                Some(next)
            }
            s if s.is_server_error() || s == StatusCode::REQUEST_TIMEOUT => {
                return Err(Failure::Retry)
            }
            s => {
                return Err(Failure::Stop(format!(
                    "更新包下载失败（HTTP {}），请稍后重新检查更新。",
                    s.as_u16()
                )))
            }
        };
        if self.total == Some(0) {
            return Err(Failure::Stop("更新包为空，已停止下载。".into()));
        }
        if self.total.is_some_and(|n| n > MAX_BYTES) {
            return Err(Failure::Stop("更新包超过大小限制，已停止下载。".into()));
        }
        let mut last = self.bytes.len();
        while let Some(chunk) = response.chunk().await.map_err(|_| Failure::Retry)? {
            if self.bytes.len() + chunk.len() > expected.unwrap_or(MAX_BYTES) {
                return Err(Failure::Stop("更新包长度与预期不符，已停止下载。".into()));
            }
            self.bytes.extend_from_slice(&chunk);
            if self.bytes.len() - last >= 128 * 1024 {
                last = self.bytes.len();
                progress(last, self.total, 0);
            }
        }
        if self.bytes.is_empty() || expected.is_some_and(|n| self.bytes.len() < n) {
            return Err(Failure::Retry);
        }
        if self.bytes.len() != last {
            progress(self.bytes.len(), self.total, 0);
        }
        Ok(self.total.is_none_or(|n| self.bytes.len() == n))
    }
}

async fn fetch(
    client: &Client,
    url: &Url,
    mut progress: impl FnMut(usize, Option<usize>, usize),
) -> Result<Vec<u8>, String> {
    let mut transfer = Transfer::default();
    let mut retries = 0;
    loop {
        match transfer.part(client, url, &mut progress).await {
            Ok(true) => return Ok(transfer.bytes),
            Ok(false) => continue,
            Err(Failure::Stop(message)) => return Err(message),
            Err(Failure::Retry) if retries < RETRIES => {
                retries += 1;
                progress(transfer.bytes.len(), transfer.total, retries);
                tokio::time::sleep(Duration::from_millis(500 << (retries - 1))).await;
            }
            Err(Failure::Retry) => {
                return Err(format!(
                    "更新包下载中断，已重试 {retries} 次。请检查网络后重新检查更新。"
                ))
            }
        }
    }
}

#[cfg(test)]
mod tests;
