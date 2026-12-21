use super::*;
use std::net::TcpListener;

#[test]
fn snippets_use_loopback_ipv4_and_contract_format() {
    let info = build_connection_info(38471, "tok_abc123".into(), "2026-01-01T00:00:00Z".into());
    assert_eq!(info.url, "http://127.0.0.1:38471/mcp");
    assert!(!info.url.contains("localhost"));
    assert!(info
        .snippets
        .claude_code
        .contains("claude mcp add --transport http reelgate http://127.0.0.1:38471/mcp"));
    assert!(info
        .snippets
        .claude_code
        .contains("Authorization: Bearer tok_abc123"));

    let cursor_json: serde_json::Value = serde_json::from_str(&info.snippets.cursor).unwrap();
    assert_eq!(
        cursor_json["mcpServers"]["reelgate"]["url"],
        "http://127.0.0.1:38471/mcp"
    );
    assert_eq!(
        cursor_json["mcpServers"]["reelgate"]["headers"]["Authorization"],
        "Bearer tok_abc123"
    );

    let agy_json: serde_json::Value = serde_json::from_str(&info.snippets.agy).unwrap();
    assert_eq!(
        agy_json["mcpServers"]["reelgate"]["serverUrl"],
        "http://127.0.0.1:38471/mcp"
    );
}

#[test]
fn port_helpers_detect_busy_and_pick_free() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let busy_port = listener.local_addr().unwrap().port();
    assert!(!is_port_available(busy_port));
    assert!(!is_port_available(0));
    drop(listener);

    let free = pick_free_port().unwrap();
    assert!(free > 0);
    assert!(is_port_available(free));
}
