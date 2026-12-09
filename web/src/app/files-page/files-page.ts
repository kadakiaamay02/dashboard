import { Component, HostListener, OnInit, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Api, errorText } from '../api.service';
import { ago } from '../format';
import { FileBackup, FileEntry, FileRead } from '../models';
import { Toast } from '../toast.service';
import { Dialog } from '../dialog/dialog.service';

/** Browse a Pi's files (?path=/folder) and edit text files (?file=/path). */
@Component({
  selector: 'app-files-page',
  imports: [FormsModule, RouterLink],
  templateUrl: './files-page.html',
})
export class FilesPage implements OnInit {
  private api = inject(Api);
  private route = inject(ActivatedRoute);
  private router = inject(Router);
  private toast = inject(Toast);
  private dialog = inject(Dialog);
  protected readonly ago = ago;

  piId = '';
  readonly sudo = signal(false);
  readonly loading = signal(false);
  readonly error = signal('');

  // folder view
  readonly path = signal('');
  readonly home = signal('');
  readonly entries = signal<FileEntry[]>([]);
  readonly showHidden = signal(false);
  readonly filter = signal('');

  // editor
  readonly file = signal<FileRead | null>(null);
  readonly content = signal('');
  readonly original = signal('');
  readonly saving = signal(false);
  readonly savedAt = signal<number | null>(null);
  readonly backups = signal<FileBackup[]>([]);
  readonly dirty = computed(() => this.content() !== this.original());

  readonly pi = computed(() => this.api.state()?.config.pis.find((p) => p.id === this.piId));
  readonly crumbs = computed(() => {
    const parts = this.path().split('/').filter(Boolean);
    return [{ name: '/', path: '/' }, ...parts.map((n, i) => ({ name: n, path: '/' + parts.slice(0, i + 1).join('/') }))];
  });
  readonly shown = computed(() => {
    const q = this.filter().trim().toLowerCase();
    return this.entries().filter((e) => (this.showHidden() || !e.name.startsWith('.') || !!q) && (!q || e.name.toLowerCase().includes(q)));
  });
  readonly places = computed(() => [
    { name: 'Home', path: this.home() || '~' },
    { name: 'Websites', path: '/var/www' },
    { name: '/etc', path: '/etc' },
    { name: 'Apache sites', path: '/etc/apache2/sites-available' },
    { name: 'Logs', path: '/var/log' },
  ]);

  ngOnInit() {
    this.piId = this.route.snapshot.paramMap.get('id') ?? '';
    // links from a site's page open system files with sudo already on
    if (this.route.snapshot.queryParamMap.get('sudo') === '1') sessionStorage.setItem(`files-sudo:${this.piId}`, '1');
    this.sudo.set(sessionStorage.getItem(`files-sudo:${this.piId}`) === '1');
    if (!this.api.state()) this.api.load().catch(() => {});
    this.route.queryParamMap.subscribe((q) => {
      const file = q.get('file');
      if (file) this.openFile(file);
      else this.openFolder(q.get('path') ?? '');
    });
  }

  // ------------------------------------------------------------------ navigation
  async go(path: string) {
    if (!(await this.leaveEditor())) return;
    this.router.navigate([], { relativeTo: this.route, queryParams: { path } });
  }
  edit(path: string) { this.router.navigate([], { relativeTo: this.route, queryParams: { file: path } }); }
  open(e: FileEntry) {
    const full = this.join(this.path(), e.name);
    if (e.type === 'dir' || e.linkToDir) this.go(full);
    else this.edit(full);
  }
  join(dir: string, name: string) { return (dir === '/' ? '' : dir) + '/' + name; }

  toggleSudo() {
    this.sudo.update((v) => !v);
    sessionStorage.setItem(`files-sudo:${this.piId}`, this.sudo() ? '1' : '0');
    const f = this.file();
    if (f) this.openFile(f.path, true);
    else this.openFolder(this.path());
  }

