use crate::redact::redact_text;
use regex::Regex;
use serde_json::Value;
use std::sync::LazyLock;
use tauri::{AppHandle, Manager};
use tauri_plugin_notification::NotificationExt;

const APPROVAL_TITLE: &str = "reelgate — Approval Needed";
const APPROVAL_PREFIX: &str = "Reel '";
const APPROVAL_SUFFIX: &str = "' is ready for review.";
const CHALLENGE_TITLE: &str = "reelgate — Verification Required";
const CHALLENGE_BODY: &str = "An Instagram account requires 2FA/checkpoint verification.";
const MAX_BODY_CHARS: usize = 140;

static FILE_URL_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r#"(?i)file://[^\s"'<>)]+"#).expect("valid file url regex"));

static WIN_PATH_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r#"(?i)\b[A-Z]:[\\/][^\s"'<>)]+"#).expect("valid win path regex"));

static POSIX_PATH_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r#"(?P<prefix>^|[\s"'(\[:=])(?:/(?:Users|home|tmp|var|private|opt|etc|Volumes|root)(?:/[^\s"'<>),;]*)+|~/(?:[^\s"'<>),;]+)|/(?:[^\s/:"'<>),;]+/)+[^\s/:"'<>),;]+)"#,
    )
    .expect("valid posix path regex")
});

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct NotificationPayload {
    pub(crate) title: String,
    pub(crate) body: String,
}

fn sanitize_text(input: &str) -> String {
    let normalized = input.split_whitespace().collect::<Vec<_>>().join(" ");
    let s = redact_text(&normalized);
    let s = FILE_URL_RE.replace_all(&s, "[REDACTED]");
    let s = WIN_PATH_RE.replace_all(&s, "[REDACTED]");
    let s = POSIX_PATH_RE.replace_all(&s, "${prefix}[REDACTED]");
    s.into_owned()
}

fn truncate_chars(input: &str, max_chars: usize) -> String {
    if input.chars().count() <= max_chars {
        return input.to_string();
    }
    if max_chars <= 3 {
        return input.chars().take(max_chars).collect();
    }
    let mut out: String = input.chars().take(max_chars - 3).collect();
    out.push_str("...");
    out
}

fn extract_non_empty_str<'a>(payload: &'a Value, key: &str) -> Option<&'a str> {
    payload
        .get(key)
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
}

pub(crate) fn build_notification(event_name: &str, payload: &Value) -> Option<NotificationPayload> {
    match event_name {
        "approval:created" => {
            let raw_label = extract_non_empty_str(payload, "title")
                .or_else(|| extract_non_empty_str(payload, "job_id"))
                .unwrap_or("Untitled");
            let sanitized_label = sanitize_text(raw_label);
            let max_label_chars =
                MAX_BODY_CHARS.saturating_sub(APPROVAL_PREFIX.len() + APPROVAL_SUFFIX.len());
            let bounded_label = truncate_chars(&sanitized_label, max_label_chars);
            let body = truncate_chars(
                &format!("{APPROVAL_PREFIX}{bounded_label}{APPROVAL_SUFFIX}"),
                MAX_BODY_CHARS,
            );
            Some(NotificationPayload {
                title: APPROVAL_TITLE.to_string(),
                body,
            })
        }
        "account:challenge_required" => Some(NotificationPayload {
            title: CHALLENGE_TITLE.to_string(),
            body: CHALLENGE_BODY.to_string(),
        }),
        _ => None,
    }
}

pub(crate) fn should_notify(window_visible: bool, window_focused: bool) -> bool {
    !window_visible || !window_focused
}

