"use strict";
// Work map: one tree of work content (not projects, not chats) on a pannable, zoomable plane.
// Assistants grow it by filing closeouts/plans under a work_path; the user adds, renames, moves, merges
// and accepts nodes here. Projects appear only as provenance ("where this happened") and as an optional filter.
// Radial growth: the root sits in the middle and work spreads out in every direction on concentric rings,
// each branch getting an angle in proportion to its size. Every node is a dot coloured by its state.
// Semantic zoom: far → dots (areas named), mid → every name, near → names with state/progress;
// a selected node opens its full card beside the dot. Nodes are keyed and reused.
(() => {
const SVG='http://www.w3.org/2000/svg';
const LEVELS=[['far',0],['mid',0.55],['near',1.0]];
const K_MIN=0.15,K_MAX=8,CARD_W=300;
// Past this zoom, names, dots and cards keep their on-screen size and only the spacing grows (CSS --s), so zooming
// into a crowded area separates the names instead of enlarging everything evenly.
const LABEL_CAP=1.25;
const capScale=()=>Math.min(1,LABEL_CAP/M.cam.k);
// Ring geometry (world px): first ring, step between rings, and the minimum arc between neighbours on a ring.
// Fractal layout (world px): leaf circle, the fan a non-root node's children may use, packing slack,
// and the shortest branch per depth (root→area is longest so the first split reads clearly).
const LEAF_R=20,FAN=Math.PI*0.92,FAN_PAD=1.12,BRANCH_MIN=[0,150,95,72,62],LABEL_ROOM=120;
const M={open:false,maximized:false,filter:'',views:new Map(),data:null,inboxOpen:false,showLegend:false,
  collapsed:new Set(),seenNodes:new Set(),cam:{x:40,y:60,k:0.85},level:'mid',
  nodes:new Map(),edges:new Map(),pos:new Map(),selected:'',serial:0,anim:null,camAnim:null,pendingFocus:'',loaded:false};
const STATE={open:'未开始',active:'进行中',waiting:'待跟进',blocked:'阻塞',done:'已完成'};
const STEP_MARK={done:'✓',active:'▶',blocked:'!',pending:'○'};
const ATTENTION={blocked:'阻塞',failed:'检查失败',verify:'待核验',user:'等用户',external:'等外部',you:'待跟进',review:'待验收',file:'待归入'};
function toolSearch(){if(M.data)guarded(findWork);}

// ---------------------------------------------------------------- panel shell
const panel=el('aside','work-panel side-dock');panel.id='workPanel';panel.hidden=true;panel.setAttribute('aria-label','工作地图');
const head=el('div','work-head'),heading=el('h2','','工作地图'),filter=el('select','text-input work-project');filter.setAttribute('aria-label','按项目筛选');filter.title='按项目筛选';
const tool=(label,glyph,fn,title)=>{const b=button(label,glyph,fn,'icon-button small');b.title=title;b.setAttribute('aria-label',title);return b;};
const narrow=matchMedia('(max-width:760px)');
const more=el('select','text-input work-more');more.setAttribute('aria-label','更多操作');more.title='更多操作';
const add=tool('','plus',()=>guarded(()=>addNode(selectedWorkId())),'新建工作');
add.setAttribute('aria-keyshortcuts','N Insert');
const searchButton=tool('','search',toolSearch,'查找工作');
searchButton.setAttribute('aria-keyshortcuts','/');
head.append(heading,filter,searchButton,add,more,tool('','close',()=>M.standalone?window.close():toggle(false),'关闭'));
// The desktop shell opens local URLs in another workbench window; a browser opens a new tab. The token travels
// in the fragment only (never sent to the server) and the new page removes it from its address bar at once.
function openMapWindow(){window.open(mapWindowUrl(),'_blank','noopener');}
const viewport=el('div','map-viewport');viewport.tabIndex=0;viewport.setAttribute('role','application');
viewport.setAttribute('aria-label','工作地图：中心是全部工作，向四周生长；颜色点表示状态。拖动空白处平移，滚轮或双指缩放，放大显示名称和进度，点节点查看详情；拖动节点可换位置，拖到另一个节点上就移到它下面；选中节点后按 Insert 或 N 添加子项，Delete 删除（可撤销）');
const grid=el('div','map-grid'),world=el('div','map-world'),edgeLayer=document.createElementNS(SVG,'svg');edgeLayer.classList.add('map-edges');
world.append(edgeLayer);viewport.append(grid,world);
const inbox=el('section','map-inbox'),zoomBar=el('div','map-zoom');
const zoomLabel=button('',null,()=>fit(true),'caption-button map-zoom-label');
zoomLabel.title='适应视图（0）';zoomLabel.setAttribute('aria-label','适应视图');
zoomBar.append(tool('','',()=>zoomBy(1/1.25),'缩小'),zoomLabel,tool('','',()=>zoomBy(1.25),'放大'));
zoomBar.children[0].textContent='−';zoomBar.children[2].textContent='+';
const empty=el('div','map-empty');empty.hidden=true;
// Colour key for the dots (same order of urgency as the inbox).
const legend=el('div','map-legend');legend.setAttribute('aria-label','状态颜色');
for(const [cls,text] of [['st-blocked','阻塞'],['at-failed','检查失败'],['at-verify','待核验'],['at-you','待跟进'],['at-review','待验收'],['st-active','进行中'],['st-open','未开始'],['st-done','已完成']]){
  const item=el('span','map-legend-item '+cls);item.append(el('i'),document.createTextNode(text));legend.append(item);}
const dropHint=el('div','map-drop-hint');dropHint.hidden=true;dropHint.setAttribute('aria-hidden','true');
// Connect mode banner (pick a new parent on the map) and the undo bar after deleting.
const modeBar=el('div','map-mode-bar');modeBar.hidden=true;modeBar.setAttribute('role','status');
const undoBar=el('div','map-undo');undoBar.hidden=true;undoBar.setAttribute('role','status');
const band=document.createElementNS(SVG,'path');band.classList.add('map-band');
const stage=el('div','map-stage');stage.append(viewport,inbox,zoomBar,legend,empty,dropHint,modeBar,undoBar);
panel.append(head,stage);document.body.append(panel);

const trigger=document.getElementById('openOrganization');
if(trigger){const fresh=trigger.cloneNode(true);fresh.addEventListener('click',()=>toggle(!M.open));trigger.replaceWith(fresh);}

function toggle(open){
  M.open=open;panel.hidden=!open;
  if(open){closeSidebar?.();if(M.pendingFocus)cancelConnect();fillMore();guarded(load);requestAnimationFrame(()=>viewport.focus({preventScroll:true}));}
  else{M.serial++;M.pendingFocus='';cancelConnect();if(M.maximized)maximize(false);}
}
function maximize(on){
  M.maximized=on;panel.classList.toggle('maximized',on);fillMore();
  requestAnimationFrame(()=>{
    if(!M.open||!M.data)return;
    // Fitting the tree alone can leave the selected card outside the new bounds.
    if(M.selected&&M.layout?.targets.has(M.selected))focusNode(M.selected,false);
    else fit(false);
  });
}
// Virtual views never become project IDs for chat creation or file imports.
const sourceView=value=>value?.startsWith(':');
function setScope(params,value){
  if(sourceView(value))params.set('source',value.slice(1));
  else if(value)params.set('project_id',value);
  return params;
}
function fillFilter(){
  const available=(state.allProjects||[]).filter(p=>!p.archived);
  const main=available.filter(p=>p.kind!=='auxiliary'),owners=new Map(main.map(p=>[p.id,p.name]));
  const helpers=available.filter(p=>p.kind==='auxiliary').map(p=>[p.id,(owners.get(p.parent_project_id)||'未指定主项目')+' / '+p.name]);
  helpers.sort((a,b)=>a[1].localeCompare(b[1],'zh-CN'));
  const groups=[['按工作来源',[['','全部项目'],[':main','主会话工作'],[':auxiliary','辅助工作与子代理'],[':unlinked','未关联会话的工作']]],
    ['按项目',main.map(p=>[p.id,p.name])],['按辅助项目',helpers]];
  const sig=JSON.stringify(groups);
  if(sig!==filter._sig){
    filter._sig=sig;filter.replaceChildren();
    for(const [name,options] of groups){
      if(!options.length)continue;
      const group=el('optgroup');group.label=name;
      for(const [id,title] of options)group.append(new Option(title,id));
      filter.append(group);
    }
  }
  filter.value=M.filter;
  if(filter.selectedIndex<0)filter.value=M.filter='';
  filter.title='按来源或项目筛选 · '+filter.selectedOptions[0].textContent;
}
filter.addEventListener('change',()=>{M.pendingFocus='';cancelConnect();M.filter=filter.value;guarded(load);});
function menuGroups(select,groups){
  const sig=JSON.stringify(groups);if(select._sig===sig)return;
  select._sig=sig;select.replaceChildren(new Option('⋯',''));
  for(const [title,options] of groups){
    if(!options.length)continue;
    const group=el('optgroup');group.label=title;
    for(const [value,label] of options)group.append(new Option(label,value));
    select.append(group);
  }
  select.value='';
}
function fillMore(){
  const view=[['refresh','刷新']];
  if(!M.standalone){
    if(!narrow.matches||M.maximized)view.push(['maximize',M.maximized?'恢复停靠':'放大地图']);
    view.push(['window','在新窗口打开']);
  }
  const tree=[['overview','收起到顶层'],['expand','展开全部'],['legend',M.showLegend?'隐藏图例':'显示图例']];
  if(M.data?.nodes.some(n=>n.pin))tree.push(['tidy',M.filter?'重排筛选内的工作':'恢复自动布局']);
  const manage=[['removed','最近删除'],['legacy-editor','工作项编辑器']];
  if(M.data?.legacy)manage.push(['import-legacy','导入旧工作项']);
  if(!sourceView(M.filter)&&(M.filter||state.project))manage.push(['import-status','导入项目工作清单']);
  menuGroups(more,[['视图',view],['布局',tree],['管理',manage]]);
}
function collapseBranches(){
  M.collapsed=new Set(M.data.nodes.filter(w=>M.children.has(w.id)).map(w=>'n:'+w.id));
}
function setOverview(fold){
  cancelConnect();M.selected='';M.pendingFocus='';
  if(fold)collapseBranches();else M.collapsed.clear();
  M.inboxOpen=false;renderInbox();render({fitAfter:true});
}
narrow.addEventListener('change',()=>{if(M.open)fillMore();});
more.addEventListener('change',()=>{const v=more.value;more.value='';
  if(v==='refresh')guarded(()=>syncWork());
  else if(v==='overview'||v==='expand')setOverview(v==='overview');
  else if(v==='legend'){M.showLegend=!M.showLegend;legend.hidden=!M.showLegend;fillMore();if(M.selected)focusNode(M.selected,false);}
  else if(v==='tidy')guarded(tidy);
  else if(v==='window')openMapWindow();
  else if(v==='maximize')maximize(!M.maximized);
  else if(v==='legacy-editor')globalThis.MWOrganization?.openOverview();
  else if(v==='import-legacy')act(()=>api('/api/work-graph/import',{}),'已导入');
  else if(v==='removed')guarded(showRemoved);
  else if(v==='import-status'){const id=M.filter||state.project?.id;if(!id||sourceView(id))return;act(()=>api('/api/work-graph/import-status',{project_id:id}),'已导入');}});

async function load(){
  const serial=++M.serial;
  fillFilter();
  let data;
  try{data=await api('/api/work-graph'+(M.filter?'?'+setScope(new URLSearchParams(),M.filter):''));}
  catch(error){
    if(serial!==M.serial)return;
    M.filter=M.appliedFilter||'';fillFilter();throw error;
  }
  if(serial!==M.serial)return;
  // Explicit navigation (including a newly created, still unlinked node)
  // takes priority over a filter left over from the previous view.
  if(M.pendingFocus&&M.filter&&!data.nodes.some(n=>n.id===M.pendingFocus)){
    data=await api('/api/work-graph');
    if(serial!==M.serial)return;
    M.filter='';fillFilter();
  }
  const first=!M.loaded,changed=M.appliedFilter!==M.filter,newView=changed&&!M.views.has(M.filter);
  if(changed){
    if(!first)M.views.set(M.appliedFilter,{collapsed:M.collapsed,seenNodes:M.seenNodes});
    const saved=M.views.get(M.filter);
    M.collapsed=saved?.collapsed||new Set();M.seenNodes=saved?.seenNodes||new Set();M.inboxKind='';
  }
  M.appliedFilter=M.filter;M.loaded=true;M.data=data;
  if(changed||!data.inbox.some(r=>r.kind==='unfiled'&&r.id===M.focusUnfiled))M.focusUnfiled='';
  if(first&&M.standalone)fillFilter();
  M.byId=new Map(data.nodes.map(n=>[n.id,n]));M.children=new Map();
  for(const n of data.nodes){const key=n.parent_id&&M.byId.has(n.parent_id)?n.parent_id:'';if(!M.children.has(key))M.children.set(key,[]);M.children.get(key).push(n);}
  // New subtrees that are all done start folded; the user's own folds are kept.
  for(const n of data.nodes)if(!M.seenNodes.has(n.id)){M.seenNodes.add(n.id);if(M.children.has(n.id)&&subtreeDone(n.id))M.collapsed.add('n:'+n.id);}
  if(newView){
    const available=viewport.clientWidth*viewport.clientHeight;
    if(data.nodes.length>Math.max(24,available/(135*70)))collapseBranches();
  }
  M.pathSignature=data.unfiled_total?JSON.stringify(data.nodes.map(n=>[n.id,n.parent_id,n.title])):'';
  fillMore();renderInbox();render({anchor:changed?'':M.selected});
  const id=M.pendingFocus;M.pendingFocus='';
  if(id&&M.byId.has(id))focusNode('n:'+id);
  else if(changed||id){
    if(id)toast('这项工作已不在地图中。');
    if(M.selected)focusNode(M.selected,false);else fit(false);
  }
}
async function syncWork(focus=''){
  paintChip(true);
  if(!M.open)return;
  if(focus)M.pendingFocus=focus;
  await load();
}
function subtreeDone(id){const kids=M.children.get(id)||[];return kids.length>0&&kids.every(k=>k.state==='done'&&(!M.children.has(k.id)||subtreeDone(k.id)));}
function pathOf(id){const parts=[];let n=M.byId?.get(id);while(n){parts.unshift(n.title);n=M.byId.get(n.parent_id);}return parts;}
function selectedWorkId(){return M.selected.startsWith('n:')?M.selected.slice(2):'';}
function countBelow(id){let total=0;const walk=key=>{for(const c of M.children?.get(key)||[]){total++;walk(c.id);}};walk(id);return total;}
function nodeOptions(exclude=''){const out=[];const walk=(key,depth)=>{for(const n of M.children?.get(key)||[]){if(n.id===exclude)continue;out.push([n.id,'　'.repeat(depth)+n.title]);walk(n.id,depth+1);}};walk('',0);return out;}

// ---------------------------------------------------------------- "等你处理" overlay
function renderInbox(){
  const all=M.data?.inbox||[];
  inbox.classList.toggle('collapsed',!M.inboxOpen);
  let headRow=inbox.querySelector('.map-inbox-head');
  if(!headRow){
    headRow=el('div','map-inbox-head');
    const select=el('select','text-input map-inbox-filter');select.setAttribute('aria-label','筛选工作清单');
    select.addEventListener('change',()=>{M.inboxKind=select.value;renderInbox();});
    headRow.append(button('',null,()=>{M.inboxOpen=!M.inboxOpen;renderInbox();},'map-inbox-toggle'),select);
    inbox.append(headRow,el('div','map-inbox-list'));
  }
  const [toggle,select]=headRow.children,list=inbox.querySelector('.map-inbox-list');
  toggle.textContent=(M.inboxOpen?'▾ ':'▸ ')+'工作清单 '+all.length;
  toggle.setAttribute('aria-expanded',String(M.inboxOpen));
  list.hidden=select.hidden=!M.inboxOpen;
  if(!M.inboxOpen)return;
  // An old wait may also have a failed/not-run check. Keep both entry points,
  // never replace the primary warning or count a row twice in the total.
  const types=new Map(),origins=new Map();
  for(const item of all){
    types.set(item.attention,(types.get(item.attention)||0)+1);
    if(item.wait_origin)origins.set(item.wait_origin,(origins.get(item.wait_origin)||0)+1);
  }
  const byOrigin=M.inboxKind?.startsWith('wait:');
  if(!(byOrigin?origins.has(M.inboxKind.slice(5)):types.has(M.inboxKind)))M.inboxKind='';
  select.hidden=types.size+origins.size<2;
  const rows=M.inboxKind?all.filter(r=>byOrigin?r.wait_origin===M.inboxKind.slice(5):r.attention===M.inboxKind):all;
  const sig=JSON.stringify([M.appliedFilter,M.inboxKind,[...types],[...origins],M.pathSignature,rows.map(r=>[r.kind,r.id,r.revision,r.attention,r.assessment,r.wait_origin,r.waiting_on,r.next_action,r.latest?.id,
    r.chat_id,r.latest_outside_filter,r.kind==='node'?pathOf(r.id):r.title])]);
  if(list._sig===sig)return;list._sig=sig;list.replaceChildren();list.scrollTop=0;
  select.replaceChildren(new Option('全部',''));
  const group=el('optgroup');group.label='首要提示';
  for(const [id,count] of types)group.append(new Option(ATTENTION[id]+' '+count,id));
  select.append(group);
  if(origins.size){
    const waits=el('optgroup');waits.label='等待对象（含有其他提示的工作）';
    for(const [id,label] of [['user','用户'],['external','外部'],['manual','手动标记'],['legacy','对象未指定']]){
      if(origins.has(id))waits.append(new Option(label+' '+origins.get(id),'wait:'+id));
    }
    select.append(waits);
  }
  select.value=M.inboxKind;
  if(!rows.length){list.append(el('p','work-empty','暂无待办'));return;}
  let count=0;
  const more=button('加载更多',null,appendInbox,'secondary-button map-inbox-more');
  function appendInbox(){
    more.remove();
    const end=Math.min(count+16,rows.length);
    for(;count<end;count++)list.append(inboxRow(rows[count]));
    if(count<rows.length)list.append(more);
  }
  appendInbox();
}
function blocker(w){
  if(w.attention==='blocked')return w.steps?.find(s=>s.status==='blocked')?.title;
  const status={failed:'failed',verify:'not_run'}[w.attention];
  if(status)return w.latest?.checks?.find(c=>c.status===status)?.summary;
}
function followupNote(w){
  if(w.assessment)return '';
  const {failed,not_run}=w.check_counts||{};
  return [({legacy:'待跟进对象未指定',manual:'手动等待',user:'等用户',external:'等外部'})[w.wait_origin],
    failed&&('失败 '+failed),not_run&&('未运行 '+not_run)].filter(Boolean).join(' · ');
}
function inboxRow(r){
  const row=el('div','map-inbox-row '+r.attention),top=el('button','map-inbox-title');top.type='button';
  const node=r.kind==='node',path=node?pathOf(r.id):[r.title];
  top.append(badge(r.assessment?.label||ATTENTION[r.attention],r.attention),el('strong','',path.slice(-2).join(' / ')));
  top.title=path.join(' / ');
  top.addEventListener('click',()=>{
    M.inboxOpen=false;renderInbox();
    if(node)return focusNode('n:'+r.id);
    M.focusUnfiled=r.id;focusNode('unfiled');
    const card=M.nodes.get('unfiled')?.querySelector('.map-card');if(card)card.scrollTop=0;
  });
  row.append(top);
  const note=[r.latest_outside_filter?'跨范围最近收尾':'',followupNote(r)].filter(Boolean).join(' · ');
  if(note&&note!==ATTENTION[r.attention])row.append(el('span','map-sub',note));
  const what=r.assessment?.note||r.latest?.suggested_path||(node&&blocker(M.byId.get(r.id)))||r.waiting_on||r.next_action||r.latest?.summary;
  if(what)row.append(el('p','map-inbox-text',what));
  if(!node)row.append(fileSelect(r.id));
  return row;
}
function fileSelect(closeoutId){
  const select=el('select','text-input work-move');select.setAttribute('aria-label','归入工作');select.addEventListener('pointerdown',e=>e.stopPropagation());
  for(const [v,t] of [['','归入…'],...nodeOptions(),['+','新建工作路径…']]){const o=el('option','',t);o.value=v;select.append(o);}
  select.addEventListener('change',()=>{const v=select.value;select.value='';if(!v)return;
    if(v==='+'){const path=(prompt('这条记录属于哪项工作？用“/”分层，例如：工作台/界面/工作地图')||'').trim();if(path)act(()=>api('/api/work-node/refile',{closeout_id:closeoutId,path}),'已归入');}
    else act(()=>api('/api/work-node/refile',{closeout_id:closeoutId,node_id:v}),'已归入');});
  return select;
}

// ---------------------------------------------------------------- model + keyed nodes
function model(){
  const root={id:'root',kind:'root',children:[]};
  const build=n=>({id:'n:'+n.id,kind:n.parent_id&&M.byId.has(n.parent_id)?'goal':'area',node:n,children:(M.children.get(n.id)||[]).map(build)});
  root.children=(M.children.get('')||[]).map(build);
  if(M.data.unfiled_total)root.children.push({id:'unfiled',kind:'unfiled',children:[]});
  return root;
}
const kids=n=>M.collapsed.has(n.id)?[]:n.children;
function levelFor(k){let level='far';for(const [name,min] of LEVELS)if(k>=min)level=name;return level;}
const urgency=['blocked','failed','verify','user','external','you','review','active'];
// Count work once, independent of how many levels of grouping are visible.
function counts(n){
  if(n.stats)return n.stats;
  const stats={nodes:0,total:0,done:0,pending:0,priority:''};
  function include(kind){
    if(kind&&(!stats.priority||urgency.indexOf(kind)<urgency.indexOf(stats.priority)))stats.priority=kind;
  }
  for(const child of n.children){
    const w=child.node;if(!w)continue;
    const sub=counts(child);stats.nodes+=1+sub.nodes;
    stats.total+=sub.total;stats.done+=sub.done;stats.pending+=sub.pending;include(sub.priority);
    if(containerOf(child))continue;
    stats.total++;
    if(w.state==='done')stats.done++;
    else if(w.attention){stats.pending++;include(w.attention);}
    else if(!w.assessment&&w.state==='active')include('active');
  }
  return n.stats=stats;
}

function nodeEl(n){
  let node=M.nodes.get(n.id);
  if(!node){node=el('div','map-node '+n.kind);node.dataset.id=n.id;node.tabIndex=-1;node.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target===node){e.preventDefault();activate(n.id);}});
    world.append(node);M.nodes.set(n.id,node);node._fresh=true;}
  const sig=JSON.stringify([M.level,n.kind,n.indexed,n.node||(n.kind==='root'?[M.data.nodes.length,M.data.inbox.length]:[M.data.unfiled_total,M.data.unfiled.map(u=>u.id)]),
    n.kind==='unfiled'?[M.appliedFilter,M.pathSignature,M.focusUnfiled]:n.node?pathOf(n.node.id):null,
    M.appliedFilter,M.selected===n.id?n.children.map(c=>[c.id,c.node?.title,c.node?.attention,c.node?.state,counts(c)]):n.children.length,kids(n).length,counts(n),M.collapsed.has(n.id),M.selected===n.id,n.side,Math.round((n.angle||0)*1000)]);
  if(node._sig!==sig){node._sig=sig;paintNode(node,n);}
  node._model=n;return node;
}
// Dot size by role: the root is largest, areas next, branches slightly larger than leaves.
function dotRadius(n){return n.kind==='root'?15:n.kind==='area'||n.kind==='unfiled'?10:n.children.length?8:6;}
function displayName(w){
  if(w.assessment?.kind==='old'&&/^\?+/.test(w.title))return '旧稿 · '+w.title;
  return w.title;
}
function hints(w){
  return w.assessment?[w.assessment.note]:[w.waiting_on&&('待跟进 · '+w.waiting_on),w.next_action&&('下一步：'+w.next_action)];
}
function statusText(w){
  if(w.assessment)return w.assessment.label;
  if(w.attention)return ATTENTION[w.attention];
  if(w.state==='open'&&!w.progress.total&&(w.chat_count||w.latest))return '有记录';
  return STATE[w.state]||w.state;
}
function containerOf(n){
  const w=n.node;
  if(w?.path_only)return true;
  return Boolean(w&&n.children.length&&w.state==='open'&&!w.attention&&!w.latest&&!w.chat_count&&!w.progress.total&&!w.next_action&&!w.result&&!w.note);
}
function aggregate(n){
  // A folder contains work of different outcomes. Never paint the entire branch as a failed check.
  const c=counts(n);
  return c.pending?'agg-pending':c.total&&c.total===c.done?'agg-done':c.priority==='active'?'agg-active':'';
}
function shortTitle(text,max=16){const chars=Array.from(text),end=Math.floor(max/3);return chars.length>max?chars.slice(0,max-end-1).join('')+'…'+chars.slice(-end).join(''):text;}
function foldBadge(n,count){const folded=M.collapsed.has(n.id),b=button(!folded?'−':n.indexed?'＋':'+'+count,null,e=>{e.stopPropagation();if(folded)M.collapsed.delete(n.id);else M.collapsed.add(n.id);render({anchor:n.id});},'map-fold');
  b.title=folded?'展开下级（共 '+count+' 个节点）':'收起';b.setAttribute('aria-expanded',String(!folded));b.setAttribute('aria-label',(folded?'展开':'收起')+'：'+(n.node?.title||''));return b;}
