import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { Api, errorText } from '../api.service';

@Component({
  selector: 'app-login',
  imports: [FormsModule],
  template: `
    <main class="login">
      <form class="card login-card" (ngSubmit)="submit()">
        <div class="logo"><i></i>Pi Dashboard</div>
        @if (notConfigured()) {
          <p class="note warn">No login has been set up yet. On the web Pi run:<br>
            <code>cd ~/dashboard/server &amp;&amp; .venv/bin/python manage.py setup</code></p>
        }
        <label for="u">Username</label>
        <input id="u" name="username" [(ngModel)]="username" autocomplete="username" required autofocus>
        <label for="p">Password</label>
        <input id="p" name="password" type="password" [(ngModel)]="password" autocomplete="current-password" required>
        <label for="c">Code from your authenticator app</label>
        <input id="c" name="code" [(ngModel)]="code" inputmode="numeric" autocomplete="one-time-code"
               maxlength="7" placeholder="123 456" class="code" required>
        @if (error()) { <p class="note bad">{{ error() }}</p> }
        <button class="btn primary wide" type="submit" [disabled]="busy()">
          @if (busy()) { <span class="spin"></span> } Sign in
        </button>
      </form>
    </main>
  `,
})
export class Login {
  private api = inject(Api);
  private router = inject(Router);
  username = '';
  password = '';
  code = '';
  readonly busy = signal(false);
  readonly error = signal('');
  readonly notConfigured = signal(false);

  constructor() {
    this.api.session().then((s) => {
      if (s.authenticated) this.router.navigate(['/']);
      this.notConfigured.set(!s.login_configured);
    }).catch(() => {});
  }

  async submit() {
    this.busy.set(true);
    this.error.set('');
    try {
      await this.api.login(this.username.trim(), this.password, this.code);
      this.password = '';
      await this.router.navigate(['/']);
    } catch (e) {
      this.error.set(errorText(e));
      this.code = '';
    } finally {
      this.busy.set(false);
    }
  }
}
