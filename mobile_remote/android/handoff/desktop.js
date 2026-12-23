(function(op,payload){
  'use strict';
  const fail=error=>({ok:false,error});
  try{
    if(window!==window.top||location.origin!=='https://remote.example.invalid'||
       !['/mw/','/mw/index.html'].includes(location.pathname))
      return fail('请在 MW 电脑会话中接续');
    const $=id=>document.getElementById(id);
    const visible=node=>{
      if(!node||node.hidden||node.getAttribute('aria-hidden')==='true')return false;
      const s=getComputedStyle(node);
      return s.visibility==='visible'&&s.display!=='none'&&s.opacity!=='0'&&
        s.contentVisibility!=='hidden'&&(s.display==='contents'||node.getClientRects().length>0);
    };
    const prompt=$('prompt'),messages=$('messages'),title=$('chatTitle');
    if(!visible($('workspace'))||!visible($('conversation'))||!visible(prompt)||
       !visible(title)||!visible(messages)||document.querySelector('dialog[open]')||visible($('fileViewer')))
      return fail('请先打开要接续的电脑会话，关闭弹窗和文件预览');
    const id=prompt.dataset.handoffId;
    if(!id)return fail('请同步当前会话，或在设置中拉取界面更新');
    const waiting=!$('question').hidden||$('runPanel').classList.contains('waiting');
    const running=waiting||!$('stop').hidden;
    const stale=!$('rebindDraft').hidden||!$('pendingPanel').hidden;
    if(op==='read'){
      // Read only the rendered message body. The raw Markdown, metadata,
      // attachments, tool receipts, process panels and link targets stay here.
      const body=node=>{
        if(!visible(node))return '';
        const parts=[];
        function visit(n){
          if(n.nodeType===3){parts.push(n.nodeValue);return}
          if(n.nodeType!==1||!visible(n)||
             n.matches('details,script,style,button,input,textarea,svg,math,iframe,.code-header,.sr-only,.katex-mathml'))return;
          for(const child of n.childNodes)visit(child);
          if(n.matches('br,p,pre,li,h1,h2,h3,h4,h5,h6,tr,blockquote'))parts.push('\n');
          if(n.matches('td,th'))parts.push('\t');
        }
        visit(node);
        return parts.join('').trim();
      };
      let request='',reply='';
      for(let row=messages.lastElementChild;row;row=row.previousElementSibling){
        if(!row.matches('article.message')||!visible(row))continue;
        const role=row.dataset.handoffRole;
        if(role==='user'&&row.classList.contains('user')){
          request=body(row.querySelector(':scope > .message-content'));
          break; // Never pair the new request with an older answer.
        }
        if(!running&&!reply&&role==='assistant'&&row.classList.contains('assistant'))
          reply=body(row.querySelector(':scope > .message-content'));
      }
      return {ok:true,id,title:body(title),request,reply,draft:waiting||stale?'':prompt.value};
    }
    if(op!=='insert'||!payload||typeof payload.text!=='string'||!payload.text.trim())
      return fail('没有可加入的接续内容');
    if(payload.id!==id)return fail('电脑会话已切换，请重新选择');
    if(waiting)return fail('请先处理电脑会话中的提问或审批');
    if(running)return fail('请等电脑本轮任务结束后再接续');
    if(stale||!$('draftFiles').hidden)return fail('请先核对已有草稿、附件或待确认的提交');
    if(prompt.dataset.handoffReady!=='true'||prompt.disabled||prompt.readOnly)
      return fail('当前电脑会话暂不可输入，请同步后重试');
    const text=payload.text.replace(/\r\n?/g,'\n'),old=prompt.value;
    if(old===text||old.endsWith('\n\n'+text))return fail('这段接续内容已在草稿中');
    const next=old?old+'\n\n'+text:text;
    if(next.length>Math.min(50000,prompt.maxLength))return fail('接续内容和原草稿合计过长，请先缩短');
    prompt.value=next;
    prompt.dispatchEvent(new Event('input',{bubbles:true}));
    return {ok:true};
  }catch(_){return fail('电脑会话暂不可用，请重新打开后再试')}
})
