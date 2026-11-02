// Synthetic loopback fixture only; never uses a production owner or ledger.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
const require=createRequire(import.meta.url);
const {chromium}=require(require.resolve('playwright',{paths:[process.env.AHSAN_QA_PACKAGES]}));
const browser=await chromium.launch({headless:true,channel:'chrome'});
const page=await browser.newPage({extraHTTPHeaders:{Origin:'http://127.0.0.1:4320'}});const errors=[];page.on('pageerror',e=>errors.push(e.message));
const base='http://127.0.0.1:4320';let scenarios=0;
try{
 for(const width of [390,1440]){
  await page.setViewportSize({width,height:1000});await page.goto(base+'/?view=finance&clock=12');
  await page.getByRole('heading',{name:'Finance & budgeting',exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:join(tmpdir(),'os011-finance-empty-'+width+'.png'),fullPage:true});scenarios++;
 }
 const initial=await page.request.post(base+'/api/workspace/read',{data:{name:'finance',arguments:{}}});const originalCount=(await initial.json()).accounts.length;
 await page.getByRole('button',{name:'Add account',exact:true}).click();
 await page.getByLabel('Name',{exact:true}).fill('Synthetic QA cash');
 await page.getByLabel('Opening balance').fill('1000.01');
 await page.getByRole('button',{name:'Review exact change'}).click();
 await page.getByRole('heading',{name:'Review financial change',exact:true}).waitFor();
 const check=await page.request.post(base+'/api/workspace/read',{data:{name:'finance',arguments:{}}});assert.equal((await check.json()).accounts.length,originalCount);
 await page.getByRole('button',{name:'Confirm these exact financial changes'}).click();
 await page.getByRole('heading',{name:'Canonical finance receipt',exact:true}).waitFor();
 const saved=await page.request.post(base+'/api/workspace/read',{data:{name:'finance',arguments:{}}});const a=(await saved.json()).accounts[0];assert.equal(a.balance_minor,'100001');scenarios++;
 await page.keyboard.press('Escape');await page.getByRole('button',{name:'+ Record transaction',exact:true}).click();
 await page.getByRole('dialog').locator('select').nth(1).selectOption(a.record_id);await page.getByLabel('Amount',{exact:true}).fill('3.01');
 await page.getByRole('button',{name:'Review exact change'}).click();await page.getByRole('button',{name:'Confirm these exact financial changes'}).click();
 await page.getByRole('heading',{name:'Canonical finance receipt',exact:true}).waitFor();await page.keyboard.press('Escape');
 await page.getByRole('button',{name:'Transactions',exact:true}).click();await page.getByText('Evidence & postings').first().waitFor();
 const final=await page.request.post(base+'/api/workspace/read',{data:{name:'finance',arguments:{}}});const data=await final.json();assert.equal(data.accounts[0].balance_minor,'99700');assert.equal(data.summary.spending_minor,'301');scenarios++;
 for(const width of [320,390,1440]){
  await page.setViewportSize({width,height:1000});await page.getByRole('button',{name:'Overview',exact:true}).click();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);await page.screenshot({path:join(tmpdir(),'os011-finance-populated-'+width+'.png'),fullPage:true});scenarios++;
 }
 await page.getByRole('button',{name:'Planning',exact:true}).click();await page.getByRole('button',{name:'Add budget',exact:true}).click();
 await page.getByLabel('Amount',{exact:true}).fill('200');await page.getByRole('button',{name:'Review exact change'}).click();
 await page.getByRole('heading',{name:'Review financial change',exact:true}).waitFor();await page.keyboard.press('Escape');scenarios++;
 assert.deepEqual(errors,[]);console.log(JSON.stringify({passed:scenarios,viewports:[320,390,1440],synthetic_account_expense_readback:true,preview_does_not_post:true,browser:'Chromium',real_iPhoneSafari:false}));
}finally{await browser.close();}
