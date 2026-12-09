import { Component, ElementRef, computed, effect, inject, viewChild } from '@angular/core';
import { Fixer } from './fixer.service';

/** The "Fix it" popup: what's wrong, what the AI suggests, the exact commands, and nothing runs until you say so. */
@Component({
  selector: 'app-fix-dialog',
  templateUrl: './fix-dialog.html',
})
export class FixDialog {
  protected f = inject(Fixer);
  private el = viewChild<ElementRef<HTMLDialogElement>>('dlg');

  readonly fix = computed(() => this.f.result()?.fixes.find((x) => x.id === this.f.chosen()) ?? null);
  readonly others = computed(() => (this.f.result()?.fixes ?? []).filter((x) => x.id !== this.f.result()?.pick));
  readonly picked = computed(() => {
    const r = this.f.result();
    return r?.fixes.find((x) => x.id === r.pick) ?? null;
  });

  constructor() {
    effect(() => {
      const p = this.f.problem(), dlg = this.el()?.nativeElement;
      if (!dlg) return;
      if (p && !dlg.open) dlg.showModal();
      else if (!p && dlg.open) dlg.close();
    });
    // focus the safe choice once there's something to choose
    effect(() => {
      if (this.f.state() !== 'ready') return;
      const danger = this.fix()?.danger;
      setTimeout(() => this.el()?.nativeElement.querySelector<HTMLElement>(danger || !this.fix() ? '.dlg-cancel' : '.dlg-ok')?.focus());
    });
  }

  cancel() { this.f.close(); }
  backdrop(e: MouseEvent) { if (e.target === this.el()?.nativeElement) this.cancel(); }
}
