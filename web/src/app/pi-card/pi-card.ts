import { Component, HostListener, computed, inject, input, output, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { ago } from '../format';
import { Api } from '../api.service';
import { level, throttleText, uptime } from '../format';
import { Jobs } from '../jobs.service';
import { Pi, PiStatus } from '../models';
import { Toast } from '../toast.service';
import { Dialog } from '../dialog/dialog.service';

@Component({
  selector: 'app-pi-card',
  imports: [RouterLink],
  templateUrl: './pi-card.html',
})
export class PiCard {
  private api = inject(Api);
  private jobs = inject(Jobs);
  private toast = inject(Toast);
  private dialog = inject(Dialog);

  readonly pi = input.required<Pi>();
  readonly status = input<PiStatus | undefined>();
  readonly busy = input(false);
  readonly edit = output<Pi>();

  readonly menuOpen = signal(false);
  protected readonly uptime = uptime;
  protected readonly level = level;

  readonly services = computed(() => Object.entries(this.status()?.services ?? {}));
  readonly power = computed(() => throttleText(this.status()?.throttled));
  /** The last backup, once a backup drive is set up (stale after 2 days counts as a warning). */
  readonly backup = computed(() => {
    const b = this.api.state()?.backups?.[this.pi().id];
    if (!b) return null;
    if (b.ok && Date.now() / 1000 - b.at > 2 * 86400) return { ...b, ok: false, error: 'nothing newer since' };
    return b;
  });
  readonly ago = ago;
  readonly model = computed(() => (this.status()?.model || '').replace('Raspberry Pi ', 'Pi '));
  readonly loadPct = computed(() => {
    const s = this.status();
    return s?.load && s.cpus ? Math.round((100 * s.load[0]) / s.cpus) : null;
  });
  readonly health = computed<'ok' | 'warn' | 'bad' | ''>(() => {
    const s = this.status();
    if (!s) return '';
    if (!s.online) return 'bad';
    const failing = this.services().some(([, v]) => v.state !== 'active');
    return failing || this.power() || (s.temp_c ?? 0) >= 75 || (s.disk_used_pct ?? 0) >= 90 ? 'warn' : 'ok';
  });

  @HostListener('document:click')
  closeMenu() { this.menuOpen.set(false); }

  toggleMenu(ev: Event) {
    ev.stopPropagation();
    this.menuOpen.update((v) => !v);
  }

  private async run(p: Promise<{ id: string }>) {
    try { this.jobs.watch(await p); this.api.load(); } catch (e) { this.toast.show(e); }
  }

  async deploy() {
    const pi = this.pi();
    if (await this.dialog.confirm({ title: `Deploy on ${pi.name}?`, body: 'Runs this on the Pi:', code: `$ ${pi.deploy}`, ok: 'Deploy' }))
      this.run(this.api.deployPi(pi.id));
  }
  async service(name: string, action: 'restart' | 'logs') {
    if (action === 'restart' && !(await this.dialog.confirm({ title: `Restart ${name} on ${this.pi().name}?`, ok: 'Restart' }))) return;
    this.run(this.api.service(this.pi().id, name, action));
  }
  async installUpdates() {
    this.menuOpen.set(false);
    const pi = this.pi(), n = this.status()?.updates;
    const what = n ? `${n} update${n === 1 ? '' : 's'}` : 'all pending updates';
    if (!(await this.dialog.confirm({
      title: `Install ${what} on ${pi.name}?`, ok: 'Install',
      body: 'This can take several minutes (longer on a Pi Zero). Services may restart briefly while they update. ' +
            'Config files you’ve changed are kept.' }))) return;
    this.run(this.api.upgrade(pi.id));
  }

  async autoUpdates(on: boolean) {
    this.menuOpen.set(false);
    const pi = this.pi();
    const ok = await this.dialog.confirm(on
      ? { title: `Turn on automatic security updates for ${pi.name}?`, ok: 'Turn on',
          body: 'Security updates install by themselves once a day. The Pi never restarts by itself: when an update needs a ' +
                'restart, the card and the morning summary say so.\n\nOther updates still wait for Install updates.' }
      : { title: `Turn off automatic updates for ${pi.name}?`, ok: 'Turn off',
          body: 'Updates will wait until you press Install updates.' });
    if (ok) this.run(this.api.autoUpdates(pi.id, on));
  }

  async command(which: string) {
    this.menuOpen.set(false);
    if (which === 'reboot') {
      const pi = this.pi();
      if (!(await this.dialog.confirm({ title: `Reboot ${pi.name}?`, ok: 'Reboot', danger: true,
        body: `${pi.host}: everything it runs will be down for about a minute.` }))) return;
    }
    this.run(this.api.command(this.pi().id, which));
  }
  openSettings() {
    this.menuOpen.set(false);
    this.edit.emit(this.pi());
  }
}
