use crate::models::{McpConnectionInfo, McpSnippets};

pub fn build_connection_info(
    port: u16,
    token: String,
    token_rotated_at: String,
) -> McpConnectionInfo {
    let url = format!("http://127.0.0.1:{port}/mcp");
    let claude_code = format!(
        "claude mcp add --transport http reelgate {url} \\\n  --header \"Authorization: Bearer {token}\""
    );
    let cursor = serde_json::to_string_pretty(&serde_json::json!({
        "mcpServers": {
            "reelgate": {
                "url": url,
                "headers": {
                    "Authorization": format!("Bearer {token}")
                }
            }
        }
    }))
    .unwrap_or_default();
    let agy = serde_json::to_string_pretty(&serde_json::json!({
        "mcpServers": {
            "reelgate": {
                "serverUrl": url,
                "headers": {
                    "Authorization": format!("Bearer {token}")
                }
            }
        }
    }))
    .unwrap_or_default();

    McpConnectionInfo {
        url,
        port,
        token,
        token_rotated_at,
        snippets: McpSnippets {
            claude_code,
            cursor,
            agy,
        },
    }
}
