import { HttpClient, HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { inject, Injectable, signal } from '@angular/core';
import { Router } from '@angular/router';
import { firstValueFrom } from 'rxjs';
import { catchError, throwError } from 'rxjs';
import { AddSiteRequest, JobSummary, Pi, SessionInfo, State } from './models';

/** Every request carries the header the server requires for changes, and skips the service worker so
 *  Pi data is always live (never served from the offline cache). A 401 sends you to the login page. */
export const apiInterceptor: HttpInterceptorFn = (req, next) => {
  const router = inject(Router);
  return next(req.clone({ setHeaders: { 'X-Dashboard': '1', 'ngsw-bypass': 'true' }, withCredentials: true })).pipe(
    catchError((err: HttpErrorResponse) => {
      if (err.status === 401 && !req.url.endsWith('/api/login')) {
        router.navigate(['/login']);
      }
      return throwError(() => err);
    }),
  );
};

export function errorText(e: unknown): string {
  if (e instanceof HttpErrorResponse) {
    if (e.status === 0) return 'Can’t reach the dashboard server.';
    return e.error?.error || `${e.status} ${e.statusText}`;
  }
  return String(e);
}

@Injectable({ providedIn: 'root' })
export class Api {
  private http = inject(HttpClient);

  /** The latest snapshot from the server, refreshed by the dashboard page. */
  readonly state = signal<State | null>(null);

  session() { return firstValueFrom(this.http.get<SessionInfo>('/api/session')); }
  login(username: string, password: string, code: string) {
    return firstValueFrom(this.http.post<SessionInfo>('/api/login', { username, password, code }));
  }
  logout() { return firstValueFrom(this.http.post('/api/logout', {})); }

  async load() {
    const s = await firstValueFrom(this.http.get<State>('/api/state'));
    this.state.set(s);
    return s;
  }
  refresh() { return firstValueFrom(this.http.post('/api/refresh', {})); }

  deployPi(id: string) { return this.job(`/api/pis/${id}/deploy`, {}); }
  service(id: string, service: string, action: 'restart' | 'logs') {
    return this.job(`/api/pis/${id}/service`, { service, action });
  }
  command(id: string, which: string) { return this.job(`/api/pis/${id}/command`, { which }); }
  editPi(id: string, changes: Partial<Pi>) { return firstValueFrom(this.http.put(`/api/pis/${id}`, changes)); }
  addPi(pi: Partial<Pi>) { return firstValueFrom(this.http.post<{ ok: boolean; pi: Pi }>('/api/pis', pi)); }
  removePi(id: string) { return firstValueFrom(this.http.delete(`/api/pis/${id}`)); }
  sshKey() { return firstValueFrom(this.http.get<{ key: string }>('/api/ssh-key')); }
  testPi(host: string, user: string, port: string) {
    return firstValueFrom(this.http.post<{ ok: boolean; message: string }>('/api/pis/test', { host, user, port }));
  }

  addSite(req: AddSiteRequest) { return firstValueFrom(this.http.post<Partial<JobSummary> & { ok?: boolean }>('/api/sites', req)); }
  deploySite(domain: string) { return this.job(`/api/sites/${domain}/deploy`, {}); }
  getHttps(domain: string) { return this.job(`/api/sites/${domain}/https`, {}); }
  removeSite(domain: string) { return firstValueFrom(this.http.delete(`/api/sites/${domain}`)); }

  private job(url: string, body: object) { return firstValueFrom(this.http.post<JobSummary>(url, body)); }
}
