import { inject } from '@angular/core';
import { CanActivateFn, Router, Routes } from '@angular/router';
import { Api } from './api.service';
import { Dashboard } from './dashboard/dashboard';
import { Login } from './login/login';

/** Send anyone without a session to the login page. */
const signedIn: CanActivateFn = async () => {
  const router = inject(Router);
  try {
    const s = await inject(Api).session();
    return s.authenticated ? true : router.parseUrl('/login');
  } catch {
    return router.parseUrl('/login');
  }
};

export const routes: Routes = [
  { path: '', component: Dashboard, canActivate: [signedIn], title: 'Pi Dashboard' },
  { path: 'login', component: Login, title: 'Sign in · Pi Dashboard' },
  { path: '**', redirectTo: '' },
];
