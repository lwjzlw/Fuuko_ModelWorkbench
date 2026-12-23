(function(op,payload){
  'use strict';
  const fail=error=>({ok:false,error});
  try{
    if(window!==window.top||location.href!=='https://appassets.androidplatform.net/index.html')return fail('请打开手机工作区');
    if(!index||tab!=='chat'||!$('shade').hidden||!$('prompt'))return fail('请先在手机端打开对话并关闭弹窗');
    const t=thread(),c=chats.get(t.id);
    if(!c||t.archived)return fail('请重新选择手机对话');
    if(op==='read'){
      let reply='',request='';
      for(let i=c.items.length-1;i>=0;i--){
        const x=c.items[i];
        if(x.role==='user'){request=x.text;break}
        if(!reply&&!x.review&&x.role==='assistant'&&!c.pending&&!c.failed)reply=x.text;
      }
      return {ok:true,id:t.id,title:t.title,request,reply,draft:$('prompt').value};
    }
    if(op!=='insert'||typeof payload?.text!=='string'||!payload.text.trim())return fail('没有接续内容');
    if(t.id!==payload.id)return fail('手机会话已切换，请重新选择');
    if(c.pending||jobs.has(t.id)||t.attached)return fail('请先处理进行中的任务或附件');
    const old=$('prompt').value,text=payload.text;
    if(old===text||old.endsWith('\n\n'+text))return fail('内容已在草稿中');
    const value=old?old+'\n\n'+text:text;
    if(value.length>50000)return fail('内容超过 5 万字，请先缩短草稿');
    setPrompt(value);
    return {ok:true};
  }catch(_){return fail('手机工作区仍在准备，请稍后再试')}
})
