'use strict';
// Display amounts in their original unit. Only the server settles charges,
// deduplicates receipts and reserves a project's budget across concurrent runs.
(()=>{
const path='/api/team/economy';
const taskNames={general:'通用',development:'开发',research:'研究',creative:'创作'};
const kinds={metered:'API 按量',subscription:'订阅额度',points:'第三方点数',unknown:'未知'};
const rateFields=[['input_per_million','输入'],['cached_input_per_million','缓存读取'],
  ['cache_write_per_million','缓存写入'],['output_per_million','输出']];
const phases={queued:'排队',starting:'准备中',running:'运行中',completed:'已完成',complete:'已完成',failed:'失败',
  error:'失败',cancelled:'已取消',interrupted:'已中断',stopped:'已停止',success:'已完成',finished:'已结束'};
const terminal=new Set(['completed','complete','failed','error','cancelled','interrupted','stopped','success','finished']);
const tabs={project:'项目预算',wallets:'购入与实付',profiles:'单价与余额',receipts:'账单与回执',stats:'历史表现'};
const num=v=>typeof v==='number'&&Number.isFinite(v);
const fmt=v=>num(v)?String(v):'未知';
const amount=(v,u)=>num(v)?String(v)+' '+(u||'单位未知'):'未知';
const average=v=>num(v)?Number(v.toPrecision(9)):null;
const stamp=v=>num(v)?new Date(v*1000).toLocaleString('zh-CN',{hour12:false}):v||'时间未知';
const effort=v=>v?(EFFORT_LABELS[v]||v):'默认';
const note=text=>el('p','ec-note',text);
const action=(text,id,fn,style='secondary-button')=>{
  const b=button(text,null,fn,style);if(id)b.id=id;return b;
};
function heading(title,...actions){
  const n=el('div','ec-heading');n.append(el('h3','',title),...actions);return n;
}
function pair(top,bottom){
  const n=el('div','ec-pair');n.append(el('span','',top),el('small','',bottom));return n;
}
function table(head,rows,empty){
  if(!rows.length)return note(empty);
  const wrap=el('div','ec-table'),t=el('table'),thead=el('thead'),tbody=el('tbody'),h=el('tr');
  for(const label of head){const th=el('th','',label);th.scope='col';h.append(th);}
  thead.append(h);
  for(const cells of rows){
    const row=el('tr');
    for(const item of cells){
      const td=el('td');
      if(item instanceof Node)td.append(item);else td.textContent=item??'未知';
      row.append(td);
    }
    tbody.append(row);
  }
  t.append(thead,tbody);wrap.append(t);return wrap;
}
function options(select,rows,wanted){
  select.replaceChildren(...rows.map(([id,name])=>new Option(name,id)));
  if(wanted!=null&&rows.some(([v])=>v===wanted))select.value=wanted;
}
function field(box,title,key,value='',choices=null,attrs={}){
  const label=el('label','ec-field',title),input=el(choices?'select':'input','text-input');
  input.id='ec-'+key;input.name=key;
  if(choices)options(input,choices,value);else input.value=value??'';
  for(const [k,v] of Object.entries(attrs))input.setAttribute(k,v);
  label.append(input);box.append(label);return input;
}
function decimal(value,title,required=false,negative=false,places=9){
  const s=String(value??'').trim();
  if(!required&&!s)return null;
  if(!/^-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(s)||!Number.isFinite(Number(s))||
      (Number(s)===0&&/[1-9]/.test(s.split(/e/i)[0]))||(!negative&&s.startsWith('-')))
    throw Error(title+(negative?'请填写有效数值。':'请填写非负数。'));
  if(Math.abs(Number(s))>1e9||Number(Number(s).toFixed(places))!==Number(s))
    throw Error(title+'超出范围，请核对金额，最多保留'+(places===10?'十':'九')+'位小数。');
  return Number(s);
}
const required={required:''},numeric={type:'number',step:'any',min:'0',placeholder:'未知可留空'};
function numberField(box,label,key,value,mandatory=false){
  return field(box,label,key,value,null,{...numeric,...(mandatory?{...required,placeholder:'必填'}:{})});
}
function text(input){
  const value=input.value.trim();
  if(!value)throw Error(input.parentElement.firstChild.textContent+'不能为空。');
  return value;
}
const dialog=el('dialog','app-dialog');dialog.id='teamEconomyDialog';dialog.setAttribute('aria-labelledby','ec-title');
const top=el('div','dialog-heading'),title=el('h2','','费用与预算'),projectName=el('span','ec-project');
title.id='ec-title';
const refresh=button('', 'refresh',()=>{if(leave())request();},'icon-button');
const close=button('', 'close',()=>{if(leave())dialog.close();},'icon-button');
for(const [b,label] of [[refresh,'刷新费用记录'],[close,'关闭费用与预算']]){
  b.title=label;b.setAttribute('aria-label',label);
}
top.append(title,projectName,refresh,close);
const nav=el('nav','ec-nav'),notice=el('p','ec-notice'),body=el('div','ec-body');
nav.setAttribute('aria-label','费用管理');notice.setAttribute('role','status');notice.hidden=true;
dialog.append(top,nav,notice,body);document.body.append(dialog);
let project='',task='general',section='project',data={},busy=false,dirty=false,serial=0;
let priceSource='',modelSearch='';
function message(value='',error=false){
  notice.hidden=!value;notice.classList.toggle('ec-error',error);
  notice.setAttribute('role',error?'alert':'status');notice.textContent=value;
}
function leave(){return !close.disabled&&(!dirty||confirm('放弃未保存的费用信息？'));}
dialog.addEventListener('cancel',e=>{if(!leave())e.preventDefault();});
dialog.addEventListener('close',()=>{serial++;data={};dirty=false;setBusy(false);body.replaceChildren();});
for(const [key,label] of Object.entries(tabs)){
  const b=action(label,'ec-tab-'+key,()=>{if(leave()){section=key;render();}},'ec-tab');
  nav.append(b);
}
function projectOpen(category){
  if(!state.project?.id){toast('请先选中项目。');return;}
  if(dialog.open)return;
  project=state.project.id;projectName.textContent=state.project.name;projectName.title=state.project.name;
  task=Object.hasOwn(taskNames,category)?category:'general';section='project';dirty=false;data={};
  priceSource='';modelSearch='';
  body.replaceChildren(note('正在读取项目费用…'));dialog.showModal();request();
}
function setBusy(value,writing=false){
  busy=value;refresh.disabled=value;close.disabled=value&&writing;
  nav.inert=value;body.inert=value;
  if(value)message(writing?'正在保存…':'正在读取项目费用…');
}
async function request(change){
  if(busy)return;
  const version=++serial,scope={project_id:project,task:task||'general'};
  setBusy(true,!!change);
  try{
    const result=await (change?api(path,{...scope,...change}):api(path+'?'+new URLSearchParams(scope)));
    if(serial!==version||!dialog.open)return;
    if(!Array.isArray(result?.totals)||!Array.isArray(result?.routes))throw Error('当前服务未返回项目账本，请核对后台版本。');
    if(result.project_id&&result.project_id!==project){
      const owner=state.allProjects.find(p=>p.id===result.project_id);
      projectName.textContent='归入父项目 · '+(owner?.name||result.project_id);
      projectName.title=projectName.textContent;
    }
    data=result;render();
    if(change)message(change.action==='receipts'?'回执已核对，重复回执不会重复计费。':'已保存。');
  }catch(error){
    if(serial!==version)return;
    message(error.message||'读取费用失败。',true);
    if(!data.routes)body.replaceChildren(note('保留了当前模板。可点击右上角刷新，重新读取项目账本。'));
  }finally{if(serial===version)setBusy(false);}
}
function sourceName(id){
  const label=data.routes?.find(r=>r.provider===id)?.provider_label||state.providers.find(p=>p.id===id)?.label;
  return label&&label!==id?label+' · '+id:id||'来源未知';
}
function sourceOptions(){
  const ids=new Set([...(data.routes||[]),...(data.profiles||[]),...(data.balances||[]),...(data.runs||[])].map(r=>r.provider).filter(Boolean));
  for(const r of [...(data.wallets||[]),...(data.wallet_history||[])]){
    if(r.provider)ids.add(r.provider);
    for(const alias of r.aliases||[])if(alias)ids.add(alias);
  }
  return [...ids].map(id=>[id,sourceName(id)]);
}
function identity(r){
  const label=r.model||'模型未知';
  return pair(label,sourceName(r.provider)+' · '+effort(r.effort));
}
function unitField(box,value){
  const input=field(box,'原始单位','unit',value,null,{...required,placeholder:'CNY、USD、点数、% 等',list:'ec-units'});
  const list=el('datalist');list.id='ec-units';
  const rows=[...data.totals,...(data.balances||[]),...(data.profiles||[]),...(data.wallets||[])];
  for(const unit of new Set(['CNY','USD','点数','%',...rows.map(r=>r.unit).filter(Boolean)]))list.append(new Option(unit,unit));
  box.append(list);return input;
}
function edit(title,help,saveLabel,build){
  const form=el('form','ec-form'),grid=el('div','ec-grid'),foot=el('div','ec-actions');
  const submit=el('button','primary-button',saveLabel);submit.id='ec-save';submit.type='submit';
  const cancel=action('取消','ec-cancel',()=>{if(leave())render();});
  const collect=build(grid,form);
  foot.append(cancel,submit);
  form.append(heading(title),note(help),grid,foot);
  form.addEventListener('input',()=>{dirty=true;message();});
  form.onsubmit=async event=>{
    event.preventDefault();if(busy)return;
    try{const change=collect();if(change)await request(change);}catch(error){message(error.message,true);}
  };
  dirty=false;message();body.replaceChildren(form);body.scrollTop=0;
  form.querySelector('input:not([disabled]),select:not([disabled]),textarea')?.focus({preventScroll:true});
}
function render(){
  dirty=false;message();body.replaceChildren();body.scrollTop=0;
  for(const b of nav.children)b.setAttribute('aria-pressed',String(b.id==='ec-tab-'+section));
  if(!data.routes){body.append(note('未读取到账本，请点击刷新。'));return;}
  ({project:overview,wallets:walletView,profiles:prices,receipts:receipts,stats:performanceView})[section]();
}
function editBudget(row={}){
  edit('项目总预算','覆盖本项目所有运行，包括直接对话。启用后，模型须有同单位的预算和正数预留才能开始运行。每个单位单独计算。','保存预算',grid=>{
    const unit=unitField(grid,row.unit),limit=numberField(grid,'预算上限','budget',row.budget,true);
    unit.readOnly=!!row.unit;
    if(num(row.budget))grid.append(action('撤销这项预算','ec-clearBudget',()=>{
      if(confirm('撤销本项目的 '+row.unit+' 预算限制？历史支出和预留将保留。'))
        request({action:'budget',unit:row.unit,budget:null});
    }));
    return ()=>{
      const value=decimal(limit.value,'预算',true),u=text(unit);
      return confirm('确认将「'+projectName.textContent+'」的预算设为 '+amount(value,u)+'？这会影响本项目的所有新运行。')?
        {action:'budget',unit:u,budget:value}:null;
    };
  });
}
function unitSummary(row){
  const block=el('section','ec-summary'),line=heading(row.unit||'单位未知');
  if(row.unit)line.append(action('调整预算','',()=>editBudget(row),'caption-button'));
  const list=el('dl','ec-totals');
  for(const [name,value] of [['预算上限',row.budget==null?'未设置':fmt(row.budget)],['账单消耗',fmt(row.actual)],['已预留',fmt(row.reserved)],['估算消耗',fmt(row.estimated)],['预算可用',fmt(row.available)]]){
    const point=el('div');point.append(el('dt','',name),el('dd','',value));list.append(point);
  }
  block.append(line,list);
  if(num(row.budget)&&row.budget>0&&num(row.committed)){
    const bar=el('progress');bar.max=row.budget;bar.value=row.committed;
    bar.setAttribute('aria-label','已占用预算比例');bar.title='已占用 '+amount(row.committed,row.unit);block.append(bar);
  }
  if(row.unknown>0)block.append(el('p','ec-warning',row.unknown+' 笔尚未结算或金额不明。已知消耗不代表最终总额。'));
  return block;
}
function overview(){
  body.append(heading('本项目的账单与预算',action('设置预算','ec-addBudget',()=>editBudget(),'primary-button')));
  if(!data.totals.length)body.append(note('暂无预算或费用记录。先在「单价与余额」维护来源单价和每次运行的预留额度。'));
  for(const row of data.totals)body.append(unitSummary(row));
  body.append(note('按项目账单的原始单位占用预算，账单未知时取预留与估算的较高值。充值和订阅付款单列于「购入与实付」。现金按运行开始时的折算率估算，不重复入账。'));
  body.append(heading('运行明细'),note('CLI 按可见用量记录，部分用量会合并，可能缺少上下文整理等消耗。运行成功和任务通过验收分开统计。'));
  const rows=(data.runs||[]).map(r=>{
    const actions=el('div','ec-actions');
    if(terminal.has(r.status)){
      actions.append(action(r.success==null?'评价':'修改评价','',()=>review(r),'caption-button'));
      if(!num(r.actual))actions.append(action('补回执','',()=>singleReceipt(r),'caption-button'));
      if(num(r.reserved)&&r.reserved>0&&!num(r.actual))actions.append(action('释放预留','',()=>{
        if(confirm('释放运行 '+r.run_id+' 的 '+amount(r.reserved,r.unit)+' 预留？实际费用仍为未知，后续回执仍会入账。'))
          request({action:'release',run_id:r.run_id});
      },'caption-button'));
    }
    const label=identity(r),detail=el('details','ec-usage'),summary=el('summary','','用量与时间');
    const usage=r.usage||{};
    detail.append(summary,el('span','','运行编号 '+r.run_id),el('span','','开始 '+stamp(r.started??r.at)),
      el('span','','请求次数 '+fmt(usage.requests)),el('span','','输入 token '+fmt(usage.input_tokens)),
      el('span','','输出 token '+fmt(usage.output_tokens)),el('span','','单价依据 '+(r.source||'未知')));
    if(r.handoff){
      const h=r.handoff,u=h.usage;
      if(h.checkpoints!=null)detail.append(el('span','','运行中累计检查点 '+fmt(h.checkpoints)+' 个'));
      if(u){
        const measured=h.elapsed_ms==null?(h.known_ms==null?'未知':'已记录 '+fmt(h.known_ms/1000)+' 秒，未报齐'):fmt(h.elapsed_ms/1000)+' 秒';
        const tokens=key=>num(u[key])?fmt(u[key]):num(u.known_totals?.[key])?'已报 '+fmt(u.known_totals[key]):'未知';
        detail.append(el('span','','历史整理 '+fmt(h.preflight_attempts)+' 次，已安装 '+fmt(h.preflight_segments)+' 段 · 运行中摘要 '+fmt(h.runtime_attempts)+' 次'),
          el('span','','摘要耗时 '+measured+' · 用量已报 '+fmt(u.usage_reported_requests)+' / '+fmt(u.requests)+' 次'),
          el('span','','其中摘要输入 '+tokens('input_tokens')+' · 输出 '+tokens('output_tokens')+' token，已计入总用量'));
      }
    }
    if(num(r.coupon_estimate))detail.append(el('span','','预计抵扣 '+amount(average(r.coupon_estimate),r.cash_unit)));
    if(num(r.cli_reference_usd))detail.append(el('span','','Claude Code 参考价 '+amount(r.cli_reference_usd,'USD')+'，消耗以账单为准'));
    if(r.managed_review)detail.append(el('span','','结果来自托管验收'));
    if(r.success!=null)detail.append(el('span','',(r.success?'成功':'未完成')+' · 质量 '+fmt(r.quality)+' · 返工 '+amount(r.rework,r.unit)));
    label.append(detail);
    return [label,pair(taskNames[r.task]||r.task||'未分类',phases[r.status]||r.status),amount(r.actual,r.unit),
      amount(r.reserved,r.unit),amount(r.estimated,r.unit),amount(average(r.cash_estimate),r.cash_unit),
      num(r.seconds)?fmt(r.seconds)+' 秒':'未知',actions];
  });
  body.append(table(['模型与用量','任务','账单消耗','预留','估算消耗','现金估算','耗时','操作'],rows,'暂无运行记录。'));
}
function review(run){
  edit('记录本次表现',run.model+' · '+(taskNames[run.task]||run.task||'未分类')+' · '+run.run_id+'。返工费用仅填写尚未在其他运行中记账的额外成本。','保存评价',grid=>{
    const success=field(grid,'任务是否成功','success',run.success==null?'':run.success?'yes':'no',[['','请选择'],['yes','成功'],['no','未完成']],required);
    const quality=numberField(grid,'质量评分（0–100）','quality',run.quality);quality.max='100';
    const rework=numberField(grid,'返工费用（'+(run.unit||'单位未知')+'）','rework',run.rework);
    rework.disabled=!run.unit;
    return ()=>({action:'review',run_id:run.run_id,success:success.value==='yes',quality:decimal(quality.value,'质量评分'),rework:decimal(rework.value,'返工费用')});
  });
}
function walletTable(rows,current){
  const cells=rows.map(r=>{
    const aliases=(r.aliases||[]).filter(id=>id!==r.provider);
    const account=pair(sourceName(r.provider),(kinds[r.kind]||'未知')+' · '+(r.period||'周期未知'));
    if(aliases.length)account.append(el('small','','共用账户 · '+aliases.join('、')));
    const source=pair(r.source||'依据未知',stamp(r.at));
    if(r.details)source.append(el('small','',r.details));
    const rate=r.credit_first?'按标价先抵券，超出部分计现金':r.conditional_credit?'有使用条件，不折算':r.kind==='subscription'?'订阅不折算':
      num(r.cash_rate)?'每 1 '+r.unit+' 面额约合 '+amount(average(r.cash_rate),r.cash_unit):'折算未知';
    const price=pair(amount(r.paid,r.cash_unit),'标价 '+amount(r.list_price,r.cash_unit));
    price.append(el('small','',rate));
    const line=[account,pair(amount(r.face,r.unit),'含赠送 '+amount(r.gift,r.unit))];
    if(current){
      const balance=pair((r.credit_first?(r.balance_calibrated?'校准券余 ':'券估余 '):'')+amount(r.remaining,r.unit),num(r.remaining)?(r.stale?'已过期 · ':'')+'快照 '+stamp(r.balance_at):'暂无余额快照');
      if(r.credit_first)balance.append(el('small','','扣预留后 '+amount(r.credit_available,r.unit)+' · 超券估计 '+amount(r.cash_overage,r.unit)+(r.credit_unknown?' · '+r.credit_unknown+' 笔待核':'')));
      if(r.stale&&num(r.remaining))balance.lastChild.classList.add('ec-expired');
      balance.append(el('small','','已用 '+amount(r.used,r.unit)+(num(r.used)?' · '+stamp(r.used_at):'')));
      line.push(balance);
    }
    line.push(price,source,action('校准本期','',()=>walletForm(r),'caption-button'));
    return line;
  });
  return table(['来源与周期','购入面额',...(current?['当前剩余']:[]),'现金实付','依据与记录时间',''],cells,
    '暂无购入记录。可录入充值订单、购买点数或订阅账单。');
}
function walletView(){
  const add=action('录入购入记录','ec-addWallet',()=>walletForm(),'primary-button');
  add.disabled=!sourceOptions().length||!Array.isArray(data.wallets);
  body.append(heading('所有项目共用的账户',add));
  if(!Array.isArray(data.wallets)){body.append(note('当前服务未返回购入记录，请检查后台版本。'));return;}
  body.append(note('累计实付仅汇总各批次的购入付款，按币种分别计算。项目账单记录面额消耗，赠额已计入购入面额。'));
  const totals=el('div','ec-cash-totals');
  for(const row of data.cash_totals||[]){
    const item=el('section','ec-summary');
    item.append(el('span','','累计实付 · '+(row.unit||'币种未知')),el('strong','',amount(row.paid,row.unit)));
    if(row.unknown>0)item.append(el('small','ec-warning','另有 '+row.unknown+' 笔实付未知'));
    totals.append(item);
  }
  if(totals.childElementCount)body.append(totals);
  const balance=action('校准余额','ec-walletBalance',()=>balanceForm());balance.disabled=add.disabled;
  body.append(heading('各账户当前批次',balance),
    note('剩余和已用来自账户快照。每单位折合现金按实付除以含赠面额估算，订阅按期记录，不做折算。'),
    walletTable(data.wallets,true));
  if(data.wallet_history?.length){
    const history=el('details','ec-previous');history.id='ec-walletHistory';
    history.append(el('summary','','全部购入批次（含本期，共 '+data.wallet_history.length+' 笔）'),
      walletTable(data.wallet_history,false));
    body.append(history);
  }
}
function walletForm(row={}){
  edit(row.provider?'校准购入记录':'录入购入记录','所有项目共享。相同账户和周期只保留一笔，另一个周期或批次请填新的编号。金额未知可留空，确认免费时填 0。','保存购入记录',grid=>{
    const provider=field(grid,'来源','provider',row.provider||state.provider,sourceOptions(),required);
    provider.disabled=!!row.provider;
    const kind=field(grid,'计费方式','kind',row.kind||'unknown',Object.entries(kinds),required);
    const period=field(grid,'周期或批次','period',row.period,null,{...required,maxlength:'80',placeholder:'如 2026-12 或充值订单号'});
    const unit=unitField(grid,row.unit);
    const face=numberField(grid,'购入面额（含赠送）','face',row.face);
    const gift=numberField(grid,'其中赠送面额','gift',row.gift);
    const paid=numberField(grid,'购入实付','paid',row.paid);
    const list=numberField(grid,'同期标价','list_price',row.list_price);
    const currency=field(grid,'实付与标价币种','cash_unit',row.cash_unit,null,{placeholder:'如 CNY、USD'});
    const ref=field(grid,'购入依据','source',row.source,null,{...required,placeholder:'如订阅订单、充值回执'});
    const hint=note('');hint.classList.add('ec-wide');grid.append(hint);
    const existing=[...(data.wallets||[]),...(data.wallet_history||[])];
    const check=()=>existing.find(r=>(r.provider===provider.value||r.aliases?.includes(provider.value))&&r.period===period.value.trim());
    const update=()=>{
      currency.required=!!(paid.value||list.value);
      const match=check();
      hint.textContent=match?'当前批次已登记 · '+sourceName(match.provider)+' · 实付 '+amount(match.paid,match.cash_unit)+' · '+match.source:'';
      if(match?.details)hint.textContent+=' · '+match.details+'。校准后以本次填写的信息为准。';
      hint.hidden=!hint.textContent;
    };
    for(const f of [provider,period,paid,list])f.oninput=update;update();
    return ()=>{
      const change={action:'wallet',provider:provider.value,kind:kind.value,period:text(period),unit:text(unit),
        face:decimal(face.value,'购入面额'),gift:decimal(gift.value,'赠送面额'),paid:decimal(paid.value,'购入实付'),
        list_price:decimal(list.value,'标价'),cash_unit:currency.required?text(currency):currency.value.trim()||null,source:text(ref)};
      if(num(change.gift)&&num(change.face)&&change.gift>change.face)throw Error('赠送面额不能超过含赠送的购入面额。');
      const match=check();
      if(match&&!confirm('确认校准「'+sourceName(match.provider)+'」的 '+match.period+' 记录？该期实付将由 '+amount(match.paid,match.cash_unit)+' 更新为 '+amount(change.paid,change.cash_unit)+'。'))return null;
      return change;
    };
  });
}
function tariffRows(r){
  const rows=[];
  function add(part,label){
    if(!part)return;
    if(Array.isArray(part.tiers)&&part.tiers.length){
      let last=null;
      for(const tier of part.tiers){
        const band=num(tier.up_to)?(num(last)?(last+1)+'–':'≤ ')+tier.up_to:num(last)?'> '+last:'全部';
        rows.push([label,band,tier]);last=tier.up_to;
      }
    }else rows.push([label,'全部',part]);
  }
  if(r.peak||r.offpeak){add(r.peak,'高峰');add(r.offpeak,'非高峰');}
  else if(r.tiers)add(r,'全时段');
  return rows;
}
function tariffDetails(r,expanded=false){
  const rows=tariffRows(r);
  const box=el('div','ec-tariff');
  if(r.details)box.append(el('small','',r.details));
  if(r.no_write_charge)box.append(el('small','','缓存写入不另收费'));
  if(rows.length){
    const details=el('details','ec-usage');details.open=expanded;
    details.append(el('summary','','查看 '+rows.length+' 档单价（'+(r.unit||'单位未知')+'，用量按每百万 token）'));
    if(expanded){
      details.append(table(['时段','输入 token',...rateFields.map(([,label])=>label),'每次请求'],
        rows.map(([label,band,t])=>[label,band,...rateFields.map(([key])=>fmt(t[key])),fmt(t.per_request)])));
    }else{
      for(const [label,band,t] of rows){
        const prices=rateFields.map(([key,name])=>name+' '+fmt(t[key]));
        if(num(t.per_request))prices.push('每次请求 '+fmt(t.per_request));
        details.append(el('span','',label+' · '+band+' token · '+prices.join('，')));
      }
    }
    box.append(details);
  }
  return box;
}
function priceQuality(r){
  const box=el('div','ec-pair'),b=r.synthetic;
  if(r.catalog_notice)box.append(el('small','ec-warning',r.catalog_notice));
  const stats=(data.stats||[]).filter(s=>s.provider===r.provider&&s.model===r.model&&
    (s.effort||'')===(r.effort||'')&&s.unit===r.unit&&(s.samples||s.reviewed));
  for(const s of stats){
    const n=s.quality_samples||0;
    box.append(el('span','',(taskNames[s.task]||s.task)+' · '+s.reviewed+' 次验收 · 通过 '+
      (num(s.success_rate)?Math.round(s.success_rate*100)+'%':'未知')));
    if(num(s.review_coverage))box.append(el('small','','评价覆盖 '+Math.round(s.review_coverage*100)+'% · 未评失败或中断 '+fmt(s.unreviewed_failures)+' 次 · 费用不全 '+fmt(s.unpriced)+' 次'));
    if(n)box.append(el('small','','质量 '+fmt(average(s.quality))+'/100 · '+n+' 次评分'+(n<3?'，样本少':'')));
  }
  if(!stats.length)box.append(el('span','','暂无同档项目验收'));
  if(b){
    box.append(el('small',b.completed?'':'ec-warning',b.date+' 盲测 · 交卷 '+b.completed+'/'+b.attempts+
      (b.questions?' · 短答 '+b.correct+'/'+b.questions:'')+
      (b.repairs?' · 整题满分 '+b.repairs_passed+'/'+b.repairs:'')));
    const detail=[];
    if(b.sql_cases)detail.push('SQL 用例 '+(num(b.sql_passed)?b.sql_passed+'/'+b.sql_cases:'未交卷'));
    if(b.review_max)detail.push('复核 '+(num(b.review_points)?b.review_points+'/'+b.review_max:'未交卷'));
    if(detail.length)box.append(el('small','',detail.join(' · ')));
  }
  return box;
}
function priceReference(r){
  const box=el('div','ec-pair');
  box.append(el('span','',r.source||'未知'),tariffDetails(r));return box;
}
function priceList(){
  const controls=el('div','ec-filters'),list=el('div','ec-prices');
  const sources=sourceOptions().filter(([id])=>data.profiles?.some(r=>r.provider===id));
  const source=field(controls,'来源','filterSource',priceSource,[['','全部来源'],...sources]);
  const model=field(controls,'搜索模型','filterModel',modelSearch,null,{type:'search',placeholder:'名称或模型 ID'});
  const count=el('span','ec-count');count.setAttribute('role','status');
  controls.append(count,action('清除筛选','ec-clearFilters',()=>{source.value='';model.value='';draw();}));
  function draw(){
    priceSource=source.value;modelSearch=model.value;
    const query=modelSearch.toLowerCase().trim();
    const rows=(data.profiles||[]).filter(r=>{
      if(priceSource&&r.provider!==priceSource)return false;
      if(!query||r.model.toLowerCase().includes(query))return true;
      const route=data.routes.find(x=>x.provider===r.provider&&x.model===r.model);
      return route?.label?.toLowerCase().includes(query);
    });
    rows.sort((a,b)=>Number(num(b.sample_price))-Number(num(a.sample_price))||
      (a.unit||'').localeCompare(b.unit||'')||(a.sample_price||0)-(b.sample_price||0));
    count.textContent='共 '+rows.length+' 条';
    list.replaceChildren(table(['来源与模型','单次估价 ↑','质量与交付','计费方式','输入','缓存读 / 写','输出','每次请求','运行预留','依据与细则',''],
      rows.map(r=>[identity(r),amount(r.sample_price,r.unit),priceQuality(r),pair(kinds[r.kind]||'未知',r.unit||'单位未知'),
        fmt(r.input_per_million),pair(fmt(r.cached_input_per_million),fmt(r.cache_write_per_million)),fmt(r.output_per_million),fmt(r.per_request),
        fmt(r.reserve),priceReference(r),action('编辑','',()=>profileForm(r),'caption-button')]),
      query||priceSource?'没有符合筛选条件的价格。':'暂无单价记录。未知费率可留空。'));
  }
  source.onchange=draw;model.oninput=draw;draw();
  body.append(note('单次估价按当前时段、10 万输入和 1 万输出计算，不含缓存、抵扣及返工。同单位从低到高排列，未启用或单价不全的型号不估价。盲测只反映当次表现，与项目验收分列。'),controls,list);
}
function prices(){
  const add=action('维护单价','ec-addProfile',()=>profileForm(),'primary-button');
  const balance=action('校准余额','ec-addBalance',()=>balanceForm());
  add.disabled=balance.disabled=!sourceOptions().length;
  body.append(heading('来源单价',add),note('单价和余额供所有项目使用。输入、缓存读写和输出按每百万 token 记录。分时或阶梯价可在「依据与细则」展开。'));
  priceList();
  const quota=action('查看与刷新额度','ec-openQuota',()=>{
    const version=serial;
    $('quotaDialog').addEventListener('close',()=>{if(serial===version&&dialog.open)request();},{once:true});
    $('openQuota').click();
  });
  body.append(heading('余额与剩余额度',quota,balance),note('仅比较同一来源、单位和依据下相邻两次记录。可在额度面板刷新来源，返回后读取最新记录。'));
  const bySource=new Map(),older=[];
  for(const row of data.balances||[]){
    const key=JSON.stringify([row.provider,row.unit,row.source]);
    if(!bySource.has(key))bySource.set(key,{latest:row});
    else{
      const series=bySource.get(key);
      if(!series.previous)series.previous=row;
      older.push(row);
    }
  }
  const when=r=>r.stale?pair(stamp(r.at),'已过期'):stamp(r.at);
  const latest=[...bySource.values()].map(({latest:r,previous})=>{
    let difference='暂无对照';
    if(previous&&num(r.amount)&&num(previous.amount)){
      const delta=Number((r.amount-previous.amount).toFixed(10));
      difference=(delta>0?'+':'')+amount(delta,r.unit==='%'?'个百分点':r.unit);
    }
    return [sourceName(r.provider),amount(r.amount,r.unit),difference,when(r),r.source||'未知',
      action('校准','',()=>balanceForm(r),'caption-button')];
  });
  body.append(table(['来源','余额或剩余额度','较上次','记录时间','原始依据',''],latest,'没有可用的余额记录。'));
  if(data.account_usage?.length){
    const spent=el('details','ec-usage');
    spent.append(el('summary','','来源已用额度与账单记录'),note('来源汇总可能包含其他任务和项目，不计入本项目账单。'),
      table(['来源','已用','记录时间','原始依据'],data.account_usage.map(r=>[sourceName(r.provider),amount(r.amount,r.unit),stamp(r.at),r.source]),''));
    body.append(spent);
  }
  if(older.length){
    const previous=el('details','ec-previous');
    previous.append(el('summary','','更早的余额记录（'+older.length+'）'),
      table(['来源','余额或剩余额度','记录时间','原始依据'],older.map(r=>[sourceName(r.provider),amount(r.amount,r.unit),when(r),r.source||'未知'])));
    body.append(previous);
  }
}
function profileForm(row={}){
  edit('维护来源单价','按来源、精确模型和思考档位保存，所有项目共用。未知项留空，只有确认免费时才填 0。运行预留用于派发前核对预算。','保存单价',grid=>{
    const source=field(grid,'来源','provider',row.provider||priceSource||state.provider,sourceOptions(),required);
    const model=field(grid,'模型','model','',[],required);
    const level=field(grid,'思考档位','effort','',[]);
    const special=el('div','ec-special ec-wide'),description=note(''),detail=el('div','ec-tariff-wrap');
    const replace=action('改用普通单价','ec-replacePrice',()=>{
      modified=true;replacing=!replacing;
      if(!replacing){
        const reserve=numbers.at(-1).value;load();numbers.at(-1).value=reserve;
      }else protectPrice();
    });
    special.append(description,replace,detail);grid.append(special);
    const kind=field(grid,'计费方式','kind','unknown',Object.entries(kinds));
    const unit=unitField(grid);
    const costFields=[...rateFields.map(([key,name])=>[key,name+' / 百万 token']),
      ['per_request','每次请求费用'],['reserve','每次运行预留']];
    const numbers=costFields.map(([key,label])=>numberField(grid,label,key));
    const ref=field(grid,'单价依据','source','',null,{placeholder:'如服务商价目表与日期',...required});ref.parentElement.classList.add('ec-wide');
    const routes=[...data.routes,...(data.profiles||[])];
    let specialPrice=null,replacing=false;
    function protectPrice(){
      special.hidden=!specialPrice;
      const locked=!!specialPrice&&!replacing;
      const banded=locked&&tariffRows(specialPrice).length>0;
      for(const f of [kind,unit,...numbers.slice(0,-1),ref]){
        f.disabled=locked;f.parentElement.hidden=banded;
      }
      const reservation=numbers.at(-1).parentElement;
      grid.insertBefore(reservation,locked?special:ref.parentElement);
      if(!specialPrice)return;
      description.textContent=locked?'仅修改运行预留将保留现有计费规则。':'保存普通单价将移除原有分时或阶梯等计费规则。';
      if(banded)description.textContent+='依据 · '+(specialPrice.source||'未知');
      detail.replaceChildren(tariffDetails(specialPrice,true));
      replace.textContent=locked?'改用普通单价':'保留原计费规则';
    }
    const load=()=>{
      const profile=(data.profiles||[]).find(r=>r.provider===source.value&&r.model===model.value&&(r.effort||'')===level.value);
      specialPrice=profile?.details||profile?.tiers||profile?.peak||profile?.offpeak||profile?.no_write_charge?profile:null;
      replacing=false;protectPrice();
      kind.value=profile?.kind||'unknown';unit.value=profile?.unit||'';ref.value=profile?.source||'';
      numbers.forEach((n,i)=>n.value=profile?.[costFields[i][0]]??'');
    };
    const levels=(preferred='')=>{
      const matches=routes.filter(r=>r.provider===source.value&&r.model===model.value);
      const values=new Set(matches.flatMap(r=>r.efforts||[r.effort]).filter(Boolean));
      options(level,[['','通用 · 适用于未单列的档位'],...[...values].map(v=>[v,effort(v)])],preferred);
      load();
    };
    const models=(preferred='',levelValue='')=>{
      const values=new Set(routes.filter(r=>r.provider===source.value).map(r=>r.model).filter(Boolean));
      options(model,[...values].map(id=>[id,id]),preferred);
      levels(levelValue);
    };
    const routeFields=[source,model,level];
    let previous,modified=false;
    const remember=()=>{previous=routeFields.map(f=>f.value);modified=false;};
    for(const f of [kind,unit,...numbers,ref])f.oninput=()=>{modified=true;};
    routeFields.forEach(f=>f.onchange=()=>{
      if(modified&&!confirm('切换后将清空尚未保存的单价修改，继续吗？')){
        routeFields.forEach((item,i)=>item.value=previous[i]);return;
      }
      if(f===source)models();else if(f===model)levels();else load();
      remember();
    });
    models(row.model||state.model,row.effort);remember();
    return ()=>{
      if(specialPrice&&!replacing)return {action:'reserve_price',provider:source.value,model:text(model),effort:level.value,
        reserve:decimal(numbers.at(-1).value,'运行预留')};
      const payload={action:'profile',provider:source.value,model:text(model),effort:level.value,kind:kind.value,unit:text(unit),source:text(ref)};
      numbers.forEach((n,i)=>payload[costFields[i][0]]=decimal(n.value,costFields[i][1]));
      if(specialPrice&&!confirm('确认用普通单价替换 '+sourceName(source.value)+' 的 '+model.value+'（'+effort(level.value)+'）？原有分时或阶梯等计费规则会被移除。'))return null;
      return payload;
    };
  });
}
function balanceForm(row={}){
  edit('校准余额或剩余额度','按来源和原始单位记录当前数值，所有项目共享。余额校准不会计入项目账单或购入实付。','记录余额',grid=>{
    const provider=field(grid,'来源','provider',row.provider||state.provider,sourceOptions(),required);
    const unit=unitField(grid,row.unit);
    const value=numberField(grid,'当前余额或剩余额度','amount',null,true);
    value.removeAttribute('min');
    const ref=field(grid,'原始依据','source','',null,{...required,placeholder:'如服务商余额页面'});
    return ()=>({action:'balance',provider:provider.value,unit:text(unit),amount:decimal(value.value,'余额',true,true,10),source:text(ref)});
  });
}
function receiptTable(rows){
  return table(['原账单号','来源','账单消耗','原始依据','关联运行','记录时间'],rows.map(r=>[
    r.receipt_id,sourceName(r.provider),amount(r.amount,r.unit),r.source||'未知',r.run_id||'独立计费',stamp(r.at)]),'未录入回执。');
}
function receipts(){
  const add=action('手动录入','ec-addReceipt',()=>singleReceipt());
  add.disabled=!sourceOptions().length;
  body.append(heading('项目费用回执',add,action('导入账单','ec-importReceipt',importForm,'primary-button')),
    note('按来源和原账单号核对重复项。关联运行时填写整轮账单消耗，未关联的消耗单独记入项目。充值或订阅付款请在「购入与实付」录入。'),
    receiptTable(data.receipts||[]));
}
function singleReceipt(run){
  edit('录入费用回执','请按账单的原始单位录入整轮消耗。选择运行后用于结算该次运行，独立计费会另记入本项目。','确认录入',grid=>{
    const ownRuns=(data.runs||[]).filter(r=>terminal.has(r.status)&&r.actual==null);
    const which=field(grid,'对应运行','run_id',run?.run_id,[['','独立计费'],...ownRuns.map(r=>[r.run_id,r.model+' · '+r.run_id])]);
    const provider=field(grid,'来源','provider',run?.provider||state.provider,sourceOptions(),required);
    const id=field(grid,'原账单号','receipt_id','',null,required);
    const unit=unitField(grid,run?.unit),value=numberField(grid,'整笔账单消耗','amount',null,true);
    const ref=field(grid,'原始依据','source','',null,{...required,placeholder:'如账单文件名 / 发票号'});
    const link=()=>{
      const r=ownRuns.find(x=>x.run_id===which.value);
      if(r){provider.value=r.provider;unit.value=r.unit||'';}
      provider.disabled=!!r;unit.readOnly=!!r?.unit;
    };
    which.onchange=link;link();
    return ()=>{
      const row={provider:text(provider),receipt_id:text(id),unit:text(unit),amount:decimal(value.value,'账单消耗',true),source:text(ref)};
      if(which.value)row.run_id=which.value;
      if(!which.value&&!confirm('将 '+amount(row.amount,row.unit)+' 作为本项目独立消耗入账？'))return null;
      return {action:'receipts',rows:[row]};
    };
  });
}
const receiptColumns=['provider','receipt_id','unit','amount','source','run_id'];
function delimited(text,separator){
  // CSV and pasted spreadsheet cells can contain separators, quotes and newlines.
  const rows=[];let field='',line=[],quoted=false,endQuote=false;
  for(let i=0;i<=text.length;i++){
    const c=text[i];
    if(quoted){
      if(c===undefined)throw Error('账单中存在未闭合的引号。');
      if(c!=='"'){field+=c;continue;}
      if(text[i+1]==='"'){field+='"';i++;continue;}
      quoted=false;endQuote=true;continue;
    }
    if(c===separator||c==='\n'||c==='\r'||c===undefined){
      line.push(field.trim());field='';endQuote=false;
      if(c!==separator){
        if(line.some(Boolean))rows.push(line);
        if(c==='\r'&&text[i+1]==='\n')i++;
        line=[];
      }
    }else if(c==='"'&&!field&&!endQuote){quoted=true;}
    else if(endQuote||c==='"')throw Error('账单中的引号格式不正确。');
    else field+=c;
  }
  const keys=rows.shift()||[];
  if(new Set(keys).size!==keys.length||receiptColumns.slice(0,5).some(k=>!keys.includes(k)))
    throw Error('首行需要包含 '+receiptColumns.slice(0,5).join('、')+'。最后一列 run_id 可选。');
  return rows.map((values,i)=>{
    if(values.length!==keys.length)throw Error('第 '+(i+1)+' 条记录列数与表头不一致。');
    return Object.fromEntries(keys.map((key,j)=>[key,values[j]]));
  });
}
function parseReceipts(raw){
  const text=raw.trim();
  let rows;
  if(text.startsWith('{')||text.startsWith('[')){
    try{const value=JSON.parse(text);rows=Array.isArray(value)?value:value.rows||[value];}
    catch{throw Error('JSON 格式有误，请检查账单数组。');}
  }else rows=delimited(text,text.split(/[\r\n]/,1)[0].includes('\t')?'\t':',');
  if(!Array.isArray(rows)||!rows.length)throw Error('账单内没有可导入的明细。');
  const unique=new Map();
  for(const [i,item] of rows.entries()){
    const label='第 '+(i+1)+' 条记录';
    const row={};
    for(const key of receiptColumns){
      if(key==='amount'){row.amount=decimal(item?.amount,label+'消耗',true);continue;}
      if(key==='run_id'&&(item?.[key]==null||item[key]===''))continue;
      if(typeof item?.[key]!=='string'||!item[key].trim())throw Error(label+'缺少文字字段 '+key+'。');
      row[key]=item[key].trim();
    }
    const key=JSON.stringify([row.provider,row.receipt_id]);
    if(unique.has(key)&&JSON.stringify(unique.get(key))!==JSON.stringify(row))throw Error(label+'与前面的同号回执冲突。请核对原账单。');
    unique.set(key,row);
  }
  if(unique.size>500)throw Error('单批最多导入 500 笔，请拆分后预览。');
  return [...unique.values()];
}
function importForm(){
  edit('导入账单','选择本地 CSV、TSV 或 JSON 文件，也可直接粘贴。来源填写来源 ID，单号保留原文，金额填写数字，单位和依据按原账单填写。原文件仅在浏览器内解析。','确认入账',grid=>{
    grid.classList.add('ec-import');
    const file=el('input');file.type='file';file.accept='.json,.csv,.tsv,.txt';file.id='ec-file';file.setAttribute('aria-label','读取本地账单');
    const raw=el('textarea','text-input');raw.rows=5;raw.id='ec-bill';raw.spellcheck=false;
    raw.placeholder=receiptColumns.join(',');raw.setAttribute('aria-label','账单原文');
    const format=el('code','',receiptColumns.join(',')),preview=el('div','ec-preview');
    const inspect=action('预览明细','ec-preview',()=>{
      try{
        const rows=parseReceipts(raw.value);
        const unlinked=rows.filter(r=>!r.run_id).length;
        preview.replaceChildren(heading('去重后 '+rows.length+' 笔'),receiptTable(rows));
        if(unlinked)preview.prepend(el('p','ec-warning',unlinked+' 笔未关联运行，将作为独立消耗入账。'));
        message();$('ec-save').disabled=false;checked=rows;
      }catch(error){message(error.message,true);}
    });
    let checked=null,revision=0;
    const reset=()=>{revision++;checked=null;inspect.disabled=false;preview.replaceChildren();$('ec-save').disabled=true;};
    raw.addEventListener('input',reset);
    file.onchange=async()=>{
      const selected=file.files[0];if(!selected)return;
      reset();inspect.disabled=true;const current=revision;
      try{
        const content=await selected.text();
        if(revision===current&&raw.isConnected){raw.value=content;reset();message();}
      }catch{
        if(revision===current&&raw.isConnected){inspect.disabled=false;message('无法读取文件，请检查格式或粘贴账单文字。',true);}
      }
    };
    grid.append(file,format,raw,inspect,preview);
    return ()=>checked?{action:'receipts',rows:checked}:null;
  });
  $('ec-save').disabled=true;
}
function performanceView(){
  const filter=el('select','text-input');filter.id='ec-task';filter.setAttribute('aria-label','按任务类型筛选');
  options(filter,[['','全部类型'],...Object.entries(taskNames)],task);
  const list=el('div');
  body.append(heading('任务表现与完成成本',filter),
    note('项目最近 2000 次运行中，每组取最近 60 次已结束的运行。成功率只看已评价的尝试。已评成本按每次通过分摊已评消耗及已知平均额外返工费。另列加上未评失败、中断的成本，未评价的其他运行仅列入小计。金额含估算，缺价或用量不全时不推算全部成本。'),list);
  const draw=()=>{
    const rows=(data.stats||[]).filter(r=>!filter.value||r.task===filter.value);
    list.replaceChildren(table(['模型与来源','任务','运行 / 已评价','已评成功率','全部已知消耗','未评失败或中断','质量 / 100','平均耗时','平均返工成本','已评完成成本','含未评失败或中断'],
      rows.map(r=>[identity(r),taskNames[r.task]||r.task,pair(fmt(r.samples)+' / '+fmt(r.reviewed),
        num(r.review_coverage)?'覆盖 '+Math.round(r.review_coverage*100)+'% · '+fmt(r.reviewed_tasks)+' 个任务':'覆盖未知'),num(r.success_rate)?(100*r.success_rate).toLocaleString('zh-CN',{maximumFractionDigits:2})+'%':'未知',
        pair(amount(average(r.known_cost),r.unit),'费用不全 '+fmt(r.unpriced)+' 次 · 未评小计 '+(r.unreviewed===0?'无':amount(average(r.unreviewed_cost),r.unit))),
        pair(r.unreviewed_failures===0?'无':amount(average(r.unreviewed_failure_cost),r.unit),fmt(r.unreviewed_failures)+' 次，其中费用不全 '+fmt(r.unpriced_failures)+' 次'),
        pair(fmt(average(r.quality)),fmt(r.quality_samples)+' 次评分'),num(r.seconds)?average(r.seconds)+' 秒':'未知',
        pair(amount(average(r.rework),r.unit),'已记录 '+fmt(r.rework_samples)+' 次'),
        pair(amount(average(r.expected),r.unit),r.rework_samples?'含已知返工':'未记录返工，暂不计入'),
        amount(average(r.expected_with_failures),r.unit)]),
      '此类任务还没有记录。可在项目预算的运行明细中补充评价。'));
  };
  filter.onchange=()=>{task=filter.value;draw();};draw();
}
globalThis.MWEconomy={open:projectOpen};
})();
