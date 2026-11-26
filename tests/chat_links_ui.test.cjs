// Offline UI check for chat links / cross-chat continuation. No server, no model, no runtime data.
const fs=require('fs'),path=require('path'),assert=require('assert');
const root=path.join(__dirname,'..','static');
const source=fs.readFileSync(path.join(root,'app.js'),'utf8');
const html=fs.readFileSync(path.join(root,'index.html'),'utf8');
const css=fs.readFileSync(path.join(root,'style.css'),'utf8');
function section(start,end){const a=source.indexOf(start),b=source.indexOf(end,a);assert(a>=0&&b>a,'missing section '+start);return source.slice(a,b);}

function node(tag,cls='',text=''){
  const n={tag,className:cls,textContent:text===undefined?'':String(text),children:[],listeners:{},hidden:false,disabled:false,type:'',title:'',value:'',style:{},open:false,
    append(...kids){for(const k of kids){k.parent=this;this.children.push(k);}},
    replaceChildren(...kids){this.children=[];this.append(...kids);},
    remove(){if(this.parent)this.parent.children=this.parent.children.filter(c=>c!==this);},
    addEventListener(type,fn){(this.listeners[type]||(this.listeners[type]=[])).push(fn);},
    fire(type,event={}){return Promise.all((this.listeners[type]||[]).map(fn=>fn({stopPropagation(){},...event})));},
    focus(){},setAttribute(key,value){this[key]=value;},showModal(){this.open=true;},close(){this.open=false;this.fire('close');},
    getBoundingClientRect(){return {left:10,right:50,top:10,bottom:30};},
    all(cls){const out=[];for(const c of this.children){if(String(c.className).split(' ').includes(cls))out.push(c);out.push(...c.all(cls));}return out;},
    allText(){return [this.textContent,...this.children.map(c=>c.allText())].join(' ');}
  };
  return n;
}
function setup({chat,chats=[],responses={}}={}){
  const ids={};for(const id of ['chatLinks','chatLinkActions','continueChat','linkOldChat','promptInput','linkChatDialog','linkChatSearch','linkChatList'])ids[id]=node('div');
  const calls=[],loaded=[],refreshed=[],toasts=[],confirms=[];let confirmAnswer=true;
  const state={chat,project:{id:'p1'},projects:[{id:'p1',name:'当前项目',path:'D:/Synthetic/One'},{id:'p2',name:'目标项目',path:'D:/Synthetic/Two'}],menu:null};
  const env={
    state,$:id=>ids[id],el:node,
    button:(label,iconName,action)=>{const b=node('button','',label);b.addEventListener('click',action);return b;},
    api:async(url,body)=>{calls.push({url,body});const key=url.split('?')[0];const r=responses[key];if(r instanceof Error)throw r;return typeof r==='function'?r(body):(r||{});},
    guarded:async fn=>{try{return await fn();}catch(e){env.lastError=e;return null;}},
    toast:t=>toasts.push(t),providerLabel:id=>({claude:'Claude',deepseek:'DeepSeek'}[id]||id),
    loadChat:async id=>{loaded.push(id);state.chat={id,title:'新对话',project_id:calls.findLast(c=>c.url==='/api/chat/continue')?.body?.project_id||'p1',messages:[]};state.project=state.projects.find(p=>p.id===state.chat.project_id);},
    refreshChats:async id=>refreshed.push(id),
    saveComposerDraft:()=>{env.savedDraft=ids.promptInput.value;},resizePrompt:()=>{},updateComposer:()=>{env.composerUpdated=true;},dirtyCanLeave:()=>!env.keepDirtyDraft,
    closeMenu:()=>{state.menu?.remove();state.menu=null;},
    window:{confirm:msg=>{confirms.push(msg);return confirmAnswer;}},
    document:{body:node('body')},innerWidth:1200,innerHeight:800
  };
  const names=Object.keys(env);
  const h=new Function(...names,`${section('// CHAT_LINKS_START','// CHAT_LINKS_END')}
    return {renderChatLinks,chatLinkLists,continueInNewChat,unlinkChat,linkCandidates,openLinkPicker,renderLinkPicker,linkChat,openLinkedChat,chatLinkState};`)(...names.map(n=>env[n]));
  return {h,env,ids,state,calls,loaded,refreshed,toasts,confirms,setConfirm:v=>{confirmAnswer=v;}};
}
const flush=()=>new Promise(r=>setImmediate(r));

