import { Component, OnDestroy, computed, input, output, signal } from '@angular/core';
import { AiRun, blocks } from './ai-run';

/** Shows one streamed answer: a "thinking" line while the Pi loads the model, then the text as it's written. */
@Component({
  selector: 'app-ai-answer',
  templateUrl: './ai-answer.html',
})
export class AiAnswer implements OnDestroy {
  readonly run = input.required<AiRun>();
  readonly title = input('Assistant');
  readonly foot = input('Written by the small model on your Pi. Check commands before you run them.');
  readonly closed = output<void>();
  readonly blocks = computed(() => blocks(this.run().text()));
  readonly now = signal(Date.now());
  readonly waited = computed(() => Math.max(0, Math.round((this.now() - this.run().startedAt()) / 1000)));
  readonly copied = signal(false);
  private timer = setInterval(() => this.now.set(Date.now()), 1000);

  ngOnDestroy() { clearInterval(this.timer); }

  close() { this.run().stop(); this.closed.emit(); }

  async copy(text: string) {
    try { await navigator.clipboard.writeText(text); this.copied.set(true); setTimeout(() => this.copied.set(false), 1500); } catch { /* no clipboard */ }
  }
}
