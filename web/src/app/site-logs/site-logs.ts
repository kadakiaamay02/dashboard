import { Component, ElementRef, OnDestroy, OnInit, afterNextRender, computed, inject, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Api, errorText } from '../api.service';
import { LogResult } from '../models';

type Kind = 'access' | 'error';
const RANGES: { id: string; label: string; secs: number }[] = [
  { id: '15m', label: 'Last 15 minutes', secs: 900 },
  { id: '1h', label: 'Last hour', secs: 3600 },
  { id: '4h', label: 'Last 4 hours', secs: 4 * 3600 },
  { id: '24h', label: 'Last 24 hours', secs: 86400 },
  { id: '7d', label: 'Last 7 days', secs: 7 * 86400 },
  { id: '30d', label: 'Last 30 days', secs: 30 * 86400 },
];
/** Validated against the dark panel (dataviz validate_palette.js): 4xx/5xx also differ by stacking order, gaps and labels. */
const SERIES: Record<Kind, { key: string; label: string; color: string; query: string }[]> = {
  access: [
    { key: '2xx', label: 'OK (2xx)', color: '#5b7cfa', query: 'status=2xx' },
    { key: '3xx', label: 'Redirect (3xx)', color: '#22a99a', query: 'status=3xx' },
    { key: '4xx', label: 'Not found etc. (4xx)', color: '#c8890c', query: 'status=4xx' },
    { key: '5xx', label: 'Server error (5xx)', color: '#e0474c', query: 'status=5xx' },
    { key: 'other', label: 'Other', color: '#5b6275', query: '' },
  ],
  error: [
    { key: 'info', label: 'Info', color: '#5b7cfa', query: 'severity=info' },
    { key: 'warn', label: 'Warning', color: '#c8890c', query: 'severity=warn' },
    { key: 'error', label: 'Error', color: '#e0474c', query: 'severity=error' },
  ],
};
const FIELD_LABELS: Record<string, string> = {
  status: 'Status', path: 'Page', query: 'Query', ref: 'Link it came from', ua: 'Browser string', bytes: 'Size',
  bot: 'Bot', probe: 'Hacking probe', severity: 'Severity', ip: 'IP address', method: 'Method', ref_host: 'Came from', browser: 'Browser',
  os: 'System', type: 'Kind', vhost: 'Site name', level: 'Level', module: 'Module', client: 'IP address',
  host: 'Site name', message: 'Message',
};
const EXAMPLES: Record<Kind, [string, string][]> = {
  access: [
    ['status=404', 'pages that weren’t found'], ['status=5xx', 'server errors'], ['-bot type=page', 'real people viewing pages'],
    ['path=/blog*', 'anything under /blog'], ['ref_host=linkedin.com', 'visitors from LinkedIn'], ['probe', 'hacking attempts'],
    ['ip=203.0.113.7', 'one visitor'], ['status>=400 -probe', 'errors, without the hacking noise'], ['"resume.pdf"', 'text anywhere in the line'],
  ],
  error: [
    ['severity=error', 'only errors'], ['-module=ssl', 'leave out SSL messages'], ['refused', 'text anywhere in the line'],
    ['client=203.0.113.7', 'one visitor'], ['path=*.php', 'requests for PHP files'],
  ],
};

interface Bar { i: number; x: number; w: number; total: number; segs: { key: string; color: string; y: number; h: number; top: boolean }[] }

/** A Splunk-style explorer for one site's access or error log: search, timeline, top values, lines. */
@Component({
  selector: 'app-site-logs',
  imports: [FormsModule, RouterLink],
  templateUrl: './site-logs.html',
})
export class SiteLogs implements OnInit, OnDestroy {
  private api = inject(Api);
  private route = inject(ActivatedRoute);
  private router = inject(Router);
  private plot = viewChild<ElementRef<HTMLDivElement>>('plot');

  domain = '';
  readonly ranges = RANGES;
  readonly kind = signal<Kind>('access');
  readonly rangeId = signal('24h');
  readonly zoom = signal<{ from: number; to: number } | null>(null);
  q = '';
  readonly ran = signal('');                // the query the shown results are for
  readonly result = signal<LogResult | null>(null);
  readonly events = signal<LogResult['events']>([]);
  readonly loading = signal(false);
  readonly loadingMore = signal(false);
  readonly error = signal('');
  readonly open = signal<number | null>(null);
  readonly help = signal(false);
  readonly refresh = signal(0);             // seconds; 0 = off
  readonly width = signal(800);
  readonly hover = signal<number | null>(null);
  readonly recent = signal<string[]>([]);
  readonly piId = computed(() => this.api.state()?.config.sites.find((s) => s.domain === this.domain)?.pi ?? '');

