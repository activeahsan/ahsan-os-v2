/* Mobile-compatible Obsidian connector: no Node filesystem or browser credentials. */
const { Plugin, PluginSettingTab, Setting, Notice, Modal, requestUrl, TFile } = require('obsidian');
const DEFAULT_SERVER = 'https://desktop-839el8q.tailbb46be.ts.net';
const serverAddress = value => {
  const u = new URL(value);
  if (u.protocol !== 'https:' || u.username || u.password || u.search || u.hash || !['','/'].includes(u.pathname)) throw new Error('https_origin_required');
  return u.origin;
};
const TOKEN_ID = 'ahsan-os-sync-device-token';
const STATE_KEY_ID = 'ahsan-os-sync-local-state-key';
const encoder = new TextEncoder();
const b64 = bytes => btoa(Array.from(bytes, b => String.fromCharCode(b)).join(''));
const unb64 = text => Uint8Array.from(atob(text), c => c.charCodeAt(0));
const id = () => crypto.randomUUID();
async function hash(text) {
  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(text))), b => b.toString(16).padStart(2, '0')).join('');
}
const supported = path => typeof path === 'string' && path.toLowerCase().endsWith('.md') && !/[\\:\x00-\x1f<>|?*]/.test(path) && !path.split('/').some(p => !p || p.startsWith('.') || /[. ]$/.test(p));

class ConflictModal extends Modal {
  constructor(plugin, conflict) { super(plugin.app); this.plugin = plugin; this.conflict = conflict; }
  async onOpen() {
    const el = this.contentEl; el.createEl('h2', { text: 'Resolve note conflict' });
    let detail;
    try { detail = await this.plugin.api('/conflicts/' + this.conflict.conflict_id); }
    catch { el.createEl('p', { text: 'Connection unavailable. All versions are preserved.' }); return; }
    const remote = detail.remote, local = detail.local_operation;
    el.createEl('p', { text: remote.path + ' — base, local and online versions are retained.' });
    for (const [label, text] of [['Base', detail.base?.content ?? 'Unknown base'], ['Local intention', local.content ?? local.kind], ['Online', remote.content]]) {
      const section = el.createEl('details'); section.createEl('summary', { text: label });
      section.createEl('pre', { text }).addClass('ahsan-conflict-text');
    }
    const textarea = el.createEl('textarea'); textarea.value = local.content ?? remote.content;
    textarea.setAttribute('aria-label', 'Merged note text'); textarea.addClass('ahsan-merge-input');
    let confirmed = false;
    new Setting(el).setName('I reviewed the versions and confirm this resolution').addToggle(t => t.onChange(v => { confirmed = v; }));
    const resolve = async choice => {
      if (!confirmed) { new Notice('Review and confirm the resolution first.'); return; }
      // Put the exact operation in durable encrypted local state BEFORE sending.
      const file = this.app.vault.getAbstractFileByPath(remote.path);
      const localBeforeHash = file instanceof TFile ? await hash(await this.app.vault.read(file)) : null;
      this.plugin.state.pending.push({ path: remote.path, localBeforeHash, conflict_id: detail.conflict_id, body: {
        operation_id: id(), kind: 'resolve', document_id: remote.document_id, base_revision: remote.revision,
        conflict_id: detail.conflict_id, resolution: choice, confirmed: true,
        content: choice === 'merged' ? textarea.value : null
      }});
      await this.plugin.persist(); this.close(); await this.plugin.sync();
    };
    new Setting(el).addButton(b => b.setButtonText('Keep online').onClick(() => resolve('remote')))
      .addButton(b => b.setButtonText('Apply local intention').onClick(() => resolve('local')))
      .addButton(b => b.setButtonText('Save merged text').onClick(() => resolve('merged')));
  }
}

