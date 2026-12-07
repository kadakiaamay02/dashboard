export interface Link { label: string; url: string; }

export interface Pi {
  id: string;
  name: string;
  role?: string;
  host: string;
  user: string;
  port?: number | null;
  services: string[];
  deploy: string;
  links: Link[];
}

export interface Site {
  domain: string;
  pi: string;
  kind?: string;
  deploy_command?: string;
}

export interface Config {
  domain?: string;
  public_host?: string;
  letsencrypt_email?: string;
  web_pi: string;
  api?: { name: string; url: string; pi: string };
  pis: Pi[];
  sites: Site[];
}

export interface ServiceState { state: string; since: string; }

export interface PiStatus {
  online: boolean;
  error: string | null;
  checked: number;
  hostname?: string;
  model?: string;
  uptime_s?: number | null;
  load?: number[] | null;
  cpus?: number;
  temp_c?: number | null;
  mem_used_pct?: number;
  disk_used_pct?: number;
  throttled?: string | null;
  os?: string;
  updates?: number | null;
  services?: Record<string, ServiceState>;
  webserver?: string | null;
  last_deploy?: string | null;
  ssh_ms?: number;
}

export interface HttpResult { code: number | null; ms: number | null; error: string | null; }

export interface SiteStatus {
  dns: string[];
  dns_ok: boolean;
  https: HttpResult;
  http?: HttpResult;
  cert: { days: number | null; error: string | null };
  up: boolean;
  checked: number;
}

export interface Status {
  pis: Record<string, PiStatus>;
  sites: Record<string, SiteStatus>;
  api: HttpResult | null;
  refreshed: number | null;
  public_ips?: string[];
}

export interface JobSummary {
  id: string;
  title: string;
  target: string;
  rc: number | null;
  started: number;
  finished: number | null;
  running: boolean;
}

export interface State {
  config: Config;
  status: Status;
  jobs: JobSummary[];
  user: string;
}

export interface SessionInfo { authenticated: boolean; user: string | null; login_configured: boolean; }

export interface AddSiteRequest {
  mode: 'new' | 'existing';
  domain: string;
  pi: string;
  kind?: 'angular' | 'static' | 'proxy';
  port?: string;
  repo?: string;
  branch?: string;
  notify?: string;
  www?: boolean;
  https?: boolean;
  deploy_command?: string;
}
