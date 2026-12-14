import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api, errorText } from '../api.service';
import { Dialog } from '../dialog/dialog.service';
import { FrameInfo, FrameKey } from '../models';
import { Toast } from '../toast.service';
import { ago } from '../format';

/** The wall frame: read-only keys for a screen in a room, the command that sets up its Pi, and night hours. */
@Component({
  selector: 'app-frame-settings',
  imports: [FormsModule],
  templateUrl: './frame-settings.html',
})
export class FrameSettings {
  private api = inject(Api);
  private toast = inject(Toast);
  private dialog = inject(Dialog);
  readonly info = signal<FrameInfo | null>(null);
  /** A key just made: shown once, with what to do with it. */
  readonly fresh = signal<{ key: string; name: string } | null>(null);
  readonly ago = ago;
  readonly now = Date.now();
  /** The screen: some need their resolution set, which the setup command then does. */
  readonly screen = signal('');
  /** The frame hangs the other way up (so a plug can leave through the bottom): turn picture and touch round. */
  readonly flip = signal(false);
  readonly screens = [
    { mode: '', label: 'Waveshare 10.1" (1280×800) or any screen that sets itself' },
    { mode: '1600x600', label: 'Waveshare 9.3" (1600×600)' },
  ];
  nightOn = false;
  off = '23:00';
  on = '07:00';

  readonly setupCmd = computed(() => {
    const f = this.fresh(), i = this.info();
    if (!f || !i) return '';
    const mode = (this.screen() ? ` ${this.screen()}` : '') + (this.flip() ? ' flip' : '');
    return `curl -fsSL -H "X-Frame-Key: ${f.key}" ${i.url}/api/frame/setup.sh | bash -s -- ${f.key}${mode}`;
  });
  readonly frameUrl = computed(() => {
    const f = this.fresh(), i = this.info();
    return f && i ? `${i.url}/frame#key=${f.key}` : '';
  });

  constructor() { this.load(); }

  async load() {
    try { this.apply(await this.api.frame()); }
    catch (e) { this.toast.show(errorText(e)); }
  }

  private apply(i: FrameInfo) {
    this.info.set(i);
    this.nightOn = !!i.night;
    if (i.night) { this.off = i.night.off; this.on = i.night.on; }
  }

  async create() {
    const name = await this.dialog.prompt({
      title: 'Make a frame key', ok: 'Make key', label: 'Where is the screen?', placeholder: 'Living room',
      body: 'The key lets a screen show the status page. It can’t change anything, see logs or open a terminal.' });
    if (name == null) return;
    try {
      const r = await this.api.frameKeyCreate(name.trim() || 'Wall frame');
      this.fresh.set({ key: r.key, name: name.trim() || 'Wall frame' });
      this.apply(await this.api.frame());
    } catch (e) { this.toast.show(errorText(e)); }
  }

  async remove(k: FrameKey) {
    const ok = await this.dialog.confirm({
      title: `Remove the key for ${k.name}?`, ok: 'Remove', danger: true,
      body: 'That screen stops showing anything within a minute. Make a new key to set it up again.' });
    if (!ok) return;
    try {
      this.apply(await this.api.frameKeyDelete(k.id));
      this.toast.show('Key removed');
    } catch (e) { this.toast.show(errorText(e)); }
  }

  async saveNight() {
    try {
      this.apply(await this.api.frameNight(this.nightOn, this.off, this.on));
      this.toast.show(this.nightOn ? `Screen off from ${this.off} to ${this.on}` : 'Screen stays on all the time');
    } catch (e) { this.toast.show(errorText(e)); }
  }

  async copy(text: string, what: string) {
    try { await navigator.clipboard.writeText(text); this.toast.show(`${what} copied`); }
    catch { this.toast.show('Couldn’t copy. Select it and copy by hand.'); }
  }
}
