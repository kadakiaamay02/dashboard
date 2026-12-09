import { Component, ElementRef, computed, effect, inject, signal, viewChild } from '@angular/core';
import { Dialog } from './dialog.service';

@Component({
  selector: 'app-dialog',
  templateUrl: './dialog.html',
})
export class AppDialog {
  protected d = inject(Dialog);
  private el = viewChild<ElementRef<HTMLDialogElement>>('dlg');
  readonly text = signal('');
  readonly touched = signal(false);

  readonly paras = computed(() => (this.d.open()?.body ?? '').split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean));
  /** Why the OK button is off, if it is. */
  readonly problem = computed(() => {
    const o = this.d.open();
    if (!o || o.kind !== 'prompt') return null;
    const v = this.text().trim();
    if (o.mustType != null) return v.toLowerCase() === o.mustType.toLowerCase() ? null : '';
    if (!v) return '';
    return o.check?.(v) ?? null;
  });

  constructor() {
    effect(() => {
      const o = this.d.open(), dlg = this.el()?.nativeElement;
      if (!dlg) return;
      if (o) {
        this.text.set(o.value ?? '');
        this.touched.set(false);
        if (!dlg.open) dlg.showModal();
        // the text box, or Cancel when the action is dangerous, or the action
        setTimeout(() => {
          const f = dlg.querySelector<HTMLElement>(o.kind === 'prompt' ? 'input' : o.danger ? '.dlg-cancel' : '.dlg-ok');
          f?.focus();
          if (f instanceof HTMLInputElement) f.select();
        });
      } else if (dlg.open) {
        dlg.close();
      }
    });
  }

  submit(e: Event) {
    e.preventDefault();
    const o = this.d.open();
    if (!o) return;
    if (o.kind === 'prompt') {
      this.touched.set(true);
      if (this.problem() != null) return;
      this.d.close(this.text().trim());
    } else {
      this.d.close(true);
    }
  }
  cancel() {
    const o = this.d.open();
    this.d.close(o?.kind === 'prompt' ? null : false);
  }
  /** A click on the dimmed backdrop (outside the box) is a cancel. */
  backdrop(e: MouseEvent) {
    if (e.target === this.el()?.nativeElement) this.cancel();
  }
}