function bar(p){const box=el('span','work-bar');box.title=p.total?`${p.done}/${p.total}`:'还没有步骤';const f=el('span','work-bar-fill');f.style.width=p.total?Math.round(p.done/p.total*100)+'%':'0%';box.append(f);return box;}
function badge(text,cls){return el('span','work-badge '+cls,text);}
function ago(stamp){const t=new Date(stamp).getTime();if(!t)return '';const m=Math.round((Date.now()-t)/60000);if(m<60)return m<=1?'刚刚':m+' 分钟前';const h=Math.round(m/60);if(h<24)return h+' 小时前';const d=Math.round(h/24);return d<30?d+' 天前':new Date(stamp).toLocaleDateString('zh-CN');}

function paintNode(node,n){
  const L=M.level,w=n.node,selected=M.selected===n.id,folded=M.collapsed.has(n.id)&&n.children.length>0,c=counts(n);
  const container=containerOf(n);
  node.className='map-node '+n.kind+' lv-'+L+(selected?' selected':'')+(w?' st-'+(w.assessment?'assessed':w.state)+(w.attention?' at-'+w.attention:''):'')+
    (kids(n).length?' branch':'')+(folded?' folded':'')+(container?' container '+aggregate(n):'')+(w?.pin?' pinned':'');
  node.style.setProperty('--r',dotRadius(n)+'px');
  node.replaceChildren();
  const text=n.kind==='root'?(M.appliedFilter?'筛选结果':'全部工作'):n.kind==='unfiled'?'待归入 '+M.data.unfiled_total:displayName(w);
  const dot=el('span','map-dot');
  dot.title=n.kind==='root'?'全部工作：点一下看全貌':n.kind==='unfiled'?'还没归到任何工作的收尾：点一下逐条归入'
    :[pathOf(w.id).join(' / '),container?'目录':statusText(w),...(!w.path_only&&w.state!=='done'?hints(w):[]),w.pin&&'位置是拖动固定的（菜单里可恢复自动位置）'].filter(Boolean).join('\n');
  node.setAttribute('role','group');node.setAttribute('aria-label',dot.title.split('\n')[0]);
  node.append(dot);
  // Leaf names run outward along their branch; branch names lie along the branch that leads in (not hung
  // across a crowded ring). Whatever still overlaps at this zoom is hidden by cullLabels until hovered.
  const mode=n.indexed?'index-row':n.kind==='root'?'pill':kids(n).length>0?'inward':'ray',pill=mode==='pill';
  const label=el('span','map-label '+mode+(!pill&&n.side==='left'?' left':''));
  label.append(el('span','map-label-text',n.indexed?shortTitle(text,15):L==='near'||selected?text:shortTitle(text,mode==='inward'?12:16)));
  if(n.indexed){
    const info=n.kind==='root'?c.total+' 项工作':container?c.total+' 项'+(c.pending?' · 待办 '+c.pending:''):w?statusText(w):'';
    if(info)label.append(el('span','map-label-sub',info));
  }else if(n.kind==='root'&&L!=='far')label.append(el('span','map-label-sub',c.total+' 项工作'));
  else if(w&&L==='near'){
    const sub=container?[]:[statusText(w)];
    if(!w.path_only&&!w.assessment&&w.progress.total&&w.state!=='done')sub.push(w.progress.done+'/'+w.progress.total+' 步');
    else if(c.total)sub.push(c.done+'/'+c.total+' 项完成');
    if(container&&c.pending)sub.push('待办 '+c.pending);
    if(sub.length)label.append(el('span','map-label-sub',sub.join(' · ')));
  }
  if(!pill)label.style.setProperty('--a',(n.side==='left'?n.angle+Math.PI:n.angle)+'rad');
  node.append(label);
  if(n.children.length&&n.kind!=='root')node.append(foldBadge(n,c.nodes));
  if(selected&&n.kind!=='root')node.append(cardFor(n));
}
// Full details for the selected node, beside its dot (on the outer side of the map).
function cardFor(n){
  const card=el('div','map-card'+(n.side==='left'?' left':'')),w=n.node;
  if(n.kind==='unfiled'){
    const t=el('div','map-row');t.append(el('strong','map-title','待归入'),el('span','map-sub',M.data.unfiled_total+' 条'));card.append(t);
    const list=el('div','map-unfiled'),records=M.data.unfiled.slice(),project=M.appliedFilter;
    let shown=0,total=M.data.unfiled_total,cursor=records.at(-1)?.id;
    const focus=M.focusUnfiled&&M.data.inbox.find(r=>r.kind==='unfiled'&&r.id===M.focusUnfiled)?.latest;
    if(focus){
      const index=records.findIndex(u=>u.id===focus.id);
      if(index>=0)records.splice(index,1);
      records.unshift(focus);
    }
    const more=button('加载更多',null,event=>{
      event.stopPropagation();
      guarded(async()=>{
        more.disabled=true;
        try{
          if(shown===records.length&&records.length){
            const query=new URLSearchParams({before:cursor});
            setScope(query,project);
            const page=await api('/api/work-graph/unfiled?'+query);
            if(!list.isConnected||project!==M.appliedFilter)return;
            cursor=page.unfiled.at(-1)?.id;
            records.push(...page.unfiled.filter(u=>u.id!==focus?.id));
            total=page.unfiled.length?page.unfiled_total:records.length;
          }
          appendRows();
        }finally{more.disabled=false;}
      });
    },'secondary-button map-unfiled-more');
    function appendRows(){
      more.remove();
      const end=Math.min(shown+12,records.length);
      while(shown<end){
        const u=records[shown++],row=el('div','map-unfiled-row');
        row.dataset.closeoutId=u.id;
        if(u.valid_through)row.append(el('span','map-sub','有效至 '+u.valid_through));
        if(u.suggested_path)row.append(el('strong','map-sub','归类建议 · '+u.suggested_path));
        row.append(el('p','map-line',u.summary||'（无摘要）'),el('span','map-sub',[u.project_name,u.chat_title,ago(u.created_at)].filter(Boolean).join(' · ')),fileSelect(u.id));
        list.append(row);
      }
      if(shown&&(shown<records.length||(cursor&&shown<total)))list.append(more);
    }
    appendRows();
    card.append(list);return card;}
  const c=counts(n),folder=containerOf(n),done=w.state==='done',folded=M.collapsed.has(n.id);
  if(w.parent_id&&M.byId.has(w.parent_id)){
    const parent=button('↑ '+M.byId.get(w.parent_id).title,null,()=>focusNode('n:'+w.parent_id),'map-parent');
    parent.title=pathOf(w.parent_id).join(' / ');card.append(parent);
  }
  const top=el('div','map-row');
  top.append(el('strong','map-title',displayName(w)),folder?badge('目录','state'):badge(statusText(w),w.attention||'state '+(w.assessment?'assessed':w.state)));
  card.append(top);
  const meta=el('div','map-row');
  if(!w.path_only&&!w.assessment&&w.progress.total&&!done)meta.append(bar(w.progress),el('span','map-sub',w.progress.done+'/'+w.progress.total+' 步'));
  else if(c.total)meta.append(bar(c),el('span','map-sub',c.done+'/'+c.total+' 项完成'));
  if(c.pending)meta.append(el('span','map-sub','待办 '+c.pending));
  if(w.path_only)meta.append(el('span','map-sub','仅显示路径'));
  else if(w.projects.length){
    const names=el('span','map-sub map-projects',w.projects.join('、'));names.title=names.textContent;meta.append(names);
  }
  if(meta.childNodes.length)card.append(meta);
  const latest=M.appliedFilter?null:w.latest?.chat_id;
  const last=latest||w.chats.at(-1)?.id,actions=el('div','map-actions');
  function fold(){
    if(folded)M.collapsed.delete(n.id);else M.collapsed.add(n.id);
    render({anchor:n.id});focusNode(n.id,false);
  }
  const expand=folded?'展开下级':'收起下级';
  if(folder){
    actions.append(button(expand,null,fold,'secondary-button'),
      button('＋ 子项',null,()=>guarded(()=>addNode(w.id)),'secondary-button'));
  }else{
    actions.append(button(last?'继续':'开始',null,()=>guarded(()=>last?openChat(last):startChat(w)),'secondary-button'));
    if(w.chat_count||w.contributions||w.chats.length)actions.append(button('记录',null,()=>showHistory(w),'secondary-button'));
    if(w.attention==='review')actions.append(button('验收通过',null,()=>acceptNode(w),'secondary-button'));
    if(done)actions.append(button('重新打开',null,()=>act(()=>api('/api/work-node/reopen',{id:w.id,revision:w.revision}),'已重新打开'),'secondary-button'));
  }
  actions.append(nodeMenu(w,{folder,hasChat:!!last,expand:n.children.length?expand:'',fold}));card.append(actions);
  const seen=new Set();
  function line(label,value,style=''){
    if(!value||seen.has(value.trim()))return;
    seen.add(value.trim());
    const text=label?label+' · '+value:value;
    if(text.length<=78&&!text.includes('\n'))return card.append(el('p','map-line '+style,text));
    const detail=el('details','map-detail '+style);
    const compact=text.replace(/\s+/g,' ');
    detail.append(el('summary','',compact.length>65?compact.slice(0,65)+'…':compact),el('p','map-line',text));card.append(detail);
  }
  if(!w.path_only&&done)line('结果',w.result);
  if(!w.path_only&&!done&&w.assessment){
    line('核对结果',w.assessment.note,w.attention==='failed'?'issue':'');
    const original=[STATE[w.state],w.assessment.previous&&ATTENTION[w.assessment.previous],
      w.waiting_on,w.next_action,w.latest?.summary,...(w.latest?.checks||[]).filter(c=>c.status!=='passed').map(c=>c.summary)];
    const history=el('details','map-detail map-before-review');
    history.append(el('summary','','核对前的状态与收尾'),el('p','map-line muted',original.filter(Boolean).join('\n')));
    card.append(history);
  }else if(!w.path_only&&!done){
    if(w.attention==='failed'||w.attention==='verify')line(ATTENTION[w.attention],blocker(w),'issue');
    line('',followupNote(w),'muted');
    if(w.latest?.valid_through&&w.wait_origin!=='manual')line('有效至',w.latest.valid_through,'muted');
    line('待跟进',w.waiting_on,'you');line('下一步',w.next_action);
  }
  if(!w.path_only){
    if(w.latest&&!w.assessment)line([w.latest_outside_filter?'跨范围最近收尾':'',ago(w.latest.created_at),w.latest.project_name].filter(Boolean).join(' · '),w.latest.summary,'muted');
    line('限制',w.latest?.limitations?.join('\n'),'muted');
    line('备注',w.note,'muted');
  }
  if(!w.path_only&&w.steps.length){
    function steps(items){
      const ul=el('ul','map-steps');
      for(const s of items){const li=el('li','map-step '+s.status);
        li.append(el('span','map-step-mark',STEP_MARK[s.status]||'○'),el('span','',s.title));ul.append(li);}
      return ul;
    }
    if(w.steps.length<=3&&!done&&!w.assessment)card.append(steps(w.steps));
    else{
      const plan=el('details','map-plan');
      plan.append(el('summary','',(w.assessment?'原步骤 · ':'全部步骤 · ')+w.steps.length),steps(w.steps));card.append(plan);
      if(!done&&!w.assessment){
        const active=['blocked','active','pending'].flatMap(state=>w.steps.filter(s=>s.status===state)).slice(0,2);
        if(active.length)plan.before(steps(active));
      }
    }
  }
  if(n.children.length){
    const list=el('div','map-children');
    for(const child of n.children){
      const work=child.node,entry=button('',null,()=>focusNode(child.id),'map-child');
      const sub=counts(child),info=containerOf(child)?(sub.pending?'待办 '+sub.pending:sub.total+' 项'):statusText(work);
      entry.append(el('span','',displayName(work)),el('small','map-sub',info));list.append(entry);
    }
    card.append(list);
  }
  card.addEventListener('toggle',()=>requestAnimationFrame(()=>{
    if(card.isConnected&&M.selected===n.id)focusNode(n.id,false);
  }),true);
  return card;
}
function acceptNode(w){
  return act(()=>api('/api/work-node/accept',{id:w.id,revision:w.revision}),'已标记为完成');
}
function nodeMenu(w,{folder,hasChat,expand,fold}){
  const select=el('select','text-input work-move');select.setAttribute('aria-label','更多操作：'+w.title);select.title='更多操作';
  select.addEventListener('pointerdown',e=>e.stopPropagation());
  const work=[],organize=[['edit','改名和备注…'],['connect','连接到…'],['merge','合并到…']];
  if((hasChat||folder)&&(!sourceView(M.appliedFilter)||chatProject(w)))work.push(['chat','在新会话中继续']);
  if(!folder)work.push(['child','添加子项…']);
  if(!folder&&expand)work.push(['fold',expand]);
  if(!w.path_only&&w.state!=='done'&&w.attention!=='review')work.push(['accept','标记为完成']);
  if(w.pin)organize.push(['unpin','恢复自动位置']);
  menuGroups(select,[['工作',work],['整理',organize],['管理',[['remove','删除…']]]]);
  select.addEventListener('change',()=>{const v=select.value;select.value='';if(!v)return;
    if(v==='accept')return acceptNode(w);
    if(v==='fold')return fold();
    if(v==='child')return guarded(()=>addNode(w.id));
    if(v==='connect')return startConnect(w);
    if(v==='remove')return guarded(()=>removeNode(w));
    if(v==='unpin')return act(()=>api('/api/work-node/pin',{id:w.id,clear:true}),'已恢复自动位置');
    if(v==='chat')return guarded(()=>startChat(w));
    if(v==='edit')return guarded(()=>editNode(w));
    const choices=nodeOptions(w.id),revisions=new Map(choices.map(([id])=>[id,M.byId.get(id).revision]));
    pickNode('把「'+w.title+'」合并到',choices,'合并后它的下级、记录和会话都归到目标下面，它自己不再单独显示。')
      .then(target=>{if(target)act(async()=>{await api('/api/work-node/merge',{id:w.id,revision:w.revision,into:target,into_revision:revisions.get(target)});},'已合并',target);});});
  return select;
}
function showHistory(w){
  const project=M.appliedFilter,dialog=el('dialog','app-dialog map-history'),tabs=el('div','map-history-tabs');
  const list=el('div','map-history-list'),hint=el('p','map-hint'),heading=el('div','map-row');
  const types={chats:'对话',contributions:'收尾'},buttons={};
  let serial=0;
  function close(){dialog.close();dialog.remove();serial++;}
  heading.append(el('h2','map-title',w.title),button('关闭',null,close,'secondary-button'));
  function entry(row,chat){
    const item=el('article','map-history-entry');
    const timestamp=chat?row.updated_at:row.created_at;
    const source=el('div','map-history-source',[row.project_name,ago(timestamp),row.model,chat&&row.archived?'已归档':''].filter(Boolean).join(' · '));
    source.title=new Date(timestamp).toLocaleString('zh-CN');
    const open=button((chat?row.title:row.chat_title)||'未命名会话',null,()=>{
      close();guarded(()=>openChat(chat?row.id:row.chat_id));
    },'work-chat-link');
    if(chat){item.append(open,source);return item;}
    item.append(source,el('p','map-history-summary',row.summary));
    if(row.checks.some(c=>c.version_status==='stale'))item.append(el('strong','map-version-stale','记录的版次已过期，需重新验证'));
    const detail=el('details','map-history-detail');detail.append(el('summary','','收尾详情'));
    function field(label,value){if(value)detail.append(el('p','map-line',label+' · '+value));}
    for(const check of row.checks)MWOrganization.closeoutCheck(check,field);
    if(row.checks.length)detail.append(el('p','map-sub','回执关联、命令启动目录与文件版次均不证明脚本内部路径、实际测试覆盖或用户验收。'));
    field('改动',row.change_list.join('\n'));field(ATTENTION[row.waiting_for]||'待跟进（对象未指定）',row.pending.join('\n'));
    field('限制',row.limitations?.join('\n'));
    field('下一步',row.next_action);field('生效',row.activation);field('备份',row.backups.join('\n'));
    if(detail.childElementCount>1)item.append(detail);
    item.append(open);return item;
  }
  function show(kind){
    const active=++serial;
    for(const [key,b] of Object.entries(buttons))b.setAttribute('aria-pressed',String(key===kind));
    list.replaceChildren();list.scrollTop=0;
    const next=button('加载更多',null,()=>fetchPage(next.dataset.cursor),'secondary-button map-history-more');
    async function fetchPage(before){
      const params=new URLSearchParams({id:w.id,kind});
      setScope(params,project);
      if(before)params.set('before',before);
      next.disabled=true;hint.textContent='读取中…';
      try{
        const data=await api('/api/work-node/history?'+params);
        if(active!==serial)return;
        buttons[kind].textContent=types[kind]+' '+data.total;
        hint.textContent=data.total?'':'暂无记录';
        next.remove();
        for(const row of data.items)list.append(entry(row,kind==='chats'));
        if(data.next_before){next.dataset.cursor=data.next_before;next.textContent='加载更多';list.append(next);}
      }catch(err){
        if(active!==serial)return;
        hint.textContent=err.message||'无法读取记录';next.textContent='重试';list.append(next);
      }finally{next.disabled=false;}
    }
    fetchPage();
  }
  for(const [key,label] of Object.entries(types)){
    const count=key==='chats'?w.chat_count:w.contributions;
    buttons[key]=button(label+' '+(count||0),null,()=>show(key),'secondary-button');tabs.append(buttons[key]);
  }
  dialog.addEventListener('cancel',e=>{e.preventDefault();close();});
  hint.setAttribute('role','status');dialog.setAttribute('aria-label',w.title+'的工作记录');
  dialog.append(heading,tabs,list,hint);document.body.append(dialog);dialog.showModal();show(w.chat_count?'chats':'contributions');
}
async function findWork(){
  const index=new Map();
  for(const w of M.data.nodes)index.set(w.id,w.path_only?pathOf(w.id).join(' / ').toLowerCase():[pathOf(w.id).join(' / '),...w.projects,w.note,w.assessment?.label,w.assessment?.note,w.latest?.valid_through,w.waiting_on,w.next_action,
    w.result,w.latest?.summary,...w.steps.map(s=>s.title)].filter(Boolean).join('\n').toLowerCase());
  const id=await pickNode('查找工作',nodeOptions(),'',index);
  if(!id)return;
  cancelConnect();M.inboxOpen=false;renderInbox();focusNode('n:'+id);
}
// Small searchable picker (instead of a numbered prompt): resolves to a node id, '' (top level) or null (cancelled).
function pickNode(title,choices,hint='',index=null){return new Promise(resolve=>{
  const dialog=el('dialog','app-dialog compact map-picker'),search=el('input','text-input'),list=el('div','map-picker-list');let done=false;
  search.type='search';search.placeholder=index?'名称、项目、步骤或摘要':'筛选（名称或路径）';search.setAttribute('aria-label','筛选工作');
  const finish=value=>{if(done)return;done=true;dialog.close();dialog.remove();resolve(value);};
  const paint=()=>{const q=search.value.trim().toLowerCase();
    const terms=q.split(/\s+/);
    const rows=choices.filter(([v,t])=>!q||(index?terms.every(term=>index.get(v).includes(term)):
      t.toLowerCase().includes(q)||(v&&pathOf(v).join(' / ').toLowerCase().includes(q))));
    list.replaceChildren(...rows.map(([v,t])=>{const b=button('',null,()=>finish(v),'map-picker-item');b.append(el('span','',q?t.trim():t));
      const where=q&&v?pathOf(v).slice(0,-1).join(' / '):'';if(where)b.append(el('small','map-picker-path',where));return b;}));
    if(!rows.length)list.append(el('p','map-hint','没有匹配的工作。'));};
  const items=()=>[...list.querySelectorAll('.map-picker-item')];
  dialog.addEventListener('keydown',e=>{if(e.key!=='ArrowDown'&&e.key!=='ArrowUp')return;const all=items();if(!all.length)return;e.preventDefault();
    const i=all.indexOf(document.activeElement);all[e.key==='ArrowDown'?Math.min(all.length-1,i+1):Math.max(0,i-1)].focus();});
  search.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();items()[0]?.click();}});
  dialog.append(el('h2','',title),...(hint?[el('p','field-hint',hint)]:[]),search,list,button('取消',null,()=>finish(null),'secondary-button'));
  dialog.addEventListener('cancel',e=>{e.preventDefault();finish(null);});
  search.addEventListener('input',paint);paint();document.body.append(dialog);dialog.showModal();search.focus();});}
