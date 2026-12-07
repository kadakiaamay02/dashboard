import { Injectable, signal } from '@angular/core';
import { errorText } from './api.service';

@Injectable({ providedIn: 'root' })
export class Toast {
  readonly message = signal<string | null>(null);
  private timer?: ReturnType<typeof setTimeout>;

  show(e: unknown) {
    this.message.set(typeof e === 'string' ? e : errorText(e));
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.message.set(null), 6000);
  }
}
