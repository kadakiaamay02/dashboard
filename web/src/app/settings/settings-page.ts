import { Component } from '@angular/core';
import { RouterLink } from '@angular/router';
import { AutoDeploySettings } from './autodeploy-settings';
import { NotifySettings } from './notify-settings';
import { BackupSettings } from './backup-settings';
import { SigninSettings } from './signin-settings';
import { FrameSettings } from './frame-settings';

/** Settings that aren't about one Pi or one site. Each section is its own component. */
@Component({
  selector: 'app-settings-page',
  imports: [RouterLink, AutoDeploySettings, NotifySettings, BackupSettings, SigninSettings, FrameSettings],
  template: `
    <header class="sub-header">
      <a class="back" routerLink="/" aria-label="Back to the dashboard"><svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 5l-7 7 7 7"/></svg><span>Dashboard</span></a>
      <div class="grow"><div class="title">Settings</div></div>
    </header>
    <main class="page narrow-page settings">
      <nav class="set-nav" aria-label="Sections">
        <a href="#notifications">Notifications</a>
        <a href="#autodeploy">Auto-deploy</a>
        <a href="#backups">Backups</a>
        <a href="#signin">Sign-in</a>
        <a href="#frame">Wall frame</a>
      </nav>
      <app-notify-settings />
      <app-autodeploy-settings />
      <app-backup-settings />
      <app-signin-settings />
      <app-frame-settings />
    </main>
  `,
})
export class SettingsPage {}