// Add / edit work in a small form (name, where it goes, optional note) instead of a bare prompt. A failed save
// (e.g. the name is taken at that place) keeps the form open with the reason.
function nodeForm({heading,submit,title='',note='',parentId=null,hint='',save}){return new Promise(resolve=>{
  const dialog=el('dialog','app-dialog compact map-form'),form=el('form'),head=el('div','dialog-heading'),error=el('p','map-form-error');
  const name=el('input','text-input'),memo=el('textarea','text-input map-form-note'),ok=el('button','primary-button',submit),cancel=el('button','secondary-button','取消');
  let parent=parentId,done=false;
  name.id='mapFormName';name.value=title;name.required=true;name.autocomplete='off';memo.id='mapFormNote';memo.value=note;memo.rows=3;
  ok.type='submit';cancel.type='button';error.hidden=true;head.append(el('h2','',heading));form.append(head);
  const label=(text,target)=>{const l=el('label','field-label',text);l.htmlFor=target.id;return l;};
  form.append(label('名称',name),name);
  if(parentId!==null){const where=el('button','secondary-button map-form-where');where.type='button';
    const paint=()=>{where.textContent=parent?pathOf(parent).join(' / '):'全部工作（最上层）';};paint();
    where.addEventListener('click',()=>pickNode('放在哪项工作下面',[['','全部工作（最上层）'],...nodeOptions()]).then(v=>{if(v!==null){parent=v;paint();}name.focus();}));
    form.append(el('span','field-label','放在'),where);}
  form.append(label('备注（可留空）',memo),memo);
  if(hint)form.append(el('p','field-hint',hint));
  const footer=el('div','dialog-footer');footer.append(cancel,ok);form.append(error,footer);dialog.append(form);
  const finish=value=>{if(done)return;done=true;dialog.close();dialog.remove();resolve(value);};
  cancel.addEventListener('click',()=>finish(null));dialog.addEventListener('cancel',e=>{e.preventDefault();if(!ok.disabled)finish(null);});
  memo.addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();form.requestSubmit();}});
  form.addEventListener('submit',async e=>{e.preventDefault();if(ok.disabled)return;const t=name.value.trim();if(!t){name.focus();return;}
    ok.disabled=cancel.disabled=true;error.hidden=true;
    try{finish(await save({title:t,note:memo.value.trim(),parent}));}
    catch(err){error.textContent=String(err?.message||err||'没有保存成功');error.hidden=false;ok.disabled=cancel.disabled=false;name.focus();}});
  document.body.append(dialog);dialog.showModal();name.focus();name.select();});}
