import { Component, ElementRef, inject, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api.service';
import { Pi } from '../models';
import { Toast } from '../toast.service';

@Component({
  selector: 'app-edit-pi',
  imports: [FormsModule],
  templateUrl: './edit-pi.html',
})
export class EditPi {
  private api = inject(Api);
  private toast = inject(Toast);
  private dlg = viewChild.required<ElementRef<HTMLDialogElement>>('dlg');

  readonly title = signal('');
  id = '';
  form = { name: '', role: '', host: '', user: '', port: '', deploy: '', services: '', links: '' };

  open(pi: Pi) {
    this.id = pi.id;
    this.title.set(`${pi.name} settings`);
    this.form = {
      name: pi.name, role: pi.role ?? '', host: pi.host, user: pi.user, port: pi.port ? String(pi.port) : '',
      deploy: pi.deploy ?? '', services: (pi.services ?? []).join(', '),
      links: (pi.links ?? []).map((l) => `${l.label} | ${l.url}`).join('\n'),
    };
    this.dlg().nativeElement.showModal();
  }
  close() { this.dlg().nativeElement.close(); }

  async save() {
    const links = this.form.links.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
      const [label, url] = l.includes('|') ? l.split('|') : ['', l];
      return { label: label.trim(), url: url.trim() };
    });
    try {
      await this.api.editPi(this.id, {
        name: this.form.name, role: this.form.role, host: this.form.host, user: this.form.user,
        port: this.form.port as unknown as number, deploy: this.form.deploy,
        services: this.form.services.split(',').map((s) => s.trim()).filter(Boolean), links,
      });
      this.close();
      await this.api.load();
    } catch (e) {
      this.toast.show(e);
    }
  }
}
