import { Component, ElementRef, effect, inject, signal, viewChild } from '@angular/core';
import { AiAnswer } from '../ai-answer/ai-answer';
import { AiRun } from '../ai-answer/ai-run';
import { Api } from '../api.service';
import { ago } from '../format';
import { Jobs } from '../jobs.service';

@Component({
  selector: 'app-console',
  imports: [AiAnswer],
  templateUrl: './console.html',
})
export class Console {
  protected jobs = inject(Jobs);
  protected api = inject(Api);
  protected readonly ago = ago;
  private out = viewChild<ElementRef<HTMLPreElement>>('out');

  constructor() {
    // Keep following the output while you're at the bottom; stay put if you scrolled up to read.
    if (!this.api.ai()) this.api.loadAi().catch(() => {});
    effect(() => {
      this.jobs.lines();
      const el = this.out()?.nativeElement;
      if (!el) return;
      const stick = el.scrollTop + el.clientHeight >= el.scrollHeight - 40;
      if (stick) queueMicrotask(() => (el.scrollTop = el.scrollHeight));
    });
  }

  toggle() { this.jobs.open.update((v) => !v); }

  // ------------------------------------------------------------------ AI explanation of the job shown
  readonly ai = new AiRun();
  readonly explainedJob = signal<string | null>(null);

  explain(ev: Event) {
    ev.stopPropagation();
    const id = this.jobs.current()?.id;
    if (!id) return;
    this.jobs.open.set(true);
    this.explainedJob.set(id);
    this.ai.start('/api/ai/explain', { kind: 'job', id });
  }
  closeExplain() { this.ai.reset(); this.explainedJob.set(null); }
}
