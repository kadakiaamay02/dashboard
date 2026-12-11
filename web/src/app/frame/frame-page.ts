import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { Component, computed, DestroyRef, inject, signal } from '@angular/core';
import { SwUpdate } from '@angular/service-worker';
import { firstValueFrom } from 'rxjs';

interface FramePi {
  id: string; name: string; online: boolean; checked: number | null;
  temp_c: number | null; disk_pct: number | null; mem_pct: number | null; load: number | null; cpus: number | null;
  uptime_s: number | null; services_down: string[]; up_pct: number | null; daily: (number | null)[];
}
interface FrameSite {
  domain: string; up: boolean | null; ms: number | null; cert_days: number | null;
  up_pct: number | null; daily: (number | null)[];
}
interface FrameProblem { id: string; kind: string; title: string; detail?: string | null; }
interface FrameData {
  now: number; screen: 'on' | 'off'; refreshed: number | null;
  pis: FramePi[]; sites: FrameSite[]; api: { up: boolean; ms: number | null } | null;
  problems: FrameProblem[];
  summary: { date: string; text: string | null; attention: string[]; fine: string[] } | null;
  backups: { failed: string[]; ok: number; at: number | null } | null;
  last_deploy: { title: string; ok: boolean; running: boolean; at: number } | null;
}

const POLL_MS = 30_000;
const MAX_SITE_ROWS = 9;

/** The wall frame: a read-only status screen for the 1280×800 display in a room. Opened as
 *  /frame#key=fk_…; the key stays in the address's #part, so it never reaches the server's logs. */
@Component({
  selector: 'app-frame-page',
  templateUrl: './frame-page.html',
  styleUrl: './frame-page.css',
  host: { '[class.wide]': 'wide()' },
})
export class FramePage {
  private http = inject(HttpClient);
  private sw = inject(SwUpdate);

  readonly key = signal(this.readKey());
  readonly data = signal<FrameData | null>(null);
  readonly error = signal<string | null>(null);
  readonly lastOk = signal<number | null>(null);
  readonly now = signal(new Date());
  readonly open = signal<FrameProblem | null>(null);
  readonly shift = signal(0);
  /** A strip of a screen, such as the 9.3" 1600×600: three columns instead of two. */
  readonly wide = signal(innerWidth / innerHeight > 2.1);
  readonly maxProblems = computed(() => (this.wide() ? 3 : 4));

  readonly asleep = computed(() => this.data()?.screen === 'off');
  readonly problems = computed(() => this.data()?.problems ?? []);
  readonly healthy = computed(() => !!this.data() && this.problems().length === 0);

  /** Websites that are down come first; past the screen's room, the rest are summed up in one line. */
  readonly siteRows = computed(() => {
    const sites = [...(this.data()?.sites ?? [])].sort((a, b) =>
      Number(a.up !== false) - Number(b.up !== false) || a.domain.localeCompare(b.domain));
    if (sites.length <= MAX_SITE_ROWS) return { shown: sites, more: 0 };
    return { shown: sites.slice(0, MAX_SITE_ROWS - 1), more: sites.length - (MAX_SITE_ROWS - 1) };
  });
  readonly sitesUp = computed(() => (this.data()?.sites ?? []).filter((s) => s.up).length);

  /** Seconds since the server last checked everything, or since this screen last heard from it. */
  readonly staleMin = computed(() => {
    const t = this.error() ? this.lastOk() : this.data()?.refreshed;
    if (!t) return null;
    const m = Math.floor((this.now().getTime() / 1000 - t) / 60);
    return m >= 3 ? m : null;
  });

  readonly headline = computed(() => {
    const n = this.problems().length;
    if (!this.data()) return this.error() ? 'Can’t reach the dashboard' : 'Connecting…';
    return n === 0 ? 'All good' : n === 1 ? '1 thing needs attention' : `${n} things need attention`;
  });
  readonly subline = computed(() => {
    const d = this.data();
    if (!d) return this.error() ?? '';
    if (this.problems().length) return this.problems()[0].title;
    const pis = d.pis.filter((p) => p.online).length;
    return this.wide()
      ? `${pis}/${d.pis.length} Pis online · ${this.sitesUp()}/${d.sites.length} websites up`
      : `${pis} of ${d.pis.length} Pis online · ${this.sitesUp()} of ${d.sites.length} websites up`;
  });

