'use strict';
// A menu contains only short labels and opaque IDs. Fetch one local action at a time.
(() => {
  const dialog=$('expressionDialog');
  if(!dialog)return;
  const stage=$('expressionView'),list=$('expressionItems'),label=$('expressionLabel');
  const group=$('expressionGroup'),search=$('expressionSearch'),play=$('expressionPlay');
  const motion=matchMedia('(prefers-reduced-motion: reduce)');
  const triggers={wave:'招呼',idle:'待机',tool:'工具',review:'阅读',output:'输出',thinking:'思考',failed:'出错',waiting:'等你',complete:'完成'};
  const kinds={video:'短片',image:'表情',pair:'双帧'};
  function load(key,entry,signal){
    const query=new URLSearchParams({id:key,expression:entry.id});
    return api('/api/theme/pets/expression?'+query,undefined,signal).then(({expression:e})=>{
      const video=e?.kind==='video',prefix=video?/^data:video\/webm;base64,/:/^data:image\/(gif|png|webp);base64,/;
      if(!e||e.id!==entry.id||e.kind!==entry.kind||!Array.isArray(e.images)||
          e.images.length!==(e.kind==='pair'?2:1)||!e.images.every(i=>prefix.test(i)))throw Error('表情素材无效。');
      return e;
    });
  }
  const random=(items,last)=>{
    const pool=items.length>1?items.filter(e=>e.id!==last):items;
    return pool[Math.floor(Math.random()*pool.length)];
  };

  // Mount only the selected media. Disposal also releases a WebM decoder or a two-frame timer.
  function show(box,entry,fail){
    const video=entry.kind==='video', node=video?document.createElement('video'):new Image();
    let timer,closed=false;
    node.draggable=false;
    node.onerror=()=>{if(!closed)fail();};
    if(video){
      node.muted=true;node.loop=true;node.playsInline=true;node.preload='auto';
    }else node.alt='';
    if(motion.matches){
      const snapshot=()=>{
        if(closed)return;
        const w=node.videoWidth||node.naturalWidth,h=node.videoHeight||node.naturalHeight;
        const canvas=document.createElement('canvas'),scale=Math.min(1,800/Math.max(w,h));
        canvas.width=Math.max(1,Math.round(w*scale));canvas.height=Math.max(1,Math.round(h*scale));
        canvas.getContext('2d').drawImage(node,0,0,canvas.width,canvas.height);
        box.replaceChildren(canvas);
      };
      if(video)node.onloadeddata=snapshot;else node.onload=snapshot;
    }else{
      box.replaceChildren(node);
      if(entry.kind==='pair'){
        let i=0;
        timer=setInterval(()=>{i=1-i;node.src=entry.images[i];},450);
      }
    }
    node.src=entry.images[0];
    if(video&&!motion.matches)node.play().catch(()=>{if(!closed)fail();});
    return ()=>{
      closed=true;clearInterval(timer);
      node.onerror=node.onload=node.onloadeddata=null;
      if(video)node.pause();
      node.removeAttribute('src');
      if(video)node.load();
      box.replaceChildren();
    };
  }

  let menu=null,visible=[],picked=null,request=null,unmount=null,selected='';
  function clearPreview(){
    request?.abort();request=null;
    unmount?.();unmount=null;
    picked=null;selected='';play.disabled=true;
  }
  async function select(entry){
    clearPreview();
    if(!menu||!entry)return;
    selected=entry.id;
    const pending=request=new AbortController();
    for(const b of list.querySelectorAll('button'))b.setAttribute('aria-pressed',String(b.dataset.id===entry.id));
    label.textContent='正在读取「'+entry.name+'」…';
    try{
      const media=await load(menu.key,entry,pending.signal);
      if(pending.signal.aborted||!dialog.open)return;
      picked=media;
      unmount=show(stage,media,()=>{
        clearPreview();label.textContent='这个表情无法播放，请选择其他表情。';
      });
      const note=motion.matches?'静帧预览':kinds[entry.kind];
      label.textContent=entry.name+' · '+note+(entry.trigger?' · '+triggers[entry.trigger]:'');
      play.disabled=false;
    }catch(e){if(!pending.signal.aborted)label.textContent=e.message;}
  }
  function filter(){
    const words=search.value.trim().toLowerCase().split(/\s+/);
    visible=menu.items.filter(e=>(!group.value||group.value===e.group)&&
      words.every(s=>(e.name+' '+e.group+' '+(triggers[e.trigger]||'')+' '+kinds[e.kind]).toLowerCase().includes(s)));
    if(selected&&!visible.some(e=>e.id===selected)){
      clearPreview();label.textContent='选择表情后在这里播放';
    }
    list.replaceChildren();list.scrollTop=0;
    for(const e of visible){
      const b=el('button','',e.name);
      b.type='button';b.dataset.id=e.id;
      b.setAttribute('aria-pressed',String(selected===e.id));
      b.onclick=()=>select(e);
      list.append(b);
    }
    $('expressionRandom').disabled=!visible.length;
    if(!visible.length)list.append(el('span','field-hint','没有匹配的表情，请换个关键词。'));
  }
  function open(key,name,items,onPlay){
    if(dialog.open||!items.length)return;
    menu={key,items,onPlay};
    $('expressionTitle').textContent=name+' · 表情';
    group.replaceChildren(new Option('全部 · '+items.length,''));
    for(const g of new Set(items.map(x=>x.group)))group.add(new Option(g,g));
    search.value='';play.hidden=!onPlay;
    $('expressionBack').textContent=onPlay?'返回':'返回角色设置';
    label.textContent=onPlay?'选好后点「在对话中播放」':'对话中右键角色可点播表情';
    filter();dialog.showModal();dialog.scrollTop=0;
    // Opening this dialog never starts decoding the first (potentially large) file.
    stage.append(el('span','expression-empty','选择表情后在这里播放'));
  }
  function reset(){
    clearPreview();menu=null;visible=[];list.replaceChildren();stage.replaceChildren();
  }
  dialog.onclose=reset;
  $('expressionBack').onclick=$('expressionClose').onclick=()=>dialog.close();
  search.oninput=group.onchange=filter;
  search.onkeydown=e=>{if(e.key==='Enter'&&visible.length){e.preventDefault();select(visible[0]);}};
  $('expressionRandom').onclick=()=>{
    const e=random(visible,picked?.id);
    if(e){list.querySelector('[data-id="'+e.id+'"]')?.scrollIntoView({block:'nearest'});select(e);}
  };
  play.onclick=()=>{
    const run=menu?.onPlay,media=picked;
    if(media&&run){dialog.close();run(media);}
  };
  function pause(){
    if(!menu)return;
    clearPreview();
    label.textContent='预览已暂停，点选后继续';
    for(const b of list.querySelectorAll('button'))b.setAttribute('aria-pressed','false');
  }
  document.addEventListener('visibilitychange',()=>{if(document.hidden)pause();});
  motion.addEventListener('change',pause);

  window.MWExpressions={open,attach(actor,sprite){
    let key='',pet=null,items=[],action='',chat,enabled=false,previous='',pending,stop,delay,expiry,lastWork=0;
    function cancel(){
      clearTimeout(delay);clearTimeout(expiry);
      pending?.abort();pending=null;
      if(stop){
        stop();stop=null;delete actor.dataset.expression;
        sprite.set(pet);sprite.state(action);
      }
    }
    function display(e){
      cancel();
      if(!pet||document.hidden)return;
      sprite.set(null);
      actor.dataset.expression=e.id;
      stop=show(actor,e,cancel);
      const duration=e.duration||2400;
      expiry=setTimeout(cancel,Math.min(15000,Math.max(2400,Math.ceil(2400/duration)*duration)));
    }
    function react(trigger,wait=0){
      if(!enabled||motion.matches||document.hidden||dialog.open)return false;
      const entry=random(items.filter(x=>x.trigger===trigger),previous);
      if(!entry)return false;
      cancel();
      delay=setTimeout(async()=>{
        if(document.hidden||dialog.open||motion.matches||!pet||!enabled)return;
        const job=pending=new AbortController();
        try{
          const media=await load(key,entry,job.signal);
          if(!job.signal.aborted&&!document.hidden){
            previous=entry.id;
            display(media);
          }
        }catch{if(!job.signal.aborted)cancel();}
      },wait);
      return true;
    }
    function menuForActor(){
      if(!pet||!items.length)return false;
      const current=key,source=chat;
      cancel();
      open(current,pet.name,items,e=>{if(current===key&&source===chat)display(e);});
      return true;
    }
    actor.addEventListener('contextmenu',e=>{if(menuForActor())e.preventDefault();});
    actor.addEventListener('keydown',e=>{
      if((e.key==='ContextMenu'||(e.shiftKey&&e.key==='F10'))&&menuForActor())e.preventDefault();
    });
    document.addEventListener('visibilitychange',()=>{if(document.hidden)cancel();});
    motion.addEventListener('change',cancel);
    return {
      bind(id,next,extras=[]){
        pet=null;cancel();
        key=id;pet=next;items=extras;action='';chat=undefined;previous='';lastWork=0;
        if(items.length)actor.setAttribute('aria-haspopup','dialog');else actor.removeAttribute('aria-haspopup');
      },
      update(next,conversation,auto){
        if(action===next&&conversation===chat&&enabled===auto)return;
        const changed=conversation!==chat;
        enabled=auto;chat=conversation;action=next;
        cancel();
        // A single idle action after a quiet spell. Never start a polling loop.
        if(next==='idle'){react('idle',75000);return;}
        if(changed)return;
        const work=['review','tool','output','thinking'].includes(next);
        if(work&&performance.now()-lastWork<4500&&lastWork)return;
        if(react(next,work?400:0)&&work)lastWork=performance.now();
      },
      wave(){cancel();if(!react('wave'))sprite.react('wave');},
      cancel,closeMenu(){if(menu?.onPlay)dialog.close();}
    };
  }};
})();
