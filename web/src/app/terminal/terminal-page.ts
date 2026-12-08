import { Component, ElementRef, OnDestroy, OnInit, computed, inject, signal, viewChild } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { FitAddon } from '@xterm/addon-fit';
import { WebLinksAddon } from '@xterm/addon-web-links';
import { Terminal } from '@xterm/xterm';
import { Api, errorText } from '../api.service';

interface SessionInfo { id: string; title: string; target: string; interactive: boolean; running: boolean; exit_code: number | null; }

/**
 * A live terminal: an interactive shell on a Pi (?pi=id), or a read-only live log
 * (?pi=id&service=name for a systemd service, ?pi=id&file=/path for a log file).
 * Reloading the page reattaches to the same session, with its scrollback.
 */
@Component({
  selector: 'app-terminal-page',
  imports: [RouterLink],
  templateUrl: './terminal-page.html',
})
export class TerminalPage implements OnInit, OnDestroy {
  private api = inject(Api);
  private route = inject(ActivatedRoute);
  private router = inject(Router);
  private host = viewChild.required<ElementRef<HTMLDivElement>>('term');

  readonly info = signal<SessionInfo | null>(null);
  readonly state = signal<'connecting' | 'live' | 'ended' | 'error'>('connecting');
  readonly error = signal('');
  readonly ctrl = signal(false);
  readonly piName = computed(() => this.api.state()?.config.pis.find((p) => p.id === this.piId)?.name ?? this.piId);
  readonly touch = typeof window !== 'undefined' && matchMedia('(pointer: coarse)').matches;

  piId = '';
  private term?: Terminal;
  private fit = new FitAddon();
  private es?: EventSource;
  private seq = 0;
  private sid = '';
  private storeKey = '';
  private queue = '';
  private sending = Promise.resolve();
  private flushTimer?: ReturnType<typeof setTimeout>;
  private resizeObs?: ResizeObserver;
  private resizeTimer?: ReturnType<typeof setTimeout>;
  private fontSize = Number(localStorage.getItem('term-font') || (this.touch ? 12 : 14));

  async ngOnInit() {
    const q = this.route.snapshot.queryParamMap;
    this.piId = q.get('pi') ?? '';
    this.storeKey = `term:${location.search}`;
    this.term = new Terminal({
      fontFamily: 'ui-monospace, "Cascadia Code", "JetBrains Mono", Consolas, monospace',
      fontSize: this.fontSize,
      cursorBlink: true,
      scrollback: 5000,
      convertEol: false,
      theme: { background: '#0a0c10', foreground: '#d7dbe5', cursor: '#25d07c', selectionBackground: '#2a3a55',
               black: '#1b1f2a', brightBlack: '#5b6275', red: '#ff5d6c', green: '#25d07c', yellow: '#f5b83d',
               blue: '#6aa8ff', magenta: '#c792ea', cyan: '#5fd7d7', white: '#d7dbe5', brightWhite: '#ffffff' },
    });
    this.term.loadAddon(this.fit);
    this.term.loadAddon(new WebLinksAddon());
    this.term.open(this.host().nativeElement);
    this.fitNow();
    this.term.onData((d) => this.send(d));
    this.resizeObs = new ResizeObserver(() => this.fitNow());
    this.resizeObs.observe(this.host().nativeElement);
    if (!this.api.state()) this.api.load().catch(() => {});
    await this.attach();
  }

  ngOnDestroy() {
    this.es?.close();
    this.resizeObs?.disconnect();
    this.term?.dispose();
  }

  /** Reattach to this tab's session if it is still running, otherwise open a new one. */
  private async attach() {
    const saved = sessionStorage.getItem(this.storeKey);
    if (saved) {
      try {
        const s = await this.api.termInfo(saved);
        if (s.running) return this.connect(s, true);
      } catch { /* gone: open a fresh one */ }
    }
    await this.openNew();
  }