async function addNode(parentId=''){
  const node=await nodeForm({heading:'新建工作',submit:'添加',parentId:parentId||'',
    hint:'在最上层可用 / 新建多级工作，如 工作台/界面。',
    save:async({title,note,parent})=>{
      // A filtered view cannot tell a new node from an existing hidden one.
      const data=await api('/api/work-node',{...(parent?{parent_id:parent,title}:{path:title}),...(note?{note}:{})});
      return {...data.node,existed:data.created===false};}});
  if(!node)return;
  toast(node.existed?'「'+node.title+'」已经有了，已定位到它':'已添加「'+node.title+'」');
  await syncWork(node.id);
}
async function editNode(w){
  const node=await nodeForm({heading:'改名和备注',submit:'保存',title:w.title,note:w.note||'',
    save:async({title,note})=>{const body={id:w.id,revision:w.revision};if(title!==w.title)body.title=title;if(note!==(w.note||''))body.note=note;
      return Object.keys(body).length>2?(await api('/api/work-node/update',body)).node:null;}});
  if(node){toast('已保存');await syncWork(node.id);}
}
// Delete with an undo bar instead of a confirmation. A node with children asks once: take everything below it along
// (nothing is left behind as loose fragments), or delete only this one and move its children up a level.
// 最近删除的工作… (header ⋯) brings older deletions back; records and chats are never deleted.
async function removeNode(w){
  let direct=(M.children?.get(w.id)||[]).length,below=countBelow(w.id);
  // Project filters hide other branches. Deletion and lifting act on the full subtree.
  const visible=below;
  if(M.appliedFilter){
    const {node}=await api('/api/work-node?'+new URLSearchParams({id:w.id}));
    direct=node.children.length;below=node.descendants;
  }
  let keep=false;
  if(direct){const choice=await removeChoice(w,below,below-visible);if(choice===null)return;keep=choice==='lift';}
  const data=await api('/api/work-node/remove',{id:w.id,revision:w.revision,keep_children:keep,expected_below:below});
  if(M.selected==='n:'+w.id)M.selected='';
  await syncWork();
  const what=keep?'已删除「'+w.title+'」，它的 '+direct+' 个下级已上移一层':'已删除「'+w.title+'」'+(below?'和它下面的 '+below+' 项':'');
  showUndo(what,async()=>{
    await api('/api/work-node/restore',{id:w.id,revision:data.node.revision,children:data.moved_children||[]});
    await syncWork(w.id);toast('已恢复「'+w.title+'」');});
}
function removeChoice(w,below,hidden){return new Promise(resolve=>{
  const dialog=el('dialog','app-dialog compact map-remove');let done=false;
  const finish=value=>{if(done)return;done=true;dialog.close();dialog.remove();resolve(value);};
  const all=button('连同下级一起删除（'+(below+1)+' 项）',null,()=>finish('all'),'primary-button map-remove-all');
  const lift=button('只删这一项，下级上移一层',null,()=>finish('lift'),'secondary-button');
  dialog.append(el('h2','','删除「'+w.title+'」'),el('p','field-hint','共 '+below+' 个下级'+(hidden?'，其中 '+hidden+' 个在当前筛选之外':'')+'。'),
    all,lift,button('取消',null,()=>finish(null),'secondary-button'));
  dialog.addEventListener('cancel',e=>{e.preventDefault();finish(null);});document.body.append(dialog);dialog.showModal();all.focus();});}