  async openFolder(path: string) {
    this.file.set(null);
    this.loading.set(true);
    this.error.set('');
    try {
      const r = await this.api.files(this.piId, 'list', { path, sudo: this.sudo() });
      this.path.set(r.path);
      this.home.set(r.home);
      this.entries.set(r.entries);
    } catch (e) {
      this.error.set(errorText(e));
      this.entries.set([]);
      if (!this.path()) this.path.set(path || '/');
    } finally {
      this.loading.set(false);
    }
  }

  // ------------------------------------------------------------------ editor
  async openFile(path: string, keepEdits = false) {
    this.loading.set(true);
    this.error.set('');
    const edits = keepEdits && this.dirty() ? this.content() : null;
    try {
      const f = await this.api.files(this.piId, 'read', { path, sudo: this.sudo() });
      this.file.set(f);
      this.path.set(path.substring(0, path.lastIndexOf('/')) || '/');
      this.original.set(f.content ?? '');
      this.content.set(edits ?? f.content ?? '');
      this.savedAt.set(null);
      this.loadBackups();
    } catch (e) {
      // a new file that doesn't exist yet: start empty
      if (errorText(e).startsWith('Not found') && sessionStorage.getItem('files-new') === path) {
        this.file.set({ path, name: path.split('/').pop()!, type: 'file', size: 0, mtime: 0, mode: '', owner: '', group: '', linkToDir: false, writable: true, content: '' });
        this.original.set('');
        this.content.set('');
        this.backups.set([]);
      } else {
        this.error.set(errorText(e));
        this.file.set(null);
      }
    } finally {
      this.loading.set(false);
    }
  }

  async loadBackups() {
    const f = this.file();
    if (!f) return;
    try {
      this.backups.set((await this.api.files(this.piId, 'backups', { path: f.path, sudo: this.sudo() })).backups);
    } catch { this.backups.set([]); }
  }

  async save() {
    const f = this.file();
    if (!f || this.saving() || f.binary || f.tooBig) return;
    this.saving.set(true);
    try {
      const r = await this.api.files(this.piId, 'write', { path: f.path, content: this.content(), mtime: f.mtime || '', sudo: this.sudo() });
      this.file.set({ ...f, mtime: r.mtime, size: r.size, owner: r.owner, group: r.group, mode: r.mode });
      this.original.set(this.content());
      this.savedAt.set(Date.now() / 1000);
      sessionStorage.removeItem('files-new');
      this.loadBackups();
    } catch (e) {
      this.toast.show(e);
    } finally {
      this.saving.set(false);
    }
  }

  async revert() {
    if (await this.dialog.confirm({ title: 'Throw away your unsaved changes?', ok: 'Throw away', cancel: 'Keep editing', danger: true }))
      this.content.set(this.original());
  }

  async restore(name: string) {
    const f = this.file();
    if (!f || !name) return;
    if (!(await this.dialog.confirm({
      title: `Put back the version saved ${name.replace('_', ' at ').replace(/-(\d\d)-(\d\d)$/, ':$1:$2')}?`, ok: 'Put it back',
      body: 'The current version is backed up first, so you can undo this.' }))) return;
    try {
      await this.api.files(this.piId, 'restore', { path: f.path, backup: name, sudo: this.sudo() });
      await this.openFile(f.path);
      this.toast.show('Restored. The version you replaced is in History.');
    } catch (e) {
      this.toast.show(e);
    }
  }

  async closeEditor() {
    if (!(await this.leaveEditor())) return;
    this.original.set(this.content());
    this.router.navigate([], { relativeTo: this.route, queryParams: { path: this.path() } });
  }

  private async leaveEditor() {
    return !this.file() || !this.dirty() || this.dialog.confirm({
      title: 'Leave without saving?', body: `Your changes to ${this.file()!.name} will be lost.`,
      ok: 'Leave without saving', cancel: 'Keep editing', danger: true });
  }

  @HostListener('window:beforeunload', ['$event'])
  unsaved(e: BeforeUnloadEvent) { if (this.file() && this.dirty()) e.preventDefault(); }

