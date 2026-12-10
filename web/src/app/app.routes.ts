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
  { path: 'login', component: Login, title: 'Laezy Dashboard' },
  { path: 'about', component: Login, title: 'Laezy Dashboard', data: { tour: true } },
  {
    path: 'pi/:id/services', canActivate: [signedIn], title: 'Services · Laezy Dashboard',
    loadComponent: () => import('./services-page/services-page').then((m) => m.ServicesPage),
  },
  {
    path: 'pi/:id/files', canActivate: [signedIn], title: 'Files · Laezy Dashboard',
    loadComponent: () => import('./files-page/files-page').then((m) => m.FilesPage),
  },
  {
    path: 'site/:domain/logs', canActivate: [signedIn], title: 'Logs · Laezy Dashboard',
    loadComponent: () => import('./site-logs/site-logs').then((m) => m.SiteLogs),
  },
  {
    path: 'site/:domain', canActivate: [signedIn], title: 'Website · Laezy Dashboard',
    loadComponent: () => import('./site-page/site-page').then((m) => m.SitePage),
  },
  {
    path: 'settings', canActivate: [signedIn], title: 'Settings · Laezy Dashboard',
    loadComponent: () => import('./settings/settings-page').then((m) => m.SettingsPage),
  },
  {
    path: 'term', canActivate: [signedIn], title: 'Terminal · Laezy Dashboard',
    loadComponent: () => import('./terminal/terminal-page').then((m) => m.TerminalPage),   // xterm.js loads only here
  },
  {
    path: 'frame', title: 'Laezy Dashboard · Frame',          // the wall screen: a frame key, no sign-in
    loadComponent: () => import('./frame/frame-page').then((m) => m.FramePage),
  },
  { path: '**', redirectTo: '' },
];
