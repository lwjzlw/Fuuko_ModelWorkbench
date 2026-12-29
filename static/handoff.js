"use strict";

const handoffView = {binding:null, version:0, timer:null, loading:false, settings:null, savingSettings:false, settingsVersion:0, pendingSetting:null};
const handoffLabels = {pending:'正在生成',ready:'待采用',installed:'已采用',superseded:'已被新包替代',
  revoked:'已撤销',rejected:'未采用',running:'正在生成',cancelling:'正在停止',cancelled:'已停止',
  complete:'生成完成',completed:'生成完成',failed:'生成失败',interrupted:'已中断',timed_out:'已超时'};

function handoffError(message='') {
  $('handoffError').textContent=message; $('handoffError').hidden=!message;
}

function renderHandoffSettings() {
  const settings=handoffView.settings,toggle=$('autoHandoffEnabled');
  toggle.checked=handoffView.pendingSetting??!!settings?.auto_enabled;
  toggle.disabled=handoffView.savingSettings||!settings;
  $('autoHandoffHint').textContent=handoffView.savingSettings?'正在保存设置…':!settings?'自动接续设置尚未读取，请刷新重试。':
    (settings.auto_enabled?'上下文达到 '+Math.round(settings.threshold_ratio*100)+'% 时调用当前模型。':'已关闭自动接续。')+
    '仅限原生 API，下一轮生效。';
}

function acceptHandoffSettings(settings) {
  if(!settings||typeof settings.auto_enabled!=='boolean'||!Number.isFinite(settings.threshold_ratio)||settings.threshold_ratio<=0||settings.threshold_ratio>1)
    throw Error('自动接续设置返回无效，请刷新重试。');
  handoffView.settings={auto_enabled:settings.auto_enabled,threshold_ratio:settings.threshold_ratio};
}

async function updateHandoffSettings() {
  if(handoffView.savingSettings||!handoffView.settings)return;
  const enabled=$('autoHandoffEnabled').checked,version=handoffView.version;
  handoffView.savingSettings=true;handoffView.pendingSetting=enabled;handoffView.settingsVersion++;handoffError();renderHandoffSettings();
  try {
    const data=await api('/api/handoff/settings',{auto_enabled:enabled});
    acceptHandoffSettings(data.settings);
  } catch(error) {if(version===handoffView.version)handoffError(error.message);}
  finally {handoffView.savingSettings=false;handoffView.pendingSetting=null;handoffView.settingsVersion++;renderHandoffSettings();}
}

async function stopHandoffJob(job) {
  handoffError();
  try {
    if(job.trigger==='automatic') {
      if(!job.owner_run_id)throw Error('自动接续缺少所属任务，请使用对话中的停止按钮。');
      await api('/api/cancel',{run_id:job.owner_run_id});
    } else await api('/api/handoff/cancel',{...handoffView.binding,id:job.id});
    await loadHandoffs();
  } catch(error) {handoffError(error.message);}
}

async function handoffAction(path, id) {
  handoffError();
  try {
    await api(path,{...handoffView.binding,id});
    await loadHandoffs();
  } catch(error) {handoffError(error.message);}
}

function handoffSummary(record, target) {
  target.replaceChildren();
  const sections={objective:'目标',constraints:'约束',decisions:'决策',completed:'完成事项',unfinished:'未完成',
    next_action:'下一步',risks:'问题与风险',artifacts:'产物',superseded:'已变更事项'};
  const verification={reported:'报告称',planned:'计划',implemented:'已修改',static_checked:'静态检查',
    runtime_checked:'运行检查',deployed:'已上线',user_accepted:'用户验收',unknown:'未核实'};
  const capsule=el('details','handoff-sources');capsule.append(el('summary','','保留的用户原文与任务状态'));
  capsule.append(el('pre','long-memory-content',JSON.stringify(record.capsule||{},null,2)));target.append(capsule);
  for(const item of record.derived_summary?.items||[]) {
    const block=el('section','handoff-summary-item');
    block.append(el('strong','',(sections[item.section]||item.section)+' · '+(verification[item.verification]||item.verification)),
      el('p','',item.text));
    if(item.sources?.length) {
      const refs=el('details','handoff-sources');refs.append(el('summary','','查看引用'));
      for(const ref of item.sources)refs.append(el('p','handoff-quote',ref.quote),el('small','',ref.source_id));
      block.append(refs);
    }
    target.append(block);
  }
  const details=el('details','handoff-sources');details.append(el('summary','','原文索引与校验结果'));
  details.append(el('pre','long-memory-content',JSON.stringify({sources:record.sources,validation:record.validation},null,2)));
  target.append(details);
}