  @HostListener('window:keydown', ['$event'])
  keys(e: KeyboardEvent) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && this.file()) { e.preventDefault(); this.save(); }
  }

  /** Tab inserts a tab instead of leaving the text box. */
  tab(e: Event) {
    const ta = e.target as HTMLTextAreaElement;
    e.preventDefault();
    const { selectionStart: a, selectionEnd: b, value } = ta;
    ta.value = value.slice(0, a) + '\t' + value.slice(b);
    ta.selectionStart = ta.selectionEnd = a + 1;
    this.content.set(ta.value);
  }

  // ------------------------------------------------------------------ folder actions
  downloadUrl(path: string) {
    const q = new URLSearchParams({ path, ...(this.sudo() ? { sudo: '1' } : {}), 'ngsw-bypass': 'true' });
    return `/api/pis/${this.piId}/files/download?${q}`;
  }

  async newFile() {
    const name = await this.dialog.prompt({ title: 'New file', label: 'Name', placeholder: 'notes.txt', ok: 'Create', mono: true,
      body: `In ${this.path()}`, check: fileName });
    if (!name) return;
    const path = this.join(this.path(), name);
    sessionStorage.setItem('files-new', path);
    this.edit(path);
  }

  async newFolder() {
    const name = await this.dialog.prompt({ title: 'New folder', label: 'Name', ok: 'Create', mono: true,
      body: `In ${this.path()}`, check: fileName });
    if (!name) return;
    try {
      await this.api.files(this.piId, 'mkdir', { path: this.join(this.path(), name), sudo: this.sudo() });
      this.openFolder(this.path());
    } catch (e) { this.toast.show(e); }
  }

  async remove(e: FileEntry) {
    const isDir = e.type === 'dir';
    if (!(await this.dialog.confirm(isDir
      ? { title: `Delete the empty folder ${e.name}?`, ok: 'Delete', danger: true }
      : { title: `Delete ${e.name}?`, body: 'A copy is kept in the backups, so it can be recovered.', ok: 'Delete', danger: true }))) return;
    try {
      await this.api.files(this.piId, 'delete', { path: this.join(this.path(), e.name), sudo: this.sudo() });
      this.openFolder(this.path());
    } catch (err) { this.toast.show(err); }
  }

  async upload(input: HTMLInputElement) {
    const files = Array.from(input.files ?? []);
    input.value = '';
    for (const f of files) {
      try {
        await this.api.upload(this.piId, this.path(), f, this.sudo(), false);
      } catch (e) {
        if (errorText(e).includes('already exists') && await this.dialog.confirm({
          title: `Replace ${f.name}?`, body: 'A file with that name is already here. The old one is backed up first.', ok: 'Replace' })) {
          try { await this.api.upload(this.piId, this.path(), f, this.sudo(), true); } catch (e2) { this.toast.show(e2); }
        } else if (!errorText(e).includes('already exists')) {
          this.toast.show(e);
        }
      }
    }
    if (files.length) this.openFolder(this.path());
  }

  size(n: number) {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
    if (n < 1024 ** 3) return `${(n / 1024 / 1024).toFixed(1)} MB`;
    return `${(n / 1024 ** 3).toFixed(1)} GB`;
  }
  when(t: number) {
    const d = new Date(t * 1000), now = new Date();
    return d.toDateString() === now.toDateString()
      ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      : d.toLocaleDateString([], { month: 'short', day: 'numeric', year: d.getFullYear() === now.getFullYear() ? undefined : 'numeric' });
  }
  backupLabel(b: FileBackup) { return `${this.when(b.mtime)} ${new Date(b.mtime * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} · ${this.size(b.size)}`; }
}

/** What's wrong with a new file or folder name, if anything. */
function fileName(v: string): string | null {
  if (v.includes('/')) return 'Just the name, without a /';
  if (v === '.' || v === '..') return 'Pick another name';
  return null;
}
