use super::{SidecarError, SidecarManager};
use crate::models::ErrorEnvelope;
use crate::redact::redact_text;
use reqwest::{Method, StatusCode};
use serde::de::DeserializeOwned;

impl SidecarManager {
    async fn internal_endpoint(&self, path: &str) -> Result<(String, String), SidecarError> {
        let guard = self.running.lock().await;
        let proc_handle = guard.as_ref().ok_or(SidecarError::NotRunning)?;
        Ok((
            format!("http://127.0.0.1:{}{}", proc_handle.internal_port, path),
            proc_handle.internal_secret.clone(),
        ))
    }

    pub async fn request_json<T: DeserializeOwned>(
        &self,
        method: Method,
        path: &str,
        body: Option<serde_json::Value>,
    ) -> Result<T, SidecarError> {
        let (url, secret) = self.internal_endpoint(path).await?;
        let mut req = self
            .http
            .request(method, &url)
            .header("X-Internal-Secret", secret);
        if let Some(b) = body {
            req = req.json(&b);
        }
        let resp = req.send().await?;
        let status = resp.status();
        let text = resp.text().await?;
        if !status.is_success() {
            let (code, message) = parse_error_envelope(status, &text);
            return Err(SidecarError::Remote {
                status: status.as_u16(),
                code,
                message: redact_text(&message),
            });
        }
        serde_json::from_str::<T>(&text)
            .map_err(|e| SidecarError::Other(format!("invalid JSON from sidecar: {e}")))
    }
}

fn parse_error_envelope(status: StatusCode, body: &str) -> (String, String) {
    if let Ok(env) = serde_json::from_str::<ErrorEnvelope>(body) {
        return (env.error.code, env.error.message);
    }
    (
        format!("HTTP_{}", status.as_u16()),
        body.chars().take(240).collect(),
    )
}
