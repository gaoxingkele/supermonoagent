'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {runInNewContext}=require('node:vm');
const {webcrypto}=require('node:crypto');

const script=readFileSync(require.resolve('../src/supermonoagent/static/coordinator.js'),'utf8');
const evidence={
  evidence_id:'evidence-a',session_id:'session-a',window_id:'window-a',
  source_type:'runtime',status:'ready',provider:'codex',revision:8,
};
const provider={provider:'gemini_api',model:'gemini-synthetic'};
const scope={project:'Synthetic',provider,evidence:[evidence],revision:5};
const ready={
  request_id:'analysis-a',status:'ready',provider,finished_at:1700000000,
  result:{summary:'Synthetic <img src=secret>',limitations:['Observed metadata only'],items:[
    {evidence_status:'observed',session_id:'session-a',conclusion:'Ready',limitations:[],
      suggestion:'Verify the result',evidence_refs:['forged-evidence','evidence-a']},
  ]},
};

class Element{
  constructor(tagName){
    this.tagName=tagName;
    this.children=[];
    this.attributes={};
    this.listeners={};
    this.textContent='';
    this.hidden=false;
  }
  append(...items){for(const item of items){item.parent=this;this.children.push(item);}}
  replaceChildren(...items){this.children=[];this.append(...items);}
  remove(){this.parent.children=this.parent.children.filter(item=>item!==this);this.parent=null;}
  addEventListener(name,handler){this.listeners[name]=handler;}
  dispatch(name){this.listeners[name]?.({preventDefault(){}});}
  setAttribute(name,value){this.attributes[name]=value;}
  showModal(){}
  get value(){return this._value??this.children[0]?.value??'';}
  set value(value){this._value=value;}
  get text(){return [this.textContent,...this.children.map(child=>child.text)].join(' ');}
  all(tag){return [...(this.tagName===tag?[this]:[]),...this.children.flatMap(child=>child.all(tag))];}
  button(label){return this.all('button').find(item=>item.textContent===label);}
  get visible(){return !this.hidden&&(!this.parent||this.parent.visible);}
}

function fixture(serve){
  const requests=[],opened=[],timers=new Map();
  const source={cockpitInstallationId:'fixture-install'};
  let targets=[['session-a','window-a','generation-a','journal-a']];
  let current=true,timerId=0,botHandoffs=0;
  const body=new Element('body');
  const root={
    document:{createElement:tag=>new Element(tag),body},crypto:webcrypto,
    setTimeout:callback=>{timers.set(++timerId,callback);return timerId;},
    clearTimeout:id=>timers.delete(id),
  };
  runInNewContext(script,root);
  const api=root.SmaCoordinator;
  const open=(readOnly=false)=>api.open({
    request:(action,params)=>{
      const copy=JSON.parse(JSON.stringify(params));
      requests.push([action,copy]);
      return serve(action,copy);
    },
    current:()=>current,readOnly,scopeKey:'test-host-a',sessionLabel:()=> 'Fixture Window',
    source,targets:()=>targets,
    openSession:item=>{opened.push(item);return true;},
    openBots:()=>{botHandoffs++;},
  });
  return {api,body,requests,opened,timers,open,source,botHandoffs:()=>botHandoffs,
    catalog(next){targets=next;api.sourceChanged(source);},
    disconnect(){current=false;api.sync();},reconnect(){current=true;},
    tick(){const [id,callback]=timers.entries().next().value;timers.delete(id);callback();}};
}

const flush=()=>new Promise(resolve=>setImmediate(resolve));
const reply=(params,revision=23)=>({revision,provider,input:{
  scope_revision:revision,kind:params.kind,question:params.question||'',evidence:scope.evidence,
}});

test('old and unauthorized backends keep the feature unavailable',()=>{
  const {available}=fixture(()=>assert.fail('no RPC')).api;
  assert.equal(available({bots:1,workers:1},'legacy-install'),false);
  assert.equal(available({coordinator:true},'previous-format'),false);
  assert.equal(available({coordinator:1},''),false);
  assert.equal(available({coordinator:1},'host-install'),true);
});

