import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const read=file=>readFileSync(new URL('../'+file,import.meta.url),'utf8');
let checks=0;
const widgets=read('components/command-center/widgets.tsx');
assert.ok(widgets.includes("data.assistant_url??'https://chatgpt.com/'"));checks++;
assert.ok(widgets.includes('Discuss in ChatGPT'));checks++;
assert.ok(widgets.includes('data.notification_url&&'));checks++;
assert.ok(widgets.includes("label(data.notification_channel??'')"));checks++;
const views=read('components/command-center/views.tsx');
assert.ok(views.includes("today.data?.assistant_url??'https://chatgpt.com/'"));checks++;
assert.ok(!views.includes('Log or schedule in Telegram'));checks++;
for(const file of ['widgets','actions','index','prayers','repair-controls','assistant']){
 assert.ok(!read('components/command-center/'+file+'.tsx').includes('Telegram'));checks++;
}
const contracts=read('lib/contracts.ts');
for(const field of ['assistant_url:', 'notification_url:', 'notification_channel:']){
 assert.ok(contracts.includes(field));checks++;
}
// Snapshot failure stays visible; an unavailable read must not become an empty list.
assert.ok(read('components/command-center/index.tsx').includes('Showing the last successful snapshot. Refresh failed.'));checks++;
console.log(JSON.stringify({passed:checks,kind:'targeted website source contracts; not browser or phone acceptance'}));
