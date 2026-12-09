import { Component, OnDestroy, OnInit, computed, inject, signal, viewChild } from '@angular/core';
import { HttpErrorResponse } from '@angular/common/http';
import { Router } from '@angular/router';
import { AddSite } from '../add-site/add-site';
import { Assistant } from '../assistant/assistant';
import { Problems } from '../fix/problems';
import { Api } from '../api.service';
import { Console } from '../console/console';
import { Jobs } from '../jobs.service';
import { EditPi } from '../edit-pi/edit-pi';
import { ago } from '../format';
import { Pi } from '../models';
import { PiCard } from '../pi-card/pi-card';
import { SitesTable } from '../sites-table/sites-table';
import { Toast } from '../toast.service';

@Component({
  selector: 'app-dashboard',
  imports: [PiCard, SitesTable, Console, AddSite, EditPi, Assistant, Problems],
  templateUrl: './dashboard.html',
})
export class Dashboard implements OnInit, OnDestroy {
  protected api = inject(Api);
  protected toast = inject(Toast);
  protected jobs = inject(Jobs);
  private router = inject(Router);
  private timer?: ReturnType<typeof setInterval>;

  private addSite = viewChild.required(AddSite);
  private editPi = viewChild.required(EditPi);

  readonly refreshing = signal(false);
  readonly offline = signal(false);
  readonly now = signal(Date.now());
  readonly state = this.api.state;
  readonly checked = computed(() => {
    this.now();
    const r = this.state()?.status.refreshed;
    return r ? `checked ${ago(r)}` : 'checking…';
  });
  readonly busyTargets = computed(() => new Set((this.state()?.jobs ?? []).filter((j) => j.running).map((j) => j.target)));

  /** Coming back to the app (phone unlocked, tab switched): refresh right away instead of showing stale numbers. */
  private onVisible = () => { if (document.visibilityState === 'visible') { this.now.set(Date.now()); this.load(); } };

  ngOnInit() {
    this.load();
    this.timer = setInterval(() => { this.now.set(Date.now()); this.load(); }, 10_000);
    document.addEventListener('visibilitychange', this.onVisible);
  }
  ngOnDestroy() {
    clearInterval(this.timer);
    document.removeEventListener('visibilitychange', this.onVisible);
  }

  async load() {
    try {
      await this.api.load();
      this.offline.set(false);
    } catch (e) {
      // status 0 = no connection (phone offline, or the Pi/API is down); 401 is handled by the interceptor
      this.offline.set(e instanceof HttpErrorResponse && e.status === 0);
    }
  }

  async refresh() {
    this.refreshing.set(true);
    try { await this.api.refresh(); await this.api.load(); } catch (e) { this.toast.show(e); }
    this.refreshing.set(false);
  }

  openAddSite() { this.addSite().open(); }
  openEdit(pi: Pi) { this.editPi().open(pi); }
  openAddPi() { this.editPi().openNew(); }

  async logout() {
    await this.api.logout().catch(() => {});
    this.router.navigate(['/login']);
  }
}
