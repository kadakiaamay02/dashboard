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
  reboot_needed?: boolean;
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
  problems?: Problem[];      // what the dashboard could try to fix (server/fixes.py)
}

/** Something wrong that "Fix it" can look into. */
export interface Problem { id: string; kind: string; title: string; detail?: string | null; state?: string; }

/** One fix the dashboard can run. The commands are shown before anything runs. */
export interface Fix { id: string; title: string; about: string; danger: boolean; commands: string[]; }

/** What "Fix it" found: the AI's pick (or none) out of the fixes that make sense. */
export interface FixSuggestion {
  id: string; problem: Problem; pick: string | null; why: string; ai_error: string | null;
  fixes: Fix[]; evidence: string | null; model: string;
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

export interface TermSession {
  id: string;
  title: string;
  target: string;
  interactive: boolean;
  started: number;
  running: boolean;
  exit_code: number | null;
}

export interface ServiceInfo {
  name: string;
  description: string;
  load: string;          // loaded / not-found / masked
  active: string;        // active / inactive / failed / activating
  sub: string;           // running / exited / dead ...
  enabled: string;       // enabled / disabled / static / masked / indirect ...
}

export interface FileEntry {
  name: string;
  type: 'file' | 'dir' | 'link' | 'other';
  linkToDir: boolean;
  size: number;
  mtime: number;
  mode: string;
  owner: string;
  group: string;
}
export interface FileList { path: string; parent: string | null; home: string; writable: boolean; entries: FileEntry[]; truncated: boolean; }
export interface FileRead extends FileEntry { path: string; writable: boolean; content?: string; binary?: boolean; tooBig?: boolean; }
export interface FileBackup { name: string; size: number; mtime: number; }

/** What the web Pi knows about one site (from remote/site.py). */
export interface SiteInfo {
  domain: string;
  webserver: string | null;
  configs: { path: string; enabled: boolean; ssl: boolean }[];
  aliases: string[];
  docroot: string | null;
  logs: { kind: 'access' | 'error'; path: string; size: number | null; shared?: boolean }[];
  cert: { file: string; expires: string | null; names: string[] } | null;
  redirectsWww: boolean;
  kind: string | null;
  webroot: string | null;
  src: string | null;
  managed: boolean;
  git: {
    branch: string; commit: string; subject: string; date: string; author: string; remote: string;
    dirty: boolean; behind: string | number | null; fetched: boolean;
  } | null;
  maintenance: boolean;
  current: string | null;
  releases: { name: string; mtime: number }[];
  history: string[];
  status?: SiteStatus;
  pi: { id: string; name: string };
}

export type SiteAction = 'maintenance-on' | 'maintenance-off' | 'rollback' | 'renew' | 'www' | 'delete';

export interface AiStatus {
  model: string; pi: string; pi_name: string; url: string;
  running: boolean; installed: boolean; version?: string;
  loaded: { name: string; size: number; until: string } | null;
  models: { name: string; size: number }[];
  busy: string | null; digest_hour: number | null;
  print_hour: number | null;   // when the summary goes to the receipt printer; null = never
}

/** The last time a summary went to the receipt printer. */
export interface PrintLog { date: string; at: number; ok: boolean; error: string | null; tries: number; why: string; }

export interface Digest {
  date: string; created: number; facts: string[]; text: string | null; model: string;
  ai_error?: string; scheduled?: boolean;
  attention?: string[]; fine?: string[];   // the facts, sorted by the dashboard (newer summaries)
}

export interface VisitorStats {
  domain: string; days: number; requests: number; visitors: number; page_views: number;
  bot_requests: number; hack_attempts: number; top_pages: [string, number][]; top_referrers: [string, number][];
  status: Record<string, number>; missing_pages: [string, number][]; top_probes: [string, number][];
  busiest_hour: number | null; shared_log?: boolean;
}

/** One search of a site's log (server/remote/logquery.py). */
export interface LogResult {
  kind: 'access' | 'error'; from: number; to: number; q: string;
  stats: { events: number; scanned: number; unique_ips: number; bytes: number; bots: number; server_errors: number;
           first: number | null; last: number | null; ms: number };
  timeline: { start: number; width: number; series: Record<string, number[]> };
  fields: Record<string, { distinct: number; top: [string | number | boolean, number][] }>;
  events: { ts: number; raw: string; f: Record<string, any> }[];
  offset: number; more: boolean;
  files: { path: string; size: number }[];
  notes: string[];
}
