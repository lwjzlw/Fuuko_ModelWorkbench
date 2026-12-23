'use strict';
// A companion sees only presentation state. No user text, model output or tool arguments are sent to the renderer.
(() => {
  const actor=$('petActor'),dialog=$('petDialog'),endpoint='/api/theme/pets';
  if(!actor||!dialog||!window.MWPetRenderer)return;
  const sprite=MWPetRenderer(actor),preview=MWPetRenderer($('petPreview'));
  const extras=window.MWExpressions?.attach(actor,sprite);
  const labels={default:'通用角色',openai:'GPT / Codex',claude:'Claude',gemini:'Gemini / agy',
    deepseek:'DeepSeek / DSH',kimi:'Kimi',qwen:'Qwen',grok:'Grok',glm:'GLM',other:'其他模型'};
  const actions={idle:'待机',thinking:'思考',review:'阅读',tool:'工具',output:'输出',waiting:'等你',complete:'完成',failed:'出错'};
  let config=null,items=[],shown='',wanted='',lastChat,feedback=null,resetTimer,edit=null,busy=false;
  function family(){
    const route=globalThis.MWTeam?.requestRoute?.()||state;
    const match=value=>{
      const text=String(value||'').toLowerCase();
      if(/claude|anthropic/.test(text))return 'claude';
      if(/gemini|antigravity|\bagy\b|cli_agy/.test(text))return 'gemini';
      if(/deepseek|\bdsh\b|cli_dsh/.test(text))return 'deepseek';
      if(/codex|gpt|openai|^o[134]\b/.test(text))return 'openai';
      if(/kimi|moonshot/.test(text))return 'kimi';
      return ['grok','qwen','glm'].find(k=>text.includes(k));
    };
    const backend=state.providers.find(p=>p.id===route.provider);
    return match(route.model)||match(backend?.protocol)||match(route.provider)||'other';
  }
  function currentAction(){
    const chat=state.chat?.id;
    if(lastChat!==chat){lastChat=chat;feedback=null;}
    const run=state.runs.get(chat);
    if(run?.status==='running'){
      feedback=null;
      if(run.waiting)return 'waiting';
      const active=run.tools?.find(t=>t.status==='running'||t.status==='pending');
      if(active)return /^(read|read_file|view_file|file_read|grep|search|search_files|list_dir|list_files)$/i.test(active.name)?'review':'tool';
      if(run.thinking)return 'thinking';
      return run.output||run.draft?'output':'thinking';
    }
    if(feedback)return feedback;
    const remote=chat&&chatRunState(chat);
    return remote==='waiting'?'waiting':remote?'thinking':'idle';
  }
  function position({x,y,size}){
    actor.style.setProperty('--pet-x',x);
    actor.style.setProperty('--pet-y',y);
    actor.style.setProperty('--pet-size',size+'px');
  }
  function sync(){
    const key=config?.enabled&&(config.bindings[family()]||config.bindings.default)||'';
    if(key!==wanted){
      wanted=key;
      actor.hidden=true;
      shown='';
      extras?.closeMenu();
      extras?.bind('',null);
      sprite.set(null);
      if(key)api(endpoint+'?id='+key).then(({pet,expressions=[]})=>{
        if(key!==wanted)return;
        shown=key;
        actor.hidden=false;
        actor.title=pet.name+' · 单击打招呼，拖动换位置'+(expressions.length?'，右键播放表情':'');
        actor.setAttribute('aria-label',actor.title);
        extras?.bind(key,pet,expressions);
        sprite.set(pet);sync();
      }).catch(e=>{if(key===wanted)toast(e.message);});
    }
    if(!key||shown!==key)return;
    const action=currentAction();
    extras?.update(action,state.chat?.id,config.autoExpressions!==false);
    sprite.state(action);
  }
  function finish(chat,kind){
    if(!shown||chat!==state.chat?.id||!['complete','error'].includes(kind))return;
    lastChat=chat;
    feedback=kind==='complete'?'complete':'failed';
    extras?.update(feedback,chat,config.autoExpressions!==false);
    sprite.state(feedback);
    clearTimeout(resetTimer);
    resetTimer=setTimeout(()=>{feedback=null;sync();},kind==='complete'?2400:4000);
  }
  window.MWPets={sync,finish};
  function load(data){
    if(!data?.settings||!Array.isArray(data.items))return;
    config=data.settings;items=data.items;
    position(config);
    const enabled=config.enabled&&Object.keys(config.bindings).length>0;
    $('petSummary').textContent=enabled?'已开启  ›':'按模型切换  ›';
    sync();
  }
  let revision=0;
  async function reload(){
    const r=++revision,data=await api(endpoint);
    if(r===revision)load(data);
  }
  async function persist(body){
    const r=++revision,data=await api(endpoint,body);
    if(r===revision)load(data);
  }
  reload().catch(()=>{});
  window.addEventListener('focus',()=>{if(!dialog.open&&!drag&&!busy)reload().catch(()=>{});});

  // Position is relative to the conversation viewport, never to the screen or the composer.
  let drag=null,moved=false;
  actor.onpointerdown=e=>{
    if(e.button!==0||!e.isPrimary)return;
    const box=actor.getBoundingClientRect();
    drag={id:e.pointerId,x:e.clientX,y:e.clientY,dx:e.clientX-box.left,dy:e.clientY-box.top};
    moved=false;
    actor.setPointerCapture(e.pointerId);
  };
  actor.onpointermove=e=>{
    if(!drag||drag.id!==e.pointerId)return;
    if(!moved&&Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<5)return;
    const parent=actor.parentElement.getBoundingClientRect(),box=actor.getBoundingClientRect();
    const ratio=(v,total)=>Math.min(1,Math.max(0,(v-10)/Math.max(1,total-20)));
    drag.pos={x:ratio(e.clientX-parent.left-drag.dx,parent.width-box.width),
              y:ratio(e.clientY-parent.top-drag.dy,parent.height-box.height)};
    if(!moved){extras?.cancel();sprite.react(e.clientX<drag.x?'left':'right');}
    moved=true;position({...config,...drag.pos});
  };
  actor.onpointerup=e=>{
    if(!drag||drag.id!==e.pointerId)return;
    const pos=drag.pos;drag=null;
    if(pos)persist(pos).catch(error=>{position(config);toast(error.message);});
  };
  actor.onlostpointercapture=actor.onpointercancel=()=>{if(drag){drag=null;position(config);}};
  actor.onclick=e=>{
    if(!moved||e.detail===0){if(extras)extras.wave();else sprite.react('wave');}
    moved=false;
  };

  function status(s=''){$('petFeedback').textContent=s;}
  async function run(fn){
    if(busy)return;
    busy=true;status();dialog.inert=true;
    try{await fn();}catch(e){status(e.message||String(e));}
    finally{dialog.inert=false;busy=false;}
  }
  for(const [scope,title] of Object.entries(labels))$('petScope').add(new Option(title,scope));
  for(const [key,text] of Object.entries(actions)){
    const b=el('button','',text);
    b.type='button';b.dataset.key=key;
    b.onclick=()=>{
      preview.state(key);
      for(const child of $('petActions').children)child.setAttribute('aria-pressed',String(child===b));
    };
    $('petActions').append(b);
  }
  function resize(){
    const size=Number($('petSize').value);
    $('petPixels').textContent=size+' px';
    $('petPreview').style.height=Math.min(size,158)+'px';
  }
  $('petSize').oninput=resize;
  function choose(pet,key,expressions=[]){
    edit.pet=pet;edit.id=key;
    edit.expressions=expressions;
    $('petExtraOpen').hidden=!extras||!expressions.length;
    $('petExtraOpen').textContent='原包表情 · '+expressions.length+'  ›';
    $('petAutoRow').hidden=!extras||!expressions.some(e=>e.trigger);
    $('petAutoRow').title='此开关适用于所有有联动动作的角色，也可以右键单独点播。';
    $('petContext').textContent='当前模型属于「'+labels[family()]+'」。专属角色优先。'+
      (expressions.length?'对话中右键角色可点播表情，单击打招呼。':'单击角色打招呼，拖动可换位置。');
    const fresh=!!pet&&!key;
    $('petName').hidden=!fresh;
    $('petName').value=pet?.name||'';
    $('petRemove').hidden=!key||Object.values(config.bindings).includes(key);
    $('petPreview').hidden=$('petActions').hidden=!pet;
    $('petIntro').hidden=!!pet;
    preview.set(pet);
    $('petActions').firstElementChild.click();
    if(fresh){
      $('petChoice').add(new Option('新导入 · '+pet.name,'_new'));
      $('petChoice').value='_new';
      $('petEnabled').checked=true;
    }
  }
  async function select(key){
    const data=key?await api(endpoint+'?id='+key):{pet:null};
    $('petChoice').querySelector('option[value="_new"]')?.remove();
    choose(data.pet,key,data.expressions);
    if(data.expressionWarning)status(data.expressionWarning);
  }
  $('petExtraOpen').onclick=()=>window.MWExpressions.open(edit.id,edit.pet.name,edit.expressions);
  async function list(){
    const scope=$('petScope').value,box=$('petChoice');
    box.replaceChildren(new Option(scope==='default'?'未设置':'沿用通用角色',''));
    for(const p of items)box.add(new Option(p.name+' · '+(p.kind==='codex'?'图集':'立绘'),p.id));
    const key=config.bindings[scope]||'';
    box.value=key;
    await select(key);
  }
  $('petScope').onchange=()=>run(async()=>{
    // A freshly imported set can be assigned to a family before it has an ID.
    if(edit?.pet&&!edit.id){
      $('petChoice').options[0].text=$('petScope').value==='default'?'未设置':'沿用通用角色';
      return;
    }
    await list();
  });
  $('petChoice').onchange=()=>run(async()=>{
    const key=$('petChoice').value;
    try{await select(key);}catch(e){$('petChoice').value=edit.id||'';throw e;}
    if(key)$('petEnabled').checked=true;
  });
  $('petOpen').onclick=()=>{
    dialog.showModal();
    dialog.scrollTop=0;
    run(async()=>{
      await reload();
      if(!config)throw Error('请重新打开 MW 以加载新版后台。');
      edit={};
      $('petScope').value=config.bindings[family()]?family():'default';
      $('petAuto').checked=config.autoExpressions!==false;
      $('petEnabled').checked=config.enabled;
      $('petSize').value=config.size;resize();
      await list();
    });
  };
  $('petReset').onclick=()=>{edit.reset=true;status('保存后角色将回到右下角。');};
  dialog.oncancel=e=>{if(busy)e.preventDefault();};
  dialog.onclose=()=>{preview.set(null);edit=null;};
  $('petBack').onclick=$('petCancel').onclick=()=>dialog.close();
  $('petRemove').onclick=()=>run(async()=>{
    if(!confirm('移除 MW 中保存的「'+edit.pet.name+'」？原文件会保留。'))return;
    await persist({remove:edit.id});await list();
  });
  $('petApply').onclick=()=>run(async()=>{
    if(!edit)throw Error('角色库尚未加载。');
    const change={enabled:$('petEnabled').checked,size:Number($('petSize').value),scope:$('petScope').value,
                  autoExpressions:$('petAuto').checked};
    if(edit.reset)Object.assign(change,{x:1,y:1});
    if(edit.pet&&!edit.id){
      const name=$('petName').value.trim();
      if(!name)throw Error('请填写角色名称。');
      change.pet={...edit.pet,name};
    }else change.id=edit.id||'';
    await persist(change);
    dialog.close();$('paletteDialog').close();
  });
  $('petImport').onclick=()=>$('petFiles').click();
  function read(file){
    return new Promise((resolve,reject)=>{
      const r=new FileReader();
      r.onload=()=>resolve({name:file.name,data:r.result.split(',')[1]});
      r.onerror=()=>reject(Error('文件读取失败。'));
      r.readAsDataURL(file);
    });
  }
  $('petFiles').onchange=e=>{
    const files=Array.from(e.target.files);e.target.value='';
    if(!files.length)return;
    run(async()=>{
      if(files.length>100||files.reduce((n,f)=>n+f.size,0)>24*1024*1024)throw Error('一次最多选择 100 个文件，合计上限 24 MiB。');
      const {pet}=await api(endpoint+'/preview',{files:await Promise.all(files.map(read))});
      for(const url of Object.values(pet.images)){
        const img=new Image();img.src=url;
        try{await img.decode();}catch{throw Error('角色图片无法解码，请检查文件是否完整。');}
      }
      $('petChoice').querySelector('option[value="_new"]')?.remove();
      choose(pet,'');
      const count=Object.keys(pet.images).filter(k=>!k.endsWith('2')).length;
      status(pet.kind==='codex'?'已识别标准图集 V'+pet.version+'。':'已读取 '+count+' 个状态。缺少动作时沿用相近姿态或待机图。');
    });
  };
})();
