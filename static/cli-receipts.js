'use strict';
// Shared desktop and mobile tool receipts. The phone release ships a byte-identical copy.
globalThis.MWReceipts = (() => {
function el(tag, className, text) {
  const node=document.createElement(tag);
  if(className)node.className=className;
  if(text!==undefined)node.textContent=String(text);
  return node;
}
// Tool receipts: outer list -> optional groups of 20 -> numbered entries -> collapsible argument/result blocks.
// Nodes are reused by key so polling updates keep the user's open/closed choices and scroll position.
const TOOL_GROUP_SIZE=20,TOOL_LONG_CHARS=1500,TOOL_LONG_LINES=24;
const TOOL_STATUS={running:'进行中',waiting:'等待你回答',complete:'已完成',error:'失败',cancelled:'已停止',interrupted:'已中断，结果未知'};
const TOOL_LABELS={user_followup:'你的补充',ask_user:'向你提问',report_progress:'进度说明'};
function toolText(value){return typeof value==='string'?value:JSON.stringify(value??{},null,2);}
function toolArgs(tool){const a=tool.arguments;if(typeof a!=='string')return a;try{return JSON.parse(a);}catch{return a;}}
// Readable views for CLI tools (Claude Code, agy, Kimi, Codex, DSH): what is being done, on what.
function toolInput(tool){const a=toolArgs(tool);if(!a||typeof a!=='object')return a;if(a.input&&typeof a.input==='object'&&(['claude','agy','kimi','dsh','qoder'].includes(a.source)||a.tool))return a.input;if(tool.name==='toolbox_call'&&a.tool&&a.arguments&&typeof a.arguments==='object')return a.arguments;if(typeof a.parameters==='string'&&(a.source==='claude'||a.source==='agy')){try{return JSON.parse(a.parameters);}catch{const m=a.parameters.match(/"(command|file_path|path|pattern|url|query|description)"\s*:\s*"((?:[^"\\]|\\.)*)/);return m?{[m[1]]:m[2].replace(/\\(.)/g,'$1')}:{};}}return a;}
function toolKind(tool){
  if(tool.name?.startsWith('codex_'))return tool.name.slice(6);
  if(tool.name==='toolbox')return tool.name;
  return String(toolArgs(tool)?.tool||tool.name||'').replace(/^(cc·|agy·|kimi·|dsh·|qoder·)/,'');
}
const nativeKinds={
  Shell:'Bash',bash:'Bash',shell:'Bash',execute_command:'Bash',run_command:'Bash',pwsh:'PowerShell',
  read_file:'Read',view_file:'Read',ReadFile:'Read',read:'Read',write:'Write',edit:'Edit',
  write_file:'Write',write_to_file:'Write',WriteFile:'Write',edit_file:'Edit',StrReplaceFile:'Edit',
  replace_file_content:'Edit',multi_replace_file_content:'Edit',SearchWeb:'WebSearch',search_web:'WebSearch',
  FetchURL:'WebFetch',read_url_content:'WebFetch',grep_search:'Grep',grep:'Grep',find_by_name:'Glob',
  glob:'Glob',list_dir:'LS',ls:'LS',SetTodoList:'TodoWrite',subagent:'Agent',subagent_fork:'Agent',skill:'Skill',
  read_image:'imageView',view_image:'imageView',open_image:'imageView',
  search_text:'Grep',list_directory:'LS',deepseek_search:'WebSearch',deepseek_fetch:'WebFetch'
};
const workbenchKinds={
  cli_plan:'TodoWrite',
  run_command:'PowerShell',exec_command:'commandExecution',read_file:'Read',write_file:'Write',
  edit_file:'Edit',search_text:'Grep',list_directory:'LS',fetch_url:'WebFetch',web_read:'WebFetch',
  delegate_task:'Agent',view_image:'imageView',read_image:'imageView',open_image:'imageView',
  deepseek_search:'WebSearch',deepseek_fetch:'WebFetch',laozhang_generate_image:'imageGeneration',
  document_read:'Read',table_info:'Read',table_read:'Read',office_inspect:'Read',office_edit:'Edit'
};
function nativeInput(raw,args){
  const firstLocation=args?.locations?.[0]?.path;
  const path=raw.file_path||raw.path||raw.Path||raw.AbsolutePath||raw.TargetFile||raw.FilePath||raw.absolute_image_path
    ||raw.DirectoryPath||raw.SearchDirectory||firstLocation;
  return {...raw,path,command:raw.command||raw.CommandLine||raw.cmd||raw.script,
    description:raw.description||raw.Description,cwd:raw.cwd||raw.workdir,offset:raw.offset??raw.StartLine??raw.line_offset,
    limit:raw.limit??raw.n_lines,pattern:raw.pattern||raw.Pattern||raw.Query||raw.glob,
    query:raw.query||raw.Query,url:raw.url||raw.Url,
    old_string:raw.old_string??raw.old_text??raw.TargetContent,new_string:raw.new_string??raw.new_text??raw.ReplacementContent,
    content:raw.content??raw.CodeContent};
}
function shortPath(p){const original=String(p||'');const parts=original.replace(/\\/g,'/').split('/').filter(Boolean);return parts.length>3?'…/'+parts.slice(-3).join('/'):original;}
function oneLine(v,n=90){v=String(v??'').replace(/\s+/g,' ').trim();return v.length>n?v.slice(0,n)+'…':v;}
const CLI_TOOL_VIEWS={
  Bash:{label:'终端',action:'运行命令',preview:i=>oneLine(i.description||'终端任务')},
  PowerShell:{label:'终端',action:'运行命令',preview:i=>oneLine(i.description||'终端任务')},
  commandExecution:{label:'终端',action:'运行命令',preview:i=>oneLine(i.description||'终端任务')},
  Read:{label:'读取',action:'读取文件',preview:i=>shortPath(i.file_path||i.path)+(i.byteRange?(i.offset?` · 字节 ${i.offset} 起`:''):(i.offset||i.limit?` · 第 ${i.offset||1} 行起${i.limit?' '+i.limit+' 行':''}`:''))},
  Edit:{label:'修改',action:'修改文件',preview:(i,a)=>shortPath(i.file_path||i.path)+(a?.lines?` · −${a.lines.old_string||0} +${a.lines.new_string||0} 行`:'')+(i.replace_all?' · 全部替换':'')},
  MultiEdit:{label:'修改',action:'修改文件',preview:(i,a)=>shortPath(i.file_path)+` · ${a?.lines?.edits||(i.edits||[]).length} 处`},
  Write:{label:'写入',action:'写入文件',preview:(i,a)=>shortPath(i.file_path||i.path)+(a?.lines?.content?` · ${a.lines.content} 行`:'')},
  fileChange:{label:'修改',action:'修改文件',preview:i=>(i.changes||[]).map(c=>shortPath(c.path)).join('，')||'文件改动'},
  NotebookEdit:{label:'笔记本',action:'修改笔记本',preview:i=>shortPath(i.notebook_path)+(i.cell_id?' · '+i.cell_id:'')},
  Grep:{label:'搜索',action:'搜索文本',preview:i=>oneLine(i.pattern,60)+(i.path||i.glob||i.type?' · '+[i.glob,i.type,shortPath(i.path)].filter(Boolean).join(' '):'')},
  Glob:{label:'查找文件',action:'查找文件',preview:i=>oneLine(i.pattern)+(i.path?' · '+shortPath(i.path):'')},
  LS:{label:'目录',action:'查看目录',preview:i=>shortPath(i.path)},
  WebFetch:{label:'网页',action:'获取网页',preview:i=>oneLine(i.url)},
  WebSearch:{label:'网页搜索',action:'搜索网页',preview:i=>oneLine(i.query)},
  webSearch:{label:'网页搜索',action:'搜索网页',preview:i=>oneLine(i.query)},
  TodoWrite:{label:'待办',action:'更新待办',preview:i=>{const t=Array.isArray(i.todos)?i.todos:[],done=t.filter(x=>x?.status==='completed').length,now=t.find(x=>x?.status==='in_progress');return `${done}/${t.length} 完成`+(now?' · 进行中：'+oneLine(now.activeForm||now.content,50):'');}},
  todo_write:{label:'待办',action:'更新待办',preview:i=>{const t=Array.isArray(i.todos)?i.todos:[],done=t.filter(x=>x?.status==='completed').length;return `${done}/${t.length} 完成`;}},
  Agent:{label:'子代理',action:'派出子代理',preview:i=>[i.subagent_type,oneLine(i.description,70)].filter(Boolean).join(' · ')},
  Task:{label:'子代理',action:'派出子代理',preview:i=>[i.subagent_type,oneLine(i.description,70)].filter(Boolean).join(' · ')},
  collabAgentToolCall:{label:'子代理',action:'协调子代理',preview:i=>oneLine(i.tool||'')+(i.prompt?' · '+oneLine(i.prompt,60):'')},
  mcpToolCall:{label:'MCP',action:'调用 MCP 工具',preview:i=>[i.server,i.tool].filter(Boolean).join(' · ')},
  dynamicToolCall:{label:'工具',action:'调用工具',preview:i=>[i.namespace,i.tool].filter(Boolean).join(' · ')},
  imageView:{label:'图片',action:'查看图片',preview:i=>shortPath(i.path)},
  imageGeneration:{label:'生成图片',action:'生成图片',preview:i=>shortPath(i.savedPath)||oneLine(i.revisedPrompt)},
  ask_user_question:{label:'提问',action:'向你提问',preview:i=>oneLine(i.questions?.[0]?.question)},
  Skill:{label:'技能',action:'加载技能',preview:i=>oneLine(i.skill||i.name)},
  ToolSearch:{label:'工具检索',action:'查找工具',preview:i=>oneLine(i.query)},
  apply_patch:{label:'修改',action:'应用补丁',preview:i=>[...String(i.patch||'').matchAll(/^\*\*\* (?:Update|Add|Delete) File: (.+)$/gm)].map(m=>shortPath(m[1])).join('，')||'文件补丁'},
};
function toolView(tool){
  const rawKind=toolKind(tool),a=toolArgs(tool),rawInput=toolInput(tool);
  const raw=rawKind==='apply_patch'&&typeof rawInput==='string'?{patch:rawInput}:rawInput;
  const result=tool.result;
  const legacyDsh=Object.hasOwn(nativeKinds,rawKind)&&typeof result?.text==='string'
    &&typeof result.truncated==='boolean'&&Object.keys(result).every(key=>key==='text'||key==='truncated');
  const native=legacyDsh||/^(agy·|kimi·|dsh·|qoder·)/.test(tool.name)||['agy','kimi','dsh','qoder'].includes(a?.source)||result?.source==='dsh';
  const workbench=!native&&Object.hasOwn(workbenchKinds,rawKind);
  const kind=native&&Object.hasOwn(nativeKinds,rawKind)?nativeKinds[rawKind]:workbench?workbenchKinds[rawKind]:rawKind;
  const input=(native||workbench)&&raw&&typeof raw==='object'?nativeInput(raw,a):raw;
  if(workbench&&input&&typeof input==='object'){
    if(rawKind==='read_file')input.byteRange=true;
    if(rawKind==='search_text')input.pattern=raw.text||raw.pattern||raw.query;
    if(rawKind==='run_command'&&raw.timeout)input.timeout=raw.timeout*1000;
  }
  if(/^mcp__/.test(kind)){const [,server,...rest]=kind.split('__');return {kind,label:'MCP '+server+' · '+rest.join('__'),action:'调用 MCP 工具 '+rest.join('__'),preview:input&&typeof input==='object'?oneLine(Object.values(input).find(v=>typeof v==='string')||''):'',input};}
  const view=Object.hasOwn(CLI_TOOL_VIEWS,kind)?CLI_TOOL_VIEWS[kind]:null;
  if(!view||!input||typeof input!=='object'){
    if(!native&&!tool.name?.startsWith('codex_')){
      const action=TOOL_ACTIONS[rawKind];
      if(!action||!input||typeof input!=='object')return null;
      const key=['query','tool','path','title','summary','question','text','id','plugin_id','job_id'].find(k=>typeof input[k]==='string'&&input[k]);
      return {kind,label:action,action,preview:oneLine(key?input[key]:''),input};
    }
    return {kind,label:rawKind,action:a?.title||rawKind,preview:oneLine(a?.title||input?.path||input?.description||input?.query||''),input:raw};
  }
  let preview='';try{preview=view.preview(input,a)||'';}catch{preview='';}
  if(native&&(!preview||preview.trim()==='$'))preview=oneLine(a?.title||rawKind);
  return {kind,label:view.label,action:view.action,preview,input};
}
function toolPreview(tool){const view=toolView(tool),input=view?.input||toolInput(tool);if(input&&typeof input==='object'&&['command','script','cmd','code'].some(key=>typeof input[key]==='string'||Array.isArray(input[key])))return oneLine(input.description||'终端任务');if(view?.preview)return view.preview.length>96?view.preview.slice(0,96)+'…':view.preview;const a=toolArgs(tool);let s='';if(a&&typeof a==='object'){const k=['question','summary','path','query','url','id','plugin_id','job_id','title','text','tool','task'].find(k=>typeof a[k]==='string'&&a[k]);s=k?a[k]:'';}else if(a!==undefined)s=String(a);s=s.replace(/\s+/g,' ').trim();return s.length>96?s.slice(0,96)+'…':s;}
// Resource links come from declared targets and structured results. Commands remain execution details.
function resourceTarget(value,kind){
  if(typeof value!=='string')return null;
  const target=value.trim();if(!target||/[\u0000-\u001f]/.test(target))return null;
  if(kind==='url'){
    try{const url=new URL(target);if(!['https:','http:'].includes(url.protocol))return null;const value=url.href;url.hash='';return {value,key:url.href};}catch{return null;}
  }
  let path=target;
  if(/^file:/i.test(path)){
    try{const url=new URL(path);path=(url.hostname&&url.hostname!=='localhost'?'//'+url.hostname:'')+url.pathname;}
    catch{path=path.replace(/^file:\/*/i,'');}
  }
  path=path.replace(/^\/([A-Za-z]:[\\/])/,'$1');
  try{path=decodeURIComponent(path);}catch{}
  if(/^[A-Za-z][A-Za-z0-9+.-]*:/.test(path)&&!(/^[A-Za-z]:[\\/]/.test(path)))return null;
  const parts=[];
  for(const part of path.replace(/\\/g,'/').replace(/(?:#L\d+(?:-L?\d+)?|:\d+(?::\d+)?)$/,'').split('/')){
    if(part==='.')continue;
    if(part==='..'&&parts.length&&parts.at(-1)!=='..'&&!/^[A-Za-z]:$/.test(parts.at(-1)))parts.pop();
    else parts.push(part);
  }
  const key=parts.join('/').replace(/\/+$/,'');
  return {value:path,key:/^[A-Za-z]:\//.test(key)?key.toLowerCase():key};
}
// A single literal file operand is unambiguous. Compound commands and shell expansion
// stay in the receipt because they cannot establish which files were actually accessed.
function simpleReadCommand(command){
  if(typeof command!=='string')return '';
  const match=command.match(/^\s*(?:cat|head|tail|Get-Content(?:\s+(?:-LiteralPath|-Path))?)\s+(?:"([^"]+)"|'([^']+)'|([^\s]+))\s*$/i);
  const path=match&&(match[1]||match[2]||match[3]);
  if(!path||/^[-~]/.test(path)||/[\x00-\x1f$`;|&<>*?\[\]{}()]/.test(path))return '';
  return path;
}
function toolResources(tool){
  const view=toolView(tool),input=view?.input||toolInput(tool)||{},kind=view?.kind||toolKind(tool);
  const status=tool.result?.ok===false||tool.result?.success===false||tool.result?.isError===true||
    tool.result?.result?.isError===true||(typeof tool.result?.exitCode==='number'&&tool.result.exitCode!==0)?'error':tool.status;
  const resources=[],byKey=new Map(),relativeTargets=[],absoluteTargets=[];
  const add=(value,action,resourceKind='file',label='')=>{
    const target=resourceTarget(value,resourceKind);if(!target)return;
    if(resourceKind==='file'&&/\.(png|jpe?g|gif|webp|bmp|tiff?|avif|svg)(?:[:#]\d.*)?$/i.test(target.value))resourceKind='image';
    const relative=resourceKind!=='url'&&!/^(?:[A-Za-z]:\/|\/)/.test(target.key);
    const targetKey=relative&&input.cwd?resourceTarget(input.cwd+'/'+target.value,resourceKind)?.key||target.key:target.key;
    const key=action+'\n'+resourceKind+'\n'+targetKey;
    const existing=byKey.get(key);
    if(existing){
      if(existing&&resourceKind!=='url'&&!relative)existing.path=target.value;
      return;
    }
    if(resourceKind!=='url'&&!input.cwd){
      const absolute=/^(?:[A-Za-z]:\/|\/)/.test(target.key);
      const related=(absolute?relativeTargets:absoluteTargets).find(resource=>resource.kind===resourceKind&&resource.action===action&&
        (absolute?target.key.endsWith('/'+resourceTarget(resource.path,resourceKind).key):resourceTarget(resource.path,resourceKind).key.endsWith('/'+target.key)));
      if(related){
        if(absolute){byKey.delete(related.key);related.path=target.value;related.key=key;byKey.set(key,related);relativeTargets.splice(relativeTargets.indexOf(related),1);absoluteTargets.push(related);}
        return;
      }
    }
    const name=resourceKind==='url'?(label||new URL(target.value).hostname):target.value.replace(/[\\/]+$/,'').split(/[\\/]/).pop();
    const resource={kind:resourceKind,action,label:oneLine(name||target.value,100),status,
      ...(resourceKind==='url'?{url:target.value}:{path:target.value,...(input.cwd?{cwd:input.cwd}:{})}),key};
    resources.push(resource);byKey.set(key,resource);
    if(resourceKind!=='url')(relative?relativeTargets:absoluteTargets).push(resource);
  };
  const action=['Edit','Write','MultiEdit','fileChange','NotebookEdit','apply_patch'].includes(kind)?'change':
    ['WebSearch','webSearch','Grep','Glob'].includes(kind)?'search':kind==='imageGeneration'?'create':kind==='WebFetch'?'visit':'read';
  const inputPath=input.file_path||input.path||input.notebook_path;
  if(['Read','Edit','Write','MultiEdit','NotebookEdit','imageView'].includes(kind))add(inputPath,action,kind==='imageView'?'image':'file');
  if(kind==='imageGeneration')add(input.savedPath||input.path,'create','image');
  if(['LS','Grep','Glob'].includes(kind))add(inputPath,action,'directory');
  if(kind==='WebFetch')add(input.url,'visit','url');
  if(kind==='fileChange')for(const change of input.changes||[])add(change?.path,'change');
  if(kind==='apply_patch')for(const match of String(input.patch||'').matchAll(/^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+)$/gm))add(match[1],'change');
  if(['Bash','PowerShell','commandExecution'].includes(kind)){
    const actions=input.commandActions||input.command_actions;
    if(Array.isArray(actions))for(const item of actions)if(item?.type==='read')add(item.path,'read');
    const target=simpleReadCommand(input.command||input.script||input.cmd);
    if(target)add(target,'read');
  }
  const inspect=result=>{
    const visited=new Set(),pending=[{value:result,wrapper:true}];
    while(pending.length){
      const {value,wrapper}=pending.pop();
      if(!value||typeof value!=='object'||visited.has(value))continue;
      visited.add(value);
      if(Array.isArray(value)){for(let index=value.length-1;index>=0;index--)pending.push({value:value[index],wrapper:false});continue;}
      for(const key of ['url','href','link'])if(typeof value[key]==='string')add(value[key],action==='search'?'search':'visit','url',value.title||value.label||'');
      const resource=value.type==='resource_link'?value:value.type==='resource'?value.resource:null;
      const uri=resource?.uri;
      if(typeof uri==='string'){
        if(/^https?:\/\//i.test(uri))add(uri,action==='search'?'search':'visit','url',value.title||value.name||'');
        else if(/^file:/i.test(uri))add(uri,action,/^image\//i.test(resource.mimeType||'')?'image':'file');
      }
      const directory=value.type==='directory'||value.kind==='directory'||value.is_dir===true||(kind==='LS'&&wrapper);
      for(const key of ['path','file_path','absolute_path','saved_path','savedPath','saved','output_path','outputPath'])if(typeof value[key]==='string')add(value[key],/^(saved|output)/.test(key)?'create':action,directory&&!/^(saved|output)/.test(key)?'directory':'file');
      const keys=['result','results','matches','links','files','images','saved','changes','entries','content','contentItems','structuredContent','structured_content'];
      for(let index=keys.length-1;index>=0;index--){const key=keys[index];if(value[key]&&typeof value[key]==='object')pending.push({value:value[key],wrapper:wrapper&&key==='result'});}
    }
  };
  if(status!=='error')inspect(tool.result);
  if(status!=='error'&&['WebSearch','webSearch'].includes(kind)){
    const result=tool.result;
    const text=result?.result?.output??result?.result?.text??result?.output??result?.text;
    if(typeof text==='string'){
      for(const match of text.matchAll(/\[([^\[\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g))add(match[2],'search','url',match[1]);
      for(const match of text.matchAll(/https?:\/\/[^\s<>"'\]\[)]+/g))add(match[0].replace(/[.,;，。；]+$/,''),'search','url');
    }
  }
  if(['mcpToolCall','dynamicToolCall'].includes(kind)||/^mcp__/.test(kind)){
    const named=String(/^mcp__/.test(kind)?kind:input.tool||kind),params=input.arguments&&typeof input.arguments==='object'?input.arguments:input;
    if(/(?:read|view|open).*image|image.*(?:read|view)/i.test(named))add(params.path||params.file_path,'read','image');
    else if(/(?:read|view|open|edit|write|replace).*file/i.test(named))add(params.path||params.file_path,/(?:edit|write|replace)/i.test(named)?'change':'read');
    if(/(?:browse|fetch|navigate|url|web)/i.test(named))add(params.url,'visit','url');
  }
  return resources;
}
function resourceList(tool,renderer,entry){
  const resources=toolResources(tool);if(!resources.length)return null;
  const list=el('span','tool-resource-list');
  const append=resource=>{
    let node=typeof renderer==='function'?renderer(resource,tool):null;
    if(!node){node=el(resource.kind==='url'?'a':'span','tool-resource',resource.label);node.title=resource.url||resource.path;if(resource.kind==='url'){node.href=resource.url;node.target='_blank';node.rel='noopener noreferrer';}}
    node.classList.add('tool-resource');node.dataset.resourceKind=resource.kind;
    list.insertBefore(node,more);
  };
  const more=el('button','tool-resource-more');more.type='button';list.append(more);
  let visible=Math.min(entry?._resourceVisible||6,resources.length);
  const updateMore=()=>{more.textContent='显示更多（还有 '+(resources.length-visible)+' 项）';if(visible===resources.length)more.remove();};
  for(const resource of resources.slice(0,visible))append(resource);
  updateMore();
  more.addEventListener('click',event=>{
    event.preventDefault();event.stopPropagation();
    const next=Math.min(visible+6,resources.length);
    for(const resource of resources.slice(visible,next))append(resource);
    visible=next;if(entry)entry._resourceVisible=visible;updateMore();
  });
  return list;
}
function resourcePreview(tool,view){
  const input=view?.input||{};
  switch(view?.kind){
    case 'Read':return input.byteRange?(input.offset?'字节 '+input.offset+' 起':''):(input.offset||input.limit?'第 '+(input.offset||1)+' 行起'+(input.limit?' · '+input.limit+' 行':''):'');
    case 'Edit':return toolArgs(tool)?.lines?'−'+(toolArgs(tool).lines.old_string||0)+' +'+(toolArgs(tool).lines.new_string||0)+' 行':'';
    case 'Write':return toolArgs(tool)?.lines?.content?toolArgs(tool).lines.content+' 行':'';
    case 'MultiEdit':return (input.edits||[]).length+' 处';
    case 'Grep':case 'Glob':return [input.pattern,input.glob,input.type].filter(Boolean).map(value=>oneLine(value,60)).join(' · ');
    case 'WebSearch':case 'webSearch':return oneLine(input.query,90);
    case 'WebFetch':return oneLine(input.prompt,90);
    default:return '';
  }
}
// Live status line: say what the model is doing in words, not just the tool name.
const TOOL_ACTIONS={run_command:'运行命令',read_file:'读取文件',write_file:'写入文件',edit_file:'修改文件',list_directory:'查看目录',search_text:'搜索文本',fetch_url:'获取网页',memory_read:'读取记忆',memory_write:'保存记忆',memory_search:'检索记忆',memory_get:'读取记忆条目',memory_note_write:'保存记忆条目',plugin_catalog:'查找扩展',plugin_install:'安装扩展',plugin_install_status:'等待扩展安装',plugin_tools:'查看扩展工具',plugin_call:'调用扩展',plugin_enable:'切换扩展',document_read:'读取文档',table_info:'查看表格',table_read:'读取表格',git_status:'查看 Git 状态',git_log:'查看提交记录',git_diff:'查看改动',web_read:'读取网页',papers_search:'检索论文',paper_lookup:'查询论文',toolbox:'查找工具箱',toolbox_call:'调用工具箱工具',delegate_task:'执行子任务',delegation_read:'读取子任务结果'};
function toolStatusText(event,run){
  if(event.status==='waiting')return toolArgs(event)?.interaction_kind==='permission'?'等待你审批工具权限':'模型在等你回答，可在下方输入后点「回答」';
  if(event.name==='report_progress')return run.statusText;
  const a=toolArgs(event),uac=event.name==='run_command'&&a&&typeof a==='object'&&a.elevated===true;
  const view=toolView(event),owner=event.agent_label?'子代理 '+event.agent_label+' ':(event.parent_call_id||event.agent_id?'子代理':'');const action=owner+(uac?'管理员命令':(view?.action||TOOL_ACTIONS[event.name]||TOOL_LABELS[event.name]||event.name||'工具'));
  if(event.status==='error')return event.result?.error?.code==='uac_declined'?'UAC 未同意，管理员命令没有执行':action+'失败，模型正在处理…';
  if(event.status==='complete')return action+'完成，继续处理…';
  if(uac)return '正在申请管理员权限：请在弹出的「用户帐户控制」窗口中点「是」';
  const preview=toolPreview(event);return '正在'+action+(preview?'：'+preview:'')+'…';
}
// Progress notes and the conversation inside a run (model questions, the user's answers and
// mid-run follow-ups) stay visible above the tool log in call order, live and in saved replies.
function askAnswer(tool){const r=tool.result;if(!r||typeof r!=='object')return '';const v=r.result&&typeof r.result==='object'?r.result.answer:r.answer;return typeof v==='string'?v.trim():'';}
function runNotes(tools){
  const notes=[];
  for(const t of tools||[]){
    const a=toolArgs(t);
    if(t.name==='report_progress'){if(t.status!=='error'&&a&&typeof a==='object'&&typeof a.summary==='string'&&a.summary.trim())notes.push({kind:'progress',args:a});}
    else if(t.name==='ask_user'){if(t.status==='waiting'||t.status==='running')continue;const q=a&&typeof a==='object'&&typeof a.question==='string'?a.question.trim():'';if(q)notes.push({kind:'ask',permission:a.interaction_kind==='permission',question:q,answer:askAnswer(t),status:t.status,call_id:t.call_id,question_files:a.question_files,skipped:t.result?.result?.skipped===true||t.result?.skipped===true});}
    else if(t.name==='user_followup'){const text=a&&typeof a==='object'&&typeof a.text==='string'?a.text.trim():'',files=a&&typeof a==='object'&&Array.isArray(a.attachments)?a.attachments.filter(x=>x&&typeof x.id==='string'):[];if(text||files.length)notes.push({kind:'followup',text,files,status:t.status,inputId:String(t.call_id||'').replace(/^note-/,''),sendNow:Boolean(t.send_now)});}
  }
  return notes;
}
function toolKey(tool,i){return String(tool.call_id||tool.id||('#'+(tool.sequence??i+1)));}
function toolValueBlock(label,value,kind,cls,wasOpen){
  const text=toolText(value),lines=text.split('\n').length,long=text.length>TOOL_LONG_CHARS||lines>TOOL_LONG_LINES;
  const box=el('details','tool-value');box.dataset.kind=kind;box.open=wasOpen??!long;
  const summary=el('summary');summary.append(el('span','tool-value-label',label),el('span','tool-value-size',`${text.length.toLocaleString()} 字符`+(long?` · ${lines} 行`:'')));
  box.append(summary,el('pre',cls,text));return box;
}
function toolReadable(view,tool){
  const i=view.input||{},box=el('div','tool-readable'),row=(label,value,cls='')=>{if(value===undefined||value===null||value==='')return;const line=el('div','tool-readable-row');line.append(el('span','tool-readable-label',label),el(typeof value==='string'&&value.includes('\n')?'pre':'span','tool-readable-value '+cls,String(value)));box.append(line);};
  switch(view.kind){
    case 'Bash':case 'PowerShell':case 'commandExecution':row('说明',i.description);row('命令',Array.isArray(i.command)?i.command.join(' '):i.command,'mono');row('目录',i.cwd);if(i.run_in_background)row('方式','后台运行');if(i.timeout)row('时限',Math.round(i.timeout/1000)+' 秒');break;
    case 'Read':row('文件',i.file_path||i.path,'mono');if(i.byteRange){if(i.offset||i.max_bytes)row('范围',`字节 ${i.offset||0} 起`+(i.max_bytes?`，最多 ${i.max_bytes} 字节`:''));}else if(i.offset||i.limit)row('范围',`第 ${i.offset||1} 行起`+(i.limit?`，${i.limit} 行`:''));break;
    case 'Edit':case 'Write':case 'MultiEdit':{row('文件',i.file_path||i.path,'mono');const diff=el('div','tool-diff');let clipped=(i.edits||[]).length>10;const add=(text,cls)=>{if(typeof text!=='string'||!text)return;const lines=text.split('\n');if(lines.length>40)clipped=true;for(const line of lines.slice(0,40))diff.append(el('div','tool-diff-line '+cls,(cls==='del'?'− ':'+ ')+line));};
      if(view.kind==='Edit'){add(i.old_string,'del');add(i.new_string,'add');}else if(view.kind==='Write')add(i.content,'add');else for(const e of (i.edits||[]).slice(0,10)){add(e?.old_string,'del');add(e?.new_string,'add');}
      if(diff.childNodes.length){box.append(diff);if(clipped)box.append(el('p','field-hint','预览已省略后续内容，展开原始参数可查看完整记录。'));}break;}
    case 'fileChange':for(const c of i.changes||[])row(typeof c.kind==='string'?c.kind:(c.kind?.type||'改动'),c.path,'mono');break;
    case 'Grep':row('模式',i.pattern,'mono');row('位置',i.path,'mono');row('筛选',[i.glob,i.type].filter(Boolean).join(' '));row('输出',i.output_mode);break;
    case 'Glob':row('模式',i.pattern,'mono');row('位置',i.path,'mono');break;
    case 'WebFetch':row('网址',i.url,'mono');row('要找',i.prompt);break;
    case 'WebSearch':case 'webSearch':row('查询',i.query);break;
    case 'TodoWrite':case 'todo_write':{const list=el('ul','tool-todos');for(const t of Array.isArray(i.todos)?i.todos:[]){const item=el('li','tool-todo '+(t?.status||''));item.append(el('span','tool-todo-mark',t?.status==='completed'?'✓':t?.status==='in_progress'?'▶':'○'),el('span','',String(t?.status==='in_progress'&&t.activeForm?t.activeForm:t?.content||'')));list.append(item);}box.append(list);break;}
    case 'Agent':case 'Task':row('子代理',i.subagent_type||'通用');row('任务',i.description);if(i.prompt){const d=el('details','tool-readable-more');d.append(el('summary','','交给子代理的说明'),el('pre','tool-readable-value',String(i.prompt)));box.append(d);}break;
    case 'apply_patch':row('文件',view.preview,'mono');break;
    default:{const shown=Object.entries(i).filter(([,v])=>typeof v==='string'||typeof v==='number').slice(0,6);for(const [k,v] of shown)row(k,String(v));}
  }
  const result=tool.result;
  const r=tool.name==='toolbox_call'&&result?.result?.tool?result.result.result:result;
  if(typeof (r?.error_summary||r?.error?.message)==='string')row('错误',r.error_summary||r.error.message,'mono output');
  const out=r?.result?.output??r?.result?.content??r?.aggregatedOutput??r?.output??r?.content??r?.text??(typeof r==='string'?r:'');
  if(typeof out==='string'&&out.trim())row('输出',out.length>3000?out.slice(0,3000)+'\n…（完整内容见原始结果）':out,'mono output');
  return box.childNodes.length?box:null;
}
function fillToolBody(entry){
  const tool=entry._tool;if(!tool||entry._painted===entry._sig)return;
  const body=entry.querySelector('.tool-entry-body'),prev={};
  body.querySelectorAll(':scope>details.tool-value').forEach(d=>{prev[d.dataset.kind]=d.open;});const moreOpen=body.querySelector('.tool-readable-more')?.open;
  body.replaceChildren();queueMicrotask(()=>{if(moreOpen){const more=body.querySelector('.tool-readable-more');if(more)more.open=true;}});
  if(tool.agent_id)body.append(el('p','field-hint','代理 ID：'+tool.agent_id));
  if(tool.target_agent_id)body.append(el('p','field-hint','委派目标 ID：'+tool.target_agent_id));
  if(tool.parent_call_id)body.append(el('p','field-hint','父调用：'+tool.parent_call_id));
  if(tool.related_call_id)body.append(el('p','field-hint','关联工具调用：'+tool.related_call_id));
  const view=toolView(tool);if(view){const readable=toolReadable(view,tool);if(readable)body.append(readable);}
  if(tool.arguments!==undefined)body.append(toolValueBlock(view?'原始参数':'参数',toolArgs(tool),'args','',prev.args??(view?false:undefined)));
  if(tool.result!==undefined)body.append(toolValueBlock(view?'原始结果':'结果',tool.result,'result','tool-result',prev.result??(view?false:undefined)));
  const child=tool.name==='delegate_task'&&tool.result?.result;
  if(child?.child_chat_id && entry._openChild){
    const link=el('button','delegation-open','查看子任务');link.type='button';
    link.addEventListener('click',()=>entry._openChild(child));body.append(link);
  }
  if(!body.childNodes.length)body.append(el('p','tool-empty',tool.status==='running'?'正在执行，结果返回后显示。':'没有记录参数或结果。'));
  entry._painted=entry._sig;
}
function mergeToolUpdate(tool,update){
  const incoming=update.arguments;
  const hasArgs=incoming!=null && (typeof incoming!=='object'||Object.keys(incoming).length>0);
  if(!hasArgs && tool.arguments && ['complete','error'].includes(update.status))delete update.arguments;
  Object.assign(tool,update);
}
function cliAgentOwner(tool){
  if(!tool.parent_call_id&&!tool.agent_id&&!tool.agent_label)return (tool.target_agent_id||tool.target_agent_label)?('委派给 '+(tool.target_agent_label||'子代理')):'';
  return tool.agent_label?'子代理 '+tool.agent_label:(tool.agent_id?'子代理':'嵌套工具');
}
function updateToolEntry(entry,tool,i){
  const signature=[tool.status,tool.arguments,tool.result,tool.agent_id,tool.agent_label,tool.parent_call_id,tool.related_call_id,tool.target_agent_id,tool.target_agent_label];
  if(!entry._values || signature.some((v,n)=>v!==entry._values[n])){entry._sig=(entry._sig||0)+1;entry._values=signature;}
  entry._tool=tool;
  entry.dataset.status=tool.status||'';
  entry.classList.toggle('error',tool.status==='error');entry.classList.toggle('running',tool.status==='running');
  const head=[entry._sig,tool.sequence??i+1,tool.name,entry._childNote?.textContent||''].join('§');if(entry._head===head){if(entry.open)fillToolBody(entry);return;}entry._head=head;
  const view=toolView(tool),summary=entry.querySelector('summary');
  const label=toolArgs(tool)?.interaction_kind==='permission'?'工具权限申请':TOOL_LABELS[tool.name]||view?.label||tool.name||'工具';
  const title=el('strong','',[cliAgentOwner(tool),label].filter(Boolean).join(' · '));
  if(view)title.title=tool.name;
  const resources=resourceList(tool,entry._renderResource,entry);
  const previewText=resources?resourcePreview(tool,view):toolPreview(tool);
  const preview=el('span','tool-preview',previewText&&title.textContent.includes(previewText)?'':previewText);preview.title=preview.textContent;
  summary.replaceChildren(el('span','tool-seq','#'+(tool.sequence??i+1)),title);
  if(resources)summary.append(resources);
  summary.append(preview);
  if(entry._childNote)summary.append(entry._childNote);
  if(TOOL_STATUS[tool.status])summary.append(el('span','tool-status '+tool.status,tool.status==='complete'&&['TodoWrite','todo_write'].includes(view?.kind)?'已更新':TOOL_STATUS[tool.status]));
  if(entry.open)fillToolBody(entry);
}
function toolEntry(){
  const entry=el('details','tool-entry');entry.append(el('summary','tool-entry-heading'),el('div','tool-entry-body'));
  entry.addEventListener('toggle',()=>{if(entry.open)fillToolBody(entry);});return entry;
}
function toolGroup(){
  const group=el('details','tool-group'),summary=el('summary');group.append(summary,el('div','tool-group-body'));
  summary.addEventListener('click',()=>{group._touched=true;});return group;
}
function renderTools(node,tools,openChild,options={}){
  let details=node.querySelector('.tool-details');
  if(!details){details=el('details','tool-details');const summary=el('summary');summary.append(document.createTextNode('工具调用'),el('span','tool-failures'),el('span','tool-live-count'),el('span','tool-count'));details.append(summary,el('div','tool-log'));node.insertBefore(details,node.querySelector('.message-content'));}
  const byId=new Map(tools.filter(t=>t.call_id).map(t=>[t.call_id,t])),top=[],kids=new Map(),owners=new Map();
  // Some native runtimes identify children by the agent created by a spawn tool.
  for(const t of tools)if(t.target_agent_id&&t.call_id&&!owners.has(t.target_agent_id))owners.set(t.target_agent_id,t.call_id);
  let agentSteps=0;
  tools.forEach((t,i)=>{
    const p=t.parent_call_id||owners.get(t.agent_id),parent=byId.get(p);
    if(!parent||p===t.call_id){top.push([t,i]);return;}
    if(!kids.has(p))kids.set(p,[]);
    kids.get(p).push([t,i]);
    if(agentChild(t,parent))agentSteps++;
  });
  const related=tools.length-top.length-agentSteps;
  const counts=[agentSteps?'子代理 '+agentSteps+' 条':'',related?'关联 '+related+' 条':''].filter(Boolean);
  details.querySelector('.tool-count').textContent=tools.length+' 条'+(counts.length?'（含'+counts.join('，')+'）':'');
  const failed=tools.filter(t=>t.status==='error').length;details.querySelector('.tool-failures').textContent=failed?failed+' 条失败':'';
  const running=tools.filter(t=>t.status==='running').length,waiting=tools.filter(t=>t.status==='waiting').length;
  details.querySelector('.tool-live-count').textContent=[running?running+' 条进行中':'',waiting?waiting+' 条等你处理':''].filter(Boolean).join(' · ');
  details.classList.toggle('has-active-tools',Boolean(running||waiting));
  const log=details.querySelector('.tool-log'),grouped=top.length>TOOL_GROUP_SIZE,mode=grouped?'grouped':'flat';
  const entries=log._entries||(log._entries=new Map()),placed=new Set();
  if(log._mode!==mode){log.replaceChildren();log._groups=[];log._mode=mode;}
  const containers=[];
  if(grouped){
    const last=Math.floor((top.length-1)/TOOL_GROUP_SIZE);
    for(const group of log._groups.splice(last+1))group.remove();
    for(let g=0;g<=last;g++){
      let group=log._groups[g];if(!group){group=toolGroup();log._groups[g]=group;log.append(group);}
      const start=g*TOOL_GROUP_SIZE,slice=top.slice(start,start+TOOL_GROUP_SIZE).map(([t])=>t);
      const fails=slice.filter(t=>t.status==='error').length,running=slice.filter(t=>t.status==='running').length;
      const first=slice[0].sequence??start+1,end=slice[slice.length-1].sequence??start+slice.length;
      group.querySelector('summary').textContent=`第 ${first}–${end} 条`+(fails?` · ${fails} 失败`:'')+(running?' · 进行中':'');
      if(!group._touched)group.open=g===last;
      containers.push(group.querySelector('.tool-group-body'));
    }
  }
  const place=(tool,i)=>{const key=toolKey(tool,i);placed.add(key);let entry=entries.get(key);if(!entry){entry=toolEntry();entries.set(key,entry);}
    const children=kids.get(tool.call_id)||[];entry._childNote=children.length?childToolNote(children.map(([t])=>t),tool):null;
    entry._openChild=openChild;
    entry._renderResource=options.renderResource;
    updateToolEntry(entry,tool,i);
    let box=entry.querySelector(':scope>.tool-children');if(children.length&&!box){box=el('div','tool-children');entry.append(box);}
    if(!children.length&&box)box.remove();
    children.forEach(([child,ci],pos)=>{const node=place(child,ci);if(box.children[pos]!==node)box.insertBefore(node,box.children[pos]||null);});
    return entry;};
  top.forEach(([tool,i],n)=>{
    const entry=place(tool,i);
    const box=grouped?containers[Math.floor(n/TOOL_GROUP_SIZE)]:log,pos=grouped?n%TOOL_GROUP_SIZE:n;
    if(box.children[pos]!==entry)box.insertBefore(entry,box.children[pos]||null);
  });
  for(const [key,entry] of entries)if(!placed.has(key)){entry.remove();entries.delete(key);}
}
function agentChild(child,parent){
  if(parent.target_agent_id||['Agent','Task','subagent','subagent_fork','collabAgentToolCall'].includes(toolKind(parent)))return true;
  return child.name!=='ask_user'&&Boolean(child.agent_id||child.agent_label);
}
function childToolNote(children,parent){const running=children.filter(t=>t.status==='running'),failed=children.filter(t=>t.status==='error').length;const current=running[running.length-1],view=current?toolView(current):null;
  const agent=children.every(t=>agentChild(t,parent));
  const text=(agent?`子代理 ${children.length} 步`:`关联记录 ${children.length} 条`)+(failed?` · ${failed} 失败`:'')+(current?' · 正在'+(view?.action||current.name)+(toolPreview(current)?'：'+toolPreview(current):''):'');return el('span','tool-child-note'+(current?' running':''),text);}
return {renderTools,toolArgs,toolText,toolKind,toolView,toolPreview,toolResources,resourceTarget,toolStatusText,mergeToolUpdate,cliAgentOwner,runNotes,shortPath,oneLine,toolKey,TOOL_STATUS,TOOL_LABELS};
})();
