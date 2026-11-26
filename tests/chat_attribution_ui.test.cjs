// Offline UI check: logical work-item attribution chip in the chat link strip. No server, no model.
const fs=require('fs'),path=require('path'),assert=require('assert');
const root=path.join(__dirname,'..','static');
const source=fs.readFileSync(path.join(root,'app.js'),'utf8');
const css=fs.readFileSync(path.join(root,'style.css'),'utf8');
const a=source.indexOf('// CHAT_LINKS_START'),b=source.indexOf('// CHAT_LINKS_END',a);
assert(a>=0&&b>a,'missing CHAT_LINKS section');
function node(tag,cls='',text=''){
  const n={tag,className:cls,textContent:String(text??''),children:[],listeners:{},hidden:false,disabled:false,title:'',type:'',
    append(...kids){for(const k of kids){k.parent=this;this.children.push(k);}},
    replaceChildren(...kids){this.children=[];this.append(...kids);},
    addEventListener(type,fn){(this.listeners[type]||(this.listeners[type]=[])).push(fn);},
    all(c){const out=[];for(const k of this.children){if(String(k.className).split(' ').includes(c))out.push(k);out.push(...k.all(c));}return out;}};
  return n;
}
function setup(chat){
  const ids={};for(const id of ['chatLinks','chatLinkActions','continueChat','linkOldChat'])ids[id]=node('div');
  const env={state:{chat,project:{id:'p1'}},$:id=>ids[id],el:node,button:()=>node('button'),api:async()=>({}),guarded:async f=>f(),
    toast(){},providerLabel:x=>x,loadChat:async()=>{},refreshChats:async()=>{},saveComposerDraft(){},resizePrompt(){},updateComposer(){},
    closeMenu(){},window:{confirm:()=>true},document:{body:node('body')},innerWidth:1200,innerHeight:800};
  const names=Object.keys(env);
  const h=new Function(...names,source.slice(a,b)+'\nreturn {renderChatLinks};')(...names.map(k=>env[k]));
  return {h,ids};
}
// 1. Attribution alone makes the strip visible with one chip; note goes to the tooltip.
{const t=setup({id:'c1',title:'x',attribution:{work_item:'MW-WI-008',note:'接续窗口'}});
 t.h.renderChatLinks();
 assert.strictEqual(t.ids.chatLinks.hidden,false);
 const tags=t.ids.chatLinks.all('chat-work-item');
 assert.strictEqual(tags.length,1);assert.strictEqual(tags[0].textContent,'工作项：MW-WI-008');assert.strictEqual(tags[0].title,'接续窗口');}
// 2. No attribution and no links: hidden, nothing rendered (old chats unchanged).
{const t=setup({id:'c1',title:'x',attribution:null});t.h.renderChatLinks();
 assert.strictEqual(t.ids.chatLinks.hidden,true);assert.strictEqual(t.ids.chatLinks.children.length,0);}
// 3. Attribution plus links: chip first, link chips still rendered.
{const t=setup({id:'c1',title:'x',attribution:{work_item:'小项目:gal',note:''},links:[{source_chat_id:'s1',title:'旧',provider:'p',model:'m'}]});
 t.h.renderChatLinks();
 assert.strictEqual(t.ids.chatLinks.children[0].className,'chat-work-item');
 assert.strictEqual(t.ids.chatLinks.all('chat-link-chip').length,1);
 assert.ok(t.ids.chatLinks.children[0].title.includes('文件未移动'));}
assert(/\.chat-work-item\{[^}]*var\(--/.test(css)&&!/\.chat-work-item\{[^}]*#[0-9a-f]{3,6}/i.test(css),'chip must use theme variables');
console.log('chat_attribution_ui ok');
