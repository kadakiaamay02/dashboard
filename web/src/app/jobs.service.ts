import { Injectable, NgZone, inject, signal } from '@angular/core';
import { Api } from './api.service';
import { JobSummary } from './models';

export type LineKind = 'ok' | 'bad' | 'warn' | 'step' | 'cmd' | '';
export interface Line { text: string; kind: LineKind; }

function classify(l: string): LineKind {
  if (/^\s*✓/.test(l)) return 'ok';
  if (/^\s*✗|error|fatal/i.test(l)) return 'bad';
  if (/^\s*!/.test(l)) return 'warn';
  if (/^==>/.test(l)) return 'step';
  if (/^\$ /.test(l)) return 'cmd';
  return '';
}

/** Follows one job's output live (server-sent events) for the console panel. */
@Injectable({ providedIn: 'root' })
export class Jobs {
  private api = inject(Api);
  private zone = inject(NgZone);
  private es?: EventSource;

  readonly current = signal<JobSummary | null>(null);
  readonly lines = signal<Line[]>([]);
  readonly open = signal(false);

  watch(job: Partial<JobSummary> & { id: string }) {
    this.es?.close();
    this.current.set({ title: 'Starting…', target: '', rc: null, started: Date.now() / 1000, finished: null, running: true, ...job });
    this.lines.set([]);
    this.open.set(true);
    const es = new EventSource(`/api/jobs/${job.id}/stream?ngsw-bypass=true`, { withCredentials: true });
    this.es = es;
    es.onmessage = (e) => this.zone.run(() => {
      const text = JSON.parse(e.data) as string;
      this.lines.update((ls) => [...ls, { text, kind: classify(text) }]);
    });
    es.addEventListener('done', (e) => this.zone.run(() => {
      es.close();
      this.current.set(JSON.parse((e as MessageEvent).data));
      this.api.load().catch(() => {});
    }));
    es.onerror = () => this.zone.run(() => {
      es.close();
      const cur = this.current();
      if (cur?.running) {
        this.lines.update((ls) => [...ls, { text: '! Lost the connection to the dashboard (it may be restarting after its own deploy). Reload the page in a moment.', kind: 'warn' }]);
      }
    });
  }
}
