// R04 offline UI check: context breakdown view and replay-safe live events. No runtime data, no model.
const fs=require('fs'),path=require('path'),assert=require('assert');
const source=fs.readFileSync(path.join(__dirname,'..','static','app.js'),'utf8');
function section(start,end){const a=source.indexOf(start),b=source.indexOf(end,a);assert(a>=0&&b>a);return source.slice(a,b);}
function el(tag,cls='',text=''){
  return {tag,cls,text,children:[],dataset:{},
    append(...children){for(const child of children){child.parent=this;this.children.push(child);}},
    insertBefore(child,anchor){child.parent=this;const i=this.children.indexOf(anchor);if(i<0)this.children.push(child);else this.children.splice(i,0,child);},
    replaceChildren(...children){this.children=[];this.append(...children);},
    remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);},
    querySelector(selector){for(const child of this.children){if(child.cls.split(' ').includes(selector.slice(1)))return child;const found=child.querySelector?.(selector);if(found)return found;}return null;},
    allText(){return [this.text,...this.children.map(c=>c.allText())].join('\n');}
  };
}
const h=new Function('el',`${section('const USAGE_FIELDS=','function messageNode(')}
  return {contextView,applyContextEvent,renderUsage};`)(el);

const metrics=(request,chars,extra={})=>({request,request_chars:chars,checkpoint:false,
  categories:{system:chars*0.1,tool_schemas:chars*0.5,tool_results:chars*0.4,user_text:0},...extra});

// Replayed polls (same request number) never double count; peak and checkpoints follow requests.
const run={};
for(const event of [metrics(1,1000),metrics(1,1000),metrics(2,3000,{checkpoint:true}),metrics(3,2000)])h.applyContextEvent(run,{metrics:event});
assert.strictEqual(run.context.requests,3);
assert.strictEqual(run.context.peak_request_chars,3000);
assert.strictEqual(run.context.checkpoints,1);
assert.strictEqual(run.context.last.request,3);
for(const bad of [null,{},{request:0,request_chars:5},{request:4,request_chars:0},{request:1.5,request_chars:9}])h.applyContextEvent(run,{metrics:bad});
assert.strictEqual(run.context.requests,3);

const view=h.contextView(run.context);
assert(view.head.includes('2,000'));
assert.strictEqual(view.parts,'工具定义 50% · 工具结果 40% · 系统提示 10%');
assert(view.tail.includes('共 3 次请求')&&view.tail.includes('峰值 3,000')&&view.tail.includes('续接 1 次'));
assert.strictEqual(h.contextView(null),null);
assert.strictEqual(h.contextView({last:{request_chars:0,categories:{}}}),null);
const tokenContext={requests:1,last:metrics(1,2400000,{budget_mode:'tokens',input_token_estimate:800000,input_token_limit:968000,soft_input_token_limit:822800,reserved_output_tokens:32000,request_char_limit:null})};
const tokenView=h.contextView(tokenContext);
assert(tokenView.head.includes('800,000 token'));
assert(tokenView.budget.includes('968,000')&&tokenView.budget.includes('822,800')&&tokenView.budget.includes('32,000'));
assert(tokenView.note.includes('无统一字符上限')&&tokenView.note.includes('本机估计'));

// Context alone still renders; nothing at all removes the block; usage text is kept when both exist.
const node=el('article');node.append(el('div','message-actions'));
h.renderUsage(node,null,run.context);
const details=node.querySelector('.message-usage');
assert(details&&details.children[0].text.startsWith('上下文 · 最近一次请求'));
assert(details.allText().includes('不是 token'));
h.renderUsage(node,{requests:1,usage_reported_requests:1,input_tokens:10,output_tokens:2,reported_requests:{}},run.context);
assert(node.querySelector('.message-usage').children[0].text.startsWith('Token'));
assert(node.querySelector('.message-usage').allText().includes('上下文构成'));
h.renderUsage(node,null,undefined);
assert.strictEqual(node.querySelector('.message-usage'),null);
h.renderUsage(node,null,tokenContext);
assert(node.querySelector('.message-usage').allText().includes('可用输入 968,000 token'));
console.log('context_view_test OK');