function showUndo(text,undo){
  clearTimeout(showUndo.timer);
  undoBar.replaceChildren(el('span','',text),button('撤销',null,()=>{undoBar.hidden=true;clearTimeout(showUndo.timer);guarded(undo);},'caption-button'));
  undoBar.hidden=false;showUndo.timer=setTimeout(()=>{undoBar.hidden=true;},10000);
}
async function showRemoved(){
  const {nodes}=await api('/api/work-graph/removed');
  const dialog=el('dialog','app-dialog compact map-picker'),list=el('div','map-picker-list');
  const close=()=>{dialog.close();dialog.remove();};
  if(!nodes.length)list.append(el('p','map-hint','最近没有删除的工作。'));
  for(const n of nodes){const row=el('div','map-removed-row'),info=el('div','map-removed-info');
    info.append(el('strong','',n.title),el('small','map-picker-path',[n.path.slice(0,-1).join(' / ')||'最上层',n.descendants?'下面 '+n.descendants+' 项':'',ago(n.removed_at)].filter(Boolean).join(' · ')));
    row.append(info,button('恢复',null,()=>guarded(async()=>{await api('/api/work-node/restore',{id:n.id,revision:n.revision});close();undoBar.hidden=true;toast('已恢复「'+n.title+'」');await syncWork(n.id);}),'secondary-button'));
    list.append(row);}
  dialog.append(el('h2','','最近删除的工作'),list,button('关闭',null,close,'secondary-button'));
  dialog.addEventListener('cancel',e=>{e.preventDefault();close();});document.body.append(dialog);dialog.showModal();
}
async function tidy(){
  cancelConnect();
  const ids=(M.data?.nodes||[]).filter(n=>n.pin).map(n=>n.id);
  if(ids.length)await api('/api/work-graph/unpin',{ids});
  M.selected='';await load();if(M.open)fit(true);toast('已恢复自动布局');
}
// Connect: give a node a new parent by clicking the parent on the map (a line follows the pointer; the centre is the
// top level), or pick it from the list. Esc or a click on empty space cancels.
function startConnect(w){
  cancelConnect();const key='n:'+w.id;
  M.connect={id:w.id,key,revision:w.revision,skip:new Set([key,...[...descendantsOf(w.id)].map(id=>'n:'+id)]),target:''};
  M.selected='';render({anchor:key});viewport.classList.add('connecting');
  modeBar.replaceChildren(el('span','','给「'+w.title+'」选新的上级：点击地图上的目标节点（中心 = 最上层）'),
    button('从列表选择…',null,()=>connectFromList(),'caption-button'),button('取消',null,()=>cancelConnect(),'caption-button'));
  modeBar.hidden=false;edgeLayer.append(band);band.setAttribute('d','');viewport.focus({preventScroll:true});
}
function descendantsOf(id){const out=new Set();const walk=key=>{for(const c of M.children?.get(key)||[]){out.add(c.id);walk(c.id);}};walk(id);return out;}
function cancelConnect(){
  const c=M.connect;if(!c)return;M.connect=null;M.nodes.get(c.key)?.classList.remove('connecting');
  if(c.target)M.nodes.get(c.target)?.classList.remove('drop-target');viewport.classList.remove('connecting');modeBar.hidden=true;band.remove();
}
function connectHover(e){
  const c=M.connect;if(!c||!M.layout)return;const target=dropTarget({subtree:[...c.skip]},e);
  if(target!==c.target){if(c.target)M.nodes.get(c.target)?.classList.remove('drop-target');c.target=target;if(target)M.nodes.get(target)?.classList.add('drop-target');}
  const from=M.pos.get(c.key);if(!from)return;const r=viewport.getBoundingClientRect();
  const to=target?M.pos.get(target):{x:(e.clientX-r.left-M.cam.x)/M.cam.k,y:(e.clientY-r.top-M.cam.y)/M.cam.k};
  band.setAttribute('d',`M${from.x} ${from.y}L${to.x} ${to.y}`);
}
async function finishConnect(target){
  const c=M.connect;if(!c)return;
  if(target&&c.skip.has(target)){toast('不能连接到它自己或它下面的节点');return;}
  if(!target||target==='unfiled'){cancelConnect();return;}
  cancelConnect();const w=M.byId.get(c.id);if(!w)return;
  const current=w.parent_id&&M.byId.has(w.parent_id)?'n:'+w.parent_id:'root';
  if(target===current){toast('它已经在「'+titleOf(target)+'」下面');return;}
  await act(async()=>{await api('/api/work-node/move',{id:w.id,revision:c.revision,parent_id:target==='root'?null:target.slice(2)});},'已连接到「'+titleOf(target)+'」下面',w.id);
}
async function connectFromList(){
  const c=M.connect;if(!c)return;cancelConnect();const w=M.byId.get(c.id);if(!w)return;
  const target=await pickNode('把「'+w.title+'」连接到',[['','全部工作（最上层）'],...nodeOptions(w.id)]);if(target===null)return;
  if((w.parent_id&&M.byId.has(w.parent_id)?w.parent_id:'')===target){toast('它已经在那里');return;}
  await act(async()=>{await api('/api/work-node/move',{id:w.id,revision:c.revision,parent_id:target||null});},'已连接到「'+(target?titleOf('n:'+target):'最上层')+'」下面',w.id);
}
function chatProject(w){
  const scope=M.appliedFilter;
  if(sourceView(scope)){
    // Do not silently create a regular chat because a helper lives inside a
    // regular project. For unattached work, use only the current main project.
    if(scope===':unlinked')return state.project?.kind==='regular'?state.project.id:null;
    const id=w.chats.at(-1)?.project_id||(!w.latest_outside_filter&&w.latest?.project_id);
    return state.projects.find(p=>p.id===id&&p.kind===(scope===':main'?'regular':'auxiliary'))?.id;
  }
  return scope||(M.standalone&&(w.latest?.project_id||w.chats.at(-1)?.project_id))||state.project?.id;
}
async function startChat(w){
  if(M.standalone)return startChatInWindow(w);
  const projectId=chatProject(w);
  if(!projectId)throw new Error('请先选择一个项目。');
  const provider=state.provider,model=state.model;const chat=(await api('/api/chats',{project_id:projectId,provider,model})).chat;
  await api('/api/work-node/chat',{chat_id:chat.id,node_id:w.id});
  await loadChat(chat.id);await refreshChats?.(projectId);
  if(state.chat?.id===chat.id&&!$('promptInput').value.trim()){$('promptInput').value='继续推进「'+pathOf(w.id).join(' / ')+'」：';saveComposerDraft();resizePrompt();}
  $('promptInput').focus();if(M.maximized||innerWidth<=900)toggle(false);
}
// Standalone map: the new chat goes into the project this work last happened in, opens in its own window and
// finds the prompt prefilled (server draft), so the map stays where it is.
async function startChatInWindow(w){
  const projectId=chatProject(w);
  if(!projectId)throw new Error('这项工作还没有关联项目：请在工作台主窗口打开一个项目后再开新会话。');
  const chat=(await api('/api/chats',{project_id:projectId,provider:state.provider,model:state.model})).chat;
  await api('/api/work-node/chat',{chat_id:chat.id,node_id:w.id});
  await api('/api/draft',{project_id:projectId,chat_key:chat.id,text:'继续推进「'+pathOf(w.id).join(' / ')+'」：',files:[],attachment_ids:[]});
  openChatWindow(chat.id);toast('已在新窗口打开会话');await load();
}
async function openChat(id){if(!id)return;if(M.standalone)return openChatWindow(id);await loadChat(id);if(M.maximized||innerWidth<=900)toggle(false);}
async function act(fn,ok,focus=''){await guarded(async()=>{await fn();if(ok)toast(ok);await syncWork(focus);});}

