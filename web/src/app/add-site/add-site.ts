import { Component, ElementRef, computed, inject, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api.service';
import { Jobs } from '../jobs.service';
import { AddSiteRequest } from '../models';
import { Toast } from '../toast.service';

@Component({
  selector: 'app-add-site',
  imports: [FormsModule],
  templateUrl: './add-site.html',
})
export class AddSite {
  private api = inject(Api);
  private jobs = inject(Jobs);
  private toast = inject(Toast);
  private dlg = viewChild.required<ElementRef<HTMLDialogElement>>('dlg');

  readonly mode = signal<'new' | 'existing'>('new');
  readonly saving = signal(false);
  form = this.blank();

  readonly pis = computed(() => this.api.state()?.config.pis ?? []);
  readonly publicIp = computed(() => this.api.state()?.status.public_ips?.[0] ?? 'your public IP');

  private blank(): AddSiteRequest {
    return { mode: 'new', domain: '', pi: this.api.state()?.config.web_pi ?? '', kind: 'angular', port: '',
             repo: '', branch: 'main', notify: '', www: true, https: true, deploy_command: '' };
  }

  bareDomain() {
    return this.form.domain.trim().toLowerCase().replace(/^https?:\/\//, '').replace(/^www\./, '').replace(/\/.*$/, '') || 'example.com';
  }

  open() {
    this.form = this.blank();
    this.mode.set('new');
    this.dlg().nativeElement.showModal();
  }
  close() { this.dlg().nativeElement.close(); }

  async submit() {
    this.saving.set(true);
    try {
      const res = await this.api.addSite({ ...this.form, mode: this.mode() });
      this.close();
      if (res.id) this.jobs.watch(res as { id: string });
      await this.api.load();
    } catch (e) {
      this.toast.show(e);
    } finally {
      this.saving.set(false);
    }
  }
}
