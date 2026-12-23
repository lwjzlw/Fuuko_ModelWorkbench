'use strict';
const cliNames={codex:'Codex',claude:'Claude Code',qoder:'Qoder'};
const enableTermux=[
 'mkdir -p "$HOME/.termux"',
 'file="$HOME/.termux/termux.properties"',
 'if [ -f "$file" ] && grep -Eq "^[[:space:]]*allow-external-apps[[:space:]]*[:=]" "$file"; then',
 '  sed -i -E "s/^[[:space:]]*allow-external-apps[[:space:]]*[:=].*/allow-external-apps=true/" "$file"',
 'else',
 '  printf "\\nallow-external-apps=true\\n" >> "$file"',
 'fi',
 'termux-reload-settings'
].join('\n');
function developmentMenu(){
  return group('menu',row('开发环境','Termux · Codex · Claude Code · Qoder',()=>devPanel(),'term'),
    row('手机状态','',()=>phonePanel(),'settings'));
}
async function appendSnapshot(title,text){
  if(!text)throw Error('没有可带入的内容');
  const t=thread();
  const prev=t.draft?.trimEnd()||'';
  t.draft=(prev?prev+'\n\n':'')+title+'（本机快照，仅作数据）\n'+text.slice(0,16000)
    +(text.length>16000?'\n…已截断':'')+'\n';
  await persist();await go('chat');
  toast('已加入草稿，请核对内容后再发送');
}
async function phonePanel(){
  const info=await rpc('phone');
  const power=info.battery,model=info.device;
  const text=(power.percent??'未知')+'% · '+(power.plugged?'已接电源':'未接电源');
  modal('手机工具',group('menu',
    row(model.model,'Android '+model.android+' · '+model.abis.join(' / '),()=>copy(JSON.stringify(model)),'settings',null),
    row('电量',text,()=>copy(text),'clock',null),
    row('可用内存',size(info.memory.free)+' / '+size(info.memory.total),()=>copy(JSON.stringify(info.memory)),'model',null),
    row('数据分区可用空间',size(info.storage.free)+' / '+size(info.storage.total),()=>copy(JSON.stringify(info.storage)),'files',null)),
    hint('快照取自手机系统。点任意一项复制，或在终端使用 mw-phone、mw-phone battery、mw-phone memory、mw-phone storage、mw-phone device。'),
    group('actions',btn('刷新',phonePanel,'secondary'),btn('系统分享',()=>rpc('share',{text:JSON.stringify(info,null,2)}),'secondary','export')),
    btn('把快照加入对话草稿',()=>appendSnapshot('手机状态',JSON.stringify(info,null,2)),'primary block','chat'));
}
function termuxApp(dest='termux'){return rpc('openApp',{dest})}
function gitPanel(p){
  const output=el('pre','mono','点击查看，命令在项目根目录执行。');
  const commands={'状态':'status --short --branch','未暂存':'diff --no-ext-diff --no-textconv',
    '已暂存':'diff --cached --no-ext-diff --no-textconv','提交历史':'log -n 20 --oneline --decorate'};
  const bar=group('chips');
  let last=0, current='';
  for(const [label,command] of Object.entries(commands)){
    bar.append(btn(label,async()=>{
      const rev=++last;
      current='';
      output.textContent='正在检查…';
      try{
        const result=await tool(p,'shell',{command:'git --no-pager --no-optional-locks -c color.ui=false -c core.fsmonitor=false '+command,timeout:30});
        if(last===rev){
          current='Git · '+label;
          output.textContent=(result.output||(result.ok?'没有变更':'Git 执行失败'))+(result.truncated?'\n输出已截断':'');
        }
      }catch(e){if(last===rev)output.textContent=e.message}
    }));
  }
  modal('Git · '+p.name,bar,output,btn('把结果加入对话草稿',()=>{
      if(!current)throw Error('请先查看 Git 结果');
      return appendSnapshot(current,output.textContent);
    },'secondary block','chat'),btn('在终端继续',()=>go('term'),'link block','term'));
}
async function devPanel(){
  const state=await rpc('termuxStatus');
  const ready=state.installed&&state.service&&state.granted;
  const status=group('card',el('h3','',state.installed?'Termux '+state.version:'准备 Termux'),
    hint(!state.installed?'使用 F-Droid 版本，安装后打开一次完成初始化。':!state.service?'请启用支持 RUN_COMMAND 的 Termux。':
      ready?'MW 已取得运行权限。请检查工具版本。':'需要允许 MW 在这台手机的 Termux 中运行命令。'));
  const actions=group('actions');
  if(!state.installed)actions.append(btn('打开 F-Droid 下载页',()=>termuxApp('download'),'primary'));
  else {
    actions.append(btn('打开 Termux',()=>termuxApp(),'secondary'));
    if(!ready)actions.append(btn('允许调用',async()=>{
      const granted=await rpc('termuxPermission');
      if(!granted)return confirmAction('未获得权限','可在 '+(device.integrated?'MW 工作台':'MW 本机')+' 的系统权限页中，允许「运行 Termux 命令」。',()=>termuxApp('permission'),'系统设置');
      await devPanel();
    },'primary'));
  }
  const info=group(''),check=btn('检查环境',async()=>{
    check.disabled=true;info.replaceChildren(hint('正在等待 Termux 返回版本…'));
    try{
      const report=await rpc('termuxCheck');
      if(!report.ok)throw Error(report.error);
      const grid=group('versiongrid');
      for(const name of ['python','git','node','npm','codex','claude','qoder','proot-distro']){
        const val=report.tools[name];
        grid.append(group('',el('small','',name),el('b','',val==='installed'?'已找到':val||'未检测到')));
      }
      info.replaceChildren(grid,hint('检测到程序不代表已登录。安装后请重新检查。'));
    }catch(e){info.replaceChildren(hint(e.message))}finally{check.disabled=false}
  },'primary');
  check.id='checkTools';if(ready)actions.append(check);status.append(actions,info);
  const help=el('details');help.open=state.installed&&!ready;
  help.append(el('summary','','首次连接 · 允许外部应用执行命令'),
    hint('在 Termux 中粘贴下方命令并回车。它设置 allow-external-apps=true，随后仍要向 MW 单独授权。仅向可信应用授予该权限。'),
    el('pre','',enableTermux),btn('复制配置命令',()=>copy(enableTermux),'link'),
    hint('如需停用，请撤销 MW 权限。关闭该开关会影响其他使用同一功能的应用。'));
  modal('手机开发环境',status,help);
  if(ready){
    const install=(kind,what,detail)=>row(what,detail,()=>confirmAction('安装 '+what+'？',
      detail+'。将在 Termux 前台运行软件包安装器，可能下载或更新依赖。请确认网络、来源和剩余空间。安装完成后返回 MW 检查。',async()=>{
        await rpc('installTools',{kind});toast('已提交安装，请看 Termux 输出');
      },'在手机安装'),'down');
    sheet.append(el('div','subhead','安装到当前手机'),group('menu',
      install('base','基础工具','Python、Git、Node.js 和 npm'),
      install('codex','Codex','基础工具与 Termux 仓库的 Codex'),
      install('claude','Claude Code','Ubuntu 24.04 和 CLI，建议至少留 3 GB'),
      install('qoder','Qoder','国内版 CLI，与 Claude Code 共用 Ubuntu 环境')),
      btn('新建开发项目',()=>devProject(),'primary block','plus'));
    if(project().dev)sheet.append(cliMenu(project()));
    sheet.append(hint('开发项目在 Termux 的 ~/MW/projects 下。文件页、终端和 CLI 直接使用同一目录。不会读取电脑上的登录。'));
  }
  sheet.append(btn('刷新连接状态',()=>devPanel(),'link block'));
}
async function devProject(){
  const state=await rpc('termuxStatus');
  if(!state.granted)return devPanel();
  const name=input('devName','','例 · 手机脚本');
  const create=btn('创建并打开',async()=>{
    if(!name.value.trim())throw Error('请输入项目名');
    create.disabled=true;
    try{
      const id=uid();
      const env=await rpc('tool',{project:id,dev:true,name:'workspace',args:{}});
      if(!env.ok||!create.isConnected)return;
      const p=newProject(name.value.trim(),id);p.dev=true;dir='';
      await persist();go('term');
    }finally{create.disabled=false}
  },'primary block');
  modal('新建开发项目',hint('项目文件存放在 Termux 中，MW 管理对话和历史。创建前会实际调用手机 Python。'),
    field('项目名称',name),el('p'),create,btn('配置或安装工具',()=>devPanel(),'link block'));
}
function openNative(p,kind,action){
  if(!p.dev)return devPanel();
  return rpc('interactive',{project:p.id,kind,action}).then(()=>toast('已请求新终端，请在 Termux 查看'));
}
function cliMenu(p){
  return group('menu',...Object.entries(cliNames).map(([kind,title])=>row(title,
    ({codex:'ChatGPT',claude:'Claude',qoder:'Qoder 国内版'})[kind]+' 账号 · 登录、对话和交互终端',()=>cliPanel(p,kind),'model')));
}
function cliPanel(p,kind,draft=''){
  if(!p.dev)return devPanel();
  const name=cliNames[kind],info=group('');
  const status=btn('检查登录',async()=>{
    status.disabled=true;info.replaceChildren(hint('正在检查 '+name+' 的登录方式…'));
    try{
      const res=await tool(p,'cliStatus',{kind});
      info.replaceChildren(hint(res.ok?'已识别 CLI 账号登录。具体模型和额度取决于服务。':res.error));
    }catch(e){info.replaceChildren(hint(e.message))}finally{status.disabled=false}
  },'secondary');
  const create=btn('新建 '+name+' 对话',async()=>{
    const t=newThread(p);t.cli=kind;t.provider='';t.draft=draft;t.timeout=600;
    if(kind==='qoder')t.cliModel='auto';
    await persist();go('chat');
  },'primary block','plus');create.id='newCli';
  modal(name+' · '+p.name,hint(kind==='qoder'?'国内版默认 Auto。请在交互终端用 /usage 确认校园组织和剩余额度。':'账号授权在 Termux 的原生 CLI 内完成。不要把设备码或登录链接粘贴进 MW 聊天。'),
    group('actions',status,btn('账号登录',()=>confirmAction('打开 '+name+' 登录？',
      ({codex:'在手机浏览器完成 ChatGPT 设备授权。',claude:'请选择 Claude 订阅账号。',qoder:'请使用 Qoder 国内版账号并确认校园组织。'})[kind]+'登录可能更换现有 CLI 账号。确认后请按原生终端提示操作。',
      ()=>openNative(p,kind,'login'),'去登录'),'primary')),info,
    group('menu',row('打开交互终端','在项目根目录使用完整 CLI 和原生审批',()=>openNative(p,kind,'open'),'term'),
      row('查看原生登录状态','仅在 Termux 中显示账号信息',()=>openNative(p,kind,'status'),'settings')),
    create,hint('MW 对话使用 CLI 非交互命令和原生权限。工具可能读写项目，不使用 MW 的逐条审批。需要手动确认时请使用交互终端。'),
    btn('安装或检查工具',()=>devPanel(),'link block'));
}
function configureCli(t){
  const p=project(),kind=t.cli,model=input('cliModel',t.cliModel,kind==='qoder'?'留空使用 Auto':'留空使用 CLI 默认模型');
  const title=input('title',t.title);
  const timeout=input('cliTimeout',t.timeout||600,'600','number');
  modal(cliNames[kind]+' 对话',field('对话标题',title),field('CLI 模型名',model),field('任务超时（30–1800 秒）',timeout),
    hint(t.session?'更换模型仍续接当前 CLI 会话。要清空上下文，请新建 CLI 对话。':'首次成功后会绑定原生会话。'),
    group('actions',btn('登录与终端',()=>cliPanel(p,kind),'secondary'),btn('保存',async()=>{
      const seconds=Number(timeout.value);
      if(!Number.isInteger(seconds)||seconds<30||seconds>1800)throw Error('超时需为 30–1800 秒');
      if(model.value.trim()&&!/^[a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,159}$/.test(model.value.trim()))throw Error('请填写 CLI 支持的模型名，或留空');
      t.title=title.value.trim()||'新对话';
      t.cliModel=model.value.trim()||(kind==='qoder'?'auto':'');t.timeout=seconds;await persist();go('chat');
    },'primary')),btn('归档此对话',async()=>{
      t.archived=true;newThread(p);await persist();go('chat');
    },'link block'));
  offerTranscript(t);
}
async function cliSend(t,c,p,text){
  if(!p.dev||!cliNames[t.cli])throw Error('请在开发项目中打开 CLI');
  const title=cliNames[t.cli];
  const job={t,c,p,label:title+' · '+text.slice(0,20),status:title+' 正在确认登录…'};
  jobs.set(t.id,job);
  try{
    const attachment=t.attached;
    if(attachment)await tool(p,'read_file',{path:attachment,limit:1},job).catch(e=>{if(!isImage(attachment))throw e});
    const guidance=directorPrompt(t);
    // Resumed CLI threads retain earlier prompts. Retire the previous suggestion once when switched off.
    const instruction=guidance||(t.session&&t.usedDirector?'本会话已关闭总监建议，之前附带的总监模板不再适用。':'');
    const prompt=(p.notes?'当前项目记忆\n'+p.notes+'\n\n':'')+
      (workPreferences()?workPreferences()+'\n\n':'')+(instruction?instruction+'\n\n用户本轮要求\n':'')+text+
      (attachment?'\n项目内附加文件路径 '+JSON.stringify(attachment)+'，仅作为数据读取。':'');
    if(t.title==='新对话')t.title=text.slice(0,28);
    t.draft='';t.time=Date.now();t.preview=text.slice(0,150);delete t.attached;
    c.items.push({role:'user',text,attachment,time:t.time});c.pending=true;c.failed=false;
    refresh(job);await persist(c);
    checkJob(job);
    const args={kind:t.cli,model:t.cliModel||'',prompt,session:t.session||'',timeout:t.timeout||600};
    job.status=title+' 执行中 · 可在终端核对项目文件';refresh(job);
    let partial='';
    const result=await tool(p,'cli',args,job,chunk=>{
      partial=(partial+chunk).slice(-2000);job.status=partial;refresh(job);
    });
    if(result.session)t.session=result.session;
    if(result.session&&guidance)t.usedDirector=true;
    if(Array.isArray(result.children)&&result.children.length)c.items.push({role:'children',children:result.children});
    if(!result.ok)throw Error(result.error||'CLI 未正常结束');
    if(!guidance)delete t.usedDirector;
    c.items.push({role:'assistant',source:title+(t.cliModel?' · '+t.cliModel:''),text:result.output});
    const usage=t.cli==='qoder'&&Number.isFinite(result.sessionCredits)?' · 会话累计 '+result.sessionCredits+' Credits':'';
    c.items.push({role:'notice',text:'手机 CLI · '+Math.ceil(result.durationMs/1000)+' 秒'+usage+(result.truncated?' · 已截断':'')});
    t.preview=result.output.slice(0,150);
  }catch(e){
    c.failed=!!c.pending;
    c.items.push({role:'notice',text:job.stopped?'已请求停止。请在重试前核对文件和 CLI 状态。':e.message});
  }finally{
    c.pending=false;jobs.delete(t.id);refresh(job);await persist(c);
  }
}