  readonly series = computed(() => SERIES[this.kind()]);
  /** Phone-sized: fewer, wider bars and closed field panels. Read once; the layout reflows by CSS anyway. */
  readonly narrow = signal(typeof window !== 'undefined' && window.innerWidth < 700);
  readonly examples = computed(() => EXAMPLES[this.kind()]);
  readonly H = 150;                         // plot height in px
  readonly PAD_L = 40;
  readonly PAD_B = 22;

  private timer?: ReturnType<typeof setTimeout>;
  private seq = 0;
  private ro?: ResizeObserver;

  constructor() {
    afterNextRender(() => {
      const el = this.plot()?.nativeElement;
      if (!el) return;
      this.width.set(el.clientWidth || 800);
      this.ro = new ResizeObserver(() => this.width.set(el.clientWidth || 800));
      this.ro.observe(el);
    });
  }

  ngOnInit() {
    this.domain = this.route.snapshot.paramMap.get('domain') ?? '';
    const p = this.route.snapshot.queryParamMap;
    this.kind.set(p.get('kind') === 'error' ? 'error' : 'access');
    if (RANGES.some((r) => r.id === p.get('range'))) this.rangeId.set(p.get('range')!);
    const f = Number(p.get('from')), t = Number(p.get('to'));
    if (f && t && t > f) this.zoom.set({ from: f, to: t });
    this.q = p.get('q') ?? '';
    if (!this.api.state()) this.api.load().catch(() => {});
    this.loadRecent();
    this.search();
    document.addEventListener('visibilitychange', this.onVisible);
  }

  ngOnDestroy() {
    clearTimeout(this.timer);
    this.ro?.disconnect();
    document.removeEventListener('visibilitychange', this.onVisible);
  }

  // ------------------------------------------------------------------ searching
  private window() {
    const z = this.zoom();
    if (z) return z;
    const now = Date.now() / 1000;
    return { from: now - RANGES.find((r) => r.id === this.rangeId())!.secs, to: now };
  }

  async search(opts: { quiet?: boolean } = {}) {
    clearTimeout(this.timer);
    const my = ++this.seq;
    const { from, to } = this.window();
    const q = this.q.trim();
    this.loading.set(!opts.quiet);
    this.error.set('');
    this.syncUrl();
    try {
      const r = await this.api.logQuery(this.domain, {
        kind: this.kind(), from, to, q, limit: 100, buckets: this.narrow() ? 30 : 60,
      });
      if (my !== this.seq) return;           // a newer search already started
      this.result.set(r);
      this.events.set(r.events);
      this.ran.set(q);
      if (!opts.quiet) this.open.set(null);
      if (q) this.remember(q);
    } catch (e) {
      if (my === this.seq) this.error.set(errorText(e));
    } finally {
      if (my === this.seq) this.loading.set(false);
      this.schedule();
    }
  }

  async more() {
    const r = this.result();
    if (!r || this.loading()) return;
    const my = this.seq;                  // a new search while this loads makes its lines stale
    this.loadingMore.set(true);
    try {
      const next = await this.api.logQuery(this.domain, {
        kind: this.kind(), from: r.from, to: r.to, q: this.ran(), offset: this.events().length, limit: 100, buckets: 10,
      });
      if (my !== this.seq) return;
      this.events.update((ev) => [...ev, ...next.events]);
      this.result.update((cur) => (cur ? { ...cur, more: next.more } : cur));
    } catch (e) {
      this.error.set(errorText(e));
    } finally {
      this.loadingMore.set(false);
    }
  }

  private schedule() {
    clearTimeout(this.timer);
    if (this.refresh() && !this.zoom() && !document.hidden) {
      this.timer = setTimeout(() => this.search({ quiet: true }), this.refresh() * 1000);
    }
  }
  private onVisible = () => { if (!document.hidden && this.refresh()) this.search({ quiet: true }); };

  setKind(k: Kind) {
    if (k === this.kind()) return;
    this.kind.set(k);
    this.q = '';
    this.zoom.set(null);
    this.loadRecent();
    this.search();
  }
  setRange(id: string) { this.rangeId.set(id); this.zoom.set(null); this.search(); }
  setRefresh(s: number) { this.refresh.set(s); this.schedule(); }
  resetZoom() { this.zoom.set(null); this.search(); }

