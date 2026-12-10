export function ago(ts: number | null | undefined): string {
  if (!ts) return 'never';
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

export function uptime(s: number | null | undefined): string {
  if (s == null) return '–';
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

const THROTTLE: [number, string][] = [
  [0x1, 'under-voltage now'], [0x2, 'CPU capped now'], [0x4, 'throttled now'],
  [0x10000, 'under-voltage since boot'], [0x40000, 'throttled since boot'],
];

/** Raspberry Pi `vcgencmd get_throttled` value in words (null when all is well). */
export function throttleText(hex: string | null | undefined): string | null {
  const v = parseInt(hex || '0', 16);
  if (!v) return null;
  return THROTTLE.filter(([bit]) => v & bit).map(([, t]) => t).join(', ') || hex!;
}

export function level(pct: number | null | undefined): 'ok' | 'warn' | 'bad' {
  if (pct == null) return 'ok';
  return pct >= 85 ? 'bad' : pct >= 70 ? 'warn' : 'ok';
}

/** 1234567 -> "1.2 MB" */
export function bytes(n: number | null | undefined): string {
  if (n == null) return '–';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1000 && i < u.length - 1) { n /= 1000; i++; }
  return `${n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)} ${u[i]}`;
}
