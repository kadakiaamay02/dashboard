import { Component, inject, signal } from '@angular/core';
import { Api, errorText } from '../api.service';
import { Dialog } from '../dialog/dialog.service';
import { AutoDeployInfo, AutoDeployTarget } from '../models';
import { Toast } from '../toast.service';
import { ago } from '../format';

/** Deploy on push: what to paste into GitHub, which sites and Pis deploy by themselves, and recent pushes. */
@Component({
  selector: 'app-autodeploy-settings',
  templateUrl: './autodeploy-settings.html',
})
export class AutoDeploySettings {
  private api = inject(Api);
  private toast = inject(Toast);
  private dialog = inject(Dialog);
  readonly info = signal<AutoDeployInfo | null>(null);
  readonly secret = signal<string | null>(null);
  readonly finding = signal(false);
  readonly ago = ago;

  constructor() { this.load(); }

  async load() {
    try {
      const i = await this.api.autoDeploy();
      this.info.set(i);
      if (!i.discovered) this.discover();          // first visit: look for the repos right away
    } catch (e) { this.toast.show(errorText(e)); }
  }

  async discover() {
    this.finding.set(true);
    try { this.info.set(await this.api.autoDeployDiscover()); }
    catch (e) { this.toast.show(`Couldn’t look for repos: ${errorText(e)}`); }
    this.finding.set(false);
  }

  async showSecret() {
    try { this.secret.set((await this.api.autoDeploySecret()).secret); }
    catch (e) { this.toast.show(errorText(e)); }
  }

  async newSecret() {
    const ok = await this.dialog.confirm({
      title: 'Make a new webhook secret?', ok: 'Make a new one', danger: true,
      body: 'GitHub’s deliveries are refused until you paste the new secret into every repo’s webhook.' });
    if (!ok) return;
    try { this.secret.set((await this.api.autoDeploySecret(true)).secret); this.toast.show('New secret made'); }
    catch (e) { this.toast.show(errorText(e)); }
  }

  async toggle(t: AutoDeployTarget, on: boolean) {
    try {
      await this.api.autoDeployToggle(t.key, on);
      this.info.update((i) => i && { ...i, targets: i.targets.map((x) => (x.key === t.key ? { ...x, on } : x)) });
    } catch (e) { this.toast.show(errorText(e)); }
  }

  async copy(text: string, what: string) {
    try { await navigator.clipboard.writeText(text); this.toast.show(`${what} copied`); }
    catch { this.toast.show('Couldn’t copy. Select it and copy by hand.'); }
  }

  repos() {
    return [...new Set((this.info()?.targets ?? []).map((t) => t.repo).filter((r): r is string => !!r))];
  }
  name(key: string) { return key.split(':').slice(1).join(':'); }
  when(t: number) { return ago(t); }
}
