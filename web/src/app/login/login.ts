import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { Api, errorText } from '../api.service';

@Component({
  selector: 'app-login',
  imports: [FormsModule],
  templateUrl: './login.html',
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
