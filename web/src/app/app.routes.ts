import { HttpErrorResponse } from '@angular/common/http';
import { inject } from '@angular/core';
import { CanActivateFn, Router, Routes } from '@angular/router';
import { Api } from './api.service';
import { Dashboard } from './dashboard/dashboard';
import { Login } from './login/login';

/** Send anyone without a session to the login page. With no connection at all, open the dashboard anyway:
 *  it says it's offline instead of asking you to sign in again. */
const signedIn: CanActivateFn = async () => {
  const router = inject(Router);
  try {
    const s = await inject(Api).session();
    return s.authenticated ? true : router.parseUrl('/login');
  } catch (e) {
    return e instanceof HttpErrorResponse && e.status === 0 ? true : router.parseUrl('/login');
  }
};

export const routes: Routes = [
  { path: '', component: Dashboard, canActivate: [signedIn], title: 'Laezy Dashboard' },
  { path: 'login', component: Login, title: 'Sign in · Laezy Dashboard' },
  { path: '**', redirectTo: '' },
];