// ---------------------------------------------------------------- layout (fractal balloon tree) + tween
// Every subtree lives in its own circle. A node's children fan out on one arc around it, pointing away from
// its parent (the root fans all the way round), and each branch is just long enough for its children's
// circles to sit side by side. Big branches therefore grow longer and wider, small ones stay short, and the
// map branches like a fractal instead of piling every node of one depth onto one crowded ring. The layout
// does not depend on zoom: zooming only changes what each dot shows and which names fit (cullLabels).
function layoutFractal(root,visible){
  const span=(c,len)=>c.reduce((a,x)=>a+2*Math.asin(Math.min(1,x.rho*FAN_PAD/len)),0);
  (function size(n){
    const c=kids(n);
    if(!c.length)return n.rho=LEAF_R;
    for(const x of c)size(x);
    const phi=n.kind==='root'?2*Math.PI:FAN,widest=Math.max(...c.map(x=>x.rho));
    let len=Math.max(BRANCH_MIN[Math.min(n.depth+1,BRANCH_MIN.length-1)],dotRadius(n)+widest+14,
      c.reduce((a,x)=>a+2*x.rho,0)*FAN_PAD/phi);
    for(let i=0;i<80&&span(c,len)>phi;i++)len*=1.06;
    n.len=len;return n.rho=len+widest;
  })(root);
  root.x=0;root.y=0;root.angle=-Math.PI/2;
  // Top level: pack the areas' circles tightly around the centre (largest first, each at the nearest free spot
  // along a spiral) instead of one huge ring, so the middle is not left empty and trunks get natural lengths.
  const areas=kids(root),spots=[];
  // A folded overview or short filtered branch fits as horizontal rows.
  // Keep hand-placed nodes in their original graph layout.
  const folded=areas.length+1===visible.length&&areas.some(a=>a.children.length);
  const compact=M.appliedFilter&&visible.length<=14&&visible.every(n=>n.depth<=4);
  if((folded||compact)&&!visible.some(n=>n.node?.pin)){
    const spacing=visible.length>10?46:58;
    visible.forEach((n,i)=>{
      n.indexed=true;n.angle=0;n.y=i*spacing;
      n.x=i?38+(n.depth-1)*20:0;
    });
    return orient();
  }
  // Nested enclosing circles grow exponentially for a long or uneven branch.
  // Use equally spaced leaf positions only when a single area gets this large.
  if(areas.some(n=>n.rho>900)){
    let leaves=0,trunk=root;
    (function measure(n){
      const c=kids(n);c.forEach(measure);
      n.slot=c.length?(c[0].slot+c.at(-1).slot)/2:leaves++;
    })(root);
    while(kids(trunk).length===1)trunk=kids(trunk)[0];
    const radial=leaves>2*Math.max(...visible.map(n=>n.depth)),step=(2*Math.PI-(trunk===root?0:.6))/leaves;
    for(const n of visible.slice(1)){
      const layer=n.depth-trunk.depth;
      if(radial&&layer>0){
        const a=(n.slot-(leaves-1)/2)*step-Math.PI/2,r=Math.max(90,46/step)+(layer-1)*82;
        n.x=r*Math.cos(a);n.y=trunk.y+r*Math.sin(a);
      }else{n.x=(n.slot-root.slot)*52;n.y=-n.depth*78;}
      n.angle=Math.atan2(n.y-n.parent.y,n.x-n.parent.x);
    }
    return orient();
  }
  [...areas].sort((a,b)=>b.rho-a.rho).forEach((area,i)=>{
    const base=-Math.PI/2+i*2.39996;let found=null;
    for(let r=dotRadius(root)+area.rho+16;!found&&r<1e6;r+=Math.max(6,area.rho*0.08))
      for(let k=0;k<96&&!found;k++){const a=base+k*Math.PI/48,x=r*Math.cos(a),y=r*Math.sin(a);
        if(spots.every(s=>Math.hypot(x-s.x,y-s.y)>=s.rho+area.rho+12))found={x,y};}
    area.x=found.x;area.y=found.y;area.angle=Math.atan2(found.y,found.x);spots.push({x:area.x,y:area.y,rho:area.rho});
  });
  (function place(n){
    const c=kids(n);if(!c.length)return;
    if(n.kind==='root'){for(const x of c)place(x);return;}
    const widths=c.map(x=>2*Math.asin(Math.min(1,x.rho*FAN_PAD/n.len))),used=widths.reduce((a,b)=>a+b,0);
    // Spare angle is shared evenly, so two children split into a Y and many children fill the fan.
    const gap=Math.max(0,FAN-used)/(c.length+1);
    let a=n.angle-FAN/2+gap;
    c.forEach((x,i)=>{x.angle=a+widths[i]/2;x.x=n.x+n.len*Math.cos(x.angle);x.y=n.y+n.len*Math.sin(x.angle);a+=widths[i]+gap;place(x);});
  })(root);
  orient();
  function orient(){
    applyPins(root);
    for(const n of visible)n.side=Math.cos(n.angle)<-1e-6?'left':'right';
  }
}
// A dragged node keeps its offset from its parent. Its subtree moves with it and turns by the same angle,
// so the branches still grow away from the parent. Parents are placed first, so nested pins compose.
function applyPins(root){
  (function walk(n){for(const c of kids(n)){const pin=c.node?.pin;
    if(pin){const a1=Math.atan2(pin.dy,pin.dx),turn=a1-c.angle,cos=Math.cos(turn),sin=Math.sin(turn),cx=c.x,cy=c.y,dx=n.x+pin.dx-cx,dy=n.y+pin.dy-cy;
      (function spin(x){for(const g of kids(x)){const rx=g.x-cx,ry=g.y-cy;g.x=cx+rx*cos-ry*sin;g.y=cy+rx*sin+ry*cos;g.angle+=turn;spin(g);}})(c);
      (function shift(x){x.x+=dx;x.y+=dy;for(const g of kids(x))shift(g);})(c);c.angle=a1;}
    walk(c);}})(root);
}

// Screen-space name culling: names are placed in priority order and a name that would overlap an already
// placed name or another dot is hidden (shown again on hover). Recomputed after layout and after zooming.
function labelPriority(n){
  const w=n.node;
  return n.kind==='root'?0:w?.attention?urgency.indexOf(w.attention)+1:
    (4+Math.min(n.depth,6))*1000-(n.children.length?counts(n).total:0);
}
function segmentDistance(a,b){
  const d=(p,s)=>{const vx=s.x2-s.x1,vy=s.y2-s.y1,len=vx*vx+vy*vy||1,t=Math.max(0,Math.min(1,((p.x-s.x1)*vx+(p.y-s.y1)*vy)/len));
    return Math.hypot(p.x-(s.x1+t*vx),p.y-(s.y1+t*vy));};
  const cross=(p,q,r)=>(q.x-p.x)*(r.y-p.y)-(q.y-p.y)*(r.x-p.x);
  const A={x:a.x1,y:a.y1},B={x:a.x2,y:a.y2},C={x:b.x1,y:b.y1},D={x:b.x2,y:b.y2};
  if(cross(A,B,C)*cross(A,B,D)<0&&cross(C,D,A)*cross(C,D,B)<0)return 0;
  return Math.min(d(A,b),d(B,b),d(C,a),d(D,a));
}
function labelSegment(n,t,label){
  const s=capScale(),L=label.offsetWidth*s,H=label.offsetHeight*s;if(!L||!H)return null;
  if(label.classList.contains('pill')){const y=t.y+(t.r+5)*s+H/2;return {x1:t.x-L/2,y1:y,x2:t.x+L/2,y2:y,h:H};}
  const ux=Math.cos(n.angle),uy=Math.sin(n.angle),start=(t.r+6)*s;
  if(label.classList.contains('ray'))return {x1:t.x+ux*start,y1:t.y+uy*start,x2:t.x+ux*(start+L),y2:t.y+uy*(start+L),h:H};
  // Inward: along the incoming branch, lifted half a line above it in the text's reading frame.
  const phi=n.side==='left'?n.angle+Math.PI:n.angle,upx=Math.sin(phi),upy=-Math.cos(phi),lift=H/2+s;
  return {x1:t.x-ux*start+upx*lift,y1:t.y-uy*start+upy*lift,x2:t.x-ux*(start+L)+upx*lift,y2:t.y-uy*(start+L)+upy*lift,h:H};
}
function cullLabels(){
  if(!M.layout||M.layout.indexed)return;
  const s=capScale(),placed=[],dots=[...M.layout.targets].map(([id,t])=>({id,x:t.x,y:t.y,r:t.r*s}));
  for(const n of [...M.layout.visible].sort((a,b)=>labelPriority(a)-labelPriority(b))){
    const node=M.nodes.get(n.id),label=node?.querySelector('.map-label');if(!label)continue;
    const seg=n.id===M.selected?null:labelSegment(n,M.layout.targets.get(n.id),label);
    if(!seg){label.classList.remove('culled');continue;}
    const clash=placed.some(p=>segmentDistance(p,seg)<(p.h+seg.h)/2-1)||
      dots.some(d=>d.id!==n.id&&segmentDistance({x1:d.x,y1:d.y,x2:d.x,y2:d.y},seg)<d.r+seg.h/2-1);
    label.classList.toggle('culled',clash);
    if(!clash)placed.push(seg);
  }
}
let cullTimer=0;
function scheduleCull(){clearTimeout(cullTimer);cullTimer=setTimeout(cullLabels,140);}
function render({fitAfter=false,anchor=''}={}){
  if(!M.data)return;const root=model(),visible=[];
  (function walk(n,depth,parent){n.depth=depth;n.parent=parent;visible.push(n);for(const c of kids(n))walk(c,depth+1,n);})(root,0,null);
  layoutFractal(root,visible);
  const keep=new Set(visible.map(n=>n.id));
  if(M.selected&&!keep.has(M.selected))M.selected='';
  if(M.connect&&!keep.has(M.connect.key))cancelConnect();
  for(const [id,node] of M.nodes)if(!keep.has(id)){M.nodes.delete(id);M.pos.delete(id);node.classList.add('leaving');setTimeout(()=>node.remove(),220);}
  for(const n of visible)nodeEl(n);
  if(M.connect)M.nodes.get(M.connect.key)?.classList.add('connecting');
  // Keep the anchor (the node being looked at, else the root) where it is: shift the whole layout, not the camera.
  const pin=[anchor,'root'].find(id=>id&&M.pos.get(id)&&visible.some(v=>v.id===id));
  if(pin){const was=M.pos.get(pin),now=visible.find(v=>v.id===pin),dx=was.x-now.x,dy=was.y-now.y;for(const v of visible){v.x+=dx;v.y+=dy;}}
  const targets=new Map(visible.map(n=>[n.id,{x:n.x,y:n.y,r:dotRadius(n),parent:n.parent?.id||'',depth:n.depth}]));
  // Bounds leave room for the names that run outward from the outermost dots.
  const xs=visible.map(v=>v.x),ys=visible.map(v=>v.y);
  const bounds={minX:Math.min(...xs)-LABEL_ROOM,minY:Math.min(...ys)-LABEL_ROOM*0.6,maxX:Math.max(...xs)+LABEL_ROOM,maxY:Math.max(...ys)+LABEL_ROOM*0.6};
  if(root.indexed)Object.assign(bounds,{minX:root.x-22,maxX:Math.max(...xs)+266,minY:root.y-24,maxY:Math.max(...ys)+26});
  viewport.classList.toggle('indexed',!!root.indexed);
  M.layout={visible,targets,bounds,indexed:!!root.indexed};
  tweenTo(targets);
  requestAnimationFrame(cullLabels);
  const blank=!M.data.nodes.length&&!M.data.unfiled_total;
  stage.classList.toggle('is-empty',blank);empty.hidden=!blank;legend.hidden=blank||!M.showLegend;
  if(blank){empty.replaceChildren(el('p','',M.filter?'当前范围暂无工作':'暂无工作'));
    const actions=el('div','map-actions');actions.append(button('新建工作',null,()=>guarded(()=>addNode()),'secondary-button'));
    if(M.data.legacy)actions.append(button(`导入旧工作项（${M.data.legacy.workstreams} 条线、${M.data.legacy.items} 个目标）`,null,()=>act(()=>api('/api/work-graph/import',{}),'已导入'),'secondary-button'));
    empty.append(actions);}
  if(fitAfter)fit(false);
}
function screenOf(p){return {x:p.x*M.cam.k+M.cam.x,y:p.y*M.cam.k+M.cam.y};}
function tweenTo(targets){
  cancelAnimationFrame(M.anim);const from=new Map(),t0=performance.now(),D=matchMedia('(prefers-reduced-motion: reduce)').matches?0:260;
  for(const [id,t] of targets){const node=M.nodes.get(id);let start=M.pos.get(id);
    // New dots grow out of their parent.
    if(!start){const parent=t.parent&&(M.pos.get(t.parent)||targets.get(t.parent));start=parent?{x:parent.x,y:parent.y}:{...t};
      if(node._fresh){node._fresh=false;node.classList.add('entering');requestAnimationFrame(()=>node.classList.remove('entering'));}}
    from.set(id,start);}
  const step=now=>{const p=D?Math.max(0,Math.min(1,(now-t0)/D)):1,e=1-Math.pow(1-p,3);
    for(const [id,t] of targets){const a=from.get(id),cur={x:a.x+(t.x-a.x)*e,y:a.y+(t.y-a.y)*e,r:t.r,parent:t.parent};M.pos.set(id,cur);const node=M.nodes.get(id);if(node)node.style.transform=`translate(${cur.x}px,${cur.y}px)`;}
    drawEdges(targets);if(p<1)M.anim=requestAnimationFrame(step);};
  M.anim=requestAnimationFrame(step);
}
function drawEdges(targets){
  // Straight branches from parent to child; data-depth lets the trunk near the root read thicker.
  const seen=new Set();let minX=Infinity,minY=Infinity,maxX=-Infinity,maxY=-Infinity;
  for(const [id,t] of targets){const cur=M.pos.get(id);minX=Math.min(minX,cur.x);minY=Math.min(minY,cur.y);maxX=Math.max(maxX,cur.x);maxY=Math.max(maxY,cur.y);
    if(!t.parent)continue;const p=M.pos.get(t.parent);if(!p)continue;
    let path=M.edges.get(id);if(!path){path=document.createElementNS(SVG,'path');path.classList.add('map-edge');edgeLayer.append(path);M.edges.set(id,path);}
    path.setAttribute('d',M.layout.indexed?`M${p.x} ${p.y}V${cur.y-10}q0 10 10 10H${cur.x}`:`M${p.x} ${p.y}L${cur.x} ${cur.y}`);path.dataset.depth=String(Math.min(t.depth||1,4));
    const w=M.nodes.get(id)?._model?.node;path.classList.toggle('done',w?.state==='done');path.classList.toggle('you',['user','external','you'].includes(w?.attention));seen.add(id);}
  for(const [id,path] of M.edges)if(!seen.has(id)){path.remove();M.edges.delete(id);}
  if(minX===Infinity)return;
  const ox=minX-60,oy=minY-60,w=maxX-minX+120,h=maxY-minY+120;
  edgeLayer.setAttribute('viewBox',`${ox} ${oy} ${w} ${h}`);edgeLayer.style.left=ox+'px';edgeLayer.style.top=oy+'px';
  // Inline size: a global svg{width/height} rule would otherwise shrink the layer to icon size.
  edgeLayer.style.width=w+'px';edgeLayer.style.height=h+'px';
}

