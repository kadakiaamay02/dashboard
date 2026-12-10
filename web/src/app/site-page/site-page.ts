import { Component, OnInit, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { AiAnswer } from '../ai-answer/ai-answer';
import { AiRun } from '../ai-answer/ai-run';
import { Api, errorText } from '../api.service';
import { Console } from '../console/console';
import { ago } from '../format';
import { Jobs } from '../jobs.service';
import { SiteAction, SiteInfo, VisitorStats } from '../models';
import { Toast } from '../toast.service';
import { Ask, Dialog } from '../dialog/dialog.service';
import { UptimeCard } from '../uptime/uptime-card';

/** One website: what's live, where its files are, and the things you'd otherwise SSH in for. */
@Component({
  selector: 'app-site-page',
  imports: [FormsModule, RouterLink, Console, AiAnswer, UptimeCard],
  templateUrl: './site-page.html',
})
export class SitePage implements OnInit {
  private api = inject(Api);
  readonly jobs = inject(Jobs);
  private toast = inject(Toast);
  private dialog = inject(Dialog);
  private route = inject(ActivatedRoute);
  private router = inject(Router);

  domain = '';
  readonly info = signal<SiteInfo | null>(null);
  readonly loading = signal(true);
  readonly checking = signal(false);
  readonly error = signal('');
  release = '';
  private reloadedFor = '';

  readonly site = computed(() => this.api.state()?.config.sites.find((s) => s.domain === this.domain));
  readonly status = computed(() => this.api.state()?.status.sites[this.domain] ?? this.info()?.status);
  readonly busy = computed(() => !!this.api.state()?.jobs.some((j) => j.running && j.target === this.domain));
  readonly piId = computed(() => this.info()?.pi.id ?? this.site()?.pi ?? '');
  readonly www = computed(() => 'www.' + this.domain);

  readonly certDays = computed(() => {
    const d = this.status()?.cert.days;
    if (d != null) return d;
    const exp = this.info()?.cert?.expires;
    const t = exp ? Date.parse(exp) : NaN;
    return isNaN(t) ? null : Math.floor((t - Date.now()) / 86400000);
  });
  /** www is fully set up when the server answers for it, the certificate covers it and it redirects. */
  readonly wwwReady = computed(() => {
    const i = this.info();
    if (!i) return true;
    const onCert = !i.cert?.names.length || i.cert.names.includes(this.www());
    return i.aliases.includes(this.www()) && onCert && i.redirectsWww;
  });
  readonly rolledBack = computed(() => {
    const i = this.info();
    return !!(i?.current && i.git && !i.git.commit.startsWith(i.current) && !i.current.startsWith(i.git.commit));
  });
  readonly behind = computed(() => {
    const b = this.info()?.git?.behind;
    return b == null || b === '' ? null : Number(b);
  });

  constructor() {
    // when an action for this site finishes, show its new state
    effect(() => {
      const j = this.jobs.current();
      if (!j || j.running || j.target !== this.domain || j.id === this.reloadedFor) return;
      this.reloadedFor = j.id;
      if (j.rc === 0 && j.title.startsWith('Delete site')) {
        this.toast.show(`${this.domain} was deleted. A backup is in ~/.pi-dashboard-backups/deleted-sites on the Pi.`);
        this.router.navigate(['/']);
        return;
      }
      this.reload();
    });
  }

  async ngOnInit() {
    this.domain = this.route.snapshot.paramMap.get('domain') ?? '';
    if (!this.api.state()) await this.api.load().catch(() => {});
    if (this.api.state() && !this.site()) {
      this.error.set(`${this.domain} isn’t on the dashboard.`);
      this.loading.set(false);
      return;
    }
    await this.reload();
  }

  async reload(fetch = false) {
    fetch ? this.checking.set(true) : this.loading.set(true);
    this.error.set('');
    try {
      const i = await this.api.siteInfo(this.domain, fetch);
      this.info.set(i);
      if (!i.releases.some((r) => r.name === this.release)) this.release = i.releases[0]?.name ?? '';
    } catch (e) {
      this.error.set(errorText(e));
    } finally {
      this.loading.set(false);
      this.checking.set(false);
    }
  }

  // ------------------------------------------------------------------ display helpers
  ago(ts: string | number | null | undefined) { return ago(Number(ts) || null); }
  size(n: number | null | undefined) {
    if (n == null) return '';
    return n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(0)} KB` : `${(n / 1048576).toFixed(1)} MB`;
  }
  certClass(d: number | null) { return d == null ? 'bad' : d < 10 ? 'bad' : d < 21 ? 'warn' : 'ok'; }
  /** "20261207-105314-601b3a3" → "Dec 7, 10:53 · 601b3a3" */
  releaseLabel(name: string) {
    const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})\d{2}-?([^-]*)(-replaced)?/.exec(name);
    if (!m) return name;
    const d = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]);
    const when = d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    return `${when}${m[6] ? ' · ' + m[6] : ''}${m[7] ? ' (replaced)' : ''}`;
  }
  historyClass(line: string) { return /FAILED|failed|error/i.test(line) ? 'bad' : / ok$/.test(line) ? 'ok' : ''; }

  // ------------------------------------------------------------------ visitors (numbers from the access log, words from the AI)
  readonly visitors = new AiRun();
  readonly visitorDays = signal<1 | 7 | null>(null);
  readonly vstats = computed(() => this.visitors.extra() as VisitorStats | null);

  summariseVisitors(days: 1 | 7) {
    this.visitorDays.set(days);
    this.visitors.start(`/api/sites/${this.domain}/visitors`, { days });
  }
  closeVisitors() { this.visitors.reset(); this.visitorDays.set(null); }
  pct(n: number, of: number) { return of ? Math.round((n * 100) / of) : 0; }

  // ------------------------------------------------------------------ actions
  private async start(p: Promise<{ id: string }>) {
    try { this.jobs.watch(await p); } catch (e) { this.toast.show(e); }
  }
  private async act(action: SiteAction, ask: Ask, extra: { release?: string; confirm?: string } = {}) {
    if (await this.dialog.confirm(ask)) this.start(this.api.siteAction(this.domain, action, extra));
  }

  async deploy() {
    if (await this.dialog.confirm({ title: `Deploy ${this.domain}?`, ok: 'Deploy',
      body: 'Pulls the latest code, builds it and publishes it. The current version is kept so you can roll back.' }))
      this.start(this.api.deploySite(this.domain));
  }
  maintenance(on: boolean) {
    this.act(on ? 'maintenance-on' : 'maintenance-off', on
      ? { title: `Show the “Back soon” page on ${this.domain}?`, ok: 'Show “Back soon”',
          body: 'Your site is kept safe and deploys still update it. Switch it off to go live again.' }
      : { title: `Take ${this.domain} out of maintenance?`, body: 'Visitors see the real site again.', ok: 'Go live' });
  }
  rollback() {
    if (!this.release) return;
    this.act('rollback', { title: `Roll ${this.domain} back to ${this.releaseLabel(this.release)}?`, ok: 'Roll back',
      body: 'The version that’s live now is kept, so you can switch back.' }, { release: this.release });
  }
  renew() {
    this.act('renew', { title: `Renew the HTTPS certificate for ${this.domain} now?`, ok: 'Renew',
      body: 'Certbot renews automatically; this is only needed if that failed.' });
  }
  async getHttps() {
    if (await this.dialog.confirm({ title: `Get an HTTPS certificate for ${this.domain}?`, ok: 'Get certificate',
      body: 'Asks Let’s Encrypt for a free certificate.', warn: 'The domain’s DNS must already point at your Pi.' }))
      this.start(this.api.getHttps(this.domain));
  }
  addWww() {
    this.act('www', { title: `Make ${this.www()} work too?`, ok: `Add ${this.www()}`,
      body: `Adds it to the web server and the certificate, and sends visitors on to ${this.domain}.`,
      warn: `Your DNS needs a record for www first (an A record to your IP, or a CNAME to ${this.domain}).` });
  }
  async removeFromDashboard() {
    if (!(await this.dialog.confirm({ title: `Remove ${this.domain} from the dashboard?`, ok: 'Remove',
      body: 'This only stops tracking it here. Nothing on the Pi is changed.' }))) return;
    try { await this.api.removeSite(this.domain); await this.api.load(); this.router.navigate(['/']); } catch (e) { this.toast.show(e); }
  }
  async deleteFromServer() {
    const typed = await this.dialog.prompt({
      title: `Delete ${this.domain} from the Pi?`, ok: 'Delete site', danger: true, mustType: this.domain,
      body: 'Its web server config and HTTPS certificate are removed, and its published files are moved to a backup folder on the Pi. ' +
            'Your source code is left alone.' });
    if (typed == null) return;
    this.start(this.api.siteAction(this.domain, 'delete', { confirm: this.domain }));
  }
}