pub(crate) fn maybe_notify(app: &AppHandle, event_name: &str, payload: &Value) {
    let Some(note) = build_notification(event_name, payload) else {
        return;
    };
    let (visible, focused) = app
        .get_webview_window("main")
        .map(|win| {
            (
                win.is_visible().unwrap_or(false),
                win.is_focused().unwrap_or(false),
            )
        })
        .unwrap_or((false, false));
    if !should_notify(visible, focused) {
        return;
    }
    if let Err(err) = app
        .notification()
        .builder()
        .title(&note.title)
        .body(&note.body)
        .show()
    {
        tracing::debug!(error = %err, event = event_name, "desktop notification skipped");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn builds_approval_notification_with_title_and_fallback() {
        let with_title = json!({
            "job_id": "job_01",
            "title": "My Reel Part 1/2",
            "local_video_path": "/Users/alice/reel.mp4",
            "local_cover_path": "/Users/alice/cover.jpg",
            "caption": "secret caption"
        });
        let note = build_notification("approval:created", &with_title).unwrap();
        assert_eq!(note.title, "reelgate — Approval Needed");
        assert_eq!(note.body, "Reel 'My Reel Part 1/2' is ready for review.");
        assert!(!note.body.contains("/Users/alice"));
        assert!(!note.body.contains("secret caption"));

        let fallback_job = json!({ "job_id": "job_fallback_42", "title": "   " });
        let note = build_notification("approval:created", &fallback_job).unwrap();
        assert_eq!(note.body, "Reel 'job_fallback_42' is ready for review.");

        let fallback_empty = json!({});
        let note = build_notification("approval:created", &fallback_empty).unwrap();
        assert_eq!(note.body, "Reel 'Untitled' is ready for review.");
    }

    #[test]
    fn truncates_long_and_unicode_approval_titles() {
        let long_title = "🎬".repeat(200);
        let payload = json!({ "title": long_title });
        let note = build_notification("approval:created", &payload).unwrap();
        assert!(note.body.chars().count() <= MAX_BODY_CHARS);
        assert!(note.body.starts_with("Reel '"));
        assert!(note.body.ends_with("' is ready for review."));
        assert!(note.body.contains("..."));
    }

    #[test]
    fn scrubs_injected_tokens_and_paths_from_title() {
        let payload = json!({
            "title": "Clip Bearer abcdef1234567890 sessionid=xyz999 /Users/alice/reel.mp4 /tmp/out.mp4 file:///var/folders/a/b.mp4 ~/clip.mp4 C:\\Users\\alice\\v.mp4"
        });
        let note = build_notification("approval:created", &payload).unwrap();
        assert!(!note.body.contains("abcdef1234567890"));
        assert!(!note.body.contains("xyz999"));
        assert!(!note.body.contains("/Users/alice"));
        assert!(!note.body.contains("/tmp/out.mp4"));
        assert!(!note.body.contains("/var/folders"));
        assert!(!note.body.contains("~/clip.mp4"));
        assert!(!note.body.contains("C:\\Users\\alice"));
        assert!(note.body.contains("[REDACTED]"));
        assert!(note.body.chars().count() <= MAX_BODY_CHARS);
    }

    #[test]
    fn builds_static_challenge_notification_without_payload_leaks() {
        let payload = json!({
            "challenge_id": "ch_123",
            "account_id": "acc_99",
            "handle": "@private_handle",
            "message": "Bearer secret_token_12345678 /Users/alice/session.json"
        });
        let note = build_notification("account:challenge_required", &payload).unwrap();
        assert_eq!(note.title, "reelgate — Verification Required");
        assert_eq!(
            note.body,
            "An Instagram account requires 2FA/checkpoint verification."
        );
        assert!(!note.body.contains("private_handle"));
        assert!(!note.body.contains("secret_token"));
        assert!(!note.body.contains("/Users/alice"));
    }

    #[test]
    fn ignores_unrelated_events() {
        assert!(build_notification("job:updated", &json!({"job": {}})).is_none());
        assert!(build_notification("log:line", &json!({"message": "hi"})).is_none());
        assert!(build_notification("sidecar:status", &json!({"state": "running"})).is_none());
    }

    #[test]
    fn focus_gating_only_suppresses_when_visible_and_focused() {
        assert!(!should_notify(true, true));
        assert!(should_notify(true, false));
        assert!(should_notify(false, true));
        assert!(should_notify(false, false));
    }
}
