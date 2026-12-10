import { Component, ElementRef, computed, effect, inject, input, signal, viewChild } from '@angular/core';
import { Api } from '../api.service';
import { UptimeSeries } from '../models';
import { UptimeStrip } from './uptime-strip';

const RANGES = [{ id: 24, label: '24 h' }, { id: 168, label: '7 days' }, { id: 720, label: '30 days' }];

/** A site's (or the API's) uptime: 30-day strip, headline numbers, response time chart, outages. */
@Component({
  selector: 'app-uptime-card',
  imports: [UptimeStrip],
  templateUrl: './uptime-card.html',
  host: { '(window:resize)': 'measure()' },
})
export class UptimeCard {
  private api = inject(Api);
  readonly key = input.required<string>();
  readonly ranges = RANGES;
  readonly range = signal(168);
  readonly series = signal<UptimeSeries | null>(null);
  readonly loading = signal(false);
  readonly width = signal(600);
  readonly hover = signal<number | null>(null);
  private box = viewChild<ElementRef<HTMLElement>>('box');

  readonly item = computed(() => this.api.uptime()?.[this.key()] ?? null);
  readonly outages = computed(() => (this.item()?.incidents ?? []).slice().reverse().slice(0, 8));

  readonly H = 170;
  readonly pad = { l: 44, r: 12, t: 12, b: 26 };

  /** Everything the chart draws, in pixels. */
  readonly chart = computed(() => {
    const s = this.series();
    if (!s) return null;
    const W = this.width(), { l, r, t, b } = this.pad, H = this.H;
    const pts = s.points;
    const max = Math.max(0, ...pts.map((p) => p.ms ?? 0));
    const step = niceStep(max / 3 || 50);
    const ymax = Math.max(step * 3, Math.ceil(max / step) * step);
    const x = (i: number) => l + ((W - l - r) * (i + 0.5)) / pts.length;
    const y = (ms: number) => t + (H - t - b) * (1 - ms / ymax);
    let d = '', pen = false;
    pts.forEach((p, i) => {
      if (p.ms == null) { pen = false; return; }
      d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)} ${y(p.ms).toFixed(1)} `;
      pen = true;
    });
    const grid = [0, 1, 2, 3].map((k) => ({ y: y((ymax / 3) * k), label: `${Math.round((ymax / 3) * k)}` }));
    const down = pts.map((p, i) => ({ i, x: x(i), p })).filter((o) => o.p.up_pct != null && o.p.up_pct < 100);
    const ticks = xTicks(s, pts.length).map((tk) => ({ ...tk, x: x(tk.i) }));
    return { W, d, grid, down, ticks, x, y, bw: Math.max(2, (W - l - r) / pts.length - 1), empty: !pts.some((p) => p.ms != null) };
  });

  readonly tip = computed(() => {
    const i = this.hover(), s = this.series(), c = this.chart();
    if (i == null || !s || !c) return null;
    const p = s.points[i];
    const when = new Date(p.t * 1000);
    const label = s.bucket_s >= 86400 ? when.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })
      : when.toLocaleString(undefined, { weekday: 'short', hour: 'numeric', minute: s.bucket_s < 3600 ? '2-digit' : undefined });
    return {
      x: c.x(i), y: p.ms != null ? c.y(p.ms) : null, label,
      text: p.checks ? `${p.ms != null ? p.ms + ' ms average' : 'no answer'}${p.max_ms ? ` · slowest ${p.max_ms} ms` : ''}` : 'no checks',
      up: p.up_pct != null && p.up_pct < 100 ? `${p.up_pct}% up` : null,
      left: c.x(i) > c.W * 0.6,
    };
  });

  constructor() {
    this.api.loadUptime();
    effect(() => { this.load(this.key(), this.range()); });
  }

  ngAfterViewInit() { this.measure(); }
  measure() {
    const w = this.box()?.nativeElement.clientWidth;
    if (w) this.width.set(Math.max(280, w));
  }

  async load(key: string, hours: number) {
    this.loading.set(true);
    try { this.series.set(await this.api.uptimeSeries(key, hours)); }
    catch { this.series.set(null); }
    this.loading.set(false);
  }

  move(e: PointerEvent) {
    const c = this.chart(), s = this.series();
    if (!c || !s) return;
    const rect = (e.currentTarget as SVGElement).getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * c.W;
    const n = s.points.length;
    const i = Math.floor(((px - this.pad.l) / (c.W - this.pad.l - this.pad.r)) * n);
    this.hover.set(i >= 0 && i < n ? i : null);
  }

  when(t: number) {
    return new Date(t * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  }
  dur(m: number) { return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`; }
}

function niceStep(raw: number) {
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  for (const m of [1, 2, 2.5, 5, 10]) if (raw <= m * p) return m * p;
  return 10 * p;
}

/** Labels along the bottom: hours for a day, weekdays for a week, dates every week for a month. */
function xTicks(s: UptimeSeries, n: number) {
  const out: { i: number; label: string }[] = [];
  const span = s.to - s.from;
  for (let i = 0; i < n; i++) {
    const d = new Date((s.from + i * s.bucket_s) * 1000), prev = new Date((s.from + (i - 1) * s.bucket_s) * 1000);
    if (span <= 86400 * 1.5) {
      if (i > 0 && d.getHours() % 6 === 0 && d.getHours() !== prev.getHours())
        out.push({ i, label: d.toLocaleTimeString(undefined, { hour: 'numeric' }) });
    } else if (span <= 86400 * 8) {
      if (i > 0 && d.getDate() !== prev.getDate()) out.push({ i, label: d.toLocaleDateString(undefined, { weekday: 'short' }) });
    } else if (i > 0 && d.getDate() !== prev.getDate() && d.getDay() === 1) {
      out.push({ i, label: d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) });
    }
  }
  return out;
}
