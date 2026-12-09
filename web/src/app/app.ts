import { Component, DestroyRef, inject, signal } from '@angular/core';
import { RouterOutlet } from '@angular/router';
import { SwUpdate } from '@angular/service-worker';
import { Toast } from './toast.service';
import { AppDialog } from './dialog/dialog';
import { FixDialog } from './fix/fix-dialog';

@Component({
  selector: 'app-root',
  imports: [RouterOutlet, AppDialog, FixDialog],
  templateUrl: './app.html',
})
export class App {
  /** True once a newer build (after a deploy) has been downloaded in the background. */
  readonly updateReady = signal(false);
  private sw = inject(SwUpdate);
  protected toast = inject(Toast);

  constructor() {
    if (!this.sw.isEnabled) return;
    const sub = this.sw.versionUpdates.subscribe((e) => {
      if (e.type === 'VERSION_READY') this.updateReady.set(true);
    });
    // Look for a new version when the app comes back to the foreground, and every 15 minutes.
    const check = () => { if (document.visibilityState === 'visible') this.sw.checkForUpdate().catch(() => {}); };
    document.addEventListener('visibilitychange', check);
    const timer = setInterval(check, 15 * 60_000);
    inject(DestroyRef).onDestroy(() => { sub.unsubscribe(); clearInterval(timer); document.removeEventListener('visibilitychange', check); });
  }

  reload() { document.location.reload(); }
}
