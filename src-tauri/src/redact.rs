use crate::models::LogLine;
use chrono::Utc;
use regex::Regex;
use std::collections::VecDeque;
use std::sync::{LazyLock, Mutex};

const MAX_LOG_ENTRIES: usize = 500;

static HEADER_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\b(authorization|x-internal-secret|cookie|set-cookie)\s*[:=]\s*[^\r\n,;]+")
        .expect("valid header regex")
});

static BEARER_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}").expect("valid bearer regex")
});

static JSON_SECRET_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r#"(?i)"(password|totp_seed|ig_session_json|internal_secret|mcp_token|sessionid|authorization_data|csrftoken|cookie|cookies)"\s*:\s*("([^"\\]|\\.)*"|\{[^}]*\})"#,
    )
    .expect("valid json secret regex")
});

static KV_SECRET_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?i)\b(password|totp_seed|ig_session_json|internal_secret|mcp_token|sessionid|authorization_data|csrftoken)\s*=\s*[^\s,;]+",
    )
    .expect("valid kv secret regex")
});

/// Strips credentials, tokens, headers, cookies, and session secrets from arbitrary text.
pub fn redact_text(input: &str) -> String {
    let s = JSON_SECRET_RE.replace_all(input, r#""$1":"[REDACTED]""#);
    let s = HEADER_RE.replace_all(&s, "$1: [REDACTED]");
    let s = BEARER_RE.replace_all(&s, "Bearer [REDACTED]");
    let s = KV_SECRET_RE.replace_all(&s, "$1=[REDACTED]");
    s.into_owned()
}

pub fn redact_log_line(line: &LogLine) -> LogLine {
    LogLine {
        ts: line.ts.clone(),
        level: line.level.clone(),
        logger: line.logger.clone(),
        message: redact_text(&line.message),
    }
}

#[derive(Debug, Default)]
pub struct LogBuffer {
    entries: Mutex<VecDeque<LogLine>>,
}

impl LogBuffer {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn push(&self, entry: LogLine) -> LogLine {
        let sanitized = redact_log_line(&entry);
        let mut guard = self.entries.lock().expect("log buffer mutex");
        if guard.len() >= MAX_LOG_ENTRIES {
            guard.pop_front();
        }
        guard.push_back(sanitized.clone());
        sanitized
    }

    pub fn push_host(&self, level: &str, logger: &str, message: impl AsRef<str>) -> LogLine {
        self.push(LogLine {
            ts: Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true),
            level: level.to_uppercase(),
            logger: logger.to_string(),
            message: message.as_ref().to_string(),
        })
    }

    pub fn snapshot(&self) -> Vec<LogLine> {
        let guard = self.entries.lock().expect("log buffer mutex");
        guard.iter().cloned().collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redacts_headers_bearer_and_json_secrets() {
        let raw = r#"Authorization: Bearer abcdef1234567890 X-Internal-Secret: supersecret {"password":"pw","totp_seed":"JBSWY3DPEHPK3PXP","sessionid":"12345","authorization_data":{"ds_user_id":"1"},"ok":true}"#;
        let out = redact_text(raw);
        assert!(!out.contains("abcdef1234567890"));
        assert!(!out.contains("supersecret"));
        assert!(!out.contains("\"pw\""));
        assert!(!out.contains("JBSWY3DPEHPK3PXP"));
        assert!(!out.contains("12345"));
        assert!(!out.contains("ds_user_id"));
        assert!(out.contains("[REDACTED]"));
        assert!(out.contains(r#""ok":true"#));
    }

    #[test]
    fn redacts_kv_tokens() {
        let raw = "failed login sessionid=xyz999 password=my_pass";
        let out = redact_text(raw);
        assert!(!out.contains("xyz999"));
        assert!(!out.contains("my_pass"));
        assert!(out.contains("sessionid=[REDACTED]"));
        assert!(out.contains("password=[REDACTED]"));
    }
}