class JournalEditModal extends Modal {
  constructor(plugin, path, edit) { super(plugin.app); this.plugin = plugin; this.path = path; this.edit = edit; }
  async onOpen() {
    const remote = await this.plugin.api('/documents/' + this.edit.documentId);
    this.contentEl.createEl('h2', { text: 'Confirm journal revision' });
    for (const [name,text] of [['Saved original',remote.content],['Exact proposed replacement',this.edit.content]]) {
      this.contentEl.createEl('h3',{text:name}); this.contentEl.createEl('pre',{text}).addClass('ahsan-conflict-text');
    }
    let reviewed = false;
    new Setting(this.contentEl).setName('I reviewed and approve this exact replacement; previous revisions remain available')
      .addToggle(t => t.onChange(v => { reviewed = v; }));
    new Setting(this.contentEl).addButton(b => b.setButtonText('Confirm exact revision').onClick(async () => {
      if (!reviewed || remote.revision !== this.edit.revision) { new Notice('Review required, or the online revision changed. Refresh before approving.'); return; }
      const file = this.app.vault.getAbstractFileByPath(this.path);
      if (!(file instanceof TFile) || await hash(await this.app.vault.read(file)) !== this.edit.localHash) { new Notice('Local text changed. Review the latest edit again.'); return; }
      this.plugin.state.pending.push({path:this.path,localHash:this.edit.localHash,body:{operation_id:id(),kind:'update',
        document_id:this.edit.documentId,base_revision:this.edit.revision,content:this.edit.content,confirmed:true}});
      delete this.plugin.state.journalEdits[this.path]; await this.plugin.persist(); this.close(); await this.plugin.sync();
    }));
  }
}

class SyncSettings extends PluginSettingTab {
  constructor(plugin) { super(plugin.app, plugin); this.plugin = plugin; }
  display() {
    const el = this.containerEl; el.empty(); el.createEl('h2', { text: 'Ahsan OS Sync' });
    el.createEl('p', { text: 'Get a one-use pairing code from your authenticated Ahsan OS setup. Codes expire after 10 minutes. Sync runs only while Obsidian is open. Do not enable another sync service on this vault.' });
    if (!this.plugin.ready) { el.createEl('p', { text: 'Update Obsidian to 1.11.4 or newer with SecretStorage support. No insecure credential fallback is available.' }); return; }
    let server = this.plugin.server;
    new Setting(el).setName('Core HTTPS address').addText(t => t.setValue(server).onChange(v => { server = v; }))
      .addButton(b => b.setButtonText('Save address').onClick(async () => {
        try {
          const next = serverAddress(server);
          if (next !== this.plugin.server && this.plugin.app.secretStorage.getSecret(TOKEN_ID)) {
            new Notice('Disconnect locally before changing the server. Pair again on the new server; existing credentials are never forwarded.'); return;
          }
          this.plugin.server = next; await this.plugin.persist(); new Notice('HTTPS address saved.');
        } catch { new Notice('Enter only an HTTPS origin, with no password, path or query.'); }
      }));
    for (const [path, edit] of Object.entries(this.plugin.state.journalEdits ?? {})) {
      new Setting(el).setName('Journal change: ' + path).setDesc('Review the complete saved and edited versions before confirming.')
        .addButton(b => b.setButtonText('Review exact edit').onClick(() => new JournalEditModal(this.plugin, path, edit).open()));
    }
    let code = '', label = 'Obsidian device';
    new Setting(el).setName('Device name').addText(t => t.setValue(label).onChange(v => { label = v; }));
    new Setting(el).setName('One-use pairing code').addText(t => { t.inputEl.type = 'password'; t.onChange(v => { code = v.trim(); }); });
    new Setting(el).addButton(b => b.setButtonText('Pair this device').onClick(async () => {
      try {
        const result = await this.plugin.api('/pair/redeem', { code, label }, false);
        if (this.plugin.state.vaultId && this.plugin.state.vaultId !== result.vault_id) throw new Error('different_vault');
        this.app.secretStorage.setSecret(TOKEN_ID, result.token);
        this.plugin.state.deviceId = result.device_id; this.plugin.state.vaultId = result.vault_id;
        await this.plugin.persist(); new Notice('Paired. Downloading the online vault.'); await this.plugin.sync(); this.display();
      } catch { new Notice('Pairing failed. Check the code, connection and cloud-vault availability.'); }
    }));
    new Setting(el).setName('Sync now').setDesc(this.plugin.status).addButton(b => b.setButtonText('Sync').onClick(() => this.plugin.sync()));
    new Setting(el).setName('Conflicts').addButton(b => b.setButtonText('Review preserved versions').onClick(async () => {
      try {
        const result = await this.plugin.api('/conflicts');
        if (!result.conflicts.length) new Notice('No open conflicts.');
        else new ConflictModal(this.plugin, result.conflicts[0]).open();
      } catch { new Notice('Connection unavailable.'); }
    }));
    new Setting(el).setName('Disconnect locally').setDesc('Stops this connector. Revoke the device on the Core to invalidate its access. Local notes remain intact.')
      .addButton(b => b.setButtonText('Disconnect').onClick(() => { this.app.secretStorage.setSecret(TOKEN_ID, ''); this.plugin.setStatus('Disconnected — saved locally'); this.display(); }));
  }
}

