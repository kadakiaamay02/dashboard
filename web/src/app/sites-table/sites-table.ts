import { Component, HostListener, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api } from '../api.service';
import { Jobs } from '../jobs.service';
import { Site, SiteStatus } from '../models';
import { Toast } from '../toast.service';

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
  imports: [RouterLink],
  templateUrl: './sites-table.html',
})
export class SitesTable {
  private api = inject(Api);
  private jobs = inject(Jobs);
  private toast = inject(Toast);
  readonly menuFor = signal<string | null>(null);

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

  deploy(d: string) {
    if (confirm(`Deploy ${d}?\n\nPulls the latest code, builds it and publishes it.`)) this.run(this.api.deploySite(d));
  }
  https(d: string) {
    if (confirm(`Request a Let's Encrypt certificate for ${d}?\n\nDNS must already point at your Pi.`)) this.run(this.api.getHttps(d));
  }
  deployApi(piId: string) {
    const pi = this.api.state()?.config.pis.find((p) => p.id === piId);
    if (pi && confirm(`Deploy on ${pi.name}?\n\n$ ${pi.deploy}`)) this.run(this.api.deployPi(piId));
  }
  async remove(d: string) {
    this.menuFor.set(null);
    if (!confirm(`Remove ${d} from the dashboard?\n\nThis only stops tracking it here. Nothing on the Pi is changed.`)) return;
    try { await this.api.removeSite(d); await this.api.load(); } catch (e) { this.toast.show(e); }
  }

  certClass(days: number) { return days < 10 ? 'bad' : days < 21 ? 'warn' : 'ok'; }
}