async function loadHandoffs() {
  if(!handoffView.binding||!$('handoffDialog').open||handoffView.loading)return;
  const version=handoffView.version,settingsVersion=handoffView.settingsVersion,binding={...handoffView.binding};handoffView.loading=true;
  clearTimeout(handoffView.timer);
  try {
    const data=await api('/api/handoff?'+new URLSearchParams(binding));
    if(version!==handoffView.version||!$('handoffDialog').open)return;
    if(!handoffView.savingSettings&&settingsVersion===handoffView.settingsVersion){acceptHandoffSettings(data.settings);renderHandoffSettings();}
    const jobs=data.jobs||[],items=data.items||[];
    const running=jobs.some(job=>['running','cancelling'].includes(job.status));
    const waiting=items.some(item=>['pending','ready'].includes(item.state));
    $('generateHandoff').disabled=running||waiting;
    $('handoffJobs').replaceChildren();
    const latest=jobs.find(job=>job.trigger==='automatic'&&job.owner_run_id);
    if(latest){
      const group=jobs.filter(job=>job.trigger==='automatic'&&job.owner_run_id===latest.owner_run_id);
      const tokens=k=>group.every(job=>Number.isFinite(job.usage?.[k]))?group.reduce((n,job)=>n+job.usage[k],0):'未知';
      $('handoffJobs').append(el('p','field-hint','最近一次自动整理'+(jobs.length===100?'（仅列最近 100 条记录）':'')+
        ' · '+group.length+' 次，已生成 '+group.filter(job=>job.status==='complete').length+' 段 · 摘要输入 '+tokens('input_tokens')+'，输出 '+tokens('output_tokens')+' token'));
    }
    for(const job of jobs.slice(0,5)) {
      const automatic=job.trigger==='automatic';
      const row=el('div','handoff-job');row.append(el('span','',(automatic?'自动接续 · ':'')+(handoffLabels[job.status]||job.status)));
      const seconds=(Date.parse(job.finished_at)-Date.parse(job.created_at))/1000;
      if(Number.isFinite(seconds)&&seconds>=0)row.append(el('small','',seconds.toFixed(1)+' 秒'));
      if(job.error)row.append(el('p','long-memory-error',job.error));
      if(job.status==='running')row.append(button(automatic?'停止本次任务':'停止',null,()=>stopHandoffJob(job),'caption-button'));
      if(!['running','cancelling'].includes(job.status)) {
        const usage=el('details','handoff-sources');usage.append(el('summary','','本次用量'));
        usage.append(el('pre','long-memory-content',job.usage_state==='unknown'?'服务未完整报告用量，无法计算成本。':JSON.stringify(job.usage,null,2)));
        row.append(usage);
      }
      $('handoffJobs').append(row);
    }
    $('handoffList').replaceChildren();
    for(const item of items) {
      const row=el('details','handoff-record');row.dataset.handoffId=item.id;
      const summary=el('summary','',(handoffLabels[item.state]||item.state)+' · '+new Date(item.created_at).toLocaleString('zh-CN'));
      row.append(summary);
      if(item.segmented)row.append(el('p','field-hint','本包只覆盖一段较早历史，其余原文保留；采用后可继续分段整理。'));
      if(item.reason)row.append(el('p','field-hint',({no_benefit:'整理后没有足够缩短，继续使用原上下文。',user_rejected:'已放弃这份候选。',user_revoked:'已恢复普通历史选择。'}[item.reason])||item.reason));
      const content=el('div');row.append(content);let loaded=false;
      row.addEventListener('toggle',async()=>{
        if(!row.open||loaded)return;loaded=true;content.replaceChildren(el('p','field-hint','正在读取…'));
        try {
          const data=await api('/api/handoff/item?'+new URLSearchParams({...binding,id:item.id}));
          if(version!==handoffView.version)return;
          handoffSummary(data.item,content);
          const actions=el('div','handoff-toolbar');
          if(item.state==='ready') {
            actions.append(button('用于后续对话',null,()=>handoffAction('/api/handoff/install',item.id),'primary-button'));
            actions.append(button('放弃此候选',null,()=>handoffAction('/api/handoff/reject',item.id),'secondary-button'));
          }
          if(item.state==='installed')actions.append(button('撤销接续包',null,()=>handoffAction('/api/handoff/revoke',item.id),'secondary-button'));
          content.append(actions);
        } catch(error) {loaded=false;content.replaceChildren(el('p','long-memory-error',error.message));}
      });
      $('handoffList').append(row);
    }
    if(!items.length)$('handoffList').append(el('p','field-hint','尚无接续包。短对话会继续使用原文。'));
    if(running)handoffView.timer=setTimeout(loadHandoffs,1500);
  } catch(error) {if(version===handoffView.version)handoffError(error.message);}
  finally {handoffView.loading=false;}
}

$('openHandoff').addEventListener('click',()=>{
  if(!state.chat||state.chat.origin==='delegation'){toast('请选择普通对话后整理接续包。');return;}
  handoffView.version++;handoffView.binding={chat_id:state.chat.id,provider:state.provider,model:state.model};
  $('handoffBinding').textContent=providerLabel(state.provider)+' · '+state.model;
  renderHandoffSettings();
  $('handoffList').replaceChildren();$('handoffJobs').replaceChildren();handoffError();
  $('generateHandoff').disabled=true;$('handoffDialog').showModal();loadHandoffs();
});
$('handoffDialog').addEventListener('close',()=>{handoffView.version++;clearTimeout(handoffView.timer);});
$('refreshHandoff').addEventListener('click',()=>{handoffError();loadHandoffs();});
$('autoHandoffEnabled').addEventListener('change',updateHandoffSettings);
$('generateHandoff').addEventListener('click',async()=>{
  if($('generateHandoff').disabled)return;
  $('generateHandoff').disabled=true;handoffError();
  const binding={...handoffView.binding},version=handoffView.version;
  try {
    await api('/api/handoff/start',binding);
    if(version===handoffView.version)await loadHandoffs();
  } catch(error) {if(version===handoffView.version){handoffError(error.message);$('generateHandoff').disabled=false;}}
});
