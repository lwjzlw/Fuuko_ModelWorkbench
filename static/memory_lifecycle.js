"use strict";

function memoryDate(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const pad = n => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth()+1)}-${pad(date.getDate())}`;
}

function fillMemoryMetadata(item) {
  $('longMemoryType').value = item?.memory_type || 'fact';
  $('longMemoryAssertion').value = item?.assertion_type || 'user_reported';
  $('longMemorySubject').value = item?.subject || '';
  $('longMemoryValidFrom').value = memoryDate(item?.valid_from);
  $('longMemoryValidUntil').value = memoryDate(item?.valid_until);
  $('longMemoryReviewAfter').value = memoryDate(item?.review_after);
}

function readMemoryMetadata() {
  const date = (id, end=false) => {
    const value = $(id).value;
    return value ? new Date(value + (end ? 'T23:59:59.999' : 'T00:00:00')).toISOString() : '';
  };
  return {memory_type:$('longMemoryType').value, assertion_type:$('longMemoryAssertion').value,
    subject:$('longMemorySubject').value.trim(), valid_from:date('longMemoryValidFrom'),
    valid_until:date('longMemoryValidUntil', true), review_after:date('longMemoryReviewAfter')};
}

function appendMemoryLifecycle(body, item, context, stillCurrent) {
  const info = el('div', 'memory-lifecycle');
  const names = {fact:'事实',preference:'偏好',episode:'任务经历',procedure:'方法'};
  const labels = {user_reported:'用户说明',observed:'已观察或验证',derived:'推断，需核实'};
  info.append(el('p','field-hint',[names[item.memory_type], labels[item.assertion_type],
    Number.isInteger(item.revision) ? '版本 '+item.revision : ''].filter(Boolean).join(' · ')));
  if(item.subject) info.append(el('p','field-hint','主题：'+item.subject));
  if(item.source_valid===false) info.append(el('p','long-memory-error','保存依据已变化或不可用，此条目当前不会用于自动召回。'));
  if(item.status==='candidate') {
    const hint=item.requires_confirmation
      ? '等待你确认。点「采用」后才会用于后续对话。开启人工确认期间，后台不会自动采用或撤回这条共享记忆。'
      : item.managed_by==='user'
        ? '编辑只保存内容，核对后需单独采用，才会用于后续对话。'
        : '暂未生效。后台复核通过后自动采用。自上次更新满 72 小时仍未通过时，后台会尝试撤回。可在“已撤回”里恢复。';
    info.append(el('p','field-hint',hint));
  }
  if(item.status==='stale') info.append(el('p','field-hint','编辑只保存内容；核对后需单独采用，才会用于后续对话。'));
  if(item.status==='superseded') info.append(el('p','field-hint','已被新条目替代。要退回这一版：先撤回新条目，再点「恢复这一版」。'));
  for(const [key, label] of [['valid_from','开始适用'],['valid_until','有效至'],['review_after','复核日期']]) {
    if(item[key]) info.append(el('p','field-hint',label+'：'+longMemoryTime(item[key])));
  }
  const actions = el('div','long-memory-actions');
  const act = async (action, metadata) => {
    actions.querySelectorAll('button').forEach(b=>b.disabled=true);
    try {
      await api('/api/long-memory/transition',{...context,id:item.id,action,expected_revision:item.revision,...(metadata?{metadata}:{})});
      if(stillCurrent()) await loadLongMemory();
      if(item.requires_confirmation) await loadAutoMemory();
      toast('记忆状态已更新');
    } finally {actions.querySelectorAll('button').forEach(b=>b.disabled=false);}
  };
  if(item.status==='candidate') actions.append(button('采用','check',()=>guarded(()=>act('accept')),'caption-button'));
  if(item.status==='active') actions.append(button('标记失效',null,()=>guarded(()=>act('mark_stale')),'caption-button'));
  if(['active','candidate','stale'].includes(item.status)) actions.append(button('撤回',null,()=>guarded(()=>act('retract')),'caption-button'));
  if(item.status==='stale') actions.append(button('确认仍然有效','refresh',()=>guarded(()=>act('accept')),'caption-button'));
  if(item.status==='retracted') actions.append(button('恢复条目','refresh',()=>guarded(()=>act('restore')),'caption-button'));
  if(item.status==='superseded') actions.append(button('恢复这一版','refresh',()=>guarded(()=>act('restore')),'caption-button'));
  info.append(actions);
  const targets = [...new Set([...(item.supersedes||[]),...(item.conflicts_with||[])])];
  if(targets.length) {
    const related = el('details','memory-relations');
    related.append(el('summary','',item.status==='candidate'?'查看拟替代或冲突的条目':'关联条目'));
    const choices = el('div'); related.append(choices); info.append(related);
    let loading=false;
    related.addEventListener('toggle',async()=>{
      if(!related.open||loading)return;loading=true;
      choices.replaceChildren(el('p','field-hint','正在读取关联条目…'));
      try {
        const rows = await Promise.all(targets.map(id=>api('/api/long-memory/item?'+new URLSearchParams({...context,id}))));
        if(!stillCurrent())return;
        choices.replaceChildren(); const checks=[];
        for(const {item:target} of rows) {
          const line=el('label','memory-relation-choice'),checkbox=el('input');checkbox.type='checkbox';
          checkbox.disabled=item.status!=='candidate';
          line.append(checkbox,el('span','',target.title+' · '+(target.content||target.excerpt||'')));
          choices.append(line);checks.push({checkbox,target});
        }
        if(item.status==='candidate')choices.append(button('采用并替代选中条目',null,()=>guarded(async()=>{
          const selected=checks.filter(row=>row.checkbox.checked);
          if(!selected.length)throw new Error('请先选择需要替代的旧条目。');
          await act('accept',{supersedes:selected.map(row=>row.target.id),
            related_revisions:Object.fromEntries(selected.map(row=>[row.target.id,row.target.revision]))});
        }),'secondary-button'));
      } catch(error) {loading=false;choices.replaceChildren(el('p','long-memory-error',error.message));}
    });
  }
  if(item.source_refs?.length) {
    const details=el('details','memory-relations');details.append(el('summary','','保存依据'));
    for(const ref of item.source_refs)details.append(el('pre','long-memory-content',JSON.stringify(ref,null,2)));
    info.append(details);
  }
  body.append(info);
}