  /** Add field=value to the search (or leave it out with exclude). */
  add(field: string, value: unknown, exclude = false) {
    let v = String(value);
    if (/[\s"]/.test(v) || v === '') v = `"${v.replace(/"/g, '')}"`;
    const term = `${exclude ? '-' : ''}${field}=${v}`;
    const others = this.q.split(/\s+/).filter((t) => t && t !== term && t !== (exclude ? `${field}=${v}` : `-${field}=${v}`));
    this.q = [...others, term].join(' ');
    this.search();
  }
  addRaw(term: string) {
    if (!term) return;
    if (!this.q.split(/\s+/).includes(term)) this.q = `${this.q} ${term}`.trim();
    this.search();
  }
  useExample(q: string) { this.q = q; this.help.set(false); this.search(); }
  clear() { this.q = ''; this.search(); }

  private syncUrl() {
    const z = this.zoom();
    this.router.navigate([], {
      relativeTo: this.route, replaceUrl: true,
      queryParams: { kind: this.kind() === 'error' ? 'error' : null, q: this.q.trim() || null,
                     range: z ? null : this.rangeId(), from: z ? Math.round(z.from) : null, to: z ? Math.round(z.to) : null },
    });
  }

  private recentKey() { return `log-searches:${this.kind()}`; }
  private loadRecent() {
    try { this.recent.set(JSON.parse(localStorage.getItem(this.recentKey()) || '[]')); } catch { this.recent.set([]); }
  }
  private remember(q: string) {
    const list = [q, ...this.recent().filter((x) => x !== q)].slice(0, 8);
    this.recent.set(list);
    try { localStorage.setItem(this.recentKey(), JSON.stringify(list)); } catch { /* private mode */ }
  }

  // ------------------------------------------------------------------ timeline
  readonly yMax = computed(() => {
    const r = this.result();
    if (!r) return 1;
    const series = Object.values(r.timeline.series);
    const n = series[0]?.length ?? 0;
    let max = 0;
    for (let i = 0; i < n; i++) max = Math.max(max, series.reduce((s, a) => s + a[i], 0));
    if (max <= 4) return 4;
    const p = Math.pow(10, Math.floor(Math.log10(max)));
    return [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].map((m) => m * p).find((v) => v >= max) ?? max;
  });

  readonly bars = computed<Bar[]>(() => {
    const r = this.result();
    if (!r) return [];
    const order = this.series().filter((s) => r.timeline.series[s.key]);
    const n = r.timeline.series[order[0]?.key]?.length ?? 0;
    const plotW = Math.max(50, this.width() - this.PAD_L);
    const step = plotW / Math.max(n, 1);
    const w = Math.max(1, step - Math.min(4, step * 0.25));
    const scale = (this.H - 6) / this.yMax();
    const out: Bar[] = [];
    for (let i = 0; i < n; i++) {
      let y = this.H;
      const segs: Bar['segs'] = [];
      let total = 0;
      for (const s of order) {
        const v = r.timeline.series[s.key][i];
        if (!v) continue;
        total += v;
        const h = Math.max(1, v * scale);
        const gap = segs.length ? 2 : 0;           // 2px surface gap between stacked segments
        segs.push({ key: s.key, color: s.color, y: y - h, h: Math.max(1, h - gap), top: false });
        y -= h;
      }
      if (segs.length) segs[segs.length - 1].top = true;
      out.push({ i, x: this.PAD_L + i * step + (step - w) / 2, w, total, segs });
    }
    return out;
  });

  /** Rounded top on the topmost segment only, square at the baseline. */
  segPath(s: { y: number; h: number }, w: number, x: number) {
    const r = Math.min(4, w / 2, s.h);
    return `M${x},${s.y + s.h}V${s.y + r}Q${x},${s.y} ${x + r},${s.y}H${x + w - r}Q${x + w},${s.y} ${x + w},${s.y + r}V${s.y + s.h}Z`;
  }

  readonly yTicks = computed(() => {
    const m = this.yMax();
    return [0, m / 2, m].map((v) => ({ v, y: this.H - (v * (this.H - 6)) / m }));
  });

  readonly xTicks = computed(() => {
    const r = this.result();
    if (!r) return [];
    const n = r.timeline.series[Object.keys(r.timeline.series)[0]]?.length ?? 0;
    const count = this.width() < 500 ? 3 : 6;
    const plotW = Math.max(50, this.width() - this.PAD_L);
    return Array.from({ length: count }, (_, k) => {
      const i = Math.round((k * (n - 1)) / (count - 1));
      const anchor = k === 0 ? 'start' : k === count - 1 ? 'end' : 'middle';      // keep the end labels inside the card
      const x = k === 0 ? this.PAD_L : k === count - 1 ? this.width() : this.PAD_L + (i + 0.5) * (plotW / n);
      return { x, anchor, label: this.timeLabel(r.timeline.start + i * r.timeline.width, r.to - r.from) };
    });
  });

  readonly tip = computed(() => {
    const i = this.hover(), r = this.result();
    if (i == null || !r) return null;
    const bar = this.bars()[i];
    const t0 = r.timeline.start + i * r.timeline.width;
    const rows = this.series().map((s) => ({ ...s, n: r.timeline.series[s.key]?.[i] ?? 0 })).filter((s) => s.n).reverse();
    const left = Math.min(Math.max(bar.x + bar.w / 2, 90), this.width() - 90);
    return { left, when: `${this.timeLabel(t0, r.to - r.from, true)} – ${this.timeLabel(t0 + r.timeline.width, r.to - r.from, true)}`, rows, total: bar.total };
  });

  zoomTo(i: number) {
    const r = this.result();
    if (!r || !this.bars()[i]?.total) return;
    const from = r.timeline.start + i * r.timeline.width;
    this.zoom.set({ from, to: from + r.timeline.width });
    this.hover.set(null);
    this.search();
  }

  legend = computed(() => {
    const r = this.result();
    if (!r) return [];
    return this.series().map((s) => ({ ...s, n: (r.timeline.series[s.key] ?? []).reduce((a, b) => a + b, 0) })).filter((s) => s.n);
  });

  // ------------------------------------------------------------------ fields panel
  readonly fieldList = computed(() => {
    const r = this.result();
    if (!r) return [];
    const order = this.kind() === 'access'
      ? ['status', 'path', 'ref_host', 'ip', 'browser', 'os', 'type', 'method', 'vhost']
      : ['severity', 'level', 'message', 'module', 'client', 'path', 'host'];
    return order
      .filter((k) => r.fields[k]?.top.length && !(k === 'vhost' && r.fields[k].distinct < 2) && !(k === 'host' && r.fields[k].distinct < 2))
      .map((k) => {
        const top = r.fields[k].top;
        const max = Math.max(...top.map((t) => t[1]));
        return { key: k, label: FIELD_LABELS[k] ?? k, distinct: r.fields[k].distinct,
                 top: top.map(([v, n]) => ({ v, n, pct: (n * 100) / max })), queryable: k !== 'message' };
      });
  });

  // ------------------------------------------------------------------ formatting
  timeLabel(ts: number, span: number, long = false) {
    const d = new Date(ts * 1000);
    if (span <= 2 * 86400 && !long) return d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
    return d.toLocaleString(undefined, span > 2 * 86400 || long
      ? { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' } : { hour: 'numeric', minute: '2-digit' });
  }
  when(ts: number) {
    const r = this.result();
    const multi = r ? r.to - r.from > 86400 : false;
    const d = new Date(ts * 1000);
    return (multi ? d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) + ' ' : '') +
      d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }
  bytes(n: number) {
    return n < 1e3 ? `${n} B` : n < 1e6 ? `${(n / 1e3).toFixed(0)} KB` : n < 1e9 ? `${(n / 1e6).toFixed(1)} MB` : `${(n / 1e9).toFixed(2)} GB`;
  }
  num(n: number) { return n.toLocaleString(); }
  pct(n: number, of: number) { return of ? `${Math.round((n * 100) / of)}%` : '0%'; }
  statusClass(s: number) { return s >= 500 ? 's5' : s >= 400 ? 's4' : s >= 300 ? 's3' : 's2'; }
  count(key: string) { return (this.result()?.timeline.series[key] ?? []).reduce((a, b) => a + b, 0); }
  rangeLabel() {
    const z = this.zoom();
    if (!z) return RANGES.find((x) => x.id === this.rangeId())!.label;
    return `${this.timeLabel(z.from, z.to - z.from, true)} – ${this.timeLabel(z.to, z.to - z.from, true)}`;
  }
  /** A line's fields in a sensible order, with readable names; long ones get a whole row. */
  fieldEntries(f: Record<string, any>) {
    const order = this.kind() === 'access'
      ? ['status', 'method', 'path', 'query', 'ip', 'browser', 'os', 'type', 'bot', 'probe', 'bytes', 'ref_host', 'vhost', 'ref', 'ua']
      : ['level', 'module', 'client', 'path', 'host', 'ref', 'message'];
    return order.filter((k) => f[k] !== '' && f[k] != null)
      .map((k) => ({ k, v: k === 'bytes' ? this.bytes(f[k]) : typeof f[k] === 'boolean' ? (f[k] ? 'yes' : 'no') : f[k],
                     raw: f[k], wide: ['ua', 'ref', 'message', 'query'].includes(k) || String(f[k]).length > 40,
                     filter: !['message', 'bytes'].includes(k) }));
  }
  livePath() {
    const files = this.result()?.files ?? [];
    return files.length ? files[files.length - 1].path : '';
  }
  label(k: string) { return FIELD_LABELS[k] ?? k; }
}
