const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const crypto = require('node:crypto').webcrypto;

class TFile { constructor(path) { this.path = path; } }
class Vault {
  constructor() { this.files = new Map(); this.text = new Map(); }
  on(name,callback) { (this.handlers ??= new Map()).set(name,callback);return {}; }
  getMarkdownFiles() { return Array.from(this.files.values()); }
  getAbstractFileByPath(path) { return this.files.get(path) ?? (this.folders?.has(path) ? { path } : null); }
  async read(file) { return this.text.get(file.path); }
  async create(path, content) { const file = new TFile(path); this.files.set(path, file); this.text.set(path, content); return file; }
  async createFolder(path) { (this.folders ??= new Set()).add(path); }
  async process(file, f) { this.text.set(file.path, f(this.text.get(file.path))); }
  async trash(file) { this.files.delete(file.path); this.text.delete(file.path); }
  async rename(file,path) { const oldPath=file.path;const content=this.text.get(file.path);this.files.delete(file.path);this.text.delete(file.path);file.path=path;this.files.set(path,file);this.text.set(path,content);this.handlers?.get('rename')?.(file,oldPath); }
}
class Plugin {
  constructor(app) { this.app = app; }
  addStatusBarItem() { return { setText() {} }; }
  addSettingTab() {} addCommand() {} addRibbonIcon() {} registerEvent() {} registerInterval() {}
  async loadData() { return this.app.pluginData; }
  async saveData(data) { this.app.pluginData = structuredClone(data); }
}
const context = { module: { exports: {} }, require: () => ({ Plugin, PluginSettingTab: class { constructor(app) { this.app=app; } }, Setting: class {}, Notice: class {}, Modal: class {}, TFile }),
  crypto, URL, TextEncoder, TextDecoder, Uint8Array, btoa, atob, console,
  window: { setInterval: () => 1, setTimeout: () => 1, clearTimeout() {} }, document: { visibilityState: 'visible' } };
vm.runInNewContext(fs.readFileSync(__dirname + '/main.js','utf8'),context);
const Connector = context.module.exports;
function app() {
  const secrets = new Map([['ahsan-os-sync-device-token','test-only-token']]);
  return { vault: new Vault(), workspace: { onLayoutReady() {} }, secretStorage: { getSecret: k => secrets.get(k), setSecret: (k,v) => secrets.set(k,v) } };
}
function server(notes = []) {
  const s = { offline: false, seq: 0, effects: 0, documents: new Map(), receipts: new Map(), conflicts: [] };
  for (const [path,content] of notes) s.documents.set(path,{document_id:'doc-'+ (++s.seq),path,content,revision:1,checksum:'checksum',cursor:s.seq,archived:false});
  s.api = async (path, body) => {
    if (s.offline) throw new Error('offline');
    if (path.startsWith('/changes')) return { documents: Array.from(s.documents.values()).filter(d => d.cursor > Number(path.split('=')[1])),cursor:s.seq,has_more:false };
    if (path.startsWith('/documents/')) return structuredClone(Array.from(s.documents.values()).find(d => d.document_id===path.split('/').at(-1)));
    if (path === '/status') return {status:'synced'};
    if (path === '/operations') {
      if (s.receipts.has(body.operation_id)) return s.receipts.get(body.operation_id);
      let doc = body.kind === 'create' ? null : Array.from(s.documents.values()).find(d => d.document_id===body.document_id);
      if (doc && body.base_revision!==doc.revision) { const receipt={status:'conflict',conflict_id:'conflict-1',document_id:doc.document_id,revision:doc.revision};s.receipts.set(body.operation_id,receipt);s.conflicts.push(body);return receipt; }
      if (!doc) { doc={document_id:'doc-'+(s.seq+1),path:body.path,revision:0,archived:false}; }
      if (body.kind==='rename') {s.documents.delete(doc.path);doc.path=body.path;}
      if (body.kind==='archive') doc.archived=true;
      if (body.kind==='restore') doc.archived=false;
      if (body.content != null) doc.content=body.content;
      doc.revision++;doc.cursor=++s.seq;doc.checksum='checksum-'+doc.revision;s.documents.set(doc.path,doc);s.effects++;
      const receipt={status:'synced',document_id:doc.document_id,revision:doc.revision,checksum:doc.checksum,archived:doc.archived};s.receipts.set(body.operation_id,receipt);return receipt;
    }
    throw new Error('unknown route');
  };
  return s;
}
async function connector(a,s) { const p=new Connector(a);await p.onload();p.api=s.api;return p; }

