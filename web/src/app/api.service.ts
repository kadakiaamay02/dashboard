import { HttpClient, HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { inject, Injectable, signal } from '@angular/core';
import { Router } from '@angular/router';
import { firstValueFrom } from 'rxjs';
import { catchError, throwError } from 'rxjs';
import { AccountInfo, AddSiteRequest, AiStatus, AutoDeployInfo, BackupInfo, FrameInfo, Digest, PrintLog, PushInfo, UsbDrive, UptimeItem, UptimeSeries, FileBackup, LogResult, FileEntry, FileList, FileRead, JobSummary, Pi, ServiceInfo, SessionInfo, SiteAction, SiteInfo, State, TermSession } from './models';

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
  /** The local AI on the web Pi: null until first checked. */
  readonly ai = signal<AiStatus | null>(null);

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
  listServices(id: string) {
    return firstValueFrom(this.http.post<{ services: ServiceInfo[] }>(`/api/pis/${id}/services/list`, {})).then((r) => r.services);
  }
  service(id: string, service: string, action: 'start' | 'stop' | 'restart' | 'enable' | 'disable' | 'logs') {
    return this.job(`/api/pis/${id}/service`, { service, action });
  }
  upgrade(id: string) { return this.job(`/api/pis/${id}/upgrade`, {}); }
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
  logQuery(domain: string, body: { kind: string; from: number; to: number; q: string; offset?: number; limit?: number; buckets?: number }) {
    return firstValueFrom(this.http.post<LogResult>(`/api/sites/${domain}/logs/query`, body));
  }
  siteInfo(domain: string, fetch = false) { return firstValueFrom(this.http.post<SiteInfo>(`/api/sites/${domain}/info`, { fetch })); }
  siteAction(domain: string, action: SiteAction, extra: { release?: string; confirm?: string } = {}) {
    return this.job(`/api/sites/${domain}/action`, { action, ...extra });
  }

  // AI (a model running on the web Pi; see server/ai.py)
  async loadAi() {
    const s = await firstValueFrom(this.http.get<AiStatus>('/api/ai/status'));
    this.ai.set(s);
    return s;
  }
  aiSetup(body: { model?: string; remove?: boolean }) { return this.job('/api/ai/setup', body); }
  digest() { return firstValueFrom(this.http.get<{ latest: Digest | null; writing: string | null; error: string | null; printed: PrintLog | null }>('/api/ai/digest')); }
  /** 30 days of history for every site, Pi and the API; refreshed by whoever shows it, at most every few minutes. */
  readonly uptime = signal<Record<string, UptimeItem> | null>(null);
  private uptimeAt = 0;
  async loadUptime(force = false) {
    if (!force && Date.now() - this.uptimeAt < 120_000) return;
    this.uptimeAt = Date.now();
    try { this.uptime.set((await firstValueFrom(this.http.get<{ items: Record<string, UptimeItem> }>('/api/uptime'))).items); }
    catch { this.uptimeAt = 0; }
  }
  uptimeSeries(key: string, hours: number) {
    return firstValueFrom(this.http.get<UptimeSeries>('/api/uptime/series', { params: { key, hours } }));
  }
  account() { return firstValueFrom(this.http.get<AccountInfo>('/api/account')); }
  passkeyRegisterOptions() { return firstValueFrom(this.http.post<Record<string, unknown>>('/api/passkeys/register/options', {})); }
  passkeyRegister(credential: unknown, name: string) {
    return firstValueFrom(this.http.post<AccountInfo>('/api/passkeys/register/verify', { credential, name }));
  }
  passkeyDelete(id: string) { return firstValueFrom(this.http.post<AccountInfo>('/api/passkeys/delete', { id })); }
  passkeyLoginOptions() { return firstValueFrom(this.http.post<Record<string, unknown>>('/api/login/passkey/options', {})); }
  passkeyLogin(credential: unknown) { return firstValueFrom(this.http.post<{ authenticated: boolean }>('/api/login/passkey/verify', { credential })); }
  endSession(id: string) { return firstValueFrom(this.http.post<AccountInfo | { ok: boolean }>('/api/account/sessions/end', { id })); }
  endOtherSessions() { return firstValueFrom(this.http.post<AccountInfo>('/api/account/sessions/end', { others: true })); }
  backupInfo() { return firstValueFrom(this.http.get<BackupInfo>('/api/backups')); }
  backupDrives() { return firstValueFrom(this.http.post<{ drives: UsbDrive[] }>('/api/backups/drives', {})); }
  backupUseDrive(uuid: string) { return firstValueFrom(this.http.post<JobSummary>('/api/backups/drive', { uuid })); }
  backupFormatDrive(path: string) { return firstValueFrom(this.http.post<JobSummary>('/api/backups/drive', { format: true, path })); }
  backupRun(pi?: string) { return firstValueFrom(this.http.post<JobSummary | { ok: boolean }>('/api/backups/run', pi ? { pi } : {})); }
  backupSettings(body: { time?: string; keep?: number; pi?: string; on?: boolean }) {
    return firstValueFrom(this.http.post<BackupInfo>('/api/backups/settings', body));
  }
  pushInfo() { return firstValueFrom(this.http.get<PushInfo>('/api/push')); }
  pushSubscribe(subscription: PushSubscriptionJSON, label: string) {
    return firstValueFrom(this.http.post<PushInfo>('/api/push/subscribe', { subscription, label }));
  }
  pushUnsubscribe(endpoint: string) { return firstValueFrom(this.http.post<PushInfo>('/api/push/unsubscribe', { endpoint })); }
  pushEvents(key: string, on: boolean) { return firstValueFrom(this.http.post<PushInfo>('/api/push/events', { key, on })); }
  pushTest() { return firstValueFrom(this.http.post<{ sent: number }>('/api/push/test', {})); }
  frame() { return firstValueFrom(this.http.get<FrameInfo>('/api/frame/keys')); }
  frameKeyCreate(name: string) { return firstValueFrom(this.http.post<{ key: string; id: string }>('/api/frame/keys', { name })); }
  frameKeyDelete(id: string) { return firstValueFrom(this.http.post<FrameInfo>('/api/frame/keys/delete', { id })); }
  frameNight(enabled: boolean, off = '', on = '') { return firstValueFrom(this.http.post<FrameInfo>('/api/frame/night', { enabled, off, on })); }
  autoDeploy() { return firstValueFrom(this.http.get<AutoDeployInfo>('/api/autodeploy')); }
  autoDeployDiscover() { return firstValueFrom(this.http.post<AutoDeployInfo>('/api/autodeploy/discover', {})); }
  autoDeploySecret(renew = false) { return firstValueFrom(this.http.post<{ secret: string }>('/api/autodeploy/secret', { new: renew })); }
  autoDeployToggle(key: string, on: boolean) { return firstValueFrom(this.http.post('/api/autodeploy/toggle', { key, on })); }
  autoUpdates(pi: string, on: boolean) { return firstValueFrom(this.http.post<JobSummary>(`/api/pis/${pi}/auto-updates`, { on })); }
  applyFix(id: string, fix: string) { return firstValueFrom(this.http.post<JobSummary>('/api/fix/apply', { id, fix })); }
  printDigest() { return firstValueFrom(this.http.post<{ printed: PrintLog }>('/api/ai/digest/print', {})); }
  newDigest() { return firstValueFrom(this.http.post<{ writing: string }>('/api/ai/digest', {})); }

  // files
  files(piId: string, op: 'list', body: { path: string; sudo: boolean }): Promise<FileList>;
  files(piId: string, op: 'read', body: { path: string; sudo: boolean }): Promise<FileRead>;
  files(piId: string, op: 'backups', body: { path: string; sudo: boolean }): Promise<{ path: string; backups: FileBackup[] }>;
  files(piId: string, op: 'write' | 'mkdir' | 'delete' | 'restore', body: object): Promise<FileEntry & { path: string; backup?: string }>;
  files(piId: string, op: string, body: object) { return firstValueFrom(this.http.post<any>(`/api/pis/${piId}/files/${op}`, body)); }
  upload(piId: string, path: string, file: File, sudo: boolean, overwrite: boolean) {
    const form = new FormData();
    form.append('path', path);
    form.append('file', file, file.name);
    if (sudo) form.append('sudo', '1');
    if (overwrite) form.append('overwrite', '1');
    return firstValueFrom(this.http.post(`/api/pis/${piId}/files/upload`, form));
  }

  // live terminals and logs
  openTerminal(piId: string) { return firstValueFrom(this.http.post<TermSession>(`/api/pis/${piId}/terminal`, {})); }
  follow(piId: string, what: { kind: 'service'; name: string } | { kind: 'file'; path: string }) {
    return firstValueFrom(this.http.post<TermSession>(`/api/pis/${piId}/follow`, what));
  }
  termInfo(sid: string) { return firstValueFrom(this.http.get<TermSession>(`/api/term/${sid}`)); }
  termInput(sid: string, data: string) { return firstValueFrom(this.http.post(`/api/term/${sid}/input`, { data })); }
  termResize(sid: string, cols: number, rows: number) { return firstValueFrom(this.http.post(`/api/term/${sid}/resize`, { cols, rows })); }
  termClose(sid: string) { return firstValueFrom(this.http.delete(`/api/term/${sid}`)); }

  private job(url: string, body: object) { return firstValueFrom(this.http.post<JobSummary>(url, body)); }
}
