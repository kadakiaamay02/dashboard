import { Component, computed, inject, signal } from '@angular/core';
import { SwPush } from '@angular/service-worker';
import { Api, errorText } from '../api.service';
import { PushInfo } from '../models';
import { Toast } from '../toast.service';

/** Phone notifications: turn them on for this device, pick what's worth one, send a test. */
@Component({
  selector: 'app-notify-settings',
  templateUrl: './notify-settings.html',
})
export class NotifySettings {
  private api = inject(Api);
  private toast = inject(Toast);
  private sw = inject(SwPush);
  readonly info = signal<PushInfo | null>(null);
  readonly busy = signal(false);
  readonly mine = signal<string | null>(null);         // this device's endpoint, when subscribed

  /** Why this browser can't, if it can't. iPhones only allow it from the app on the Home Screen. */
  readonly blocker = computed(() => {
    const ios = /iPhone|iPad|iPod/.test(navigator.userAgent);
    const installed = matchMedia('(display-mode: standalone)').matches || (navigator as { standalone?: boolean }).standalone;
    if (ios && !installed) return 'On an iPhone, add the dashboard to your Home Screen first (Share › Add to Home Screen), then turn notifications on from there.';
    if (!this.sw.isEnabled || !('PushManager' in window)) return 'This browser can’t receive notifications from the dashboard.';
    if (typeof Notification !== 'undefined' && Notification.permission === 'denied')
      return 'Notifications are blocked for this site. Allow them in the browser’s site settings, then come back.';
    return null;
  });
  readonly events = computed(() => this.info()?.events ?? []);

  constructor() {
    this.load();
    this.sw.subscription.subscribe((s) => this.mine.set(s?.endpoint ?? null));
  }

  async load() {
    try { this.info.set(await this.api.pushInfo()); } catch (e) { this.toast.show(errorText(e)); }
  }

  onHere() { const m = this.mine(); return !!m && !!this.info()?.devices.some((d) => d.endpoint === m); }

  async turnOn() {
    const i = this.info();
    if (!i) return;
    this.busy.set(true);
    try {
      const sub = await this.sw.requestSubscription({ serverPublicKey: i.public_key });
      this.info.set(await this.api.pushSubscribe(sub.toJSON(), deviceName()));
      this.mine.set(sub.endpoint);
      this.toast.show('Notifications are on for this device');
    } catch (e) {
      this.toast.show(Notification.permission === 'denied' ? 'Notifications were blocked. Allow them in the browser’s site settings.'
        : `Couldn’t turn them on: ${errorText(e)}`);
    }
    this.busy.set(false);
  }

  async turnOff(endpoint?: string) {
    this.busy.set(true);
    try {
      const ep = endpoint ?? this.mine();
      if (!endpoint) await this.sw.unsubscribe().catch(() => undefined);
      if (ep) this.info.set(await this.api.pushUnsubscribe(ep));
    } catch (e) { this.toast.show(errorText(e)); }
    this.busy.set(false);
  }

  async setEvent(key: string, on: boolean) {
    try { this.info.set(await this.api.pushEvents(key, on)); } catch (e) { this.toast.show(errorText(e)); }
  }

  async test() {
    this.busy.set(true);
    try { const r = await this.api.pushTest(); this.toast.show(`Sent to ${r.sent} device${r.sent === 1 ? '' : 's'}`); }
    catch (e) { this.toast.show(errorText(e)); }
    this.busy.set(false);
  }

  since(t: number) { return new Date(t * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }); }
}

/** A name for this device in the list: "Chrome on Android", "Safari on iPhone"… */
function deviceName() {
  const ua = navigator.userAgent;
  const os = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android' : /Windows/.test(ua) ? 'Windows'
    : /Mac OS X/.test(ua) ? 'Mac' : /Linux/.test(ua) ? 'Linux' : 'this device';
  const br = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /CriOS|Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : 'Browser';
  const app = matchMedia('(display-mode: standalone)').matches ? 'App' : br;
  return `${app} on ${os}`;
}
