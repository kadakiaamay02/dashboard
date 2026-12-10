import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api, errorText } from '../api.service';
import { Dialog } from '../dialog/dialog.service';
import { ago, bytes } from '../format';
import { Jobs } from '../jobs.service';
import { BackupInfo, UsbDrive } from '../models';
import { Toast } from '../toast.service';

/** Nightly backups onto a USB drive on the web Pi: the drive, the time, which Pis, and what's on it. */
@Component({
  selector: 'app-backup-settings',
  imports: [FormsModule],
  templateUrl: './backup-settings.html',
})
export class BackupSettings {
  private api = inject(Api);
  private jobs = inject(Jobs);
  private toast = inject(Toast);
  private dialog = inject(Dialog);
  readonly info = signal<BackupInfo | null>(null);
  readonly drives = signal<UsbDrive[] | null>(null);
  readonly looking = signal(false);
  readonly open = signal<string | null>(null);
  readonly ago = ago;
  readonly bytes = bytes;
  time = '03:30';
  keep = 7;

  readonly usedPct = computed(() => {
    const d = this.info()?.drive;
    return d?.total ? Math.round(100 * (1 - (d.free ?? 0) / d.total)) : null;
  });

  constructor() { this.load(); }

  async load() {
    try {
      const i = await this.api.backupInfo();
      this.info.set(i);
      this.time = i.time;
      this.keep = i.keep;
    } catch (e) { this.toast.show(errorText(e)); }
  }

  async findDrives() {
    this.looking.set(true);
    try { this.drives.set((await this.api.backupDrives()).drives); }
    catch (e) { this.toast.show(errorText(e)); }
    this.looking.set(false);
  }

  usable(d: UsbDrive) { return !!d.uuid && ['ext4', 'ext3', 'ext2', 'exfat', 'vfat'].includes(d.fstype ?? ''); }
  name(d: UsbDrive) { return `${d.model} ${d.label ? `“${d.label}”` : ''} (${bytes(d.size)})`.replace(/\s+/g, ' '); }

  async use(d: UsbDrive) {
    const fat = d.fstype === 'vfat';
    const ok = await this.dialog.confirm({
      title: `Keep the backups on ${this.name(d)}?`, ok: 'Use this drive',
      body: 'It’s mounted at /mnt/pi-backups, now and after every restart. If it’s unplugged, the Pi still starts normally and backups wait until it’s back.\n\nNothing on it is deleted.',
      warn: fat ? 'It’s FAT32, which can’t hold files over 4 GB. If a backup grows past that, format the drive as ext4.' : undefined });
    if (!ok || !d.uuid) return;
    try { this.jobs.watch(await this.api.backupUseDrive(d.uuid)); this.afterJob(); }
    catch (e) { this.toast.show(errorText(e)); }
  }

  async format(d: UsbDrive) {
    const typed = await this.dialog.prompt({
      title: `Erase ${this.name(d)}?`, ok: 'Erase and format', danger: true, mustType: 'ERASE',
      body: `Everything on ${d.path} is deleted. It’s formatted as ext4 (Linux), labelled pi-backups, and used for the backups.\n\nA drive formatted this way can’t be opened on Windows without extra software.` });
    if (typed == null) return;
    try { this.jobs.watch(await this.api.backupFormatDrive(d.path)); this.afterJob(); }
    catch (e) { this.toast.show(errorText(e)); }
  }

  /** Reload once the console's job is done (drive set-up takes a few seconds). */
  private afterJob() { setTimeout(() => { this.load(); this.drives.set(null); }, 6000); }

  async saveSchedule() {
    try { this.info.set(await this.api.backupSettings({ time: this.time, keep: this.keep })); this.toast.show('Saved'); }
    catch (e) { this.toast.show(errorText(e)); }
  }

  async include(pi: string, on: boolean) {
    try { this.info.set(await this.api.backupSettings({ pi, on })); } catch (e) { this.toast.show(errorText(e)); }
  }

  async runNow(pi?: string) {
    try {
      const r = await this.api.backupRun(pi);
      if ('id' in r) this.jobs.watch(r);
      else this.toast.show('Backing up every Pi, one after another. The console shows each.');
    } catch (e) { this.toast.show(errorText(e)); }
  }
}