test('switching providers clears approval and retains the actual provider on a pending result',async()=>{
  const deepseek={provider:'deepseek_api',model:'deepseek-synthetic'};
  const providerScope={...scope,providers:[deepseek,provider]};
  let job=null,wrongProvider=false;
  const state=fixture((action,params)=>{
    if(action==='scope')return providerScope;
    if(action==='status')return params.last_ready?null:job;
    if(action==='preview')return {...reply(params),provider:wrongProvider?provider:deepseek};
    if(action==='submit')return job={request_id:'analysis-a',status:'queued',provider:deepseek};
    assert.fail(action);
  });
  const dialog=state.open();
  await flush();
  const selector=dialog.all('select').find(item=>item.id==='coordinator-provider');
  assert.equal(selector.value,provider.provider);
  assert.equal(selector.visible,true);
  selector.value=deepseek.provider;selector.dispatch('input');
  const form=dialog.all('form')[0],confirm=dialog.button('确认并发送');
  wrongProvider=true;
  form.dispatch('submit');
  await flush();
  assert.equal(confirm.visible,false);
  wrongProvider=false;
  form.dispatch('submit');
  await flush();
  assert.match(dialog.text,/模型服务 · DeepSeek API · deepseek-synthetic/);
  assert.equal(confirm.visible,true);
  selector.value=provider.provider;selector.dispatch('input');
  confirm.dispatch('click');
  assert.equal(state.requests.filter(([action])=>action==='submit').length,0);
  selector.value=deepseek.provider;selector.dispatch('input');
  form.dispatch('submit');
  await flush();
  confirm.dispatch('click');
  await flush();
  assert.equal(state.requests.at(-1)[1].provider,deepseek.provider);
  assert.equal(state.requests.at(-1)[1].revision,23);
  selector.value=provider.provider;selector.dispatch('input');
  assert.match(dialog.text,/排队中 · DeepSeek API/);
  assert.equal(state.timers.size,1);
  job={...ready,provider:deepseek};
  state.tick();
  await flush();
  assert.equal(selector.value,provider.provider);
  assert.match(dialog.text,/分析已完成 · DeepSeek API/);
  assert.match(dialog.text,/Synthetic <img src=secret>/);
  assert.equal(state.timers.size,0);
});

test('a question must match the displayed preview before one explicit send; cancel uses its exact ID',async()=>{
  let job=null;
  const state=fixture((action,params)=>{
    if(action==='scope')return scope;
    if(action==='status')return params.last_ready?null:job;
    if(action==='preview')return reply(params);
    if(action==='submit')return job={request_id:'analysis-a',status:'queued'};
    if(action==='cancel')return job={request_id:params.request_id,status:'cancelled'};
    assert.fail(action);
  });
  const dialog=state.open();
  await flush();
  assert.deepEqual(state.requests.map(([action])=>action),['scope','status','status']);
  assert.equal(state.timers.size,0);
  const [kind]=dialog.all('select'),[question]=dialog.all('textarea');
  kind.value='question';kind.dispatch('input');question.value='  审核 <img>  ';
  dialog.all('form')[0].dispatch('submit');
  await flush();
  assert.equal(JSON.parse(dialog.all('pre')[0].textContent).question,'审核 <img>');
  assert.equal(dialog.all('img').length,0);
  assert.equal(state.requests.filter(([action])=>action==='submit').length,0);
  question.value='不同的问题';question.dispatch('input');
  dialog.button('确认并发送').dispatch('click');
  assert.equal(state.requests.filter(([action])=>action==='submit').length,0);
  dialog.all('form')[0].dispatch('submit');
  await flush();
  dialog.button('确认并发送').dispatch('click');
  dialog.button('确认并发送').dispatch('click');
  await flush();
  const [sent]=state.requests.filter(([action])=>action==='submit');
  assert.deepEqual({...sent[1],nonce:'nonce'},{kind:'question',question:'不同的问题',revision:23,nonce:'nonce'});
  assert.match(sent[1].nonce,/^[\w-]{32,64}$/);
  assert.equal(state.requests.filter(([action])=>action==='submit').length,1);
  assert.equal(state.timers.size,1);
  dialog.button('取消分析').dispatch('click');
  await flush();
  assert.deepEqual(state.requests.at(-1),['cancel',{request_id:'analysis-a'}]);
  assert.match(dialog.text,/已取消/);
  assert.equal(state.timers.size,0);
});

test('polling stops on close and reconnect reads the current status without replaying mutations',async()=>{
  let job=null,submittedNonce,loseAck;
  const state=fixture((action,params)=>{
    if(action==='scope')return scope;
    if(action==='status'){
      if(params.nonce){assert.equal(params.nonce,submittedNonce);return job;}
      if(params.request_id)return job;
      return null;
    }
    if(action==='preview')return reply(params);
    if(action==='submit'){
      submittedNonce=params.nonce;
      job={request_id:'analysis-a',status:'running'};
      return new Promise((resolve,reject)=>{
        loseAck=()=>reject(Object.assign(new Error('lost ACK'),{code:'timeout'}));
      });
    }
    assert.fail(action);
  });
  let dialog=state.open();
  await flush();
  dialog.all('form')[0].dispatch('submit');
  await flush();
  dialog.button('确认并发送').dispatch('click');
  await flush();
  state.disconnect();
  loseAck();
  await flush();
  assert.equal(state.body.children.length,0);
  assert.equal(state.timers.size,0);
  state.reconnect();
  const prior=state.requests.length;
  dialog=state.open();
  await flush();
  assert.deepEqual(state.requests.slice(prior).map(([action])=>action),['scope','status','status']);
  assert.deepEqual(state.requests[prior+1],['status',{nonce:submittedNonce}]);
  assert.equal(state.timers.size,1);
  job=ready;
  state.tick();
  await flush();
  assert.equal(state.timers.size,0);
  assert.match(dialog.text,/Synthetic <img src=secret>/);
  assert.equal(dialog.all('img').length,0);
  assert.equal(state.requests.filter(([action])=>action==='submit').length,1);
  dialog.button('关闭').dispatch('click');
});

