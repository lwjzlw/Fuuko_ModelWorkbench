// Built-in CLI shell sources (e.g. agy_cli) are listed read-only: the save button is disabled.
const fs=require('fs'),path=require('path'),assert=require('assert');
const source=fs.readFileSync(path.join(__dirname,'..','static','app.js'),'utf8');
const start=source.indexOf('function renderProviderList('),end=source.indexOf('function openProviderSettings(',start);
assert(start>0&&end>start,'provider list/edit functions not found');
const fields={};
const node=()=>({value:'',checked:false,disabled:false,required:false,textContent:'',children:[],
  replaceChildren(){this.children=[];},append(...n){this.children.push(...n);},querySelector(){return null;}});
const $=id=>fields[id]??=node();
const el=(tag,cls,text)=>({tag,cls,textContent:text||'',children:[],append(...n){this.children.push(...n);}});
const button=(label,icon,action,cls)=>({cls,action,children:[],append(...n){this.children.push(...n);}});
const state={providerEditVersion:0,providerEditingId:null,providers:[
  {id:'agy_cli',label:'Antigravity CLI (agy)',vendor:'Google Antigravity CLI',protocol:'cli_agy',configured:true,readonly:true,builtin:true,auth:{mode:'none'}},
  {id:'api1',label:'API',vendor:'custom',protocol:'anthropic',configured:true,auth:{mode:'bearer'}}]};
const api=new Function('$','state','el','button',`
 const renderProviderPromptCache=()=>{},renderProviderTimeout=()=>{},renderProviderAuth=()=>{},renderProviderTemplateHint=()=>{};
 ${source.slice(start,end)}
 return {renderProviderList,editProvider};
`)($,state,el,button);
api.editProvider('agy_cli');
assert.strictEqual($('saveProvider').disabled,true);
assert.match($('saveProvider').textContent,/内置来源/);
assert.strictEqual($('deleteProvider').hidden,true,'built-in sources cannot be deleted');
const rows=$('providerList').children;
assert.strictEqual(rows.length,2);
assert.match(rows[0].children[1].textContent,/内置 · 只读/);
assert.doesNotMatch(rows[1].children[1].textContent,/只读/);
api.editProvider('api1');
assert.strictEqual($('saveProvider').disabled,false);
assert.strictEqual($('saveProvider').textContent,'保存修改');
assert.strictEqual($('deleteProvider').hidden,false,'an API source can be deleted');
api.editProvider(null);
assert.strictEqual($('deleteProvider').hidden,true,'nothing to delete while adding a new source');
console.log('cli_source_ui test ok');