test('empty new phone downloads without inferring deletion', async () => {
  const a=app(),s=server([['04 Daily/test.md','Online journal']]);const p=await connector(a,s);await p.sync();
  assert.equal(await a.vault.read(a.vault.getAbstractFileByPath('04 Daily/test.md')),'Online journal');
  assert.equal(s.effects,0);assert.equal(p.status,'Synced');
  assert.ok(!JSON.stringify(a.pluginData).includes('Online journal'));
  assert.ok(!JSON.stringify(a.pluginData).includes('test-only-token'));
});
test('offline edit and exact queued operation survive restart', async () => {
  const a=app(),s=server([['Daily.md','Base']]);let p=await connector(a,s);await p.sync();
  a.vault.text.set('Daily.md','Offline edit');s.offline=true;await p.sync();
  assert.equal(p.state.pending.length,1);const operation=p.state.pending[0].body.operation_id;
  p=await connector(a,s);assert.equal(p.state.pending[0].body.operation_id,operation);
  s.offline=false;await p.sync();assert.equal(s.documents.get('Daily.md').content,'Offline edit');assert.equal(s.effects,1);
});
test('unknown local file is preserved as conflict, not overwritten', async () => {
  const a=app(),s=server([['Daily.md','Remote']]);await a.vault.create('Daily.md','Unsent local');
  const p=await connector(a,s);await p.sync();
  assert.equal(await a.vault.read(a.vault.getAbstractFileByPath('Daily.md')),'Unsent local');
  assert.equal(s.documents.get('Daily.md').content,'Remote');assert.equal(p.status,'Conflict — review versions');
});
test('server receipt lost in transit replays once after restart', async () => {
  const a=app(),s=server([['Daily.md','Base']]);let p=await connector(a,s);await p.sync();a.vault.text.set('Daily.md','New');
  let fail=true;p.api=async (path,body)=>{const r=await s.api(path,body);if(path==='/operations'&&fail){fail=false;throw new Error('response lost');}return r;};
  await p.sync();assert.equal(s.effects,1);assert.equal(p.state.pending.length,1);
  p=await connector(a,s);await p.sync();assert.equal(s.effects,1);assert.equal(p.state.pending.length,0);
});
test('a device without SecretStorage refuses insecure fallback', async () => {
  const a=app();delete a.secretStorage;const p=new Connector(a);await p.onload();assert.equal(p.ready,false);assert.equal(a.pluginData,undefined);
});

test('queued edit followed by two offline renames preserves identity',async () => {
  const a=app(),s=server([['Daily.md','Base']]);const p=await connector(a,s);await p.sync();
  const original=s.documents.get('Daily.md').document_id;
  a.vault.text.set('Daily.md','Offline revised');await p.collect();
  await a.vault.rename(a.vault.getAbstractFileByPath('Daily.md'),'Intermediate.md');await p.eventTail;
  await a.vault.rename(a.vault.getAbstractFileByPath('Intermediate.md'),'Final.md');await p.eventTail;
  await p.sync();await p.sync();
  assert.equal(s.documents.size,1);assert.equal(s.documents.get('Final.md').document_id,original);
  assert.equal(s.documents.get('Final.md').content,'Offline revised');
});

test('local delete archives and restore remains recoverable',async () => {
  const a=app(),s=server([['Daily.md','Base']]);const p=await connector(a,s);await p.sync();
  const original=s.documents.get('Daily.md').document_id;
  await a.vault.trash(a.vault.getAbstractFileByPath('Daily.md'));await p.sync();
  assert.equal(s.documents.get('Daily.md').archived,true);
  await a.vault.create('Daily.md','Base');await p.sync();
  assert.equal(s.documents.get('Daily.md').archived,false);assert.equal(s.documents.get('Daily.md').document_id,original);
});