(async()=>{
  // Static wiring: entry buttons, link strip, picker dialog, updateView hook and theme-safe CSS.
  for(const id of ['continueChat','linkOldChat','chatLinks','chatLinkActions','linkChatDialog','linkChatSearch','linkChatList'])assert(html.includes(`id="${id}"`),'index.html missing #'+id);
  assert(html.includes('在新对话中接续')&&html.includes('关联旧对话'));
  assert(/function updateView\(\)\{[^\n]*renderChatLinks\(\)/.test(source),'updateView must render chat links');
  assert(css.includes('.chat-link-chip')&&!/\.chat-link[^{]*\{[^}]*#[0-9a-f]{3,6}/i.test(css),'chat link styles must use theme variables');

  // 1. Missing fields render nothing and are treated as empty arrays.
  {const t=setup({chat:{id:'c1',title:'当前',project_id:'p1'}});
   assert.deepStrictEqual(t.h.chatLinkLists(t.state.chat),{links:[],linked_from:[]});
   assert.deepStrictEqual(t.h.chatLinkLists(null),{links:[],linked_from:[]});
   assert.deepStrictEqual(t.h.chatLinkLists({links:null,linked_from:'x'}),{links:[],linked_from:[]});
   t.h.renderChatLinks();
   assert.strictEqual(t.ids.chatLinks.hidden,true);assert.strictEqual(t.ids.chatLinks.children.length,0);
   assert.strictEqual(t.ids.chatLinkActions.hidden,false);
   t.state.chat=null;t.h.renderChatLinks();
   assert.strictEqual(t.ids.chatLinkActions.hidden,true);assert.strictEqual(t.ids.continueChat.disabled,true);}

  // 2. Links render as compact chips with source/model, jump on title click; linked_from shows a count.
  {const t=setup({chat:{id:'c1',title:'当前',project_id:'p1',
     links:[{source_chat_id:'s1',title:'旧对话 A',provider:'claude',model:'opus',project_id:'p1'},{source_chat_id:'s2',title:'',provider:'deepseek',model:''}],
     linked_from:[{target_chat_id:'t1',title:'后续 1'},{target_chat_id:'t2',title:'后续 2'}]}});
   t.h.renderChatLinks();
   const box=t.ids.chatLinks;assert.strictEqual(box.hidden,false);
   const chips=box.all('chat-link-chip');assert.strictEqual(chips.length,2);
   assert(box.allText().includes('已关联：'));
   assert(chips[0].allText().includes('旧对话 A')&&chips[0].allText().includes('（Claude · opus）'));
   assert(chips[1].allText().includes('未命名对话')&&chips[1].allText().includes('（DeepSeek）'));
   assert.strictEqual(chips[0].all('chat-link-remove')[0].textContent,'取消关联');
   const from=box.all('chat-linked-from')[0];assert.strictEqual(from.textContent,'已被 2 个对话接续');
   await chips[0].all('chat-link-title')[0].fire('click');await flush();
   assert.deepStrictEqual(t.loaded,['s1']);
   // Several continuations open a menu; choosing one jumps there.
   t.state.chat={id:'c9',linked_from:[{target_chat_id:'t1',title:'后续 1'},{target_chat_id:'t2',title:'后续 2'}]};
   t.h.renderChatLinks();await t.ids.chatLinks.all('chat-linked-from')[0].fire('click');
   assert(t.state.menu&&t.state.menu.children.length===2);
   await t.state.menu.children[1].fire('click');await flush();
   assert.deepStrictEqual(t.loaded.slice(-1),['t2']);assert.strictEqual(t.state.menu,null);}

  // 3. Unlink asks first and posts {chat_id, source_chat_id}; declining sends nothing.
  {const t=setup({chat:{id:'c1',links:[{source_chat_id:'s1',title:'旧对话 A'}]},responses:{'/api/chat/unlink':{links:[]}}});
   t.h.renderChatLinks();
   t.setConfirm(false);await t.ids.chatLinks.all('chat-link-remove')[0].fire('click');await flush();
   assert.strictEqual(t.calls.length,0);assert(t.confirms[0].includes('旧对话 A'));
   t.setConfirm(true);await t.ids.chatLinks.all('chat-link-remove')[0].fire('click');await flush();
   assert.deepStrictEqual(t.calls,[{url:'/api/chat/unlink',body:{chat_id:'c1',source_chat_id:'s1'}}]);
   assert.deepStrictEqual(t.state.chat.links,[]);assert.strictEqual(t.ids.chatLinks.hidden,true);
   assert(t.toasts.includes('已取消关联'));}

  // 4. Continue creates the new chat, refreshes the sidebar, switches and pre-fills without sending.
  {const t=setup({chat:{id:'c1',title:'当前',project_id:'p1'},responses:{'/api/chat/continue':{chat:{id:'n1',project_id:'p1'}}}});
   await t.h.continueInNewChat('p1');
   assert.deepStrictEqual(t.calls,[{url:'/api/chat/continue',body:{source_chat_id:'c1',project_id:'p1'}}]);
   assert.deepStrictEqual(t.refreshed,['p1']);assert.deepStrictEqual(t.loaded,['n1']);
   assert.strictEqual(t.state.chat.id,'n1');
   assert.strictEqual(t.ids.promptInput.value,'继续上一个对话的工作');assert.strictEqual(t.env.savedDraft,'继续上一个对话的工作');
   assert(t.env.composerUpdated);assert(!t.calls.some(c=>c.url.includes('/send')||c.url.includes('/run')),'must not auto-send');
   assert.strictEqual(t.h.chatLinkState.continuing,false);
   // An existing draft in the new chat is kept; a failed continue keeps the current chat.
   const t2=setup({chat:{id:'c1',project_id:'p1'},responses:{'/api/chat/continue':{chat:{id:'n2',project_id:'p1'}}}});
   t2.ids.promptInput.value='我的草稿';await t2.h.continueInNewChat('p1');
   assert.strictEqual(t2.ids.promptInput.value,'我的草稿');
   const t3=setup({chat:{id:'c1',project_id:'p1'},responses:{'/api/chat/continue':new Error('失败')}});
   await assert.rejects(t3.h.continueInNewChat('p1'));assert.strictEqual(t3.state.chat.id,'c1');assert.strictEqual(t3.loaded.length,0);
   assert.strictEqual(t3.h.chatLinkState.continuing,false);}

  // Destination selection defaults to the source project; cancelling creates nothing.
  {const t=setup({chat:{id:'c1',title:'源对话',project_id:'p1'},responses:{'/api/chat/continue':{chat:{id:'n1',project_id:'p2'}}}});
   t.state.projects.push({id:'archived',name:'已归档',archived:true,path:'D:/Synthetic/Archived'});
   await t.h.continueInNewChat();let picker=t.h.chatLinkState.continuePicker;
   assert(picker.dialog.open);assert.strictEqual(picker.select.value,'p1');assert.strictEqual(picker.select.children.length,2);
   assert.strictEqual(t.calls.length,0);picker.dialog.close();assert.strictEqual(t.h.chatLinkState.continuePicker,null);
   await t.h.continueInNewChat();picker=t.h.chatLinkState.continuePicker;picker.select.value='p2';await picker.select.fire('change');
   assert(picker.dialog.allText().includes('D:/Synthetic/Two'));
   await picker.dialog.children[0].fire('submit',{preventDefault(){}});await flush();
   assert.deepStrictEqual(t.calls,[{url:'/api/chat/continue',body:{source_chat_id:'c1',project_id:'p2'}}]);
   assert.deepStrictEqual(t.refreshed,['p2']);assert.strictEqual(t.state.project.id,'p2');assert.strictEqual(t.state.chat.id,'n1');
   assert.strictEqual(t.h.chatLinkState.continuePicker,null);assert(t.toasts[0].includes('目标项目'));
   assert(!t.calls.some(c=>c.url.includes('/send')));}

  // Dirty-state cancellation and invalid destinations do not create orphaned chats.
  {const t=setup({chat:{id:'c1',project_id:'p1'}});t.env.keepDirtyDraft=true;
   await t.h.continueInNewChat('p2');assert.strictEqual(t.calls.length,0);
   t.env.keepDirtyDraft=false;await assert.rejects(t.h.continueInNewChat('missing'),/目标项目/);
   assert.strictEqual(t.calls.length,0);}

  // 5. Picker lists same-project chats, excludes self and linked ones, filters by title, then links.
  {const chats=[{id:'c1',title:'当前'},{id:'s1',title:'已关联'},{id:'a',title:'部署脚本',provider:'claude',model:'opus'},{id:'b',title:'前端 Bug'}];
   const t=setup({chat:{id:'c1',project_id:'p1',links:[{source_chat_id:'s1',title:'已关联'}]},
     responses:{'/api/chats':{chats},'/api/chat/link':body=>({links:[{source_chat_id:'s1',title:'已关联'},{source_chat_id:body.source_chat_id,title:'部署脚本'}]})}});
   assert.deepStrictEqual(t.h.linkCandidates(chats,t.state.chat,'').map(c=>c.id),['a','b']);
   assert.deepStrictEqual(t.h.linkCandidates(chats,t.state.chat,'bug').map(c=>c.id),['b']);
   await t.h.openLinkPicker();
   assert.strictEqual(t.calls[0].url,'/api/chats?project_id=p1');assert(t.ids.linkChatDialog.open);
   assert.strictEqual(t.ids.linkChatList.all('link-chat-option').length,2);
   t.ids.linkChatSearch.value='部署';t.h.renderLinkPicker();
   const options=t.ids.linkChatList.all('link-chat-option');assert.strictEqual(options.length,1);
   await options[0].fire('click');await flush();
   assert.deepStrictEqual(t.calls[1],{url:'/api/chat/link',body:{chat_id:'c1',source_chat_id:'a'}});
   assert.strictEqual(t.state.chat.links.length,2);assert.strictEqual(t.ids.linkChatDialog.open,false);
   assert.strictEqual(t.ids.chatLinks.all('chat-link-chip').length,2);
   t.ids.linkChatSearch.value='不存在';t.h.renderLinkPicker();
   assert(t.ids.linkChatList.allText().includes('没有标题匹配的对话'));}

  console.log('chat_links_ui_test OK');
})().catch(error=>{console.error(error);process.exit(1);});
