// Shared environment for offline browser tests.
// - Playwright: WORKBENCH_PLAYWRIGHT (module dir) > normal require > known local runtimes.
// - Python: WORKBENCH_PYTHON > 'python' on PATH.
// - Output: WORKBENCH_UI_OUTPUT_DIR/<name> if set, else a fresh temp dir, so reruns
//   never overwrite evidence kept under work\.
const fs=require('fs'),os=require('os'),path=require('path');

const FALLBACK_PLAYWRIGHT=[
  path.join(os.homedir(),'.cache','codex-runtimes','codex-primary-runtime','dependencies','node','node_modules','playwright'),
];

function loadPlaywright(){
  const tried=[];
  const candidates=[process.env.WORKBENCH_PLAYWRIGHT,'playwright',...FALLBACK_PLAYWRIGHT].filter(Boolean);
  for(const id of candidates){
    try{return require(id);}catch(e){tried.push(id+': '+(e.code||e.message));}
  }
  throw new Error('找不到 playwright。设置 WORKBENCH_PLAYWRIGHT 为 playwright 模块目录后重试。已尝试：\n'+tried.join('\n'));
}

function pythonExe(){return process.env.WORKBENCH_PYTHON||'python';}

function outputDir(name){
  const base=process.env.WORKBENCH_UI_OUTPUT_DIR;
  const dir=base?path.resolve(base,name):fs.mkdtempSync(path.join(os.tmpdir(),'mw-'+name+'-'));
  fs.mkdirSync(dir,{recursive:true});
  console.error('[browser_env] output: '+dir);
  return dir;
}

// Rarely used buttons live in "⋯" menus (same element, moved). Open the containing menu, then click.
async function menuClick(page,selector){
  const target=page.locator(selector);
  if(await target.evaluate(n=>Boolean(n.closest('.team-settings-links')))){
    await page.locator('#configure').evaluate(b=>b.click());
  }else if(await target.evaluate(n=>Boolean(n.closest('#conversationMaintenance')))){
    await page.locator('#configure').evaluate(b=>b.click());
    await page.locator('#conversationMaintenance>summary').click();
  }else await page.evaluate(s=>globalThis.MWShell?.reveal?.(s),selector);
  await target.click();
}
// "Is this action offered right now" for a button that may sit in a closed menu.
async function available(page,selector){return page.evaluate(s=>{const n=document.querySelector(s);return Boolean(n&&!n.hidden&&!n.closest('[hidden]:not(.mw-menu)'));},selector);}

module.exports={loadPlaywright,pythonExe,outputDir,menuClick,available};
