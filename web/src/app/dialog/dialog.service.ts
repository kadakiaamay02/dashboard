import { Injectable, signal } from '@angular/core';

/** What a popup asks. Paragraphs in `body` are separated by a blank line. */
export interface Ask {
  title: string;
  body?: string;
  /** A command or path, shown in monospace. */
  code?: string;
  /** Shown in amber above the buttons: what could go wrong. */
  warn?: string;
  /** The button that goes ahead. Name it after what it does: "Deploy", "Delete". Default "OK". */
  ok?: string;
  cancel?: string;
  /** A red button, and Cancel gets the focus so Enter doesn't do it by accident. */
  danger?: boolean;
}

export interface AskText extends Ask {
  label?: string;
  value?: string;
  placeholder?: string;
  mono?: boolean;
  /** The button stays off until this is typed (case and spaces at the ends don't matter). */
  mustType?: string;
  /** Returns what's wrong with the text, or null when it's fine. */
  check?: (v: string) => string | null;
}

export interface Open extends AskText {
  kind: 'confirm' | 'prompt' | 'alert';
  done: (v: string | boolean | null) => void;
}

/** The dashboard's own popups, in place of the browser's confirm(), prompt() and alert(). One at a time. */
@Injectable({ providedIn: 'root' })
export class Dialog {
  readonly open = signal<Open | null>(null);
  private queue: Open[] = [];

  confirm(a: Ask): Promise<boolean> {
    return new Promise((r) => this.push({ ...a, kind: 'confirm', done: (v) => r(v === true) }));
  }
  prompt(a: AskText): Promise<string | null> {
    return new Promise((r) => this.push({ ...a, kind: 'prompt', done: (v) => r(typeof v === 'string' ? v : null) }));
  }
  alert(a: Ask): Promise<void> {
    return new Promise((r) => this.push({ ok: 'OK', ...a, kind: 'alert', done: () => r() }));
  }

  /** Called by the popup when it closes. */
  close(v: string | boolean | null) {
    const cur = this.open();
    if (!cur) return;
    this.open.set(null);
    cur.done(v);
    const next = this.queue.shift();
    if (next) setTimeout(() => this.open.set(next));
  }

  private push(o: Open) {
    if (this.open()) this.queue.push(o);
    else this.open.set(o);
  }
}
