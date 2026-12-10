import { Component, HostListener, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api } from '../api.service';
import { Jobs } from '../jobs.service';
import { Site, SiteStatus } from '../models';
import { Toast } from '../toast.service';
import { Dialog } from '../dialog/dialog.service';
import { UptimeStrip } from '../uptime/uptime-strip';

interface Row {
  site: Site;
  s?: SiteStatus;
  piName: string;
  busy: boolean;
  code: number | null;
  ms: number | null;
  error: string;
}

@Component({
  selector: 'app-sites-table',
  imports: [RouterLink, UptimeStrip],
  templateUrl: './sites-table.html',
})
export class SitesTable {
  private api = inject(Api);
  private jobs = inject(Jobs);
  private toast = inject(Toast);
  private dialog = inject(Dialog);
  readonly menuFor = signal<string | null>(null);
  readonly uptime = this.api.uptime;
  private timer = setInterval(() => this.api.loadUptime(), 150_000);

  constructor() { this.api.loadUptime(); }
  ngOnDestroy() { clearInterval(this.timer); }

  readonly rows = computed<Row[]>(() => {
    const st = this.api.state();
    if (!st) return [];
    return st.config.sites.map((site) => {
      const s = st.status.sites[site.domain];
      const pi = st.config.pis.find((p) => p.id === site.pi);
      return {
        site, s,
        piName: pi?.name ?? site.pi,
        busy: st.jobs.some((j) => j.running && j.target === site.domain),
        code: s ? (s.https.code ?? s.http?.code ?? null) : null,
        ms: s ? (s.https.ms ?? s.http?.ms ?? null) : null,
        error: s?.https.error ?? '',
      };
    });
  });

  readonly apiRow = computed(() => {
    const st = this.api.state();
    const a = st?.config.api;
    if (!st || !a?.url) return null;
    const pi = st.config.pis.find((p) => p.id === a.pi);
    return { ...a, s: st.status.api, pi };
  });

  @HostListener('document:click')
  closeMenu() { this.menuFor.set(null); }

  toggleMenu(ev: Event, domain: string) {
    ev.stopPropagation();
    this.menuFor.update((d) => (d === domain ? null : domain));
  }

  private async run(p: Promise<{ id: string }>) {
    try { this.jobs.watch(await p); this.api.load(); } catch (e) { this.toast.show(e); }
  }

  async deploy(d: string) {
    if (await this.dialog.confirm({ title: `Deploy ${d}?`, body: 'Pulls the latest code, builds it and publishes it.', ok: 'Deploy' }))
      this.run(this.api.deploySite(d));
  }
  async https(d: string) {
    if (await this.dialog.confirm({ title: `Get an HTTPS certificate for ${d}?`, ok: 'Get certificate',
      body: 'Asks Let’s Encrypt for a free certificate.', warn: 'The domain’s DNS must already point at your Pi.' }))
      this.run(this.api.getHttps(d));
  }
  async deployApi(piId: string) {
    const pi = this.api.state()?.config.pis.find((p) => p.id === piId);
    if (pi && await this.dialog.confirm({ title: `Deploy on ${pi.name}?`, body: 'Runs this on the Pi:', code: `$ ${pi.deploy}`, ok: 'Deploy' }))
      this.run(this.api.deployPi(piId));
  }
  async remove(d: string) {
    this.menuFor.set(null);
    if (!(await this.dialog.confirm({ title: `Remove ${d} from the dashboard?`, ok: 'Remove',
      body: 'This only stops tracking it here. Nothing on the Pi is changed.' }))) return;
    try { await this.api.removeSite(d); await this.api.load(); } catch (e) { this.toast.show(e); }
  }

  certClass(days: number) { return days < 10 ? 'bad' : days < 21 ? 'warn' : 'ok'; }
}