module.exports = class AhsanSync extends Plugin {
  async onload() {
    this.ready = !!(this.app.secretStorage?.getSecret && this.app.secretStorage?.setSecret && globalThis.crypto?.subtle);
    this.status = 'Saved locally — not connected'; this.busy = false; this.applying = false;
    this.persistTail = Promise.resolve(); this.eventTail = Promise.resolve();
    this.statusEl = this.addStatusBarItem(); this.setStatus(this.status);
    this.addSettingTab(new SyncSettings(this));
    this.addCommand({ id: 'sync-now', name: 'Sync now', callback: () => this.sync() });
    this.addRibbonIcon('refresh-cw', 'Sync Ahsan OS vault', () => this.sync());
    if (!this.ready) { new Notice('Ahsan OS Sync needs Obsidian 1.11.4+ with SecretStorage.'); return; }
    let secret = this.app.secretStorage.getSecret(STATE_KEY_ID);
    const stored = await this.loadData();
    this.server = serverAddress(stored?.serverUrl || DEFAULT_SERVER);
    if (!secret && stored?.encryptedState) { this.ready = false; new Notice('Local sync-state key missing. Notes are preserved; reconnect only after recovering the key.'); return; }
    if (!secret) { secret = b64(crypto.getRandomValues(new Uint8Array(32))); this.app.secretStorage.setSecret(STATE_KEY_ID, secret); }
    this.stateKey = await crypto.subtle.importKey('raw', unb64(secret), 'AES-GCM', false, ['encrypt', 'decrypt']);
    this.state = { cursor: 0, files: {}, pending: [], conflicts: {} };
    if (stored?.encryptedState) {
      try { this.state = JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: unb64(stored.iv) }, this.stateKey, unb64(stored.encryptedState)))); }
      catch { this.ready = false; new Notice('Sync-state integrity check failed. Local notes are untouched.'); return; }
    }
    const changed = file => { if (!this.applying && file instanceof TFile && supported(file.path)) this.debounce(); };
    this.registerEvent(this.app.vault.on('modify', changed)); this.registerEvent(this.app.vault.on('create', changed)); this.registerEvent(this.app.vault.on('delete', changed));
    this.registerEvent(this.app.vault.on('rename', (file, oldPath) => {
      if (this.applying || !(file instanceof TFile) || !supported(file.path)) return;
      this.eventTail = this.eventTail.then(async () => {
        const originalPath = this.state.files[oldPath] ? oldPath : Object.keys(this.state.files).find(p => this.state.files[p].localRename === oldPath);
        const entry = originalPath ? this.state.files[originalPath] : null;
        if (entry && !entry.archived) {
          if (['read_only','journal_confirmation'].includes(entry.editPolicy)) {
            entry.localRename = file.path; await this.persist();
            this.setStatus('Protected document renamed locally — preserved, not uploaded'); return;
          }
          if (this.state.pending.some(p => p.path === originalPath || p.body.document_id === entry.documentId)) {
            // A rename during an in-flight edit is reconciled only after its receipt.
            entry.localRename = file.path; await this.persist();
          } else {
            this.state.pending.push({ path: file.path, oldPath, body: { operation_id: id(), kind: 'rename', document_id: entry.documentId, base_revision: entry.revision, path: file.path } });
            this.state.files[file.path] = entry; delete this.state.files[originalPath]; await this.persist();
          }
        }
        this.debounce();
      }).catch(() => this.setStatus('Saved locally — sync-state error'));
    }));
    this.registerInterval(window.setInterval(() => { if (document.visibilityState !== 'hidden') this.sync(); }, 60000));
    this.app.workspace.onLayoutReady(() => this.sync());
  }
  onunload() { window.clearTimeout(this.timer); }
  setStatus(text) { this.status = text; this.statusEl?.setText('Ahsan: ' + text); }
  debounce() { window.clearTimeout(this.timer); this.setStatus('Saved locally — upload pending'); this.timer = window.setTimeout(() => this.sync(), 5000); }
  async persist() {
    const snapshot = JSON.stringify(this.state);
    const save = async () => {
      const iv = crypto.getRandomValues(new Uint8Array(12));
      const encrypted = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, this.stateKey, encoder.encode(snapshot));
      await this.saveData({ version: 1, serverUrl: this.server, iv: b64(iv), encryptedState: b64(new Uint8Array(encrypted)) });
    };
    this.persistTail = this.persistTail.then(save, save);
    return this.persistTail;
  }
  async api(path, body, authenticated = true) {
    const token = authenticated ? this.app.secretStorage.getSecret(TOKEN_ID) : null;
    if (authenticated && !token) throw new Error('not_paired');
    const response = await requestUrl({ url: this.server + '/v1/vault' + path, method: body ? 'POST' : 'GET',
      headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: 'Bearer ' + token } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}), throw: false });
    if (response.status === 409 && response.json?.status === 'conflict') return response.json;
    if (response.status < 200 || response.status >= 300) {
      const reason = ['vault_storage_limit_uploads_paused','note_size_limit'].includes(response.json?.detail) ? response.json.detail : 'sync_request_failed_' + response.status;
      throw new Error(reason);
    }
    return response.json;
  }
  async folders(path) {
    const parts = path.split('/'); parts.pop(); let current = '';
    for (const part of parts) { current = current ? current + '/' + part : part; if (!this.app.vault.getAbstractFileByPath(current)) await this.app.vault.createFolder(current); }
  }
  async collect() {
    for (const file of this.app.vault.getMarkdownFiles().filter(f => supported(f.path))) {
      const entry = this.state.files[file.path];
      if (this.state.pending.some(p => p.path === file.path) || this.state.conflicts[file.path] || entry?.localRename || Object.values(this.state.files).some(e => e.localRename === file.path)) continue;
      const content = await this.app.vault.read(file), localHash = await hash(content);
      if (entry && entry.localHash === localHash && !entry.archived) continue;
      if (entry?.editPolicy === 'read_only') { this.setStatus('Protected document edited locally — preserved, not uploaded. Use a separate reflection note.'); continue; }
      if (entry?.editPolicy === 'journal_confirmation') {
        this.state.journalEdits ??= {};
        this.state.journalEdits[file.path] = { content, localHash, documentId: entry.documentId, revision: entry.revision };
        this.setStatus('Journal edit needs review in Ahsan OS Sync settings'); continue;
      }
      if (encoder.encode(content).length > 1048576) { this.setStatus('Note too large — saved locally'); continue; }
      this.state.pending.push({ path: file.path, localHash: entry?.archived ? entry.localHash : localHash, body: { operation_id: id(), kind: entry?.archived ? 'restore' : entry ? 'update' : 'create',
        ...(entry ? { document_id: entry.documentId, base_revision: entry.revision } : { path: file.path }), ...(entry?.archived ? {} : { content }) } });
    }
    for (const [path, entry] of Object.entries(this.state.files)) {
      if (!entry.archived && !entry.localRename && !this.app.vault.getAbstractFileByPath(path) && !this.state.pending.some(p => p.path === path) && !this.state.conflicts[path])
        if (!['read_only','journal_confirmation'].includes(entry.editPolicy)) this.state.pending.push({ path, body: { operation_id: id(), kind: 'archive', document_id: entry.documentId, base_revision: entry.revision } });
    }
    await this.persist();
  }
  async upload() {
    while (this.state.pending.length) {
      const pending = this.state.pending[0];
      const receipt = await this.api('/operations', pending.body);
      if (receipt.status === 'conflict') {
        this.state.conflicts[pending.path] = receipt.conflict_id;
      } else {
        const prior = this.state.files[pending.path] ?? this.state.files[pending.oldPath] ?? {};
        this.state.files[pending.path] = { ...prior, documentId: receipt.document_id, revision: receipt.revision,
          checksum: receipt.checksum, archived: receipt.archived, localHash: pending.localHash ?? prior.localHash };
        if (pending.oldPath) delete this.state.files[pending.oldPath];
        if (pending.conflict_id) {
          delete this.state.conflicts[pending.path];
          // Download the chosen/merged result, but never replace a subsequent edit.
          const resolved = await this.api('/documents/' + receipt.document_id);
          this.state.files[pending.path].localHash = pending.localBeforeHash;
          this.applying = true;
          try { await this.writeLocal(resolved, this.state.files[pending.path]); }
          finally { this.applying = false; }
        }
      }
      this.state.pending.shift(); await this.persist();
    }
    for (const [oldPath, entry] of Object.entries(this.state.files)) {
      if (entry.localRename && !['read_only','journal_confirmation'].includes(entry.editPolicy)) {
        const path = entry.localRename; delete entry.localRename;
        this.state.files[path] = entry; delete this.state.files[oldPath];
        this.state.pending.push({ path, oldPath, body: { operation_id: id(), kind: 'rename', document_id: entry.documentId, base_revision: entry.revision, path } });
      }
    }
    await this.persist();
  }
  async writeLocal(remote, entry, confirmed = false) {
    const file = this.app.vault.getAbstractFileByPath(remote.path);
    if (file && !(file instanceof TFile)) throw new Error('local_path_collision');
    if (file) {
      const current = await this.app.vault.read(file);
      const currentHash = await hash(current);
      if (!confirmed && entry?.localHash && currentHash !== entry.localHash) return false;
      if (!confirmed && !entry?.localHash && current !== remote.content) return false;
      if (remote.archived) await this.app.vault.trash(file, true);
      else {
        // Vault.process checks the same text atomically, so typing during download wins locally.
        await this.app.vault.process(file, value => value === current ? remote.content : value);
        if (await this.app.vault.read(file) !== remote.content) return false;
      }
    } else if (!remote.archived) {
      if (entry?.revision > 0 && !entry.archived && !confirmed) return false; // Local deletion must upload, not be resurrected.
      await this.folders(remote.path); await this.app.vault.create(remote.path, remote.content);
    }
    entry.localHash = await hash(remote.content); return true;
  }
  async download() {
    let more = true;
    while (more) {
      const page = await this.api('/changes?cursor=' + this.state.cursor);
      for (const change of page.documents) {
        if (!supported(change.path)) throw new Error('unsupported_remote_path');
        let oldPath = Object.keys(this.state.files).find(p => this.state.files[p].documentId === change.document_id);
        let entry = oldPath ? this.state.files[oldPath] : null;
        if (this.state.pending.some(p => p.path === change.path || p.body.document_id === change.document_id) || this.state.conflicts[change.path]) continue;
        if (entry && entry.revision >= change.revision) continue;
        const remote = await this.api('/documents/' + change.document_id);
        if (oldPath && oldPath !== remote.path) {
          const file = this.app.vault.getAbstractFileByPath(oldPath);
          if (file && await hash(await this.app.vault.read(file)) === entry.localHash && !this.app.vault.getAbstractFileByPath(remote.path)) {
            await this.folders(remote.path); await this.app.vault.rename(file, remote.path);
            this.state.files[remote.path] = entry; delete this.state.files[oldPath]; oldPath = remote.path;
          } else { this.setStatus('Rename conflict — local file preserved'); throw new Error('rename_needs_review'); }
        }
        const target = entry ?? { documentId: remote.document_id, revision: 0 };
        if (await this.writeLocal(remote, target)) {
          Object.assign(target, { documentId: remote.document_id, revision: remote.revision, checksum: remote.checksum, archived: remote.archived, editPolicy: remote.edit_policy ?? 'editable' });
          this.state.files[remote.path] = target;
        } else if (!entry) {
          // Existing unknown local text is NOT consent to overwrite either copy.
          this.state.files[remote.path] = { documentId: remote.document_id, revision: 0, archived: false };
        }
      }
      this.state.cursor = page.cursor; more = page.has_more; await this.persist();
    }
  }
  async sync() {
    if (!this.ready || !this.state || this.busy || !this.app.secretStorage.getSecret(TOKEN_ID)) return;
    this.busy = true;
    try {
      await this.eventTail; await this.persistTail; this.setStatus('Syncing');
      if (this.state.cursor === 0 && !Object.keys(this.state.files).length && !this.state.pending.length) {
        this.applying = true; try { await this.download(); } finally { this.applying = false; }
      }
      await this.collect(); await this.upload();
      this.applying = true; try { await this.download(); } finally { this.applying = false; }
      await this.collect(); await this.upload();
      await this.api('/status', { cursor: this.state.cursor });
      const processing = await this.api('/status');
      this.setStatus(Object.keys(this.state.conflicts).length ? 'Conflict — review versions' : Object.keys(this.state.journalEdits ?? {}).length ? 'Journal edits await exact review in Sync settings' : this.state.pending.length ? 'Saved locally — upload pending' : processing.pending_index_jobs ? 'Synced — recall indexing pending' : 'Synced');
    } catch (error) { this.setStatus(['vault_storage_limit_uploads_paused','note_size_limit'].includes(error.message) ? 'Upload limit reached — local edits preserved' : 'Connection unavailable — local edits preserved'); }
    finally { this.busy = false; }
  }
};
