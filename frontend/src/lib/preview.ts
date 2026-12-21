import type { McpConnectionInfo, ServerStatus } from "../types";

let previewPort = 38471;
let previewToken = "preview_token_not_for_production";

export const getPreviewPort = (): number => previewPort;

export const setPreviewPort = (port: number): void => {
  previewPort = port;
};

export const rotatePreviewToken = (): string => {
  previewToken = `preview_rot_${Date.now()}`;
  return previewToken;
};

export const buildPreviewConnection = (
  port: number = previewPort,
  token: string = previewToken,
): McpConnectionInfo => {
  const url = `http://127.0.0.1:${port}/mcp`;
  return {
    url,
    port,
    token,
    token_rotated_at: new Date().toISOString(),
    snippets: {
      claude_code: `claude mcp add --transport http reelgate ${url} \\\n  --header "Authorization: Bearer ${token}"`,
      cursor: JSON.stringify(
        {
          mcpServers: {
            "reelgate": {
              url,
              headers: { Authorization: `Bearer ${token}` },
            },
          },
        },
        null,
        2,
      ),
      agy: JSON.stringify(
        {
          mcpServers: {
            "reelgate": {
              serverUrl: url,
              headers: { Authorization: `Bearer ${token}` },
            },
          },
        },
        null,
        2,
      ),
    },
  };
};

export const previewStoppedStatus = (): ServerStatus => ({
  state: "stopped",
  mcp_port: previewPort,
  uptime_sec: null,
  version: "0.1.0-preview",
  ytdlp_version: null,
  ffmpeg_version: null,
  active_jobs: 0,
  last_error: null,
});
