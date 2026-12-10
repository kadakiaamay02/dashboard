import { Component, inject, signal } from '@angular/core';
import { HttpErrorResponse } from '@angular/common/http';
import { Router } from '@angular/router';
import { Api, errorText } from '../api.service';
import { Dialog } from '../dialog/dialog.service';
import { ago } from '../format';
import { AccountInfo } from '../models';
import { createPasskey, passkeyError, passkeysSupported } from '../passkey';
import { Toast } from '../toast.service';

/** Passkeys, and the devices signed in right now. */
@Component({
  selector: 'app-signin-settings',
  templateUrl: './signin-settings.html',
})
export class SigninSettings {
  private api = inject(Api);
  private toast = inject(Toast);
  private dialog = inject(Dialog);
  private router = inject(Router);
  readonly info = signal<AccountInfo | null>(null);
  readonly busy = signal(false);
  readonly supported = passkeysSupported();
  readonly ago = ago;

  constructor() { this.load(); }

  async load() {
    try { this.info.set(await this.api.account()); } catch (e) { this.toast.show(errorText(e)); }
  }

  async add() {
    const name = await this.dialog.prompt({
      title: 'Add a passkey', label: 'Name it after this device', value: guessDevice(), ok: 'Next',
      body: 'Your device asks for Face ID, a fingerprint or its PIN, then keeps the passkey. After that you can sign in with it, without the password and code.' });
    if (!name) return;
    this.busy.set(true);
    try {
      const cred = await createPasskey(await this.api.passkeyRegisterOptions());
      this.info.set(await this.api.passkeyRegister(cred, name));
      this.toast.show('Passkey added');
    } catch (e) {
      this.toast.show(e instanceof HttpErrorResponse ? errorText(e) : passkeyError(e));
    }
    this.busy.set(false);
  }

  async remove(p: { id: string; name: string }) {
    const ok = await this.dialog.confirm({ title: `Remove the passkey “${p.name}”?`, ok: 'Remove', danger: true,
      body: 'It stops working here right away. Also delete it on the device (in its passwords or passkeys settings) so it isn’t offered any more.' });
    if (!ok) return;
    try { this.info.set(await this.api.passkeyDelete(p.id)); } catch (e) { this.toast.show(errorText(e)); }
  }

  async signOut(s: { id: string; current: boolean; ua: string }) {
    if (!(await this.dialog.confirm({ title: s.current ? 'Sign out here?' : `Sign out ${device(s.ua)}?`, ok: 'Sign out' }))) return;
    try {
      const r = await this.api.endSession(s.id);
      if (s.current || !('sessions' in r)) { this.router.navigate(['/login']); return; }
      this.info.set(r);
    } catch (e) { this.toast.show(errorText(e)); }
  }

  async signOutOthers() {
    const n = (this.info()?.sessions.length ?? 1) - 1;
    const ok = await this.dialog.confirm({ title: `Sign out the other ${n === 1 ? 'device' : n + ' devices'}?`, ok: 'Sign them out', danger: true,
      body: 'Everywhere but here has to sign in again. Do this if a phone or computer is lost, or you signed in somewhere you shouldn’t stay signed in.' });
    if (!ok) return;
    try { this.info.set(await this.api.endOtherSessions()); this.toast.show('Signed out everywhere else'); }
    catch (e) { this.toast.show(errorText(e)); }
  }

  device(ua: string) { return device(ua); }
}

function guessDevice() {
  const ua = navigator.userAgent;
  return /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android phone'
    : /Windows/.test(ua) ? 'Windows PC' : /Mac OS X/.test(ua) ? 'Mac' : 'This device';
}

/** "Chrome on Windows" from a user agent. */
export function device(ua: string) {
  const os = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android' : /Windows/.test(ua) ? 'Windows'
    : /Mac OS X/.test(ua) ? 'Mac' : /Linux/.test(ua) ? 'Linux' : 'unknown device';
  const br = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /CriOS|Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari'
    : /curl|python|HeadlessChrome/i.test(ua) ? 'a script' : 'A browser';
  return `${br} on ${os}`;
}
