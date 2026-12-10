import { Injectable, inject, signal } from '@angular/core';
import { Api, errorText } from '../api.service';
import { Jobs } from '../jobs.service';
import { FixSuggestion, Problem } from '../models';

export type FixState = 'looking' | 'ready' | 'error' | 'applying';

/** "Fix it": look into a problem (server-sent events), show the suggestion, run it only when approved. */
@Injectable({ providedIn: 'root' })
export class Fixer {
  private api = inject(Api);
  private jobs = inject(Jobs);

  readonly problem = signal<Problem | null>(null);
  readonly state = signal<FixState>('looking');
  readonly step = signal('');
  readonly result = signal<FixSuggestion | null>(null);
  readonly error = signal('');
  readonly chosen = signal<string | null>(null);
  private ctrl?: AbortController;

  async open(p: Problem) {
    this.ctrl?.abort();
    const ctrl = new AbortController();
    this.ctrl = ctrl;
    this.problem.set(p);
    this.state.set('looking');
    this.step.set('Starting');
    this.result.set(null);
    this.error.set('');
    this.chosen.set(null);
    try {
      const res = await fetch('/api/fix/diagnose', {
        method: 'POST', credentials: 'include', signal: ctrl.signal, body: JSON.stringify({ problem: p.id }),
        headers: { 'Content-Type': 'application/json', 'X-Dashboard': '1', 'ngsw-bypass': 'true' },
      });
      if (!res.ok || !res.body) {
        const j = await res.json().catch(() => null);
        return this.fail(res.status === 401 ? 'You were signed out. Reload the page.' : j?.error || `${res.status} ${res.statusText}`);
      }
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i: number;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          this.handle(buf.slice(0, i));
          buf = buf.slice(i + 2);
        }
      }
      if (this.state() === 'looking') this.fail('The answer was cut off. Try again.');
    } catch {
      if (!ctrl.signal.aborted) this.fail('Lost the connection to the dashboard.');
    }
  }

  close() { this.ctrl?.abort(); this.problem.set(null); }

  /** Runs the chosen fix. The page sends only which one; the server has the commands. */
  async apply() {
    const r = this.result(), fix = this.chosen();
    if (!r || !fix) return;
    this.state.set('applying');
    try {
      this.jobs.watch(await this.api.applyFix(r.id, fix));
      this.close();
    } catch (e) {
      this.fail(errorText(e));
    }
  }

  private fail(msg: string) { this.error.set(msg); this.state.set('error'); }

  private handle(block: string) {
    let ev = 'message', data = '';
    for (const line of block.split('\n')) {
      if (line.startsWith('event:')) ev = line.slice(6).trim();
      else if (line.startsWith('data:')) data += line.slice(5);
    }
    if (!data) return;
    const d = JSON.parse(data);
    if (ev === 'step') this.step.set(d.text);
    else if (ev === 'error') this.fail(d.error);
    else if (ev === 'result') {
      const p = this.problem();
      if (p && d.problem?.title) this.problem.set({ ...p, ...d.problem });   // the server's own title for it
      this.result.set(d);
      this.chosen.set(d.pick);
      this.state.set('ready');
    }
  }
}
