import { Component, ElementRef, effect, inject, viewChild } from '@angular/core';
import { Api } from '../api.service';
import { ago } from '../format';
import { Jobs } from '../jobs.service';

@Component({
  selector: 'app-console',
  templateUrl: './console.html',
})
export class Console {
  protected jobs = inject(Jobs);
  protected api = inject(Api);
  protected readonly ago = ago;
  private out = viewChild<ElementRef<HTMLPreElement>>('out');

  constructor() {
    // Keep following the output while you're at the bottom; stay put if you scrolled up to read.
    effect(() => {
      this.jobs.lines();
      const el = this.out()?.nativeElement;
      if (!el) return;
      const stick = el.scrollTop + el.clientHeight >= el.scrollHeight - 40;
      if (stick) queueMicrotask(() => (el.scrollTop = el.scrollHeight));
    });
  }

  toggle() { this.jobs.open.update((v) => !v); }
}
