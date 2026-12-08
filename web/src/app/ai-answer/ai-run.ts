import { signal } from '@angular/core';

export type AiState = 'idle' | 'waiting' | 'writing' | 'done' | 'error';

/** One streamed answer from the local model (server-sent events over a POST). Stopping closes the
 *  connection, and the server then stops the model so the Pi isn't busy for nothing. */
export class AiRun {
  readonly text = signal('');
  readonly state = signal<AiState>('idle');
  readonly error = signal('');
  readonly extra = signal<any>(null);          // e.g. visitor numbers sent before the answer
  readonly startedAt = signal(0);
  private ctrl?: AbortController;

  get active() { return this.state() === 'waiting' || this.state() === 'writing'; }

  async start(url: string, body: object) {
    this.stop();
    const ctrl = new AbortController();
    this.ctrl = ctrl;
    this.text.set('');
    this.error.set('');
    this.extra.set(null);
    this.state.set('waiting');
    this.startedAt.set(Date.now());
    try {
      const res = await fetch(url, {
        method: 'POST', credentials: 'include', signal: ctrl.signal, body: JSON.stringify(body),
        headers: { 'Content-Type': 'application/json', 'X-Dashboard': '1', 'ngsw-bypass': 'true' },
      });
      if (!res.ok || !res.body) {
        const j = await res.json().catch(() => null);
        this.fail(res.status === 401 ? 'You were signed out. Reload the page.' : j?.error || `${res.status} ${res.statusText}`);
        return;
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
      if (this.active) this.fail('The answer was cut off. Try again.');
    } catch (e) {
      if (ctrl.signal.aborted) { if (this.active) this.state.set(this.text() ? 'done' : 'idle'); return; }
      this.fail('Lost the connection to the dashboard.');
    }
  }

  stop() { this.ctrl?.abort(); }

  reset() { this.stop(); this.state.set('idle'); this.text.set(''); this.error.set(''); this.extra.set(null); }

  private fail(msg: string) { this.error.set(msg); this.state.set('error'); }

  private handle(block: string) {
    let ev = 'message', data = '';
    for (const line of block.split('\n')) {
      if (line.startsWith('event:')) ev = line.slice(6).trim();
      else if (line.startsWith('data:')) data += line.slice(5);
    }
    if (!data) return;
    const d = JSON.parse(data);
    if (ev === 'text') { this.text.update((t) => t + d); this.state.set('writing'); }
    else if (ev === 'stats') this.extra.set(d);
    else if (ev === 'done') { this.text.set(d.text ?? this.text()); this.state.set('done'); }
    else if (ev === 'error') this.fail(d.error);
  }
}

/** Plain text from the model → paragraphs and bullet points with `code` spans. Never HTML. */
export interface Block { li: boolean; parts: { code: boolean; text: string }[] }
export function blocks(text: string): Block[] {
  return text.split('\n').map((l) => l.trimEnd()).filter((l) => l.trim()).map((l) => {
    const m = /^\s*(?:[-*•]|\d+[.)])\s+(.*)$/.exec(l);
    const body = (m ? m[1] : l).replace(/\*\*(.+?)\*\*/g, '$1');      // drop markdown bold
    const parts = body.split('`').map((t, i) => ({ code: i % 2 === 1, text: t })).filter((p) => p.text);
    return { li: !!m, parts };
  });
}
