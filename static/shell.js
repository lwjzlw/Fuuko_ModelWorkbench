"use strict";
// Shell behaviour shared by all views: follow-the-bottom scrolling, one right dock at a time,
// drag-resizable sidebar and dock (saved server-side via /api/ui-layout; widths reach CSS through
// --sidebar-width / --dock-width, served as /layout.css before first paint).
(() => {
const root=document.documentElement,body=document.body,area=$('messagesScroll'),list=$('messageList');
const LIMITS={sidebar:[200,520],dock:[320,1200]},MIN_MAIN=420,DEFAULTS={sidebar:264,dock:420};

// ---------------------------------------------------------------- follow the bottom
// Programmatic scrolls (follow.until) don't count; a user scroll decides whether we keep following.
// Wheel/touch/keys/scrollbar drags mark a user scroll; only those (or scrolls outside our own short window) decide following.
const userInput=()=>{follow.input=performance.now();};
for(const type of ['wheel','touchmove','pointerdown'])area.addEventListener(type,userInput,{passive:true});
document.addEventListener('keydown',e=>{if(['PageUp','PageDown','Home','End','ArrowUp','ArrowDown',' '].includes(e.key)&&!e.target.closest('input,textarea,select,[contenteditable]'))userInput();});
area.addEventListener('scroll',()=>{const user=performance.now()-(follow.input||0)<500;if(!user&&performance.now()<follow.until)return;follow.on=area.scrollHeight-area.scrollTop-area.clientHeight<48;paintJump();},{passive:true});
for(const type of ['pointerdown','keydown'])list.addEventListener(type,e=>{follow.touched=performance.now();follow.touchedTarget=e.target;},true);
// Opening a tool card, process notes or run details means the user is inspecting: stop following.
// A user-toggled section keeps the user's choice when the run finishes (otherwise live process notes fold away).
// Only a press on that section's own summary counts: the app opening or folding live work right after some
// other click (send, retry, an answer option) is not the user's choice.
list.addEventListener('toggle',e=>{const user=performance.now()-follow.touched<1500&&Boolean(e.target.querySelector?.(':scope>summary')?.contains(follow.touchedTarget));if(!user)return;e.target._userToggled=true;if(e.target.open){follow.on=false;paintJump();}},true);

// ---------------------------------------------------------------- one right dock at a time
const docks=[['memory',$('memoryPanel'),()=>$('closeMemories')?.click()],['delegation',$('delegationPanel'),()=>$('closeDelegations')?.click()],
  ['agent',$('agentInspector'),()=>closeAgentInspector(false)],
  ['work',document.getElementById('workPanel'),()=>globalThis.MWWorkMap?.close()]].filter(([,node])=>node);
let current='';
function syncDock(){
  const open=docks.filter(([,node])=>!node.hidden).map(([name])=>name);
  const opened=open.find(name=>name!==current)||open[0]||'';
  if(opened&&open.length>1)for(const [name,,close] of docks)if(name!==opened&&open.includes(name))close();
  current=opened;body.classList.toggle('dock-open',Boolean(current));body.dataset.dock=current;placeHandle(dockHandle,current?'dock':'');clampWidths();
}
const observer=new MutationObserver(syncDock);for(const [,node] of docks)observer.observe(node,{attributes:true,attributeFilter:['hidden']});

// ---------------------------------------------------------------- drag-resizable sidebar and dock
// pref = what the user chose (saved); the applied width is pref clamped to the current window, so a small
// window narrows the panels temporarily and they come back when the window grows again.
const cssVar=name=>name==='sidebar'?'--sidebar-width':'--dock-width';
const readVar=name=>parseInt(getComputedStyle(root).getPropertyValue(cssVar(name)),10)||DEFAULTS[name];
const pref={sidebar:readVar('sidebar'),dock:readVar('dock')};
const width=name=>readVar(name);
const splitAgent=()=>current==='agent'&&innerWidth>760&&innerWidth<=1100;
const docked=()=>innerWidth>1100||splitAgent();
function maxFor(name){
  if(name==='dock'&&!docked())return Math.max(LIMITS.dock[0],Math.min(LIMITS.dock[1],innerWidth-24));
  const other=name==='sidebar'?(current&&docked()?Math.min(pref.dock,maxFor('dock')):0):(splitAgent()||body.classList.contains('sidebar-collapsed')?0:width('sidebar'));
  return Math.max(LIMITS[name][0],Math.min(LIMITS[name][1],innerWidth-other-MIN_MAIN));
}
function apply(name){const [low]=LIMITS[name];root.style.setProperty(cssVar(name),Math.round(Math.max(low,Math.min(pref[name],maxFor(name))))+'px');}
function setWidth(name,value){const [low,high]=LIMITS[name];pref[name]=Math.round(Math.max(low,Math.min(high,value)));apply(name);}
function clampWidths(){if(innerWidth<=760)return;apply('sidebar');apply('dock');}
let saveTimer=0;
function save(){clearTimeout(saveTimer);saveTimer=setTimeout(()=>api('/api/ui-layout',{sidebar_width:pref.sidebar,dock_width:pref.dock,sidebar_collapsed:body.classList.contains('sidebar-collapsed')}).catch(()=>{}),250);}
function handle(name,label){
  const h=el('div','resize-handle resize-'+name);h.setAttribute('role','separator');h.setAttribute('aria-orientation','vertical');h.setAttribute('aria-label',label);h.tabIndex=0;h.title=label+'：拖动调整宽度，双击恢复默认';
  let drag=null,frame=0,pending=0;
  h.addEventListener('pointerdown',e=>{if(e.button!==0)return;e.preventDefault();drag={x:e.clientX,w:width(name)};h.setPointerCapture(e.pointerId);body.classList.add('resizing');h.classList.add('active');});
  h.addEventListener('pointermove',e=>{if(!drag)return;const dx=e.clientX-drag.x;pending=drag.w+(name==='sidebar'?dx:-dx);if(!frame)frame=requestAnimationFrame(()=>{frame=0;setWidth(name,Math.min(pending,maxFor(name)));h.setAttribute('aria-valuenow',String(width(name)));});});
  const end=()=>{if(!drag)return;drag=null;body.classList.remove('resizing');h.classList.remove('active');save();};
  h.addEventListener('pointerup',end);h.addEventListener('pointercancel',end);
  h.addEventListener('dblclick',()=>{setWidth(name,DEFAULTS[name]);save();});
  h.addEventListener('keydown',e=>{const step=e.shiftKey?64:16,d={ArrowLeft:-step,ArrowRight:step}[e.key];if(d===undefined)return;e.preventDefault();setWidth(name,Math.min(width(name)+(name==='sidebar'?d:-d),maxFor(name)));save();});
  body.append(h);return h;
}
const sidebarHandle=handle('sidebar','调整左侧栏宽度'),dockHandle=handle('dock','调整右侧面板宽度');
function placeHandle(h,name){h.hidden=!name;}
const syncSidebar=()=>{sidebarHandle.hidden=body.classList.contains('sidebar-collapsed');};
new MutationObserver(()=>{const collapsed=body.classList.contains('sidebar-collapsed');if(collapsed!==body._collapsed){body._collapsed=collapsed;syncSidebar();clampWidths();if(body._layoutReady)save();}}).observe(body,{attributes:true,attributeFilter:['class']});
addEventListener('resize',()=>{
  clearTimeout(clampWidths.t);
  if(current==='agent')clampWidths();
  else clampWidths.t=setTimeout(clampWidths,120);
});

// Restore the saved collapsed state without animating the sidebar in or out (two frames: after the first style pass).
api('/api/ui-layout').then(data=>{const layout=data.layout||{};if(innerWidth>760&&layout.sidebar_collapsed&&!body.classList.contains('sidebar-collapsed')){body.classList.add('resizing');body.classList.add('sidebar-collapsed');requestAnimationFrame(()=>requestAnimationFrame(()=>body.classList.remove('resizing')));}}).catch(()=>{}).finally(()=>{body._collapsed=body.classList.contains('sidebar-collapsed');body._layoutReady=true;syncSidebar();});
// Keep the alert in its own row above messages, including the timeline and its scroll controls.
syncDock();
// ---------------------------------------------------------------- overflow menus
// Rarely used buttons move into small "⋯" menus. The original elements are moved (same id, same handlers),
// so every feature and every caller keeps working; hidden/disabled states still come from their owners.
const menus=[];
function closeMenus(except){for(const m of menus)if(m!==except&&!m.panel.hidden){m.panel.hidden=true;m.trigger.setAttribute('aria-expanded','false');}}
function overflowMenu(host,{label,items,before=null,glyph='⋯',cls=''}){
  const nodes=items.map(id=>document.getElementById(id)).filter(Boolean);if(!host||!nodes.length)return null;
  const trigger=el('button','icon-button small mw-menu-trigger '+cls);trigger.type='button';trigger.textContent=glyph;trigger.title=label;trigger.setAttribute('aria-label',label);trigger.setAttribute('aria-haspopup','menu');trigger.setAttribute('aria-expanded','false');
  const panel=el('div','mw-menu');panel.hidden=true;panel.setAttribute('role','menu');panel.setAttribute('aria-label',label);
  for(const node of nodes){node.classList.add('mw-menu-item');node.setAttribute('role','menuitem');
    if(!node.textContent.trim()||node.id==='cliCommandsButton'){
      // Icon-only buttons get their accessible name as a visible label inside the menu.
      const text=node.getAttribute('aria-label')||node.title||'';if(text&&!node.querySelector('.mw-menu-label'))node.append(el('span','mw-menu-label',text));}
    panel.append(node);}
  host.insertBefore(trigger,before);document.body.append(panel);
  panel.id='actions-'+nodes[0].id;
  trigger.setAttribute('aria-controls',panel.id);
  const menu={trigger,panel,nodes,open(){closeMenus(menu);panel.hidden=false;panel.scrollTop=0;trigger.setAttribute('aria-expanded','true');place();},close(){panel.hidden=true;trigger.setAttribute('aria-expanded','false');}};
  const place=()=>{
    const r=trigger.getBoundingClientRect(),above=r.top-12,below=innerHeight-r.bottom-12;
    panel.style.maxHeight=Math.max(0,above,below)+'px';
    panel.style.left=Math.max(8,Math.min(r.right-panel.offsetWidth,innerWidth-panel.offsetWidth-8))+'px';
    panel.style.top=(panel.offsetHeight>below&&above>below?r.top-panel.offsetHeight-4:r.bottom+4)+'px';
  };
  const enabled=()=>nodes.filter(n=>!n.hidden&&!n.disabled&&n.getClientRects().length);
  trigger.addEventListener('click',e=>{
    e.stopPropagation();
    if(!panel.hidden)return menu.close();
    menu.open();
    if(!e.detail)enabled()[0]?.focus();
  });
  // Close after the item's own handler ran; keep open for disabled items.
  // Capture phase: decide before the item's own handler runs (it may disable itself, e.g. 收起 after collapsing).
  panel.addEventListener('click',e=>{const item=e.target.closest('.mw-menu-item');if(item&&!item.disabled)setTimeout(()=>menu.close(),0);},true);
  panel.addEventListener('keydown',e=>{
    if(e.key==='Escape'||e.key==='Tab'){
      // Restore the trigger before the browser continues tabbing in the toolbar.
      if(e.key==='Escape'){e.preventDefault();e.stopPropagation();}
      menu.close();trigger.focus();return;
    }
    const items=enabled(),i=items.indexOf(document.activeElement);
    if(e.key==='Home'||e.key==='End'){e.preventDefault();items[e.key==='Home'?0:items.length-1]?.focus();}
    else if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();const next=items[(i+(e.key==='ArrowDown'?1:-1)+items.length)%items.length];next?.focus();}
  });
  trigger.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&!panel.hidden){e.preventDefault();e.stopPropagation();menu.close();}
    if(e.key==='ArrowDown'||e.key==='ArrowUp'){
      e.preventDefault();menu.open();
      const items=enabled();
      items[e.key==='ArrowDown'?0:items.length-1]?.focus();
    }
  });
  // The trigger disappears when nothing inside is currently available.
  const sync=()=>{trigger.hidden=nodes.every(n=>n.hidden);if(trigger.hidden)menu.close();else if(!panel.hidden)place();};new MutationObserver(sync).observe(panel,{attributes:true,subtree:true,attributeFilter:['hidden']});sync();
  menus.push(menu);return menu;
}
document.addEventListener('pointerdown',e=>{if(!e.target.closest('.mw-menu,.mw-menu-trigger'))closeMenus();},true);
document.addEventListener('focusin',e=>{if(!e.target.closest('.mw-menu,.mw-menu-trigger'))closeMenus();});
addEventListener('resize',()=>closeMenus());addEventListener('blur',()=>closeMenus());
function reveal(target){const node=typeof target==='string'?document.querySelector(target):target;const menu=menus.find(m=>m.panel.contains(node));if(menu&&menu.panel.hidden)menu.open();return Boolean(node);}
function buildMenus(){
  // Run after organization has mounted its pending banner below the header.
  const bar=document.querySelector('.conversation-bar'),tools=document.querySelector('.topbar-actions');
  if(bar&&tools)tools.before(bar);
  overflowMenu(tools,{label:'更多对话操作',items:[
    'continueChat','linkOldChat','openChatWindow',
    'openProject','openQuota'
  ]});
  const actions=document.querySelector('.project-tree-toolbar .section-actions');
  overflowMenu(actions,{label:'更多项目操作',items:['openOrganization','organizeProjects','collapseProjects','toggleArchived','openCliSessions'],before:document.getElementById('newProject')});
  overflowMenu(document.querySelector('.sidebar-footer .local-status'),{label:'更多工作台操作',items:['refreshApp','shutdownApp']});
  // Composer "+": add a file (most common) or reference a local path, in one place.
  const left=document.querySelector('.composer-left');
  overflowMenu(left,{label:'添加附件或打开命令',items:['addFile','addPath','cliCommandsButton'],before:document.getElementById('effortWrap'),glyph:'+',cls:'composer-add'});
  const add=document.getElementById('addFile'),ref=document.getElementById('addPath');
  if(add){add.querySelector('.mw-menu-label')?.replaceChildren(document.createTextNode('图片或文件…'));}
  if(ref)ref.querySelector('.mw-menu-label')?.replaceChildren(document.createTextNode('引用本机路径…'));
  const toggle=document.getElementById('toggleArchived');if(toggle){const label=toggle.querySelector('.mw-menu-label');const paint=()=>{if(label)label.textContent=toggle.getAttribute('aria-pressed')==='true'?'隐藏已归档对话':'显示已归档对话';};new MutationObserver(paint).observe(toggle,{attributes:true,attributeFilter:['aria-pressed']});paint();}
  const overview=document.getElementById('openOrganization');if(overview){const text=[...overview.childNodes].find(n=>n.nodeType===3&&n.textContent.trim());if(text)text.textContent='工作地图';overview.title='工作地图';}
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',buildMenus,{once:true});else setTimeout(buildMenus,0);
globalThis.MWShell={syncDock,setWidth,width,reveal,closeMenus};
})();
