use super::*;
use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::time::Duration;

const CUT: &str = "200 OK\r\nContent-Length: 8\r\nETag: \"v1\"\r\n\r\nabc";

// Each reply uses a fresh socket so closing it really interrupts the response body.
fn run(replies: &[&'static str]) -> (Result<Vec<u8>, String>, Vec<String>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/installer", listener.local_addr().unwrap())
        .parse()
        .unwrap();
    let replies = replies.to_vec();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for reply in replies {
            let (mut socket, _) = listener.accept().unwrap();
            let request = BufReader::new(&socket)
                .lines()
                .map(Result::unwrap)
                .take_while(|line| !line.is_empty())
                .collect::<Vec<_>>()
                .join("\n");
            if tx.send(request.to_lowercase()).is_err() {
                return;
            }
            write!(socket, "HTTP/1.1 {reply}").unwrap();
        }
    });
    // Match the provider initialized by tauri-plugin-updater during a real check.
    #[allow(deprecated)]
    let _ = rustls::crypto::ring::default_provider().install_default();
    let result = tauri::async_runtime::block_on(async {
        let client = Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs(3))
            .build()
            .unwrap();
        fetch(&client, &url, |_, _, _| {}).await
    });
    (result, rx.try_iter().collect())
}

#[test]
fn resumes_a_broken_body_from_the_first_missing_byte() {
    let (data, requests) = run(&[
        CUT,
        "206 Partial Content\r\nContent-Range: bytes 3-7/8\r\nContent-Length: 5\r\n\r\ndefgh",
    ]);
    assert_eq!(data.unwrap(), b"abcdefgh");
    assert!(requests[1].contains("range: bytes=3-7"));
    assert!(requests[1].contains("if-range: \"v1\""));
}

#[test]
fn replaces_the_partial_buffer_if_server_ignores_range() {
    let (data, _) = run(&[CUT, "200 OK\r\nContent-Length: 5\r\n\r\nfresh"]);
    assert_eq!(data.unwrap(), b"fresh");
}

#[test]
fn never_joins_an_overlapping_range() {
    let (data, _) = run(&[
        CUT,
        "206 Partial Content\r\nContent-Range: bytes 2-7/8\r\nContent-Length: 6\r\n\r\ncdefgh",
    ]);
    assert!(data.unwrap_err().contains("范围"));
}

#[test]
fn repeated_interruptions_stop_with_a_download_error() {
    let (data, requests) = run(&[CUT; 4]);
    let message = data.unwrap_err();
    assert!(message.contains("下载") && !message.contains("签名"));
    assert_eq!(requests.len(), 4);
}

#[test]
fn permanent_http_errors_are_not_retried() {
    let (data, requests) = run(&["404 Not Found\r\nContent-Length: 0\r\n\r\n"]);
    assert!(data.unwrap_err().contains("404"));
    assert_eq!(requests.len(), 1);
}

#[test]
fn empty_body_is_not_a_valid_resume_point() {
    let (data, _) = run(&["200 OK\r\nContent-Length: 0\r\n\r\n"]);
    assert!(data.unwrap_err().contains("空"));
}

#[test]
fn rejects_a_changed_entity_or_changed_total_when_resuming() {
    for response in [
        "206 Partial Content\r\nContent-Range: bytes 3-7/8\r\nContent-Length: 5\r\nETag: \"v2\"\r\n\r\ndefgh",
        "206 Partial Content\r\nContent-Range: bytes 3-7/9\r\nContent-Length: 5\r\n\r\ndefgh",
    ] {
        let (data, _) = run(&[CUT, response]);
        assert!(data.unwrap_err().contains("范围"));
    }
}

#[test]
fn a_transient_server_error_does_not_prevent_a_valid_download() {
    let (data, _) = run(&[
        "503 Service Unavailable\r\nContent-Length: 0\r\n\r\n",
        "206 Partial Content\r\nContent-Range: bytes 0-3/4\r\nContent-Length: 4\r\n\r\ndata",
    ]);
    assert_eq!(data.unwrap(), b"data");
}
