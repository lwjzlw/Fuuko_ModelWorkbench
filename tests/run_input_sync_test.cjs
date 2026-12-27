'use strict';
// Use the desktop composer and pending-save queue with a controlled transport.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const app = read('app.js'), attachments = read('attachments.js');
function section(source, begin, end) {
  const from = source.indexOf(begin), to = source.indexOf(end, from);
  assert.ok(from >= 0 && to > from);
  return source.slice(from, to);
}
const source = [
  section(attachments, 'const composerDrafts=', 'function composerProtected('),
  section(attachments, 'const draftSync=', 'function attachmentSize('),
  section(app, 'function applyRunInput(', 'function ackRunInputs('),
  section(app, 'function runInputAttachments(', 'async function sendQueuedInput('),
  'function resizePrompt(){ saveComposerDraft(); }',
  'return {composerDraft,saveComposerDraft,syncDrafts,sendRunInput,reconcileDraft,draftSync};'
].join('\n');

const project = 'a'.repeat(32), chat = 'b'.repeat(32), key = project+'|'+chat;
const file = {id:'c'.repeat(32),status:'ready'}, later = {id:'d'.repeat(32),status:'ready'};
async function fixture() {
  const run = {chatId:chat,id:'run',status:'running',tools:[]};
  const state = {project:{id:project},chat:{id:chat},runs:new Map([[chat,run]]),files:[]};
  const prompt = {value:''}, storage = new Map(), noop = ()=>{};
  const transport = {writes:[],posts:[],save:async()=>{},accept:async()=>{}};
  const env = {
    state,$:()=>prompt,document:{hidden:false,getElementById:()=>null},setTimeout:noop,
    sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)},
    hasAnswerForm:()=>false,isMwMemoryCommand:()=>false,composerMode:()=>'full',
    sourceKind:()=>'api',selectedProvider:()=>({}),runningProvider:()=>({}),
    cliSupportsInput:()=>true,draftAttachmentIssue:()=>'',renderDraftAttachments:noop,
    syncSteer:noop,paintRun:noop,toast:noop,
    async api(url, body) {
      if(url==='/api/draft'){
        transport.writes.push(body);
        await transport.save(body);
        transport.durable = body;
        return {};
      }
      assert.equal(url,'/api/run/input');
      transport.posts.push(body);
      assert.equal(transport.durable.edit_id,body.edit_id);
      assert.equal(transport.durable.text,body.text);
      assert.deepEqual(transport.durable.attachment_ids,body.attachment_ids||[]);
      await transport.accept();
      return {id:body.submission_id,edit_id:body.edit_id,receipt_seq:1,kind:'note',
              attachments:(body.attachment_ids||[]).map(id=>({id}))};
    }
  };
  const lib = new Function(...Object.keys(env),source)(...Object.values(env));
  const edit = text => {prompt.value=text; return lib.saveComposerDraft();};
  edit('A');
  await lib.syncDrafts();
  transport.writes.length=0;
  return {...lib,transport,edit,run,prompt,storage};
}

test('one failed write retries the draft only, before a single accepted supplement',async()=>{
  const h=await fixture(), t=h.transport;
  h.composerDraft().attachments.push(file);
  h.edit('AB');
  t.save=async()=>{if(t.writes.length===1)throw Error('offline');};
  await h.sendRunInput();
  assert.equal(t.writes.length,2);
  assert.deepEqual(t.writes[0],t.writes[1]);
  assert.equal(t.posts.length,1);
  assert.equal(h.prompt.value,'');
  assert.deepEqual(h.composerDraft().attachments,[]);
  assert.equal(h.draftSync.failed.size,0);
});

test('persistent failure blocks delivery and keeps text and attachments for manual retry',async()=>{
  for(const text of ['AB','']){
    const h=await fixture(), t=h.transport;
    h.composerDraft().attachments.push(file);
    h.edit(text);
    t.save=async()=>{throw Error('offline');};
    await assert.rejects(h.sendRunInput(),/未提交.*重试/);
    assert.equal(t.posts.length,0);
    assert.equal(t.writes.length,2);
    assert.equal(t.durable.text,'A');
    assert.equal(h.run.inputSending,false);
    assert.equal(h.run.pendingInput,null);
    assert.equal(h.prompt.value,text);
    assert.deepEqual(h.composerDraft().attachments,[file]);
    const cached=new Map(JSON.parse(h.storage.get('workbench-composer-drafts'))).get(key);
    assert.equal(cached.text,text);
    assert.deepEqual(cached.attachments,[file]);
    assert.equal(cached.synced,false);
    t.save=async()=>{};
    await h.sendRunInput();
    assert.equal(t.posts.length,1);
    assert.deepEqual(h.composerDraft().attachments,[]);
  }
});

test('failure of a shared pending autosave cannot submit or retry a different edit',async()=>{
  const h=await fixture(), t=h.transport;
  const pending=Promise.withResolvers();
  t.save=()=>pending.promise;
  h.edit('AB');
  const background=h.syncDrafts();
  const submit=h.sendRunInput();
  h.composerDraft().attachments.push(later);
  h.edit('ABC');
  pending.reject(Error('offline'));
  await assert.rejects(submit,/未提交.*重试/);
  await background;
  assert.equal(t.writes.length,1);
  assert.equal(t.posts.length,0);
  assert.equal(h.prompt.value,'ABC');
  assert.deepEqual(h.composerDraft().attachments,[later]);
});

test('a late acceptance and repeated return preserve a later independent edit with identical text',async()=>{
  const h=await fixture(), t=h.transport;
  const posted=Promise.withResolvers(), response=Promise.withResolvers();
  t.accept=()=>{posted.resolve();return response.promise;};
  h.composerDraft().attachments.push(file);
  h.edit('AB');
  const submit=h.sendRunInput();
  await posted.promise;
  h.edit('other');
  h.composerDraft().attachments.push(later);
  const next=h.edit('AB').editId;
  assert.notEqual(next,t.posts[0].edit_id);
  response.resolve();
  await submit;
  assert.equal(h.prompt.value,'AB');
  assert.equal(h.composerDraft().editId,next);
  assert.deepEqual(h.composerDraft().attachments,[later]);
  const back={action:'return',seq:2,id:t.posts[0].submission_id,text:'AB',attachments:[file]};
  assert.equal(h.reconcileDraft(key,back),true);
  assert.equal(h.reconcileDraft(key,back),false);
  assert.equal(h.prompt.value,'AB\n\nAB');
  assert.deepEqual(h.composerDraft().attachments.map(f=>f.id),[later.id,file.id]);
});