// ---------------------------------------------------------------- camera: pan, zoom at a point, semantic level
// While the camera moves the world is one composited layer (smooth); once it rests the layer is dropped so the
// browser repaints names and lines at the current zoom: sharp at any scale instead of a stretched bitmap.
let settleTimer=0;
function markMoving(){world.classList.add('moving');clearTimeout(settleTimer);settleTimer=setTimeout(()=>world.classList.remove('moving'),160);}
function applyCamera(){
  markMoving();
  const {x,y,k}=M.cam;world.style.transform=`translate(${x}px,${y}px) scale(${k})`;
  // Far away the dots and area names are counter-scaled (CSS reads --k) so the whole map stays legible.
  world.style.setProperty('--k',String(k));
  const s1=Math.max(12,24*k),s2=5*s1;grid.style.backgroundSize=`${s1}px ${s1}px,${s2}px ${s2}px`;grid.style.backgroundPosition=`${x}px ${y}px,${x*0.6}px ${y*0.6}px`;
  zoomLabel.textContent=Math.round(k*100)+'%';
  if(Math.abs(k-(M.culledAt||0))>0.02){M.culledAt=k;scheduleCull();}
  const level=levelFor(k);if(level!==M.level&&M.data){M.level=level;viewport.dataset.level=level;for(const n of M.layout.visible)nodeEl(n);scheduleCull();}else M.level=level;
}
function zoomAt(px,py,k){if(!Number.isFinite(k)||k<=0)return;cancelAnimationFrame(M.camAnim);k=Math.max(M.zoomFloor||K_MIN,Math.min(K_MAX,k));const r=k/M.cam.k;M.cam.x=px-(px-M.cam.x)*r;M.cam.y=py-(py-M.cam.y)*r;M.cam.k=k;applyCamera();}
function zoomBy(f){const r=viewport.getBoundingClientRect();animateCamera(null,M.cam.k*f,{x:r.width/2,y:r.height/2});}
function animateCamera(target,k,pivot){
  cancelAnimationFrame(M.camAnim);const start={...M.cam},t0=performance.now(),D=matchMedia('(prefers-reduced-motion: reduce)').matches?0:320;k=Math.max(M.zoomFloor||K_MIN,Math.min(K_MAX,k));
  let end;if(target)end={k,x:target.sx-target.x*k,y:target.sy-target.y*k};else{const r=k/start.k;end={k,x:pivot.x-(pivot.x-start.x)*r,y:pivot.y-(pivot.y-start.y)*r};}
  const step=now=>{const p=D?Math.max(0,Math.min(1,(now-t0)/D)):1,e=p<.5?4*p*p*p:1-Math.pow(-2*p+2,3)/2;M.cam={x:start.x+(end.x-start.x)*e,y:start.y+(end.y-start.y)*e,k:start.k+(end.k-start.k)*e};applyCamera();if(p<1)M.camAnim=requestAnimationFrame(step);};
  M.camAnim=requestAnimationFrame(step);
}
// The whole tree, centred on its middle; small screens may start below 100% and zoom in from there.
function fit(animated){
  if(!M.layout)return;const r=viewport.getBoundingClientRect();if(!r.width)return;const pad=M.layout.indexed?14:28,b=M.layout.bounds,w=b.maxX-b.minX,h=b.maxY-b.minY,free=freeArea(r);
  free.h=Math.min(free.h,Math.min(r.bottom,...[zoomBar,legend,undoBar].filter(el=>el.offsetHeight).map(el=>el.getBoundingClientRect().top))-r.top-free.y);
  const k=Math.min(1.05,Math.max(1,free.w-pad*2)/Math.max(w,1),Math.max(1,free.h-pad*2)/Math.max(h,1));
  M.zoomFloor=Math.min(K_MIN,k);
  const target={x:(b.minX+b.maxX)/2,y:(b.minY+b.maxY)/2,sx:free.x+free.w/2,sy:free.y+free.h/2};
  if(animated)animateCamera(target,k);else{cancelAnimationFrame(M.camAnim);M.cam={k,x:target.sx-target.x*k,y:target.sy-target.y*k};applyCamera();}
}
function freeArea(r){
  // The inbox floats top-left: beside it on wide docks, below it on narrow ones.
  const box=inbox.getBoundingClientRect(),v=viewport.getBoundingClientRect();if(!box.width)return {x:0,y:0,w:r.width,h:r.height};
  const right=box.right-v.left+12,bottom=box.bottom-v.top+12;
  return r.width-right>=360?{x:right,y:0,w:r.width-right,h:r.height}:{x:0,y:Math.min(bottom,r.height*0.5),w:r.width,h:r.height-Math.min(bottom,r.height*0.5)};
}
function focusNode(id,moveFocus=true){
  const t=M.layout?.targets.get(id);
  if(!t){// unfold ancestors of a node that is currently hidden
    if(id.startsWith('n:')){let n=M.byId?.get(id.slice(2)),changed=false;while(n&&n.parent_id){if(M.collapsed.delete('n:'+n.parent_id))changed=true;n=M.byId.get(n.parent_id);}if(changed){render();focusNode(id,moveFocus);}}
    return;}
  M.selected=id;const r=viewport.getBoundingClientRect();
  // Keep all actions reachable above the floating footer. On a short dock an
  // expanded inbox may itself consume most of the space needed by a card.
  let free=freeArea(r);
  const bottom=Math.min(r.bottom,...[zoomBar,legend,undoBar].filter(el=>el.offsetHeight).map(el=>el.getBoundingClientRect().top))-r.top;
  if(M.inboxOpen&&!free.x&&bottom-(inbox.getBoundingClientRect().bottom-r.top)<420){
    M.inboxOpen=false;renderInbox();free=freeArea(r);
  }
  free.h=Math.max(60,bottom-free.y);
  // Readable card size, but never wider than the free area allows.
  const k=Math.max(0.6,Math.min(1.15,(free.w-32)/(CARD_W+40)));
  viewport.style.setProperty('--map-card-height',Math.min(420,Math.max(60,Math.floor((free.h-20)/k)))+'px');
  if(levelFor(k)!==M.level){M.level=levelFor(k);viewport.dataset.level=M.level;}
  render();
  const n=M.layout.visible.find(v=>v.id===id),p=M.layout.targets.get(id);if(!p)return;
  // Centre the card that opens beside the dot on the outer side.
  const card=M.nodes.get(id)?.querySelector('.map-card'),h=card?card.offsetHeight:180;
  const dir=n?.side==='left'?-1:1,cx=p.x+dir*(p.r+14+CARD_W/2),cy=p.y-p.r-14+h/2;
  const sy=free.y+free.h/2;
  animateCamera({x:cx,y:cy,sx:free.x+free.w/2,sy},k);
  if(moveFocus)M.nodes.get(id)?.focus({preventScroll:true});
}
// Dock width changes without a window resize. Keep the user's selection in
// view, without moving keyboard focus or resetting an unselected, panned map.
const cardResize=new ResizeObserver(()=>{
  if(M.open&&M.selected&&!drag&&!M.connect)focusNode(M.selected,false);
});
cardResize.observe(viewport);
function deselect(){if(!M.selected)return;const id=M.selected;M.selected='';render({anchor:id});}
function activate(id){
  if(id==='root'){M.selected='';render();return fit(true);}
  const n=M.layout?.visible.find(v=>v.id===id);if(!n)return;
  // A second click on the selected dot closes its card.
  if(M.selected===id)return deselect();
  focusNode(id);
}