  async openNew() {
    const q = this.route.snapshot.queryParamMap;
    this.state.set('connecting');
    this.error.set('');
    try {
      let s: SessionInfo;
      if (q.get('service')) s = await this.api.follow(this.piId, { kind: 'service', name: q.get('service')! });
      else if (q.get('file')) s = await this.api.follow(this.piId, { kind: 'file', path: q.get('file')! });
      else s = await this.api.openTerminal(this.piId);
      this.term?.reset();
      this.seq = 0;
      sessionStorage.setItem(this.storeKey, s.id);
      this.connect(s, false);
    } catch (e) {
      this.state.set('error');
      this.error.set(errorText(e));
    }
  }

  private connect(s: SessionInfo, reattach: boolean) {
    this.info.set(s);
    this.sid = s.id;
    if (reattach) { this.term?.reset(); this.seq = 0; }
    this.listen();
    this.sendSize();
    if (s.interactive) this.term?.focus();
  }

  private listen() {
    this.es?.close();
    const es = new EventSource(`/api/term/${this.sid}/stream?after=${this.seq}&ngsw-bypass=true`, { withCredentials: true });
    this.es = es;
    es.onopen = () => this.state.set('live');
    es.onmessage = (e) => {
      const { s, t } = JSON.parse(e.data) as { s: number; t: string };
      if (s <= this.seq) return;
      this.seq = s;
      this.term?.write(t);
    };
    es.addEventListener('exit', (e) => {
      es.close();
      const code = JSON.parse((e as MessageEvent).data).code;
      this.state.set('ended');
      this.term?.write(`\r\n\x1b[90m[${this.info()?.interactive ? 'session ended' : 'stopped'}${code ? `, exit code ${code}` : ''}]\x1b[0m\r\n`);
      sessionStorage.removeItem(this.storeKey);
    });
    es.onerror = () => {
      es.close();
      if (this.state() === 'ended') return;
      this.state.set('connecting');
      // the dashboard restarted or the network blipped: try to pick up where we left off
      setTimeout(async () => {
        try {
          const s = await this.api.termInfo(this.sid);
          if (s.running || this.seq === 0) this.listen();
          else this.state.set('ended');
        } catch {
          this.state.set('ended');
          this.term?.write('\r\n\x1b[90m[disconnected: the dashboard restarted or the session closed]\x1b[0m\r\n');
          sessionStorage.removeItem(this.storeKey);
        }
      }, 2000);
    };
  }

  // ------------------------------------------------------------------ keyboard
  private send(data: string) {
    if (!this.info()?.interactive || this.state() !== 'live') return;
    if (this.ctrl() && data.length === 1) {
      const c = data.toUpperCase().charCodeAt(0);
      if (c >= 64 && c <= 95) data = String.fromCharCode(c - 64);      // Ctrl+letter from the phone key bar
      this.ctrl.set(false);
    }
    this.queue += data;
    clearTimeout(this.flushTimer);
    this.flushTimer = setTimeout(() => this.flush(), 12);   // batch fast typing / pastes into one request
  }

  private flush() {
    const data = this.queue;
    this.queue = '';
    if (!data) return;
    const sid = this.sid;
    this.sending = this.sending.then(() => this.api.termInput(sid, data)).then(() => {}, () => {});
  }

  key(seq: string) {
    if (seq === 'ctrl') { this.ctrl.update((v) => !v); this.term?.focus(); return; }
    this.send(seq);
    this.term?.focus();
  }

  // ------------------------------------------------------------------ size + font
  private fitNow() {
    try { this.fit.fit(); } catch { return; }
    clearTimeout(this.resizeTimer);
    this.resizeTimer = setTimeout(() => this.sendSize(), 150);
  }

  private sendSize() {
    if (this.sid && this.term) this.api.termResize(this.sid, this.term.cols, this.term.rows).catch(() => {});
  }

  zoom(delta: number) {
    this.fontSize = Math.max(9, Math.min(22, this.fontSize + delta));
    localStorage.setItem('term-font', String(this.fontSize));
    if (this.term) this.term.options.fontSize = this.fontSize;
    this.fitNow();
  }

  async closeSession() {
    if (this.sid) await this.api.termClose(this.sid).catch(() => {});
    sessionStorage.removeItem(this.storeKey);
    this.router.navigate(['/']);
  }
}
