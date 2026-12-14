// Desktop renderer core SHA256: bee70ffead23be8ede93fecd8bc8a7814d76de877a8e52d2615e36379ef43071
(() => {
'use strict';
const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=String(text);return n;};
const button=(label,unused,action)=>{const b=el('button','',label);b.type='button';b.addEventListener('click',action);return b;};
const guarded=async fn=>{try{await fn();}catch{/* Manual selection remains available. */}};
const toast=text=>{const n=document.getElementById('toast');if(!n)return;n.textContent=String(text);n.hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>{n.hidden=true;},2500);};
async function copyText(text){try{await navigator.clipboard.writeText(String(text));}catch{const t=el('textarea','',String(text));document.body.append(t);t.select();document.execCommand('copy');t.remove();}}
function fileReference(label,path){const n=el('code','file-reference',label);n.title=path;n.append(el('span','file-path',label===path?'':' ('+path+')'));return n;}
const FILE_EXTENSIONS=new Set('md txt log py pyw pyi js mjs cjs ts tsx jsx json jsonl html htm css scss yaml yml toml ini cfg conf cs csproj sln ps1 psm1 bat cmd sh csv tsv xlsx xls docx doc pptx pdf png jpg jpeg gif webp svg ico xml sql java go rs c cpp h hpp lock env.example'.split(' '));
function stripFileUrl(path){if(/^file:/i.test(path)){try{return decodeURIComponent(path.replace(/^file:\/*/i,''));}catch{return path.replace(/^file:\/*/i,'');}}return path;}
function isLocalPath(path){path=stripFileUrl(String(path||'').trim());return /^\/?[A-Za-z]:[\\/]/.test(path)||/^\/mnt\/[A-Za-z]\//.test(path);}
// Relative references such as `static/app.js:106` or `STATUS.md`; resolved by the server inside the current project.
function isRelativeFileRef(text){const value=String(text||'').trim().replace(/(?::\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$/,'');if(!value||value.length>260||/^[a-z][a-z0-9+.-]*:/i.test(value)||/\s{2,}|[<>"|*?`]/.test(value)||/^[\\/]/.test(value))return false;const name=value.split(/[\\/]/).pop();const dot=name.lastIndexOf('.');if(dot<=0&&!(dot===0&&name.length>1))return false;const ext=name.slice(dot+1).toLowerCase();if(!FILE_EXTENSIONS.has(ext))return false;return /[\\/]/.test(value)||!/\s/.test(value);}
function fileLabel(path){const clean=stripFileUrl(path).replace(/[\\/]+$/,'');const line=/(:\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$/.exec(clean);const base=clean.replace(/(:\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$/,'').split(/[\\/]/).pop()||clean;return base+(line?line[1]:'');}
const BARE_PATH=String.raw`(?<![A-Za-z0-9:/])(?:[A-Za-z]:[\\/]|file:\/\/(?:\/[A-Za-z]:\/|[^/\s]+\/)|\\\\[^\\/\s]+[\\/]|\/mnt\/[A-Za-z]\/)[^\s\`<>"'|*?，。；、！？）)\]】]+`;
// Bare http(s) URLs in prose; same stop characters as BARE_PATH.
const BARE_URL=String.raw`https?:\/\/[^\s\`<>"'|，。；、！？）)\]】]+`;
function webLink(label,href){const a=el('a','web-link',label);try{a.href=new URL(href).href;}catch{return document.createTextNode(label);}a.target='_blank';a.rel='noopener noreferrer';a.title=a.href;return a;}
// Inline Markdown: escapes, <br>, images, links, autolinks, code spans, bold/italic/strike, bare paths and URLs.
// Named groups pick the token; emphasis renders its inner text recursively so `**见 `x.py`**` keeps the code span.
const MD_WORD=String.raw`A-Za-z0-9_\u00C0-\u024F\u3040-\u9FFF\uAC00-\uD7AF`;
const MD_INLINE=[
  '(?<path>'+BARE_PATH+')',
  String.raw`\$\$(?<dm>[^$\n]+?)\$\$`,
  String.raw`\\\((?<pm>[^\n]+?)\\\)`,
  String.raw`\\\[(?<bm>[^\n]+?)\\\]`,
  String.raw`(?<!\$)\$(?<m>[^\s$](?:[^$\n]*?[^\s$\\])?)\$(?![\d$])`,
  String.raw`\\(?<esc>[!-\/:-@\[-\`{-~])`,
  String.raw`(?<br><br\s*\/?>)`,
  String.raw`!\[(?<imgAlt>[^\]\n]*)\]\((?<imgHref><[^>\n]+>|[^)\n]+)(?:\s+"[^"\n]*")?\)`,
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
  '(?<url>'+BARE_URL+')'
].join('|');
function inlineLink(container,label,href,raw,kind=''){
  let path=href.trim().replace(/\s+"[^"\n]*"$/,'');
  if(path.startsWith('<')&&path.endsWith('>'))path=path.slice(1,-1);
  const relative=path&&!/^(?:[a-z][a-z0-9+.-]*:|[\\/]{2}|#)/i.test(path)&&!/[<>"|*?\u0000-\u001f]/.test(path);
  if(isLocalPath(path)||relative){container.append(fileReference(label,path,kind));return;}
  if(/^https?:\/\//i.test(path)){container.append(webLink(label,path));return;}
  container.append(document.createTextNode(raw));
}
function inlineWrap(container,tag,text){const node=el(tag);inlineText(node,text);container.append(node);}
function inlineTrailing(container,value,make){const tail=/[.,;:!?]+$/.exec(value);if(tail)value=value.slice(0,-tail[0].length);container.append(make(value));if(tail)container.append(document.createTextNode(tail[0]));}
function inlineToken(container,g,raw){
  if(g.dm!==undefined||g.bm!==undefined)mdMath(container,g.dm??g.bm,true,raw,false);
  else if(g.m!==undefined||g.pm!==undefined)mdMath(container,g.m??g.pm,false,raw,false);
  else if(g.esc!==undefined)container.append(document.createTextNode(g.esc));
  else if(g.br!==undefined)container.append(el('br'));
  else if(g.imgHref!==undefined)inlineLink(container,g.imgAlt.trim()||'图片',g.imgHref,raw,'image');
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
// The token regex stops at the first closing parenthesis. Complete balanced Markdown destinations
// such as reports/(draft)/plot.png before passing the original path to the opener.
function completeLink(text,match,pattern){
  const field=match.groups.imgHref!==undefined?'imgHref':'linkHref',href=match.groups[field];
  if(!href||href.startsWith('<')||!href.includes('('))return match[0];
  let depth=1;
  const start=match.index+match[0].indexOf('](')+2;
  for(let i=start;i<text.length&&text[i]!=='\n';i++){
    if(text[i]==='(')depth++;
    if(text[i]===')'&&--depth===0){
      match.groups[field]=text.slice(start,i);pattern.lastIndex=i+1;return text.slice(match.index,i+1);
    }
  }
  return null;
}
function inlineText(container,text){text=String(text??'');const pattern=new RegExp(MD_INLINE,'g');let from=0,match;while((match=pattern.exec(text))){container.append(document.createTextNode(text.slice(from,match.index)));const raw=completeLink(text,match,pattern);if(raw===null)container.append(document.createTextNode(match[0]));else inlineToken(container,match.groups,raw);from=pattern.lastIndex;}container.append(document.createTextNode(text.slice(from)));}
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
function mdCode(target,codeText,language){
  const lang=String(language||'').slice(0,30);
  if(lang.toLowerCase()==='svg'){let figure=null;try{figure=svgFigure(codeText);}catch{}if(figure){target.append(figure);return;}}
  const wrapper=el('div','code-block'),header=el('div','code-header'),pre=el('pre'),c=el('code','',codeText);header.append(el('span','',lang||'代码'),button('复制','copy',()=>guarded(()=>copyText(codeText))));pre.append(c);wrapper.append(header,pre);target.append(wrapper);
}
// ```svg fences render as vector figures. DOMParser only builds an inert XML document; the live node is
// rebuilt child by child from the whitelists below, so scripts, foreignObject/iframe/<style>/<image>,
// event handlers, outside hrefs and url(...) references never reach the page (nothing runs or loads).
const SVG_NS='http://www.w3.org/2000/svg',SVG_XLINK_NS='http://www.w3.org/1999/xlink';
// Limits: source 256 000 chars, 4 000 elements, depth 64, viewBox sides <= 100 000, 520px display height.
const SVG_MAX_SOURCE=256000,SVG_MAX_NODES=4000,SVG_MAX_DEPTH=64,SVG_MAX_VIEW=100000,SVG_MAX_ATTR=100000,SVG_MAX_HEIGHT=520;
const SVG_TAG_NAMES=['svg','g','defs','symbol','use','a','title','desc','path','rect','circle','ellipse','line','polyline','polygon','text','tspan','textPath','linearGradient','radialGradient','stop','clipPath','mask','pattern','marker'];
const SVG_TAGS=new Map(SVG_TAG_NAMES.map(name=>[name.toLowerCase(),name]));
const SVG_ATTR_NAMES=['d','x','y','x1','y1','x2','y2','cx','cy','r','rx','ry','width','height','points','viewBox','preserveAspectRatio','transform','pathLength','fill','fill-opacity','fill-rule','stroke','stroke-width','stroke-linecap','stroke-linejoin','stroke-miterlimit','stroke-dasharray','stroke-dashoffset','stroke-opacity','opacity','color','display','visibility','vector-effect','shape-rendering','paint-order','clip-path','clip-rule','clipPathUnits','mask','maskUnits','maskContentUnits','font-family','font-size','font-weight','font-style','font-variant','font-stretch','font-size-adjust','letter-spacing','word-spacing','text-anchor','dominant-baseline','alignment-baseline','baseline-shift','text-decoration','text-rendering','dx','dy','rotate','textLength','lengthAdjust','startOffset','method','spacing','marker-start','marker-mid','marker-end','markerWidth','markerHeight','markerUnits','refX','refY','orient','gradientUnits','gradientTransform','spreadMethod','fx','fy','fr','offset','stop-color','stop-opacity','patternUnits','patternContentUnits','patternTransform','id','href','xlink:href','style'];
const SVG_ATTRS=new Map(SVG_ATTR_NAMES.map(name=>[name.toLowerCase(),name]));
const SVG_STYLE_PROPS=new Set(['fill','fill-opacity','fill-rule','stroke','stroke-width','stroke-linecap','stroke-linejoin','stroke-miterlimit','stroke-dasharray','stroke-dashoffset','stroke-opacity','opacity','color','display','visibility','vector-effect','shape-rendering','paint-order','clip-path','clip-rule','mask','font','font-family','font-size','font-weight','font-style','font-variant','letter-spacing','word-spacing','text-anchor','dominant-baseline','alignment-baseline','baseline-shift','text-decoration','text-rendering','transform','transform-origin','stop-color','stop-opacity','marker-start','marker-mid','marker-end']);
const SVG_URL_REF=/url\(\s*(['"]?)([^'")]*?)\1\s*\)/gi,SVG_BAD_VALUE=/javascript:|vbscript:|data:|https?:|expression\s*\(|@import|behavior:|-moz-binding/i;
let svgSerial=0;
function svgId(value){const id=String(value??'').trim();return /^[A-Za-z_][A-Za-z0-9_.:-]{0,100}$/.test(id)?id:'';}
function svgNumber(value){return String(Number(Number(value).toPrecision(12)));}
function svgLength(value){const m=/^\s*(\d+(?:\.\d+)?(?:e[+-]?\d+)?)\s*(?:px)?\s*$/i.exec(String(value??''));const n=m?Number(m[1]):0;return Number.isFinite(n)&&n>0&&n<=SVG_MAX_VIEW?n:0;}
function svgRefs(value,prefix){
  if(value.length>SVG_MAX_ATTR||/url\s*\(/i.test(value.replace(SVG_URL_REF,'')))return null;
  let bad=false;
  const out=value.replace(SVG_URL_REF,(all,quote,ref)=>{const ref2=ref.trim(),id=ref2.startsWith('#')?svgId(ref2.slice(1)):'';if(!id){bad=true;return all;}return 'url('+quote+'#'+prefix+id+quote+')';});
  return bad?null:out;
}
function svgAttrValue(value,prefix){
  const raw=String(value??'');
  if(raw.length>SVG_MAX_ATTR)return null;
  const compact=raw.replace(/[\x00-\x20\x7f]+/g,'');
  if(SVG_BAD_VALUE.test(compact)||compact.includes('//'))return null;
  return svgRefs(raw,prefix);
}
function svgStyle(out,raw,prefix){
  for(const part of String(raw??'').split(';')){
    const at=part.indexOf(':');if(at<1)continue;
    const prop=part.slice(0,at).trim().toLowerCase(),value=part.slice(at+1).trim();
    if(!SVG_STYLE_PROPS.has(prop)||!value||value.length>500||/[\\<>@]/.test(value))continue;
    const compact=value.replace(/[\x00-\x20\x7f]+/g,'');
    if(SVG_BAD_VALUE.test(compact)||compact.includes('//'))continue;
    const leftover=value.replace(SVG_URL_REF,'');let bad=false;
    const clean=value.replace(SVG_URL_REF,(all,quote,ref)=>{const ref2=ref.trim(),id=ref2.startsWith('#')?svgId(ref2.slice(1)):'';if(!id){bad=true;return all;}return 'url('+quote+'#'+prefix+id+quote+')';});
    if(bad||/url\s*\(/i.test(leftover))continue;
    try{out.style.setProperty(prop,clean);}catch{}
  }
}
function svgClone(node,prefix,budget,depth,isRoot){
  if(node.nodeType===3||node.nodeType===4){const text=node.nodeValue||'';return text?document.createTextNode(text):null;}
  if(node.nodeType!==1)return null;
  if(depth>SVG_MAX_DEPTH)throw new Error('SVG too deep');
  if(++budget.nodes>SVG_MAX_NODES)throw new Error('SVG too many nodes');
  const tag=SVG_TAGS.get(String(node.localName||'').toLowerCase());if(!tag)return null;
  const out=document.createElementNS(SVG_NS,tag);
  for(const attr of [...node.attributes]){
    const name=String(attr.name||'').toLowerCase();
    if(name.startsWith('on'))continue;
    if(name==='id'){const id=svgId(attr.value);if(id)out.setAttribute('id',prefix+id);continue;}
    if(name==='href'||name==='xlink:href'){const m=/^#([A-Za-z_][A-Za-z0-9_.:-]{0,100})$/.exec(String(attr.value||'').trim());if(m){const href='#'+prefix+m[1];out.setAttribute('href',href);out.setAttributeNS(SVG_XLINK_NS,'xlink:href',href);}continue;}
    if(name==='style'){svgStyle(out,attr.value,prefix);continue;}
    const canonical=SVG_ATTRS.get(name);if(!canonical)continue;
    if(name==='viewbox'){const view=isRoot?null:svgViewBoxValue(attr.value);if(view)out.setAttribute(canonical,view);continue;}
    if(isRoot&&(name==='width'||name==='height'))continue;
    const value=svgAttrValue(attr.value,prefix);if(value!==null)out.setAttribute(canonical,value);
  }
  for(const child of [...node.childNodes]){const clean=svgClone(child,prefix,budget,depth+1,false);if(clean)out.append(clean);}
  return out;
}
function svgViewBoxValue(raw){
  const text=String(raw??'').trim();if(!text)return null;
  const nums=text.split(/[\s,]+/).filter(Boolean).map(Number);
  if(nums.length!==4||nums.some(n=>!Number.isFinite(n)||Math.abs(n)>SVG_MAX_VIEW)||nums[2]<=0||nums[3]<=0)return null;
  return nums.map(svgNumber).join(' ');
}
function svgRootView(root){
  const view=svgViewBoxValue(root.getAttribute('viewBox')||root.getAttribute('viewbox'));
  if(view)return view;
  const w=svgLength(root.getAttribute('width')),h=svgLength(root.getAttribute('height'));
  return w&&h?'0 0 '+svgNumber(w)+' '+svgNumber(h):null;
}
function svgParse(text){
  if(typeof DOMParser!=='function')return null;
  const source=String(text??'');
  if(!source.trim()||source.length>SVG_MAX_SOURCE||/<!DOCTYPE|<!ENTITY|<\?xml-stylesheet/i.test(source))return null;
  let doc;try{doc=new DOMParser().parseFromString(source,'image/svg+xml');}catch{return null;}
  const root=doc&&doc.documentElement;
  if(!root||String(root.localName||'').toLowerCase()!=='svg')return null;
  if(doc.querySelector&&doc.querySelector('parsererror'))return null;
  const rootW=svgLength(root.getAttribute('width')),rootH=svgLength(root.getAttribute('height')),view=svgRootView(root);if(!view)return null;
  const prefix='mwsvg'+(++svgSerial)+'-',budget={nodes:0};
  let svg;try{svg=svgClone(root,prefix,budget,0,true);}catch{return null;}
  if(!svg)return null;
  svg.setAttribute('viewBox',view);svg.setAttribute('focusable','false');
  // Explicit pixel sizes keep icons small; viewBox-only drawings still use the full message width.
  if(rootW&&rootH){svg.setAttribute('width',svgNumber(rootW));svg.setAttribute('height',svgNumber(rootH));}
  return {svg,prefix};
}
function svgTitle(svg){const title=[...svg.children].find(node=>node.localName==='title');return title?(title.textContent||'').trim():'';}
function svgSource(parsed){
  if(typeof XMLSerializer!=='function')return '';
  let source='';try{source=new XMLSerializer().serializeToString(parsed.svg);}catch{return '';}
  return parsed.prefix?source.split(parsed.prefix).join(''):source;
}
function svgFileName(title){
  let base=String(title||'').replace(/[\\/:*?"<>|\u0000-\u001f]+/g,' ').replace(/\s+/g,'-').replace(/^[.\-\s]+|[.\-\s]+$/g,'').slice(0,60).replace(/[.\-\s]+$/,'');
  if(!base||/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$/i.test(base))base='vector';
  return /\.svg$/i.test(base)?base:base+'.svg';
}
function svgDownload(parsed,title){
  const source=svgSource(parsed);if(!source)throw new Error('无法生成 SVG 文件。');
  const name=svgFileName(title),blob=new Blob(['<?xml version="1.0" encoding="UTF-8"?>\n'+source],{type:'image/svg+xml;charset=utf-8'}),url=URL.createObjectURL(blob),a=el('a');
  a.href=url;a.download=name;a.hidden=true;document.body.append(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),2000);toast('已下载 '+name);
}
function svgFigure(codeText){
  const parsed=svgParse(codeText);if(!parsed)return null;
  const title=svgTitle(parsed.svg),wrapper=el('div','code-block svg-block'),header=el('div','code-header'),actions=el('div','svg-actions'),figure=el('div','svg-figure');
  header.append(el('span','svg-caption',title?'矢量图 · '+title:'矢量图'),actions);
  figure.setAttribute('role','img');figure.setAttribute('aria-label','矢量图'+(title?'：'+title:''));
  figure.style.maxHeight=(SVG_MAX_HEIGHT+28)+'px';
  figure.append(parsed.svg);
  actions.append(button('复制 SVG','copy',()=>guarded(()=>{const source=svgSource(parsed);if(!source)throw new Error('无法生成 SVG 源码。');return copyText(source);})),button('下载','file',()=>guarded(()=>svgDownload(parsed,title))));
  wrapper.append(header,figure);
  return wrapper;
}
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