// Pointer: drag anywhere to pan (inputs and buttons keep working); a click without movement selects a dot,
// a click on empty space closes the open card. Clicks inside a card never count as node clicks.
// Dragging a work node's dot moves the node and its subtree instead of panning: dropped on another node it
// moves under that node (same API as 移动到…), dropped on empty space it stays there (offset from its parent).
let drag=null;
viewport.addEventListener('pointerdown',e=>{if(e.button!==0||e.target.closest('.map-card,button,select,input,textarea,a'))return;cancelAnimationFrame(M.camAnim);
  const node=e.target.closest('.map-node');
  drag={x:e.clientX,y:e.clientY,cx:M.cam.x,cy:M.cam.y,moved:false,node,grab:node&&!M.connect&&node.dataset.id.startsWith('n:')?node.dataset.id:''};viewport.setPointerCapture(e.pointerId);});
viewport.addEventListener('pointermove',e=>{if(M.connect&&!drag?.moved)connectHover(e);if(!drag)return;const dx=e.clientX-drag.x,dy=e.clientY-drag.y;if(!drag.moved&&Math.hypot(dx,dy)<4)return;
  if(!drag.moved){drag.moved=true;if(drag.grab)startNodeDrag(drag);if(!drag.subtree)viewport.classList.add('panning');}
  if(drag.subtree)return moveNodeDrag(drag,e);
  M.cam.x=drag.cx+dx;M.cam.y=drag.cy+dy;applyCamera();});
viewport.addEventListener('pointerup',e=>{if(!drag)return;const d=drag;drag=null;viewport.classList.remove('panning');if(d.subtree)return endNodeDrag(d);if(d.moved)return;
  if(M.connect)return void guarded(()=>finishConnect(d.node?.dataset.id||M.connect.target||''));if(d.node)activate(d.node.dataset.id);else deselect();});
viewport.addEventListener('pointercancel',()=>{if(drag?.subtree)cancelNodeDrag(drag);drag=null;viewport.classList.remove('panning');});
function subtreeOf(id){const n=M.layout?.visible.find(v=>v.id===id),out=[];const walk=x=>{out.push(x.id);for(const c of kids(x))walk(c);};if(n)walk(n);return out;}
function titleOf(id){return id==='root'?'全部工作（最上层）':M.byId?.get(id.slice(2))?.title||'';}
function startNodeDrag(d){
  const ids=subtreeOf(d.grab);if(!ids.length||!M.layout)return;cancelAnimationFrame(M.anim);
  d.subtree=ids;d.start=new Map(ids.map(id=>[id,{...M.pos.get(id)}]));d.parent=M.layout.targets.get(d.grab)?.parent||'root';d.target='';
  for(const id of ids)M.nodes.get(id)?.classList.add('dragging');viewport.classList.add('dragging-node');dropHint.hidden=false;
}
// The nearest other dot under the pointer (screen distance), never the dragged subtree itself.
function dropTarget(d,e){
  const r=viewport.getBoundingClientRect(),px=e.clientX-r.left,py=e.clientY-r.top,skip=new Set(d.subtree);let best='',dist=Infinity;
  const k=Math.min(Math.max(M.cam.k,0.55),LABEL_CAP);
  for(const [id,t] of M.layout.targets){if(skip.has(id)||id==='unfiled')continue;const s=screenOf(M.pos.get(id)||t),reach=Math.max(16,t.r*k+10),dd=Math.hypot(s.x-px,s.y-py);if(dd<reach&&dd<dist){dist=dd;best=id;}}
  return best;
}
function moveNodeDrag(d,e){
  const wx=(e.clientX-d.x)/M.cam.k,wy=(e.clientY-d.y)/M.cam.k;
  for(const id of d.subtree){const s=d.start.get(id),cur=M.pos.get(id);if(!s||!cur)continue;cur.x=s.x+wx;cur.y=s.y+wy;const node=M.nodes.get(id);if(node)node.style.transform=`translate(${cur.x}px,${cur.y}px)`;}
  drawEdges(M.layout.targets);
  const target=dropTarget(d,e);
  if(target!==d.target){if(d.target)M.nodes.get(d.target)?.classList.remove('drop-target');d.target=target;if(target)M.nodes.get(target)?.classList.add('drop-target');}
  const r=viewport.getBoundingClientRect();dropHint.style.transform=`translate(${e.clientX-r.left+14}px,${e.clientY-r.top+16}px)`;
  dropHint.textContent=!target?'松开：固定在这里':target===d.parent?'松开：放回原处':'松开：移到「'+titleOf(target)+'」下面';
}
function finishNodeDrag(d){for(const id of d.subtree)M.nodes.get(id)?.classList.remove('dragging');if(d.target)M.nodes.get(d.target)?.classList.remove('drop-target');viewport.classList.remove('dragging-node');dropHint.hidden=true;}
function cancelNodeDrag(d){finishNodeDrag(d);render({anchor:'root'});}
function endNodeDrag(d){
  finishNodeDrag(d);const w=M.byId?.get(d.grab.slice(2));if(!w)return render({anchor:'root'});
  if(d.target&&d.target!==d.parent)return act(async()=>{await api('/api/work-node/move',{id:w.id,revision:w.revision,parent_id:d.target==='root'?null:d.target.slice(2)});M.collapsed.delete(d.target);},'已移到「'+titleOf(d.target)+'」下面');
  if(d.target)return render({anchor:'root'});// dropped back on its own parent: nothing changes
  const me=M.pos.get(d.grab),par=M.pos.get(d.parent)||{x:0,y:0},previous=w.pin||null;
  w.pin={dx:Math.round((me.x-par.x)*10)/10,dy:Math.round((me.y-par.y)*10)/10};render({anchor:'root'});
  guarded(async()=>{try{await api('/api/work-node/pin',{id:w.id,...w.pin});fillMore();}catch(error){w.pin=previous;render({anchor:'root'});throw error;}});
}
viewport.addEventListener('dblclick',e=>{if(!e.target.closest('.map-node'))fit(true);});
// Vertical wheel zooms; horizontal swipes pan (never page navigation or sideways scrolling of the panel).
viewport.addEventListener('wheel',e=>{const card=e.target.closest('.map-card');if(card&&card.scrollHeight>card.clientHeight+1)return;// a long card scrolls itself
  e.preventDefault();cancelAnimationFrame(M.camAnim);const r=viewport.getBoundingClientRect();
  if(Math.abs(e.deltaX)>Math.abs(e.deltaY)&&!e.ctrlKey){M.cam.x-=e.deltaX;applyCamera();return;}
  const f=Math.exp(-e.deltaY*(e.ctrlKey?0.01:0.0016));zoomAt(e.clientX-r.left,e.clientY-r.top,M.cam.k*f);},{passive:false});
viewport.addEventListener('keydown',e=>{if(e.target!==viewport&&!e.target.classList?.contains('map-node'))return;const step=60;const map={ArrowLeft:[step,0],ArrowRight:[-step,0],ArrowUp:[0,step],ArrowDown:[0,-step]};
  if(map[e.key]){e.preventDefault();M.cam.x+=map[e.key][0];M.cam.y+=map[e.key][1];applyCamera();}else if(e.key==='+'||e.key==='='){e.preventDefault();zoomBy(1.25);}else if(e.key==='-'){e.preventDefault();zoomBy(0.8);}else if(e.key==='0'){e.preventDefault();fit(true);}
  else if(e.key==='/'){e.preventDefault();toolSearch();}
  else if(e.key==='Escape'&&M.connect){e.preventDefault();cancelConnect();}
  else if((e.key==='Insert'||e.key==='n'||e.key==='N')&&!e.ctrlKey&&!e.metaKey&&!e.altKey){e.preventDefault();guarded(()=>addNode(selectedWorkId()));}
  else if(e.key==='Delete'&&selectedWorkId()){e.preventDefault();const w=M.byId?.get(selectedWorkId());if(w)guarded(()=>removeNode(w));}
  else if(e.key==='Escape'&&drag?.subtree){e.preventDefault();cancelNodeDrag(drag);drag=null;}
  else if(e.key==='Escape'&&M.selected){e.preventDefault();deselect();}});
viewport.dataset.level=M.level;applyCamera();

// ---------------------------------------------------------------- compact work chip in the conversation bar
const chip=el('button','goal-chip');chip.type='button';chip.id='goalChip';chip.hidden=true;chip.title='在工作地图中查看';
chip.addEventListener('click',()=>{if(!chip.hidden&&chip.dataset.node){M.pendingFocus=chip.dataset.node;toggle(true);}});
(document.getElementById('currentWorkItem')?.parentElement||document.querySelector('.conversation-bar')||document.body).insertBefore(chip,document.getElementById('currentWorkItem')||null);
const chipState={key:null,serial:0,stale:true};
async function paintChip(force=false){
  const chat=state.chat,key=chat&&chat.origin!=='delegation'?chat.id:null;
  if(!force&&key===chipState.key&&!chipState.stale)return;
  const changed=key!==chipState.key;chipState.key=key;chipState.stale=false;const serial=++chipState.serial;
  if(changed){chip.hidden=true;delete chip.dataset.node;}
  if(!key)return;
  try{const {node}=await api('/api/work-node/for-chat?'+new URLSearchParams({chat_id:key}));if(serial!==chipState.serial)return;
    if(!node||node.state==='done'){chip.hidden=true;return;}
    chip.dataset.node=node.id;const parts=[el('span','goal-chip-dot'+(node.attention?' '+node.attention:'')),el('span','goal-chip-title',node.path.slice(-2).join(' / '))];
    if(!node.assessment&&node.progress.total)parts.push(el('span','goal-chip-meta',`${node.progress.done}/${node.progress.total}`));
    if(node.attention||node.assessment)parts.push(el('span','goal-chip-meta '+(node.attention||''),statusText(node)));
    const sig=JSON.stringify([node.id,node.path,node.progress,node.attention,node.assessment]);if(chip._sig!==sig){chip._sig=sig;chip.replaceChildren(...parts);}
    chip.title=[node.path.join(' / '),...hints(node),'点击在工作地图中查看'].filter(Boolean).join('\n');
    chip.hidden=false;}catch{if(serial===chipState.serial){chip.hidden=true;chipState.stale=true;}}
}
const org=globalThis.MWOrganization;
if(org){const previous=org.contextChanged,previousInvalidate=org.invalidateChat;
  org.contextChanged=(...args)=>{previous?.(...args);paintChip();};
  // loadChat() invalidates on real reloads (e.g. after a run): closeouts/plans may have grown the tree.
  org.invalidateChat=id=>{previousInvalidate?.(id);if(state.chat?.id===id)paintChip(true);if(M.open)guarded(load);};}
// Own tab/window: the map fills it, it refreshes itself while visible (nothing else here reloads it).
if(typeof startView!=='undefined'&&startView==='map'){
  M.standalone=true;document.body.classList.add('secondary-window','map-window');document.title='工作地图';
  panel.classList.add('standalone');toggle(true);maximize(true);
  const refresh=()=>{if(document.visibilityState==='visible'&&!drag)guarded(load);};
  setInterval(refresh,30000);addEventListener('focus',refresh);document.addEventListener('visibilitychange',refresh);
}
globalThis.MWWorkMap={open:()=>toggle(true),close:()=>toggle(false),focus:id=>{M.pendingFocus=id;toggle(true);},
  fit:()=>fit(false),deselect:()=>deselect(),zoom:k=>{const r=viewport.getBoundingClientRect();zoomAt(r.width/2,r.height/2,k);},state:M};
paintChip();
})();
