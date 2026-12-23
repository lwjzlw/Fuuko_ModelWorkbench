'use strict';
// This is a preference list, not a directory of accounts installed on the phone.
const directorTemplates={
  general:['综合交付','接续时核对最新要求、现场和已有进展。先解决会改变方向的问题，整合成能直接使用的成果。'],
  development:['开发与排障','先看项目入口，保护原件和并发修改。复现后修复，按影响面回归。实测调用入口、窄屏按钮和重开状态，区分源码通过、已上线与用户确认，留好回退入口。'],
  research:['研究与汇报','追到原始证据，写明版本、参数和分母。控制变量，检查反例和全量结果。区分事实、推断与未知，先讲结论，核对图表，让非专业读者也能理解。'],
  creative:['内容创作','明确受众、时长和风格，可独立提案。按用户意图取舍，由原作者沿同一会话迭代，同版评审。按实际观看、阅读或聆听场景复验，保留可编辑源稿。']
};
const directorModes={
  coordinate:['仅统筹','总监负责澄清、分工、监督进度和成本、取舍与验收。让成员负责具体执行，缺人时说明缺口。'],
  participate:['共同执行','总监统筹和验收，也可亲自动手，小事直接完成。']
};
const directorBudgets={
  quality:['完成度优先','逐项对照需求，关键部分可独立复核。失败先排查、返工或换路线，继续能推进的部分，直到可用或明确阻塞。'],
  balanced:['平衡','按需要选人，需要独立判断时再复核，避免重复劳动。'],
  save:['节省优先','能力适合时优先用已有额度，先看一份成果，质量不足再加投入。']
};
const directorAgents={
  auto:['按来源',''],
  external:['优先其他来源','优先让其他来源的成员执行和复核，避免自开子代理重复计费。'],
  allow:['按需自开','按实际收益使用可用的自身子代理，独立工作可并行。']
};
function directorDefaults(){
  return {enabled:false,template:'general',mode:'coordinate',budget:'quality',subagents:'auto',note:'',
    members:['Codex gpt-6.3-astra ultra','agy gemini-4-neon xhigh','DeepSeek deepseek-flash max',
      '阿里云百炼 qwen4-max','阿里云百炼 glm-5.4','Qoder mmodel_latest','Qoder kmodel_latest']
      .map(route=>({route,enabled:true}))};
}
function directorPolicy(t,choice){
  if(choice!=='auto')return directorAgents[choice][1];
  // A mobile CLI session exposes the CLI name, not the account's billing route.
  if(t.cli==='claude')return '手机无法识别 Claude Code 的计费来源。如走 4Router ClaudeMax，优先其他来源，避免自开高成本子代理。其他来源按需自开。';
  const p=t.cli?null:profile(t.provider);
  if(/^claude-/i.test(p?.model)&&/4router/i.test(p.name)&&/claudemax/i.test(p.name))
    return '来源名称匹配 4Router ClaudeMax。'+directorAgents.external[1];
  return directorAgents.allow[1];
}
function directorRouteOK(route){
  const [source,model]=route.split(' ');
  return /^[^\s]{1,48} [a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,159}( [a-zA-Z0-9_-]{1,24})?$/.test(route)
    && !/kimi|moonshot/i.test(source)
    && (!/kimi|moonshot|^k(?:model|\d)/i.test(model)||/^qoder(?:_cli)?$/i.test(source));
}
function workPreferences(){
  return index.qualityFirst?'工作偏好（仅本轮）：默认简体中文，直接给结论和关键依据，区分已验证、推断和待确认。完成度优先。按当前任务核对现场、原始证据及既有进展，先保留有效成果和他人修改。可逆步骤主动继续，关键授权或取舍再询问。分阶段简报，按影响范围验证实际入口，交付可用结果、必要风险和回退方式。成本未知不视为免费。':'';
}
function directorPrompt(t){
  const d=t.director;
  if(!d?.enabled)return '';
  const members=d.members.filter(m=>m.enabled&&directorRouteOK(m.route)).map(m=>m.route);
  const line=pair=>pair.join('。');
  return [
    '本轮项目组建议，由当前模型担任总监。以用户最新要求、原有授权和手机实际可用工具为准。MW 本机不提供桌面派工，不假设已配置下列账号或有额外权限。',
    line(directorTemplates[d.template]),line(directorModes[d.mode]),line(directorBudgets[d.budget]),
    directorPolicy(t,d.subagents),
    '按实际表现分工，职责可组合。交代获准分享的需求、可写范围、交付物与验收方法，避免同改一处。续稿优先原会话，评审看同一版。',
    '计入主会话、子代理、重试与返工成本。价格未知别当免费，新增支出超出授权先问。阶段变化简报，交付时给出结论、入口和未验项。',
    members.length?'候选偏好按优先顺序排列，仅在实际可用时考虑。Kimi 仅走 Qoder。\n'+members.join('\n'):'未指定候选成员。',
    d.note&&'补充偏好与预算（不扩大授权）'+JSON.stringify(d.note)
  ].filter(Boolean).join('\n');
}
function directorButton(t){
  const on=!!t.director?.enabled;
  const b=btn('项目组',()=>directorPanel(t),on?'tint':'secondary');
  b.id='directorButton';b.setAttribute('aria-haspopup','dialog');
  b.setAttribute('aria-label','项目组 · 总监建议，'+(on?'已开启':'已关闭'));
  b.setAttribute('aria-pressed',String(on));
  return b;
}
function directorPanel(t){
  if(jobs.has(t.id))return toast('请等当前任务结束再修改配置');
  const d=t.director||directorDefaults();
  const enabled=input('directorEnabled','','','checkbox');enabled.checked=d.enabled;
  enabled.setAttribute('aria-label','本对话启用总监建议');
  const toggle=el('label','director-toggle');toggle.append(el('b','','本对话启用总监建议'),enabled);
  const picker=(id,items,value)=>select(id,Object.entries(items).map(([key,[name]])=>[key,name]),value);
  const template=picker('directorTemplate',directorTemplates,d.template),
    mode=picker('directorMode',directorModes,d.mode),budget=picker('directorBudget',directorBudgets,d.budget),
    agents=picker('directorAgents',directorAgents,d.subagents),
    note=input('directorNote',d.note,'验收要求、支出或重试偏好。请勿填写凭据。','area');
  note.maxLength=500;
  const description=hint(''),operation=hint(''),policy=hint('');
  function update(){
    description.textContent=directorTemplates[template.value][1];
    operation.textContent=directorModes[mode.value][1];
    policy.textContent=directorPolicy(t,agents.value);
  }
  template.onchange=mode.onchange=agents.onchange=update;
  update();
  const members=el('details','director-list'),list=group('');
  const summary=el('summary');
  function recount(){
    const rows=Array.from(list.children);
    summary.textContent='候选模型 · '+rows.filter(r=>r.querySelector('input').checked).length+' 项启用';
    rows.forEach((row,i)=>{
      row.querySelector('.raise').disabled=i===0;
      row.querySelector('.lower').disabled=i===rows.length-1;
    });
  }
  function add({route,enabled}){
    const use=input('','','','checkbox'),name=input('',route,'来源 模型 档位');
    use.checked=enabled;use.onchange=recount;
    use.setAttribute('aria-label','启用候选模型');name.setAttribute('aria-label','来源 模型 档位');
    name.maxLength=234;
    const toggle=el('label','director-check');toggle.append(use);
    const row=group('director-member',group('row',toggle,name));
    row.append(group('row',
      btn('上移',()=>{list.insertBefore(row,row.previousElementSibling);recount()},'raise secondary'),
      btn('下移',()=>{list.insertBefore(row.nextElementSibling,row);recount()},'lower secondary'),
      btn('移除',()=>{row.remove();recount()},'warn')));
    list.append(row);return name;
  }
  function fill(rows){
    list.replaceChildren();rows.forEach(add);recount();
  }
  fill(d.members);
  members.append(summary,hint('按优先顺序填写「来源 模型 档位」，用空格分隔，档位可省略。Qoder 的 mmodel_latest 是 MiniMax，kmodel_latest 是 Kimi。Kimi 仅走 Qoder。'),
    list,group('actions',btn('添加模型',()=>{const n=add({route:'',enabled:true});recount();n.focus()},'secondary','plus'),
      btn('恢复推荐名单',()=>fill(directorDefaults().members),'link')));
  const save=btn('保存',async()=>{
    if(jobs.has(t.id))throw Error('任务仍在进行');
    const rows=[],seen=new Set();
    for(const row of list.children){
      const [use,name]=row.querySelectorAll('input'),route=name.value.trim().replace(/\s+/g,' ');
      const id=route.split(' ').slice(0,2).join(' ').toLowerCase();
      if(!directorRouteOK(route)||seen.has(id)){
        members.open=true;name.focus();
        throw Error(seen.has(id)?'同一来源和模型只能选一次':'请填写「来源 模型 档位」，Kimi 仅走 Qoder');
      }
      seen.add(id);rows.push({route,enabled:use.checked});
    }
    const old=t.director;
    t.director={enabled:enabled.checked,template:template.value,mode:mode.value,budget:budget.value,
      subagents:agents.value,note:note.value.trim(),members:rows};
    save.disabled=true;
    try{await persist()}catch(e){if(old)t.director=old;else delete t.director;save.disabled=false;throw e}
    await go('chat');
  },'primary');
  save.id='directorSave';
  modal('项目组 · 总监设置',toggle,
    hint(t.cli?'仅建议分工，实际能力取决于手机 CLI。':'仅建议分工。独立复核另开，额外调用一次。'),
    field('任务模板',template),description,
    group('director-grid',field('运行模式',mode),field('预算偏好',budget)),operation,
    field('子代理',agents),policy,members,
    field('补充偏好与预算',note),hint('预算只作建议，无法自动限额。'),
    group('actions director-actions',btn('取消',()=>close(),'secondary'),save));
}
