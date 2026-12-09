import { Component, OnDestroy, OnInit, computed, inject, signal } from '@angular/core';
import { blocks } from '../ai-answer/ai-run';
import { Api, errorText } from '../api.service';
import { ago } from '../format';
import { Jobs } from '../jobs.service';
import { Digest, PrintLog } from '../models';
import { Toast } from '../toast.service';
import { Dialog } from '../dialog/dialog.service';

/** The dashboard's AI card: this morning's summary, and setting the model up. */
@Component({
  selector: 'app-assistant',
  templateUrl: './assistant.html',
})
export class Assistant implements OnInit, OnDestroy {
  protected api = inject(Api);
  private jobs = inject(Jobs);
  private toast = inject(Toast);
  private dialog = inject(Dialog);

  readonly ai = this.api.ai;
  readonly digest = signal<Digest | null>(null);
  readonly writing = signal<string | null>(null);
  readonly printed = signal<PrintLog | null>(null);
  readonly printing = signal(false);
  /** What the card says about paper: printed, failed, or when it will print. Only about the summary shown. */
  readonly paper = computed(() => {
    const d = this.digest(), p = this.printed(), h = this.ai()?.print_hour;
    if (p && d && p.date === d.date) {
      const t = new Date(p.at * 1000).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
      return p.ok ? { text: `printed at ${t}`, bad: false, title: '' }
                  : { text: 'didn’t print', bad: true, title: p.error ?? '' };
    }
    if (h == null || !d || d.date !== new Date().toLocaleDateString('en-CA')) return null;
    const at = new Date(2000, 0, 1, h).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
    return new Date().getHours() < h ? { text: `prints at ${at}`, bad: false, title: '' } : null;
  });
  readonly loaded = signal(false);
  readonly showFacts = signal(false);
  readonly collapsed = signal(this.stored('assistant-collapsed') === '1');
  readonly blocks = computed(() => blocks(this.digest()?.text ?? ''));
  readonly settingUp = computed(() => !!this.api.state()?.jobs.some((j) => j.running && j.title.includes(' AI')));
  readonly when = computed(() => {
    const d = this.digest();
    if (!d) return '';
    const today = new Date().toLocaleDateString('en-CA');
    const hour = new Date(d.created * 1000).getHours();
    const part = hour < 12 ? 'morning' : hour < 17 ? 'afternoon' : 'evening';
    return d.date === today ? `This ${part}` : new Date(d.created * 1000).toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric' });
  });
  readonly hourLabel = computed(() => {
    const h = this.ai()?.digest_hour;
    return h == null ? null : new Date(2000, 0, 1, h).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  });
  readonly printLabel = computed(() => {
    const h = this.ai()?.print_hour;
    return h == null ? null : new Date(2000, 0, 1, h).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  });
  readonly ago = ago;
  gb(n: number) { return (n / 1e9).toFixed(1); }
  private timer?: ReturnType<typeof setTimeout>;

  ngOnInit() { this.poll(); }
  ngOnDestroy() { clearTimeout(this.timer); }

  /** Every minute; every 3 seconds while a summary is being written. */
  private async poll() {
    clearTimeout(this.timer);
    try {
      const [, d] = await Promise.all([this.api.loadAi(), this.api.digest()]);
      this.digest.set(d.latest);
      this.printed.set(d.printed);
      const wasWriting = this.writing();
      this.writing.set(d.writing);
      if (wasWriting && !d.writing && d.error) this.toast.show(`The summary failed: ${d.error}`);
    } catch { /* offline: the dashboard says so */ }
    this.loaded.set(true);
    this.timer = setTimeout(() => this.poll(), this.writing() || this.settingUp() ? 3000 : 60_000);
  }

  async write() {
    try {
      const r = await this.api.newDigest();
      this.writing.set(r.writing);
      this.collapsed.set(false);
      this.poll();
    } catch (e) { this.toast.show(errorText(e)); }
  }

  async print() {
    this.printing.set(true);
    try {
      this.printed.set((await this.api.printDigest()).printed);
      this.toast.show('Sent to the printer');
    } catch (e) { this.toast.show(`It didn’t print: ${errorText(e)}`); this.poll(); }
    this.printing.set(false);
  }

  async setup(model?: string) {
    const st = this.ai();
    const m = model ?? st?.model ?? 'qwen3.5:2b';
    const where = st?.pi_name ?? 'the web server Pi';
    const ok = await this.dialog.confirm({
      title: `Set up the AI on ${where}?`, ok: 'Set up',
      body: `It installs Ollama and downloads ${m} (a few GB, once).\n\n` +
            'While it answers, it uses up to 3 of the 4 CPU cores and at most 4 GB of memory, and it unloads after 5 idle minutes. ' +
            'It only listens on the Pi itself.' });
    if (!ok) return;
    try { this.jobs.watch(await this.api.aiSetup({ model: m })); this.api.load(); setTimeout(() => this.poll(), 3000); }
    catch (e) { this.toast.show(e); }
  }

  async changeModel() {
    const m = await this.dialog.prompt({
      title: 'Change model', label: 'Ollama model', value: this.ai()?.model ?? 'qwen3.5:2b', mono: true, ok: 'Next',
      body: 'qwen3.5:2b is the default. qwen3.5:4b is smarter (better at picking fixes) but writes at about half the speed and needs ' +
            'an 8 GB Pi. qwen3.5:0.8b is the fastest.',
      check: (v) => /^[a-z0-9][a-z0-9._\/-]*(:[a-z0-9._-]+)?$/i.test(v) ? null : 'A model name looks like qwen3.5:2b' });
    if (m) this.setup(m.toLowerCase());
  }

  async remove() {
    if (!(await this.dialog.confirm({ title: `Remove the AI from ${this.ai()?.pi_name}?`, ok: 'Remove', danger: true,
      body: 'Stops Ollama and deletes the downloaded models to free the disk space. You can set it up again any time.' }))) return;
    try { this.jobs.watch(await this.api.aiSetup({ remove: true })); setTimeout(() => this.poll(), 3000); }
    catch (e) { this.toast.show(e); }
  }

  toggle() {
    this.collapsed.update((v) => !v);
    try { localStorage.setItem('assistant-collapsed', this.collapsed() ? '1' : '0'); } catch { /* private mode */ }
  }

  private stored(key: string) { try { return localStorage.getItem(key); } catch { return null; } }
}