  constructor() {
    const destroy = inject(DestroyRef);
    const timers = [
      setInterval(() => this.now.set(new Date()), 1000),
      setInterval(() => this.load(), POLL_MS),
      // Move everything by a couple of pixels every 10 minutes, so no edge sits still for days.
      setInterval(() => this.shift.update((s) => (s + 1) % 4), 10 * 60_000),
      // A fresh start twice a day, in case anything in the browser slowly goes stale.
      setTimeout(() => location.reload(), 12 * 3600_000),
    ];
    destroy.onDestroy(() => timers.forEach((t) => clearInterval(t)));
    const onResize = () => this.wide.set(innerWidth / innerHeight > 2.1);
    addEventListener('resize', onResize);
    destroy.onDestroy(() => removeEventListener('resize', onResize));
    if (this.sw.isEnabled) {
      // A new dashboard build was deployed: switch to it.
      const sub = this.sw.versionUpdates.subscribe((e) => { if (e.type === 'VERSION_READY') location.reload(); });
      const check = setInterval(() => this.sw.checkForUpdate().catch(() => {}), 30 * 60_000);
      destroy.onDestroy(() => { sub.unsubscribe(); clearInterval(check); });
    }
    this.load();
  }

  private readKey(): string {
    const m = /(?:^|[#&])key=([\w-]+)/.exec(location.hash);
    return m ? m[1] : '';
  }

  async load() {
    if (!this.key()) return;
    try {
      const d = await firstValueFrom(this.http.get<FrameData>('/api/frame', { headers: { 'X-Frame-Key': this.key() } }));
      this.data.set(d);
      this.error.set(null);
      this.lastOk.set(Date.now() / 1000);
    } catch (e) {
      if (e instanceof HttpErrorResponse && e.status === 403) {
        this.data.set(null);
        this.error.set(e.error?.error ?? 'This frame key isn’t valid any more.');
      } else {
        this.error.set('The dashboard isn’t answering. Showing the last thing it said.');
      }
    }
  }

  tap(p: FrameProblem) {
    this.open.set(p);
    setTimeout(() => { if (this.open() === p) this.open.set(null); }, 20_000);
  }

  // ---------------------------------------------------------------- display helpers

  time() { return this.now().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }).replace(/\s?[AP]M$/i, ''); }
  ampm() { return /([AP]M)/i.exec(this.now().toLocaleTimeString([], { hour: 'numeric' }))?.[1] ?? ''; }
  date() { return this.now().toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric' }); }

  dayCls(p: number | null) { return p == null ? 'none' : p >= 99.9 ? 'ok' : p >= 99 ? 'warn' : 'bad'; }
  pct(p: number | null) { return p == null ? '–' : p === 100 ? '100%' : `${p.toFixed(p >= 99 ? 2 : 1)}%`; }

  piState(p: FramePi) { return !p.online ? 'bad' : p.services_down.length ? 'warn' : 'ok'; }
  piLine(p: FramePi): string {
    if (!p.online) return p.checked ? `offline · ${this.ago(p.checked)}` : 'offline';
    if (p.services_down.length) return `${p.services_down.join(', ')} stopped`;
    const parts: string[] = [];
    if (p.temp_c != null) parts.push(`${Math.round(p.temp_c)}°C`);
    if (p.load != null && p.cpus) parts.push(`CPU ${Math.min(100, Math.round((p.load / p.cpus) * 100))}%`);
    if (p.disk_pct != null && !this.wide()) parts.push(`disk ${p.disk_pct}%`);   // no room on a strip
    return parts.join(' · ') || 'online';
  }
  siteState(s: FrameSite) { return s.up == null ? 'none' : s.up ? (s.cert_days != null && s.cert_days < 14 ? 'warn' : 'ok') : 'bad'; }
  siteNote(s: FrameSite): string {
    if (s.up === false) return 'down';
    if (s.cert_days != null && s.cert_days < 14) return `HTTPS ends in ${s.cert_days} d`;
    return s.ms != null ? `${s.ms} ms` : '';
  }

  ago(t: number): string {
    const s = Math.max(0, this.now().getTime() / 1000 - t);
    if (s < 90) return 'just now';
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400 * 2) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} days ago`;
  }
  clock(t: number): string {
    const d = new Date(t * 1000);
    const today = d.toDateString() === this.now().toDateString();
    const hm = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    return today ? hm : `${d.toLocaleDateString([], { weekday: 'short' })} ${hm}`;
  }

  /** The morning summary: the AI's words if it wrote some, otherwise the facts it would have used. */
  morning(): string[] {
    const s = this.data()?.summary;
    if (!s) return [];
    if (s.text) return s.text.split(/\n+/).map((l) => l.replace(/^[-*•]\s*/, '').trim()).filter(Boolean).slice(0, 4);
    return [...s.attention, ...s.fine].slice(0, 4);
  }
  morningWhen(): string {
    const s = this.data()?.summary;
    if (!s) return '';
    const d = new Date(s.date + 'T12:00');
    return d.toDateString() === this.now().toDateString() ? 'This morning' : d.toLocaleDateString([], { weekday: 'long' });
  }
}
