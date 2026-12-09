import { Component, computed, inject } from '@angular/core';
import { Api } from '../api.service';
import { Fixer } from './fixer.service';

/** "Needs attention": problems the dashboard can try to fix, each with a Fix it button. Hidden when all is well. */
@Component({
  selector: 'app-problems',
  template: `
    @if (list().length) {
      <section class="problems" aria-label="Needs attention">
        <div class="problems-h">Needs attention <span class="count">{{ list().length }}</span></div>
        @for (p of list(); track p.id) {
          <div class="problem">
            <span class="dot bad" aria-hidden="true"></span>
            <div class="grow">
              <div>{{ p.title }}</div>
              @if (p.detail) { <div class="faint problem-d">{{ p.detail }}</div> }
            </div>
            <button class="btn small fix-btn" (click)="fixer.open(p)">Fix it</button>
          </div>
        }
      </section>
    }
  `,
})
export class Problems {
  private api = inject(Api);
  protected fixer = inject(Fixer);
  readonly list = computed(() => this.api.state()?.problems ?? []);
}
