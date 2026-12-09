import { Component, ElementRef, inject, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api, errorText } from '../api.service';
import { Pi } from '../models';
import { Toast } from '../toast.service';
import { Dialog } from '../dialog/dialog.service';

/** One dialog for adding a new Pi and for changing (or removing) an existing one. */
@Component({
  selector: 'app-edit-pi',
  imports: [FormsModule],
  templateUrl: './edit-pi.html',
})
export class EditPi {
  private api = inject(Api);
  private toast = inject(Toast);
  private dialog = inject(Dialog);
  private dlg = viewChild.required<ElementRef<HTMLDialogElement>>('dlg');

  readonly title = signal('');
  readonly adding = signal(false);
  readonly key = signal('');
  readonly copied = signal(false);
  readonly testing = signal(false);
  readonly test = signal<{ ok: boolean; message: string } | null>(null);
  readonly saving = signal(false);
  id = '';
  form = this.blank();

  private blank() {
    return { name: '', role: '', host: '', user: 'laezy', port: '', deploy: '', services: '', links: '' };
  }

  /** The command to paste on the Pi so it lets the dashboard log in. */
  keyCommand() {
    const k = this.key();
    return k ? `mkdir -p ~/.ssh && echo '${k}' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys` : '';
  }

  private reset() {
    this.test.set(null);
    this.copied.set(false);
    this.api.sshKey().then((r) => this.key.set(r.key)).catch(() => this.key.set(''));
  }

  openNew() {
    this.adding.set(true);
    this.id = '';
    this.title.set('Add a Raspberry Pi');
    this.form = this.blank();
    this.reset();
    this.dlg().nativeElement.showModal();
  }

  open(pi: Pi) {
    this.adding.set(false);
    this.id = pi.id;
    this.title.set(`${pi.name} settings`);
    this.form = {
      name: pi.name, role: pi.role ?? '', host: pi.host, user: pi.user, port: pi.port ? String(pi.port) : '',
      deploy: pi.deploy ?? '', services: (pi.services ?? []).join(', '),
      links: (pi.links ?? []).map((l) => `${l.label} | ${l.url}`).join('\n'),
    };
    this.reset();
    this.dlg().nativeElement.showModal();
  }

  close() { this.dlg().nativeElement.close(); }

  async copyKey() {
    try {
      await navigator.clipboard.writeText(this.keyCommand());
      this.copied.set(true);
      setTimeout(() => this.copied.set(false), 2000);
    } catch {
      this.toast.show('Couldn’t copy. Select the command and copy it by hand.');
    }
  }

  async testConnection() {
    if (!this.form.host.trim()) { this.test.set({ ok: false, message: 'Enter the host or IP first.' }); return; }
    this.testing.set(true);
    this.test.set(null);
    try {
      this.test.set(await this.api.testPi(this.form.host.trim(), this.form.user.trim(), this.form.port.trim()));
    } catch (e) {
      this.test.set({ ok: false, message: errorText(e) });
    } finally {
      this.testing.set(false);
    }
  }

  private body(): Partial<Pi> {
    const links = this.form.links.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
      const [label, url] = l.includes('|') ? l.split('|') : ['', l];
      return { label: label.trim(), url: url.trim() };
    });
    return {
      name: this.form.name, role: this.form.role, host: this.form.host, user: this.form.user,
      port: this.form.port as unknown as number, deploy: this.form.deploy,
      services: this.form.services.split(',').map((s) => s.trim()).filter(Boolean), links,
    };
  }

  async save() {
    this.saving.set(true);
    try {
      if (this.adding()) await this.api.addPi(this.body());
      else await this.api.editPi(this.id, this.body());
      this.close();
      await this.api.load();
    } catch (e) {
      this.toast.show(e);
    } finally {
      this.saving.set(false);
    }
  }

  async remove() {
    if (!(await this.dialog.confirm({ title: `Remove ${this.form.name} from the dashboard?`, ok: 'Remove',
      body: 'This only stops watching it here. Nothing on the Pi is changed.' }))) return;
    try {
      await this.api.removePi(this.id);
      this.close();
      await this.api.load();
    } catch (e) {
      this.toast.show(e);
    }
  }
}
