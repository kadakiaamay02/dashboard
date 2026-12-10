import { HttpErrorResponse } from '@angular/common/http';
import { Component, ElementRef, HostListener, inject, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Api, errorText } from '../api.service';
import { getPasskey, passkeyError, passkeysSupported } from '../passkey';

const OWNER_KEY = 'laezy-owner-device';

/** The public page: a tour of what the dashboard does (with made-up examples only; it loads nothing from
 *  the Pis), and the sign-in, which opens by itself on devices that have signed in before. */
@Component({
  selector: 'app-login',
  imports: [FormsModule, RouterLink],
  templateUrl: './login.html',
  styleUrl: './login.css',
})
export class Login {
  private api = inject(Api);
  private router = inject(Router);
  private route = inject(ActivatedRoute);
  private userInput = viewChild<ElementRef<HTMLInputElement>>('user');

  username = '';
  password = '';
  code = '';
  readonly busy = signal(false);
  readonly error = signal('');
  readonly notConfigured = signal(false);
  readonly signedIn = signal(false);
  readonly sheet = signal(false);
  readonly year = new Date().getFullYear();
  /** /about stays a tour even when signed in: that's the address to share. */
  private readonly tour = !!this.route.snapshot.data['tour'];

  constructor() {
    this.api.session().then((s) => {
      this.notConfigured.set(!s.login_configured);
      if (s.authenticated) {
        if (!this.tour) this.router.navigate(['/']);
        this.signedIn.set(true);
        return;
      }
      if (!this.tour && (this.isInstalledApp() || this.isOwnerDevice() || this.route.snapshot.queryParamMap.has('signin'))) {
        this.openSignin();
      }
    }).catch(() => {});
  }

  openSignin() {
    this.sheet.set(true);
    setTimeout(() => this.userInput()?.nativeElement.focus(), 50);
  }

  closeSignin() {
    this.sheet.set(false);
    this.error.set('');
  }

  @HostListener('document:keydown.escape')
  onEscape() { if (this.sheet()) this.closeSignin(); }

  readonly canPasskey = passkeysSupported();

  /** Face ID, fingerprint or the device PIN, instead of password and code. */
  async passkey() {
    this.busy.set(true);
    this.error.set('');
    try {
      const cred = await getPasskey(await this.api.passkeyLoginOptions());
      await this.api.passkeyLogin(cred);
      try { localStorage.setItem(OWNER_KEY, '1'); } catch { /* private mode */ }
      await this.router.navigate(['/']);
    } catch (e) {
      this.error.set(e instanceof HttpErrorResponse ? errorText(e) : passkeyError(e));
    } finally {
      this.busy.set(false);
    }
  }

  async submit() {
    this.busy.set(true);
    this.error.set('');
    try {
      await this.api.login(this.username.trim(), this.password, this.code);
      this.password = '';
      try { localStorage.setItem(OWNER_KEY, '1'); } catch { /* private mode */ }
      await this.router.navigate(['/']);
    } catch (e) {
      this.error.set(errorText(e));
      this.code = '';
    } finally {
      this.busy.set(false);
    }
  }

  private isInstalledApp() {
    return typeof matchMedia !== 'undefined' && matchMedia('(display-mode: standalone)').matches;
  }
  private isOwnerDevice() {
    try { return localStorage.getItem(OWNER_KEY) === '1'; } catch { return false; }
  }
}
