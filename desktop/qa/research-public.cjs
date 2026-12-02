'use strict';
// Read public source only. Never execute third-party code or attach any account.
const fs=require('node:fs'),path=require('node:path');
const directory=path.resolve(__dirname,'../dist/acceptance-20261112/research');
fs.mkdirSync(directory,{recursive:true});
const projects=[
  {repo:'NanmiCoder/MediaCrawler',files:['config/base_config.py','media_platform/douyin/core.py','README.md']},
  {repo:'apify/crawlee',files:['packages/basic-crawler/src/internals/basic-crawler.ts','packages/browser-crawler/src/internals/browser-crawler.ts','packages/core/src/session_pool/session.ts']},
  {repo:'scrapy/scrapy',files:['scrapy/extensions/throttle.py','docs/topics/autothrottle.rst']},
];
async function read(url){
  const response=await fetch(url,{headers:{'User-Agent':'OfferDesktop-source-review','Accept':'application/vnd.github+json'},signal:AbortSignal.timeout(30000)});
  if(!response.ok)throw Error(`HTTP ${response.status}: ${url}`);
  return response.text();
}
async function review(project){
  const commits=JSON.parse(await read(`https://api.github.com/repos/${project.repo}/commits?per_page=1`));
  const commit=commits[0];if(!/^[a-f0-9]{40}$/.test(commit?.sha))throw Error('Invalid commit identity');
  const files=await Promise.allSettled(project.files.map(async file=>{
    const payload=JSON.parse(await read(`https://api.github.com/repos/${project.repo}/contents/${file}?ref=${commit.sha}`));
    if(payload.encoding!=='base64'||typeof payload.content!=='string')throw Error('Unsupported source response');
    const source=Buffer.from(payload.content,'base64').toString('utf8');
    const name=project.repo.replaceAll('/','--')+'--'+file.replaceAll('/','--');
    fs.writeFileSync(path.join(directory,name),source);
    return {path:file,local_file:name,lines:source.split('\n').length,url:`https://github.com/${project.repo}/blob/${commit.sha}/${file}`};
  }));
  return {repo:project.repo,sha:commit.sha,date:commit.commit.committer.date,files:files.map(r=>r.status==='fulfilled'?r.value:{error:String(r.reason)})};
}
Promise.allSettled(projects.map(review)).then(results=>{
  const report={retrieved_at:new Date().toISOString(),read_only:true,projects:results.map((r,i)=>r.status==='fulfilled'?r.value:{repo:projects[i].repo,error:String(r.reason)})};
  fs.writeFileSync(path.join(directory,'sources.json'),JSON.stringify(report,null,2));
  console.log(JSON.stringify(report,null,2));
}).catch(error=>{console.error(error.message);process.exitCode=1;});
