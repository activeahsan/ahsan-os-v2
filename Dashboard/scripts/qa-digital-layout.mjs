// Loopback-only synthetic UI verification. Never sends real device records.
import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
const require=createRequire(import.meta.url);
const {chromium}=require(require.resolve('playwright',{paths:[process.env.AHSAN_QA_PACKAGES]}));
const browser=await chromium.launch({headless:true,channel:'chrome'});
const folder=join(tmpdir(),'ahsan-digital-layout-qa');await mkdir(folder,{recursive:true});
const errors=[];let mode='empty',failPreview=false,confirmCalls=0;
const data={period:{start:'2026-10-14',end:'2026-10-20'},policy:{revision:1,categories:['Other / Unclassified'],rules:[],exclude_apps:[],exclude_domains:[],share_domains:false,idle_threshold_seconds:180},devices:[],daily:[],top_apps:[],top_domains:[],categories:[],timeline:[],iphone:{records:[{on:'2026-10-19',total_minutes:300}],possibly_incomplete:false},interpretation:'Synthetic fixture. No XP; unknown is not sleep.',query_truncated:false,timeline_truncated:false};
try{
 const page=await browser.newPage({reducedMotion:'reduce'});page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/api/workspace/preview',route=>failPreview?route.fulfill({status:409,json:{error:'Synthetic registration failure: refresh and retry.'}}):route.fulfill({json:{action_id:'synthetic-preview',fingerprint:'0'.repeat(64),state:'proposed',preview:[{operation:'digital_enroll',parameters:{label:'Synthetic PC',own_windows_user_consent:true}}]}}));
 await page.route('**/api/workspace/confirm',route=>{confirmCalls++;return route.fulfill({status:403,json:{error:'No confirmation authorized in this fixture'}});});
 await page.route('**/api/workspace/read',async route=>{
  const request=route.request().postDataJSON();if(request.name!=='digital_activity')return route.continue();
  const fixture=structuredClone(data);
  if(mode==='populated'){
   fixture.devices=[{device_id:'synthetic',label:'Synthetic Windows PC',revision:1,state:'active',collector_state:'running',connection:'online',last_seen_at:'2026-10-20T04:00:00Z',last_upload_at:'2026-10-20T04:00:00Z',last_interval_end:'2026-10-20T03:55:00Z',browser_available:false,buffered:0}];
   fixture.daily=[{device_id:'synthetic',on:'2026-10-20',active:3600,input_idle:1800,passive_media:0,locked:0,unknown:0,excluded:0,unavailable:0,untracked_seconds:900,captured_seconds:5400}];
   fixture.top_apps=[{name:'synthetic-app.exe',seconds:5400}];fixture.categories=[{name:'Other / Unclassified',seconds:5400,active_seconds:3600}];
   fixture.hourly=[{device_id:'synthetic',start:'2026-10-20T09:00:00+05:00',active:1800,input_idle:900,passive_media:0,locked:0,unknown:0,excluded:0,unavailable:0}];
   fixture.watchlist={domains:[{name:'avoid.example',seconds:60}],configured_domains:['avoid.example'],notifications_enabled:false};
  }
  await route.fulfill({json:fixture});
 });
 for(const width of [390,1440]){
  await page.setViewportSize({width,height:1000});
  for(mode of ['empty','populated']){
   await page.goto('about:blank');
   await page.goto('http://127.0.0.1:4320/?view=pillars&clock=12#digital-activity');
   const panel=page.locator('#digital-activity');await panel.getByRole('button',{name:'Today',exact:true}).waitFor();
   await page.evaluate(()=>document.fonts.ready);
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${width}px overflow`);
   if(mode==='populated')await panel.getByText('synthetic-app.exe',{exact:true}).waitFor();
   else await panel.getByText('Connect your Windows PC',{exact:true}).waitFor();
   assert.equal(await panel.locator('table').count(),mode==='empty'?0:1);
   if(mode==='empty'){
    assert.equal(await panel.getByText('Not tracked yet',{exact:true}).count(),2);
    await panel.getByRole('link',{name:'Set up Windows tracking'}).click();
    assert.equal(await panel.locator('#digital-setup').evaluate(e=>e.open),true);
    await panel.getByText('Start Setup.cmd',{exact:true}).waitFor();
    await panel.locator('#digital-setup input[type=checkbox]').check();
    await panel.getByRole('button',{name:'Review registration',exact:true}).click();
    const heading=panel.getByRole('heading',{name:'Review exact change'});await heading.waitFor();
    await page.waitForFunction(()=>document.activeElement?.classList.contains('da-feedback'));
    const bounds=await heading.boundingBox();assert.ok(bounds&&bounds.y>=0&&bounds.y<1000,'Registration preview must scroll into view');
    await panel.getByRole('button',{name:'Confirm these exact changes'}).waitFor();
    await panel.getByRole('button',{name:'Hide preview / credential'}).click();
    failPreview=true;await panel.getByRole('button',{name:'Review registration',exact:true}).click();
    await panel.getByText('Synthetic registration failure: refresh and retry.',{exact:true}).waitFor();
    await page.waitForFunction(()=>document.activeElement?.classList.contains('da-feedback'));failPreview=false;
    await panel.locator('#digital-setup summary').click();
   }else{
    await panel.getByText('1h 0m',{exact:true}).first().waitFor();
    await panel.getByText('avoid.example',{exact:true}).waitFor();
    assert.equal(await panel.locator('.da-hourly>div').count(),24);
    assert.equal(await panel.locator('th').count(),6);
   }
   const columns=await panel.locator('.da-source-grid').evaluate(e=>getComputedStyle(e).gridTemplateColumns.split(' ').length);
   assert.equal(columns,width<700?1:2);
   await panel.screenshot({path:join(folder,`${mode}-${width}.png`)});
  }
 }
 assert.deepEqual(errors,[]);assert.equal(confirmCalls,0);
 console.log(JSON.stringify({passed:true,scenarios:4,widths:[390,1440],empty_table_hidden:true,missing_not_zero:true,setup_link:true,registration_preview_focused:true,registration_error_focused:true,unapproved_confirmations:confirmCalls,console_errors:errors,synthetic_only:true,screenshots:folder}));
}finally{await browser.close();}