test('a missing nonce receipt sends nothing until the same preview is explicitly approved again',async()=>{
  const state=fixture((action,params)=>{
    if(action==='scope')return scope;
    if(action==='status')return null;
    if(action==='preview')return reply(params);
    if(action==='submit')throw Object.assign(new Error('lost ACK'),{code:'timeout'});
    assert.fail(action);
  });
  const dialog=state.open();
  const sent=()=>state.requests.filter(([action])=>action==='submit');
  await flush();
  dialog.all('form')[0].dispatch('submit');
  await flush();
  dialog.button('确认并发送').dispatch('click');
  await flush();
  assert.equal(sent().length,1);
  assert.match(dialog.text,/未查到此次发送回执/);
  assert.deepEqual(state.requests.at(-2),['status',{nonce:sent()[0][1].nonce}]);
  dialog.button('刷新').dispatch('click');
  dialog.all('form')[0].dispatch('submit');
  await flush();
  assert.equal(sent().length,1);
  dialog.all('form')[0].dispatch('submit');
  await flush();
  dialog.button('确认并发送').dispatch('click');
  await flush();
  assert.deepEqual(sent(),[sent()[0],sent()[0]]);
});

test('the Android view reads the last verified result on failure and rechecks evidence before opening',async()=>{
  let currentScope=scope;
  const failed={request_id:'failed-a',status:'failed',error:'rate_limited'};
  const state=fixture((action,params)=>{
    if(action==='scope')return currentScope;
    assert.equal(action,'status');
    return params.last_ready?ready:failed;
  });
  const dialog=state.open(true);
  await flush();
  assert.match(dialog.text,/请求已达限额/);
  assert.match(dialog.text,/上次成功分析/);
  assert.match(dialog.text,/Synthetic <img src=secret>/);
  assert.equal(dialog.button('预览发送内容').visible,false);
  assert.equal(dialog.button('确认并发送').visible,false);
  assert.equal(dialog.button('取消分析').visible,false);
  dialog.all('form')[0].dispatch('submit');
  dialog.button('确认并发送').dispatch('click');
  assert.equal(state.requests.length,3);
  assert.equal(dialog.all('button').filter(item=>item.textContent==='打开 Fixture Window').length,2);
  currentScope={...scope,revision:6,evidence:[{...evidence,evidence_id:'new-generation'}]};
  dialog.button('打开 Fixture Window').dispatch('click');
  await flush();
  assert.deepEqual(state.opened,[]);
  assert.match(dialog.text,/窗口已变化/);
  currentScope=scope;
  dialog.button('打开 Fixture Window').dispatch('click');
  await flush();
  assert.deepEqual(state.opened,[evidence]);
  assert.equal(state.body.children.length,0);
});

test('the worker handoff opens only the separately approved Bot flow',async()=>{
  const state=fixture(action=>action==='scope'?scope:ready);
  const dialog=state.open();
  await flush();
  dialog.button('打开 Bot 与 Worker').dispatch('click');
  assert.equal(state.botHandoffs(),1);
  assert.deepEqual(state.requests.map(([action])=>action),['scope','status']);
  assert.equal(state.body.children.length,0);
});

test('authoritative runtime and catalog changes invalidate an open result without idle RPCs',async()=>{
  let observedScope=scope,job=ready;
  const state=fixture((action,params)=>{
    if(action==='scope')return observedScope;
    assert.equal(action,'status');
    return params.last_ready?null:job;
  });
  const dialog=state.open();
  await flush();
  assert.equal(state.timers.size,0);
  assert.match(dialog.text,/Synthetic <img src=secret>/);
  const event={session_id:evidence.session_id,window_id:evidence.window_id,journal_id:'journal-a',
    process_generation:'generation-a',runtime_epoch:'epoch-a',
    host_installation_id:state.source.cockpitInstallationId,revision:9};
  state.api.sourceChanged({cockpitInstallationId:'wrong-host'},event);
  state.api.sourceChanged(state.source,{...event,process_generation:'wrong-generation'});
  state.api.sourceChanged(state.source,{...event,revision:evidence.revision});
  assert.equal(state.timers.size,0);
  state.api.sourceChanged(state.source,event);
  state.api.sourceChanged(state.source,event);
  state.api.sourceChanged(state.source,{...event,revision:10});
  assert.doesNotMatch(dialog.text,/Synthetic <img src=secret>/);
  assert.match(dialog.text,/正在核对分析证据/);
  assert.equal(state.timers.size,1);
  observedScope={...scope,revision:6,evidence:[{...evidence,revision:10}]};
  job={...ready,status:'stale',result:null};
  state.tick();
  await flush();
  assert.match(dialog.text,/分析已过期/);
  assert.deepEqual(state.requests.map(([action])=>action),['scope','status','scope','status','status']);
  assert.equal(state.timers.size,0);
  state.catalog([['session-a','window-a','generation-a','journal-a']]);
  assert.equal(state.timers.size,0);
  state.catalog([['session-a','window-a','generation-b','journal-b']]);
  assert.equal(state.timers.size,1);
  dialog.button('关闭').dispatch('click');
  assert.equal(state.timers.size,0);
  state.catalog([]);
  assert.equal(state.requests.length,5);
});

