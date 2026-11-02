// Synthetic loopback fixture only; never targets the hosted workspace.
import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
const require=createRequire(import.meta.url);
const {chromium}=require(require.resolve('playwright',{paths:[process.env.AHSAN_QA_PACKAGES]}));
const browser=await chromium.launch({headless:true,channel:'chrome'});
const root='http://127.0.0.1:4320',errors=[],checks=[];
try{
 const ctx=await browser.newContext({reducedMotion:'reduce'});const page=await ctx.newPage();
 page.on('pageerror',e=>errors.push(e.message));
 for(const width of [320,390]){
  await page.setViewportSize({width,height:844});
  for(const view of ['today','pillars','calendar','coach','insights','history','system']){
   await page.goto(root+'/?view='+view);await page.getByText('Core snapshot loaded',{exact:true}).waitFor();
   await page.evaluate(()=>document.fonts.ready);
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${width}px ${view} overflow`);
  }
  checks.push(width+'px direct views without page overflow');
 }
 await page.goto(root+'/?view=today');await page.getByText('Core snapshot loaded',{exact:true}).waitFor();
 await page.locator('[data-widget="commitments"] summary').filter({hasText:'Unresolved proposals'}).click();
 await page.locator('[data-widget="commitments"]').getByRole('button',{name:'Mark done',exact:true}).first().click();
 const dialog=page.getByRole('dialog');await dialog.waitFor();
 assert.equal(await dialog.getByLabel('Pillar',{exact:true}).count(),0);
 assert.equal(await dialog.getByText('Choose a logged completion',{exact:true}).count(),0);
 await dialog.getByRole('button',{name:'Today',exact:true}).click();
 const date=await dialog.locator('input[type="date"]').inputValue();
 await page.keyboard.press('Escape');
 await page.locator('[data-widget="commitments"]').getByRole('button',{name:'Mark done',exact:true}).first().click();
 assert.equal(await page.getByRole('dialog').locator('input[type="date"]').inputValue(),date);
 await page.keyboard.press('Escape');checks.push('Personal completion has no evidence-picker/pillar dead end; date draft survives close');
 await page.locator('[data-widget="daily-pulse"] summary').filter({hasText:/Prayer/i}).click();
 await page.getByText('No prayer XP or religious score. Unlogged remains unknown.',{exact:true}).waitFor();
 assert.equal(await page.getByRole('button',{name:'Done',exact:true}).count(),5);checks.push('optional prayer tracker loads shared unknown states');
 await page.goto(root+'/?view=history');await page.getByText('Core snapshot loaded',{exact:true}).waitFor();
 const technical=page.getByRole('checkbox',{name:'Show technical ingestion records'});assert.equal(await technical.isChecked(),false);
 await page.goto(root+'/?view=insights');await page.getByText('Core snapshot loaded',{exact:true}).waitFor();
 await page.goBack();await technical.waitFor();await page.goForward();await page.getByText('Observations & retained context',{exact:true}).waitFor();
 checks.push('History defaults and Back/Forward direct links');
 await page.goto(root+'/?view=system');await page.getByText('Check-in delivery decisions',{exact:true}).waitFor();
 await page.screenshot({path:join(tmpdir(),'ahsan-command-center-qa','system-390.png'),fullPage:true});
 assert.equal(errors.length,0,JSON.stringify(errors));console.log(JSON.stringify({status:'passed',checks,browserErrors:errors.length,realSafari:false}));
}finally{await browser.close();}
