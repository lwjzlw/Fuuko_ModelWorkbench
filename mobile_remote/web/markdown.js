// Desktop renderer core SHA256: f1617d32e21fd2e577696481c20505c21775bf805815079ed952a17dae780288
(() => {
'use strict';
const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=String(text);return n;};
const button=(label,unused,action)=>{const b=el('button','',label);b.type='button';b.addEventListener('click',action);return b;};
const guarded=async fn=>{try{await fn();}catch{/* Manual selection remains available. */}};
async function copyText(text){try{await navigator.clipboard.writeText(String(text));}catch{const t=el('textarea','',String(text));document.body.append(t);t.select();document.execCommand('copy');t.remove();}}
function fileReference(label,path){const n=el('code','file-reference',label);n.title=path;n.append(el('span','file-path',label===path?'':' ('+path+')'));return n;}
const FILE_EXTENSIONS=new Set('md txt log py pyw pyi js mjs cjs ts tsx jsx json jsonl html htm css scss yaml yml toml ini cfg conf cs csproj sln ps1 psm1 bat cmd sh csv tsv xlsx xls docx doc pptx pdf png jpg jpeg gif webp svg ico xml sql java go rs c cpp h hpp lock env.example'.split(' '));
function stripFileUrl(path){if(/^file:/i.test(path)){try{return decodeURIComponent(path.replace(/^file:\/*/i,''));}catch{return path.replace(/^file:\/*/i,'');}}return path;}
function isLocalPath(path){path=stripFileUrl(String(path||'').trim());return /^[A-Za-z]:[\\/]/.test(path)||/^\/mnt\/[A-Za-z]\//.test(path);}
// Relative references such as `static/app.js:106` or `STATUS.md`; resolved by the server inside the current project.
function isRelativeFileRef(text){const value=String(text||'').trim().replace(/(?::\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$/,'');if(!value||value.length>260||/^[a-z][a-z0-9+.-]*:/i.test(value)||/\s{2,}|[<>"|*?`]/.test(value)||/^[\\/]/.test(value))return false;const name=value.split(/[\\/]/).pop();const dot=name.lastIndexOf('.');if(dot<=0&&!(dot===0&&name.length>1))return false;const ext=name.slice(dot+1).toLowerCase();if(!FILE_EXTENSIONS.has(ext))return false;return /[\\/]/.test(value)||!/\s/.test(value);}
function fileLabel(path){const clean=stripFileUrl(path).replace(/[\\/]+$/,'');const line=/(:\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$/.exec(clean);const base=clean.replace(/(:\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$/,'').split(/[\\/]/).pop()||clean;return base+(line?line[1]:'');}
const BARE_PATH=String.raw`(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/]|file:\/\/\/[A-Za-z]:\/)[^\s\`<>"'|*?，。；、！？）)\]】]+`;
// Bare http(s) URLs in prose; same stop characters as BARE_PATH.
const BARE_URL=String.raw`https?:\/\/[^\s\`<>"'|，。；、！？）)\]】]+`;
function webLink(label,href){const a=el('a','web-link',label);try{a.href=new URL(href).href;}catch{return document.createTextNode(label);}a.target='_blank';a.rel='noopener noreferrer';a.title=a.href;return a;}
// Inline Markdown: escapes, <br>, images, links, autolinks, code spans, bold/italic/strike, bare paths and URLs.
// Named groups pick the token; emphasis renders its inner text recursively so `**见 `x.py`**` keeps the code span.
const MD_WORD=String.raw`A-Za-z0-9_\u00C0-\u024F\u3040-\u9FFF\uAC00-\uD7AF`;
const MD_INLINE=[
  String.raw`\$\$(?<dm>[^$\n]+?)\$\$`,
  String.raw`\\\((?<pm>[^\n]+?)\\\)`,
  String.raw`\\\[(?<bm>[^\n]+?)\\\]`,
  String.raw`(?<!\$)\$(?<m>[^\s$](?:[^$\n]*?[^\s$\\])?)\$(?![\d$])`,
  String.raw`\\(?<esc>[!-\/:-@\[-\`{-~])`,
  String.raw`(?<br><br\s*\/?>)`,
  String.raw`!\[(?<imgAlt>[^\]\n]*)\]\((?<imgHref><[^>\n]+>|[^)\s]+)(?:\s+"[^"\n]*")?\)`,
  String.raw`\[(?<linkLabel>[^\]\n]+)\]\((?<linkHref><[^>\n]+>|[^)\n]+)\)`,
  String.raw`<(?<auto>https?:\/\/[^>\s]+)>`,
  String.raw`\`\`(?<code2>[^\n]+?)\`\``,
  String.raw`\`(?<code>[^\`\n]+)\``,
  String.raw`\*\*\*(?<bi>[^*\n]+)\*\*\*`,
  String.raw`\*\*(?<b>(?=\S)[^\n]*?\S)\*\*`,
  String.raw`(?<![${MD_WORD}])__(?<b2>(?=\S)[^\n]*?\S)__(?![${MD_WORD}])`,
  String.raw`~~(?<s>(?=\S)[^\n]*?\S)~~`,
  String.raw`\*(?<i>(?=[^\s*])[^*\n]*?[^\s*])\*`,
  String.raw`(?<![${MD_WORD}])_(?<i2>(?=[^\s_])[^_\n]*?[^\s_])_(?![${MD_WORD}])`,
  '(?<path>'+BARE_PATH+')',
  '(?<url>'+BARE_URL+')'
].join('|');
function inlineLink(container,label,href,raw){let path=href.trim();const wrapped=path.startsWith('<')&&path.endsWith('>');if(wrapped)path=path.slice(1,-1);if(!wrapped&&/[()]/.test(path)&&(isLocalPath(path)||isRelativeFileRef(path))){container.append(document.createTextNode(raw));return;}if(isLocalPath(path)||(!/^[a-z][a-z0-9+.-]*:/i.test(path)&&isRelativeFileRef(path))){container.append(fileReference(label,path));return;}try{const url=new URL(path);if(url.protocol==='https:'||url.protocol==='http:'){container.append(webLink(label,url.href));return;}}catch{}container.append(document.createTextNode(raw));}
function inlineWrap(container,tag,text){const node=el(tag);inlineText(node,text);container.append(node);}
function inlineTrailing(container,value,make){const tail=/[.,;:!?]+$/.exec(value);if(tail)value=value.slice(0,-tail[0].length);container.append(make(value));if(tail)container.append(document.createTextNode(tail[0]));}
function inlineToken(container,g,raw){
  if(g.dm!==undefined||g.bm!==undefined)mdMath(container,g.dm??g.bm,true,raw,false);
  else if(g.m!==undefined||g.pm!==undefined)mdMath(container,g.m??g.pm,false,raw,false);
  else if(g.esc!==undefined)container.append(document.createTextNode(g.esc));
  else if(g.br!==undefined)container.append(el('br'));
  else if(g.imgHref!==undefined)inlineLink(container,g.imgAlt.trim()||'图片',g.imgHref,raw);
  else if(g.linkHref!==undefined)inlineLink(container,g.linkLabel,g.linkHref,raw);
  else if(g.auto!==undefined)container.append(webLink(g.auto,g.auto));
  else if(g.code2!==undefined||g.code!==undefined){const code=g.code2!==undefined?g.code2.replace(/^ (.*) $/,'$1'):g.code,value=code.trim();if(isLocalPath(value)||isRelativeFileRef(value))container.append(fileReference(fileLabel(value),value));else container.append(el('code','',code));}
  else if(g.bi!==undefined){const strong=el('strong');inlineWrap(strong,'em',g.bi);container.append(strong);}
  else if(g.b!==undefined||g.b2!==undefined)inlineWrap(container,'strong',g.b??g.b2);
  else if(g.s!==undefined)inlineWrap(container,'del',g.s);
  else if(g.i!==undefined||g.i2!==undefined)inlineWrap(container,'em',g.i??g.i2);
  else if(g.path!==undefined)inlineTrailing(container,g.path,path=>fileReference(fileLabel(path),path));
  else inlineTrailing(container,g.url,href=>webLink(href,href));
}
function inlineText(container,text){text=String(text??'');const pattern=new RegExp(MD_INLINE,'g');let from=0,match;while((match=pattern.exec(text))){container.append(document.createTextNode(text.slice(from,match.index)));inlineToken(container,match.groups,match[0]);from=pattern.lastIndex;}container.append(document.createTextNode(text.slice(from)));}
// GFM pipe tables: split rows on unescaped pipes (outside balanced inline code), read column alignment, render cells inline.
function splitTableRow(line,codeAware=true){let s=String(line||'').trim();if(s.startsWith('|'))s=s.slice(1);if(s.endsWith('|')&&!s.endsWith('\\|'))s=s.slice(0,-1);const cells=[];let cur='',tick=false,math=false;for(let i=0;i<s.length;i++){const ch=s[i];if(ch==='\\'&&s[i+1]==='|'){cur+='|';i++;continue;}if(codeAware&&ch==='`'&&!math)tick=!tick;if(codeAware&&ch==='$'&&!tick&&s[i-1]!=='\\'&&(math?/\S/.test(s[i-1]||''):/[^\s$]/.test(s[i+1]||'')))math=!math;if(ch==='|'&&!tick&&!math){cells.push(cur.trim());cur='';continue;}cur+=ch;}if(tick||math)return splitTableRow(line,false);cells.push(cur.trim());return cells;}
function tableAlign(line){if(typeof line!=='string'||!line.includes('|')||!line.includes('-'))return null;const cells=splitTableRow(line,false);if(!cells.every(c=>/^:?-+:?$/.test(c)))return null;return cells.map(c=>c.startsWith(':')&&c.endsWith(':')?'center':c.endsWith(':')?'right':c.startsWith(':')?'left':'');}
function tableCell(cell,text){String(text||'').split(/<br\s*\/?>/i).forEach((part,i)=>{if(i)cell.append(el('br'));inlineText(cell,part);});}
function emitTable(target,header,align,rows){const wrap=el('div','md-table'),table=el('table'),head=el('thead');const row=(cells,tag)=>{const tr=el('tr');align.forEach((a,i)=>{const cell=el(tag);if(a)cell.style.textAlign=a;tableCell(cell,cells[i]);tr.append(cell);});return tr;};head.append(row(header,'th'));table.append(head);if(rows.length){const body=el('tbody');rows.forEach(r=>body.append(row(r,'td')));table.append(body);}wrap.append(table);target.append(wrap);}
// Block Markdown (CommonMark/GFM subset): fences (``` ~~~), indented code, ATX/setext headings, rules, block quotes
// and GitHub alerts, nested/ordered/task lists, pipe tables, paragraphs with line breaks. Unclosed fences render as code (streaming).
const MD_FENCE=/^ {0,3}(`{3,}|~{3,})[ \t]*([^\s`]*)[^`]*$/,MD_HEADING=/^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$/,MD_SETEXT=/^ {0,3}(=+|-+)[ \t]*$/,MD_HR=/^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/,MD_QUOTE=/^ {0,3}> ?/,MD_ITEM=/^( *)([-*+]|\d{1,9}[.)])(?:([ \t]+)(.*))?$/,MD_TASK=/^\[([ xX])\][ \t]+/,MD_ALERT=/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*$/i,MD_ALERTS={note:'注意',tip:'提示',important:'重要',warning:'警告',caution:'小心'},MD_MAX_DEPTH=8;
function mdTabs(line){return line.replace(/^[ \t]+/,m=>{let n=0;for(const ch of m)n=ch==='\t'?n+4-(n%4):n+1;return ' '.repeat(n);});}
function mdIndent(line){return /^ */.exec(line)[0].length;}
function mdItem(line){const m=MD_ITEM.exec(line);return m&&!MD_HR.test(line)?m:null;}
function mdStarts(lines,i){const line=lines[i],item=mdItem(line);return MD_FENCE.test(line)||MD_MATH_OPEN.test(line)||MD_HEADING.test(line)||MD_HR.test(line)||MD_QUOTE.test(line)||!!(item&&item[4]?.trim())||(line.includes('|')&&!!tableAlign(lines[i+1]));}
function mdCode(target,codeText,language){const wrapper=el('div','code-block'),header=el('div','code-header'),pre=el('pre'),c=el('code','',codeText);header.append(el('span','',String(language||'').slice(0,30)||'代码'),button('复制','copy',()=>guarded(()=>copyText(codeText))));pre.append(c);wrapper.append(header,pre);target.append(wrapper);}
// LaTeX math via vendored KaTeX (static/vendor/katex). Untrusted input: trust off, size/expansion capped; parse errors
// show the source text. KaTeX's own setAttribute('style') on SVG is blocked by CSP, so widths are re-applied via CSSOM.
const MD_MATH_OPEN=/^ {0,3}(\$\$|\\\[|\\begin\{[a-zA-Z]+\*?\})/,MD_MATH_OPTIONS={throwOnError:true,strict:'ignore',trust:false,maxSize:40,maxExpand:500,output:'htmlAndMathml'};
function mdMath(container,tex,display,raw,block){const host=el(block?'div':'span',display?'md-math md-math-display':'md-math');tex=String(tex||'').trim();try{if(typeof katex==='undefined'||!tex)throw new Error('KaTeX unavailable');katex.render(tex,host,{...MD_MATH_OPTIONS,displayMode:display});host.querySelectorAll?.('svg[width]').forEach(svg=>{if(!svg.style.width)svg.style.width=svg.getAttribute('width');});}catch{host.replaceChildren();host.className+=' md-math-error';host.title='公式无法解析，显示原文';host.append(document.createTextNode(raw));}container.append(host);}
function mdMathBlock(lines,start){const first=lines[start].trim(),env=/^\\begin\{([a-zA-Z]+\*?)\}/.exec(first),[open,close]=env?['','\\end{'+env[1]+'}']:first.startsWith('$$')?['$$','$$']:['\\[','\\]'];const parts=[];let i=start,rest=first.slice(open.length),tail='';for(;;){const at=rest.indexOf(close);if(at>=0){tail=rest.slice(at+close.length).trim();if(tail&&i===start&&!env)return null;parts.push(env?rest.slice(0,at+close.length):rest.slice(0,at));break;}parts.push(rest);if(i+1>=lines.length)break;rest=lines[++i];}return {end:i,tex:parts.join('\n'),raw:lines.slice(start,i+1).join('\n'),tail};}
function mdParagraph(target,lines){lines.forEach((line,i)=>{if(i)target.append(el('br'));inlineText(target,line.trim().replace(/\\$/,''));});}
function mdQuote(target,lines,start,depth){const inner=[];let i=start;while(i<lines.length&&lines[i].trim()){if(MD_QUOTE.test(lines[i]))inner.push(lines[i].replace(MD_QUOTE,''));else if(inner.at(-1)?.trim()&&!mdStarts(lines,i))inner.push(lines[i]);else break;i++;}const alert=MD_ALERT.exec(inner[0]||''),quote=el('blockquote',alert?'md-alert md-alert-'+alert[1].toLowerCase():'');if(alert){quote.append(el('p','md-alert-title',MD_ALERTS[alert[1].toLowerCase()]));inner.shift();}mdBlocks(quote,inner,depth+1,false);target.append(quote);return i;}
function mdList(target,lines,start,depth){
  const head=mdItem(lines[start]),ordered=/\d/.test(head[2]),base=head[1].length,list=el(ordered?'ol':'ul'),bodies=[];
  if(ordered&&parseInt(head[2],10)!==1)list.setAttribute('start',String(parseInt(head[2],10)));
  const sibling=m=>m&&/\d/.test(m[2])===ordered&&m[1].length<=base+1;
  let i=start,loose=false;
  while(i<lines.length){
    const m=mdItem(lines[i]);if(!sibling(m))break;
    const indent=m[1].length,offset=indent+m[2].length+(m[3]&&m[3].length<=4?m[3].length:1),body=[m[4]||''];let j=i+1;
    while(j<lines.length){
      const line=lines[j];
      if(!line.trim()){let k=j;while(k<lines.length&&!lines[k].trim())k++;if(k<lines.length&&mdIndent(lines[k])>indent){while(j<k){body.push('');j++;}loose=true;continue;}break;}
      if(mdIndent(line)>indent){body.push(line.slice(Math.min(mdIndent(line),offset)));j++;continue;}
      if(body.at(-1).trim()&&!mdStarts(lines,j)){body.push(line.trim());j++;continue;}
      break;
    }
    bodies.push(body);i=j;
    if(i<lines.length&&!lines[i].trim()){let k=i;while(k<lines.length&&!lines[k].trim())k++;if(k<lines.length&&sibling(mdItem(lines[k]))){loose=true;i=k;continue;}break;}
  }
  for(const body of bodies){const li=el('li'),task=MD_TASK.exec(body[0]);if(task){const box=el('input','md-task');box.type='checkbox';box.disabled=true;box.checked=task[1]!==' ';box.setAttribute('aria-label',box.checked?'已完成':'未完成');li.className='md-task-item';li.append(box);body[0]=body[0].slice(task[0].length);}if(depth>=MD_MAX_DEPTH)inlineText(li,body.join(' '));else mdBlocks(li,body,depth+1,!loose);list.append(li);}
  target.append(list);return i;
}
function mdBlocks(target,lines,depth,tight){
  let paragraph=[],inlined=false;
  const flush=()=>{if(!paragraph.length)return;if(tight&&!inlined){mdParagraph(target,paragraph);inlined=true;}else{const p=el('p');mdParagraph(p,paragraph);target.append(p);}paragraph=[];};
  for(let i=0;i<lines.length;i++){
    const line=lines[i];
    if(!line.trim()){flush();continue;}
    if(mdIndent(line)>=4){if(paragraph.length){paragraph.push(line);continue;}const code=[];let j=i;while(j<lines.length&&(mdIndent(lines[j])>=4||!lines[j].trim())){code.push(lines[j].slice(4));j++;}while(code.length&&!code.at(-1).trim())code.pop();mdCode(target,code.join('\n'),'');i=j-1;continue;}
    const fence=MD_FENCE.exec(line);
    if(fence){flush();const mathFence=/^(math|latex-math|katex)$/i.test(fence[2]);const close=new RegExp('^ {0,3}\\'+fence[1][0]+'{'+fence[1].length+',}[ \\t]*$'),strip=new RegExp('^ {0,'+mdIndent(line)+'}'),code=[];let j=i+1;while(j<lines.length&&!close.test(lines[j])){code.push(lines[j].replace(strip,''));j++;}if(mathFence)mdMath(target,code.join('\n'),true,lines.slice(i,j+1).join('\n'),true);else mdCode(target,code.join('\n'),fence[2]);i=j;continue;}
    const math=MD_MATH_OPEN.test(line)&&mdMathBlock(lines,i);
    if(math){flush();mdMath(target,math.tex,true,math.raw,true);if(math.tail){const p=el('p');inlineText(p,math.tail);target.append(p);}i=math.end;continue;}
    const align=line.includes('|')?tableAlign(lines[i+1]):null;
    if(align&&splitTableRow(line).length===align.length){flush();const rows=[];let j=i+2;while(j<lines.length&&lines[j].trim()&&lines[j].includes('|')&&!MD_FENCE.test(lines[j])){rows.push(splitTableRow(lines[j]));j++;}emitTable(target,splitTableRow(line),align,rows);i=j-1;continue;}
    const setext=paragraph.length&&MD_SETEXT.exec(line);
    if(setext){const h=el(setext[1][0]==='='?'h2':'h3');mdParagraph(h,paragraph);paragraph=[];target.append(h);continue;}
    const heading=MD_HEADING.exec(line);
    if(heading){flush();const h=el('h'+Math.min(heading[1].length+1,5));inlineText(h,(heading[2]||'').replace(/(^|[ \t]+)#+$/,''));target.append(h);continue;}
    if(MD_HR.test(line)){flush();target.append(el('hr'));continue;}
    if(MD_QUOTE.test(line)&&depth<MD_MAX_DEPTH){flush();i=mdQuote(target,lines,i,depth)-1;continue;}
    const item=mdItem(line);
    if(item&&(!paragraph.length||(item[4]?.trim()&&(!/\d/.test(item[2])||parseInt(item[2],10)===1)))){flush();i=mdList(target,lines,i,depth)-1;continue;}
    paragraph.push(line);
  }
  flush();
}
function renderMarkdown(target,text){target.replaceChildren();const lines=String(text||'').replace(/\r\n?/g,'\n').split('\n').map(mdTabs);mdBlocks(target,lines,0,false);}

window.MWMarkdown=Object.freeze({render:renderMarkdown});
})();
