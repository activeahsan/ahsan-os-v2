// Scripted SSR smoke check only; not browser/mobile or live-provider evidence.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const require=createRequire(import.meta.url),ts=require('typescript'),React=require('react');
const {renderToStaticMarkup}=require('react-dom/server');let reads=0;
const exports={};
function localRequire(name){
 if(name==='@/lib/client')return {request(){reads++;throw new Error('Collapsed modules must not fetch private records');},label:v=>v};
 if(name==='./common')return {
  Panel:({title,children})=>React.createElement('section',null,React.createElement('h2',null,title),children),
  Failure:()=>React.createElement('p',null,'Unavailable'),Status:({value})=>React.createElement('span',null,value),
 };
 return require(name);
}
vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../components/command-center/personal-workspaces.tsx',import.meta.url),'utf8'),{
 compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,jsx:ts.JsxEmit.ReactJSX},
}).outputText,{exports,require:localRequire,Date,Object,JSON,Error,crypto:globalThis.crypto});
const markup=renderToStaticMarkup(React.createElement(exports.PersonalWorkspaces));
for(const title of ['Reading &amp; Learning','Screen Time','Journal photos'])assert.ok(markup.includes(title));
assert.equal((markup.match(/<details/g)||[]).length,3);assert.equal(reads,0);
assert.ok(!markup.includes('Synthetic'));assert.ok(!markup.includes('type="file"'));
console.log(JSON.stringify({passed:7,kind:'scripted collapsed SSR; no private reads; browser, mobile and interactive submission remain separate checks'}));
