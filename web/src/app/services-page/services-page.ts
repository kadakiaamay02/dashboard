import { Component, OnInit, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { AiAnswer } from '../ai-answer/ai-answer';
import { AiRun } from '../ai-answer/ai-run';
import { Api, errorText } from '../api.service';
import { Console } from '../console/console';
import { Jobs } from '../jobs.service';
import { ServiceInfo } from '../models';
import { Toast } from '../toast.service';
import { Dialog } from '../dialog/dialog.service';
import { Fixer } from '../fix/fixer.service';

/** Stopping these can cut off the dashboard itself or your websites. */
const CRITICAL: Record<string, string> = {
  ssh: 'the dashboard reaches this Pi over SSH, so you would lose access from here',
  sshd: 'the dashboard reaches this Pi over SSH, so you would lose access from here',
  'pi-dashboard': 'this is the dashboard itself',
  apache2: 'it serves your websites', nginx: 'it serves your websites', caddy: 'it serves your websites',
  NetworkManager: 'it keeps this Pi on the network', networking: 'it keeps this Pi on the network',
  dhcpcd: 'it keeps this Pi on the network', 'systemd-networkd': 'it keeps this Pi on the network',
  wpa_supplicant: 'it keeps this Pi on Wi-Fi', 'systemd-resolved': 'it resolves names (DNS)',
};

type View = 'running' | 'problems' | 'all';

@Component({
  selector: 'app-services-page',
  imports: [FormsModule, RouterLink, Console, AiAnswer],
  templateUrl: './services-page.html',
})
export class ServicesPage implements OnInit {
  private api = inject(Api);
  private jobs = inject(Jobs);
  private toast = inject(Toast);
  private dialog = inject(Dialog);
  private fixer = inject(Fixer);
  private route = inject(ActivatedRoute);

  piId = '';
  readonly services = signal<ServiceInfo[]>([]);
  readonly loading = signal(true);
  readonly error = signal('');
  readonly view = signal<View>('running');
  readonly filter = signal('');

  readonly pi = computed(() => this.api.state()?.config.pis.find((p) => p.id === this.piId));
  readonly watched = computed(() => new Set(this.pi()?.services ?? []));
  readonly busy = computed(() => !!this.api.state()?.jobs.some((j) => j.running && j.target === this.pi()?.name));

  readonly shown = computed(() => {
    const q = this.filter().trim().toLowerCase();
    const rank = (s: ServiceInfo) => (s.active === 'failed' ? 0 : this.watched().has(s.name) ? 1 : s.active === 'active' ? 2 : 3);
    return this.services()
      .filter((s) => {
        if (q) return s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q);
        if (this.view() === 'running') return s.active === 'active' || s.active === 'failed' || this.watched().has(s.name);
        if (this.view() === 'problems') return s.active === 'failed';
        return true;
      })
      .sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
  });
  readonly counts = computed(() => {
    const all = this.services();
    return { running: all.filter((s) => s.active === 'active').length, failed: all.filter((s) => s.active === 'failed').length, all: all.length };
  });

  async ngOnInit() {
    this.piId = this.route.snapshot.paramMap.get('id') ?? '';
    if (!this.api.state()) await this.api.load().catch(() => {});
    if (!this.api.ai()) this.api.loadAi().catch(() => {});
    await this.reload();
  }

  async reload() {
    this.loading.set(true);
    this.error.set('');
    try {
      this.services.set(await this.api.listServices(this.piId));
    } catch (e) {
      this.error.set(errorText(e));
    } finally {
      this.loading.set(false);
    }
  }

  stateLabel(s: ServiceInfo) {
    if (s.active === 'active') return s.sub === 'running' ? 'running' : s.sub;      // e.g. "exited" for one-shot jobs
    if (s.active === 'failed') return 'failed';
    if (s.active === 'activating') return 'starting';
    return 'stopped';
  }
  stateClass(s: ServiceInfo) {
    return s.active === 'failed' ? 'bad' : s.active === 'active' ? 'ok' : s.active === 'activating' ? 'warn' : '';
  }
  canToggleBoot(s: ServiceInfo) { return s.enabled === 'enabled' || s.enabled === 'disabled'; }

  async act(s: ServiceInfo, action: 'start' | 'stop' | 'restart' | 'enable' | 'disable') {
    const pi = this.pi();
    if (!pi) return;
    const why = CRITICAL[s.name];
    const verb = { start: 'Start', stop: 'Stop', restart: 'Restart', enable: 'Start at boot:', disable: 'Don’t start at boot:' }[action];
    const risky = !!why && (action === 'stop' || action === 'disable');
    const ok = await this.dialog.confirm({
      title: `${verb} ${s.name} on ${pi.name}?`,
      ok: { start: 'Start', stop: 'Stop', restart: 'Restart', enable: 'Start at boot', disable: 'Don’t start at boot' }[action],
      warn: risky ? `Careful: ${why}.` : undefined,
      body: why && action === 'restart' ? `It will be briefly unavailable (${why}).` : undefined,
      danger: risky });
    if (!ok) return;
    try {
      this.jobs.watch(await this.api.service(pi.id, s.name, action));
      // refresh the list once the action has had time to finish
      setTimeout(() => this.reload(), 4500);
    } catch (e) {
      this.toast.show(e);
    }
  }

  // ------------------------------------------------------------------ AI explanation of one service
  readonly aiReady = computed(() => !!this.api.ai()?.installed);
  readonly ai = new AiRun();
  readonly explaining = signal<string | null>(null);

  fix(s: ServiceInfo) {
    const pi = this.pi();
    if (pi) this.fixer.open({ id: `service:${pi.id}:${s.name.replace(/\.service$/, '')}`, kind: 'service', title: `${s.name} failed on ${pi.name}` });
  }

  explain(s: ServiceInfo) {
    this.explaining.set(s.name);
    this.ai.start('/api/ai/explain', { kind: 'service', pi: this.piId, name: s.name });
  }
  closeExplain() { this.ai.reset(); this.explaining.set(null); }

  async toggleWatch(s: ServiceInfo) {
    const pi = this.pi();
    if (!pi) return;
    const list = this.watched().has(s.name) ? pi.services.filter((x) => x !== s.name) : [...pi.services, s.name];
    try {
      await this.api.editPi(pi.id, { services: list });
      await this.api.load();
    } catch (e) {
      this.toast.show(e);
    }
  }
}
