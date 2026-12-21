export function formatUptime(sec: number | null): string {
  if (sec === null || !Number.isFinite(sec)) return "—";
  const total = Math.floor(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}h ${m}m ${s}s`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

export function formatTimestamp(sec: number | null): string {
  if (sec === null || !Number.isFinite(sec) || sec < 0) return "auto";
  const totalCs = Math.round(sec * 100);
  const mins = Math.floor(totalCs / 6000);
  const rem = (totalCs % 6000) / 100;
  return `${mins}:${rem.toFixed(2).padStart(5, "0")}`;
}
