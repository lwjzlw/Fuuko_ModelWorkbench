'use strict';
// All imported styles pass through the local palette parser. Never insert a stylesheet or markup.
(() => {
  const dialog=$('themeDialog');
  if(!dialog)return;
  const root=document.documentElement;
  const fields={background:'背景',foreground:'正文',accent:'强调色',accentText:'按钮文字',sidebar:'侧栏',surface:'面板',
    border:'分隔线',muted:'辅助文字',link:'链接',selection:'已选项',userBackground:'提问背景',userForeground:'提问文字',
    codeBackground:'代码背景',codeForeground:'代码文字',success:'正常',warning:'提醒',error:'错误'};
  const inputs={},properties=new Set();
  let draft=null,variants=[],busy=false;
  const channels=hex=>[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16));
  function luminance(hex){
    const [r,g,b]=channels(hex).map(x=>x<=10?x/3294.6:((x/255+.055)/1.055)**2.4);
    return .2126*r+.7152*g+.0722*b;
  }
  function contrast(a,b){
    const x=luminance(a)+.05,y=luminance(b)+.05;
    return Math.max(x,y)/Math.min(x,y);
  }
  function mix(a,b,amount){
    const to=channels(b);
    return '#'+channels(a).map((x,i)=>Math.round(x+(to[i]-x)*amount).toString(16).padStart(2,'0')).join('');
  }
  function readable(ink,bg,min=4.5){
    const target=luminance(bg)>.179?'#000000':'#ffffff';
    if(!ink)return target;
    for(let i=0;i<20;i++){
      const trial=i?mix(ink,target,i/20):ink;
      if(contrast(trial,bg)>=min)return trial;
    }
    return target;
  }
  function palette(p,invert){
    const c={};
    for(const key of Object.keys(fields)){
      const v=p.colors[key];
      if(HEX6.test(v))c[key]=invert?invertHex(v):v;
    }
    const bg=c.background,fg=readable(c.foreground,bg),a=readable(c.accent,bg);
    const panel=(value,fallback)=>value&&contrast(value,fg)>=4.5?value:fallback;
    const side=panel(c.sidebar,mix(bg,fg,.05)),surface=panel(c.surface,bg);
    const code=c.codeBackground||mix(bg,fg,.065),bubble=c.userBackground||mix(bg,a,.105);
    return {background:bg,foreground:fg,accent:a,accentText:readable(c.accentText,a),sidebar:side,surface,
      border:c.border||mix(bg,fg,.16),muted:readable(c.muted||mix(bg,fg,.65),bg),link:readable(c.link||a,bg),
      selection:panel(c.selection,mix(side,a,.14)),userBackground:bubble,userForeground:readable(c.userForeground||fg,bubble),
      codeBackground:code,codeForeground:readable(c.codeForeground||fg,code),
      success:readable(c.success||'#29835d',bg),warning:readable(c.warning||'#b77619',bg),error:readable(c.error||'#ca4855',bg)};
  }
  // The system caption sits outside WebView2. Send only the two rendered colours.
  function caption(bg,fg){
    const meta=document.querySelector('meta[name="theme-color"]');
    if(meta)meta.content=bg;
    if(HEX6.test(bg)&&HEX6.test(fg)){
      try{window.chrome?.webview?.postMessage?.('mw-caption:'+bg.toLowerCase()+':'+fg.toLowerCase());}catch{}
    }
  }
  // app.js owns the four legacy base variables. Remove only the extra inline overrides on reset.
  function paint(p,invert=false){
    for(const key of properties)root.style.removeProperty(key);
    properties.clear();
    $('themeCurrent').textContent=themeState.profile?.name||'主题库与导入';
    root.toggleAttribute('data-profile',!!p);
    if(!p){
      const {bg,fg}=resolvedTheme();
      caption(mix(bg,fg,.024),fg);
      return;
    }
    const c=palette(p,invert);
    const bg=c.background,fg=c.foreground;
    caption(bg,fg);
    const style={bg,fg,accent:c.accent,'accent-text':c.accentText,canvas:bg,ink:fg,sidebar:c.sidebar,surface:c.surface,
      muted:c.muted,quiet:c.muted,line:c.border,run:c.success,wait:c.warning,red:c.error,selected:c.selection,
      'text-2':c.muted,'text-3':c.muted,'prose-ink':fg,'prose-strong':fg,'prose-rule':c.border,
      'code-bg':c.codeBackground,'code-ink':c.codeForeground,'theme-user':c.userBackground,'theme-user-ink':c.userForeground,
      'theme-link':c.link,'theme-side-ink':readable(c.muted,c.sidebar),'theme-surface-ink':readable(c.muted,c.surface),
      'theme-panel-title':readable(c.accent,c.surface)};
    if(p.wallpaper&&/^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/]+=*$/.test(p.wallpaper)){
      style['theme-image']='url("'+p.wallpaper+'")';
      style['theme-opacity']=String(Math.max(0,Math.min(.35,p.opacity??.12)));
    }
    root.dataset.dark=String(luminance(bg)<.179);
    for(const [key,value] of Object.entries(style)){
      const prop='--'+key;
      root.style.setProperty(prop,value);
      if(!['bg','fg','accent','accent-text'].includes(key))properties.add(prop);
    }
    return c;
  }
  window.MWThemes={paint};
  paintTheme();

  function status(message=''){$('themeFeedback').textContent=message;}
  async function run(fn){
    if(busy)return;
    status();
    busy=true;
    dialog.inert=true;
    try{await fn();}catch(error){status(error.message||String(error));}
    finally{dialog.inert=false;busy=false;}
  }
  function refresh(){
    const c=paint(draft);
    for(const [key,input] of Object.entries(inputs))input.value=draft.colors[key]||c[key];
    for(const b of $('themeCatalog').children)b.setAttribute('aria-pressed',String(b.dataset.id===draft.id));
    $('themeApply').textContent=draft.id?'应用主题':'保存并应用';
    $('themeRemove').hidden=!draft.id||draft.builtin||draft.id===themeState.profile?.id;
    $('themeSource').textContent=draft.source;
    $('themeStrength').hidden=$('themeClearImage').hidden=!draft.wallpaper;
    $('themeOpacity').value=Math.round((draft.opacity??.12)*100);
    $('themePercent').textContent=$('themeOpacity').value+'%';
    const notes=[];
    if(draft.wallpaperHint&&!draft.wallpaper)notes.push('可手动选择壁纸 '+draft.wallpaperHint);
    if(draft.skipped?.length)notes.push('略过无效颜色 '+draft.skipped.map(k=>fields[k]).join('、'));
    if(draft.inherited)notes.push('未载入外部引用，缺少的配色已用默认值补齐');
    if(draft.skippedImage)notes.push('内嵌壁纸过大或格式不支持，可单独选择图片');
    if(Object.keys(fields).some(k=>draft.colors[k]&&draft.colors[k]!==c[k]))notes.push('已调整部分颜色以保持可读');
    if(themeState.invert)notes.push('应用主题会关闭反色');
    if(draft.wallpaper)notes.push('导出文件将包含壁纸');
    $('themeHint').textContent=notes.join('。');
  }
  function stage(p){
    draft={...p,colors:{...p.colors}};
    $('themeName').value=draft.name;
    refresh();
  }
  function modify(){
    if(draft.id){
      delete draft.id;
      delete draft.builtin;
    }
    refresh();
  }
  function current(){
    if(themeState.profile)return themeState.profile;
    const {bg,fg,accent}=resolvedTheme();
    return {name:'我的配色',source:'MW',colors:{background:bg,foreground:fg,accent}};
  }
  function clearImport(){
    variants=[];
    $('themeVariants').hidden=true;
    $('themeVariants').replaceChildren();
    $('themeClipboard').hidden=true;
    $('themeText').value='';
  }
  async function catalog(){
    const {items}=await api('/api/theme/catalog');
    if(!items)throw Error('请重新打开 MW 以加载新版后台。');
    const box=$('themeCatalog'),find=$('themeFind');
    find.hidden=items.length<=8;
    find.value='';
    $('themeEmpty').hidden=true;
    find.oninput=()=>{
      const terms=find.value.toLowerCase().trim().split(/\s+/);
      let matches=0;
      for(const card of box.children){
        card.hidden=!terms.every(word=>card.title.toLowerCase().includes(word));
        if(!card.hidden)matches++;
      }
      box.scrollTop=0;
      $('themeEmpty').hidden=!!matches;
    };
    box.replaceChildren();
    for(const item of items){
      const b=el('button','theme-tile'),chip=el('span');
      b.type='button';b.dataset.id=item.id;b.title=item.name+' · '+item.source;
      const c=palette(item);
      chip.style.background='linear-gradient(110deg,'+c.sidebar+' 26%,'+c.background+' 26% 68%,'+c.accent+' 68% 86%,'+c.foreground+' 86%)';
      b.append(chip,el('span','',item.name));
      b.setAttribute('aria-pressed',String(item.id===draft.id));
      b.onclick=()=>run(async()=>{
        const p=item.builtin?item:(await api('/api/theme/catalog?id='+encodeURIComponent(item.id))).profile;
        clearImport();stage(p);
      });
      box.append(b);
    }
    box.scrollTop=0;
  }
  $('themeOpen').onclick=async()=>{
    await themeWrites;
    if(dialog.open||!$('paletteDialog').open)return;
    $('themeEdit').open=false;
    clearImport();
    stage(current());
    dialog.showModal();
    dialog.scrollTop=0;
    await run(catalog);
  };
  dialog.addEventListener('cancel',e=>{if(busy)e.preventDefault();});
  dialog.addEventListener('close',()=>{clearImport();draft=null;paintTheme();});
  $('themeCancel').onclick=$('themeBack').onclick=()=>dialog.close();
  $('themeApply').onclick=()=>run(async()=>{
    if(!draft.name.trim())throw Error('请填写主题名称。');
    const ok=await saveTheme({mode:'custom',profile:draft,invert:false,accent:draft.colors.accent,background:draft.colors.background});
    if(!ok){refresh();throw Error($('paletteNote').textContent);}
    dialog.close();$('paletteDialog').close();
  });
  $('themeRemove').onclick=()=>run(async()=>{
    if(!confirm('从 MW 主题库移除「'+draft.name+'」？原始导入文件会保留。'))return;
    await api('/api/theme/remove',{id:draft.id});
    stage(current());await catalog();
  });
  $('themeName').oninput=e=>{draft.name=e.target.value;modify();};
  for(const [key,label] of Object.entries(fields)){
    const l=el('label','',label),input=el('input');
    input.type='color';input.setAttribute('aria-label',label);
    input.oninput=()=>{draft.colors[key]=input.value;modify();};
    l.append(input);$('themeFields').append(l);inputs[key]=input;
  }
  async function parse(text,filename=''){
    const {items}=await api('/api/theme/preview',{text,filename});
    if(!items?.length)throw Error('未找到主题。');
    clearImport();
    variants=items;
    const select=$('themeVariants');
    select.hidden=items.length<2;
    items.forEach((p,i)=>select.add(new Option(p.name+' · '+p.source,String(i))));
    stage(items[0]);
  }
  $('themeVariants').onchange=e=>{status();stage(variants[e.target.value]);};
  $('themePaste').onclick=()=>{
    $('themeClipboard').hidden=!$('themeClipboard').hidden;
    if(!$('themeClipboard').hidden)$('themeText').focus();
  };
  $('themeParse').onclick=()=>run(()=>parse($('themeText').value));
  function filePicker(button,id,handler){
    const input=$(id);
    $(button).onclick=()=>input.click();
    input.onchange=()=>{
      const file=input.files[0];input.value='';
      if(file)run(()=>handler(file));
    };
  }
  filePicker('themeImport','themeFile',async file=>{
    if(file.size>3*1024*1024)throw Error('单个文件上限 3 MiB，请选择主题定义文件。');
    const text=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
    await parse(text,file.name);
  });
  $('themeExport').onclick=()=>{
    const {name,source,colors,wallpaper,opacity}=draft;
    const text=JSON.stringify({format:'mw-theme-v1',name,source,colors,wallpaper,opacity},null,2);
    const a=el('a');
    a.href=URL.createObjectURL(new Blob([text],{type:'application/json'}));
    a.download=(name.replace(/[\\/:*?"<>|]/g,'_').trim()||'MW')+'.mw-theme.json';
    a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  };
  // Decode explicitly selected images only in image context. Persist a bounded, static raster.
  filePicker('themeImage','themeImageFile',async file=>{
    if(file.size>12*1024*1024||!['image/png','image/jpeg','image/webp','image/svg+xml'].includes(file.type))
      throw Error('请选择 12 MiB 内的 PNG、JPEG、WebP 或 SVG 壁纸。');
    const image=new Image(),url=URL.createObjectURL(file);
    try{
      image.src=url;await image.decode();
      const w=image.naturalWidth,h=image.naturalHeight,scale=Math.min(1,2400/Math.max(w,h));
      const canvas=el('canvas');
      canvas.width=Math.max(1,Math.round(w*scale));canvas.height=Math.max(1,Math.round(h*scale));
      canvas.getContext('2d').drawImage(image,0,0,canvas.width,canvas.height);
      const data=canvas.toDataURL('image/webp',.85);
      if(data.length>2800000||!data.startsWith('data:image/'))throw Error();
      draft.wallpaper=data;draft.opacity??=.12;modify();
    }catch{throw Error('壁纸读取失败，请使用尺寸较小的静态图片。');}
    finally{URL.revokeObjectURL(url);}
  });
  $('themeClearImage').onclick=()=>{delete draft.wallpaper;delete draft.wallpaperHint;delete draft.opacity;modify();};
  $('themeOpacity').oninput=e=>{draft.opacity=Number(e.target.value)/100;modify();};
})();
