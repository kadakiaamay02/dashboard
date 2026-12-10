import { Component, computed, input } from '@angular/core';
import { UptimeItem } from '../models';

/** 30 small bars, one per day: green all up, amber some downtime, red more than 1% down, grey no checks.
 *  The colour never stands alone: each bar's label says the figure, and the overall % sits beside it. */
@Component({
  selector: 'app-uptime-strip',
  template: `
    @if (item(); as it) {
      <span class="ut" [class.big]="big()" role="img" [attr.aria-label]="label()">
        <span class="ut-bars" aria-hidden="true">
          @for (d of it.daily; track d.day) {
            <i [class]="cls(d.up_pct)" [title]="tip(d)"></i>
          }
        </span>
        <span class="ut-pct" [class]="cls(it.up_pct)">{{ pct(it.up_pct) }}</span>
      </span>
    }
  `,
})
export class UptimeStrip {
  readonly item = input<UptimeItem | null | undefined>(null);
  readonly big = input(false);

  readonly label = computed(() => {
    const it = this.item();
    if (!it || it.up_pct == null) return 'No uptime history yet';
    const bad = it.daily.filter((d) => d.up_pct != null && d.up_pct < 100).length;
    return `${this.pct(it.up_pct)} up over ${it.daily.length} days` + (bad ? `, with downtime on ${bad} of them` : ', no downtime');
  });

  cls(p: number | null) { return p == null ? 'none' : p >= 99.9 ? 'ok' : p >= 99 ? 'warn' : 'bad'; }
  pct(p: number | null) {
    if (p == null) return '–';
    return p === 100 ? '100%' : `${p.toFixed(p >= 99 ? 2 : 1)}%`;
  }
  tip(d: { day: string; up_pct: number | null; checks: number; ms: number | null }) {
    const day = new Date(d.day + 'T12:00').toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
    if (d.up_pct == null) return `${day}: no checks`;
    const down = Math.round(((100 - d.up_pct) / 100) * d.checks * 0.5);   // checks are 30 s apart
    return `${day}: ${this.pct(d.up_pct)} up` + (down ? ` (about ${down} min down)` : '') + (d.ms ? ` · ${d.ms} ms average` : '');
  }
}
