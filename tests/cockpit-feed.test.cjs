'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {runInNewContext}=require('node:vm');
const {orderedMessages,selectTarget}=require('../src/supermonoagent/static/cockpit-feed.js');
const script=readFileSync(require.resolve('../src/supermonoagent/static/cockpit-feed.js'),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const target={window_id:'window-a',session_id:'session-a',generation:'generation-a'};
const message={...target,id:'message-a',kind:'final',machine:'Fixture PC',window:'Fixture CLI',
  endpoint:'wss://relay.example/ws',room:'fixture-room',host_installation_id:'host-a',
  event_id:'event-one',seq:1,journal_id:'journal-a',text:'Known <img src=never> text',read:false};
const connected={endpoint:message.endpoint,room:message.room,installation:'host-a',targets:[target]};
const deepseek={provider:'deepseek_api',model:'DeepSeek Fixture'};
const kimi={provider:'kimi_api',model:'Kimi Fixture'};

class Element{
  constructor(tag){
    this.tagName=tag;this.textContent='';this.children=[];this.listeners={};this.attributes={};
    this.hidden=false;this.scrollHeight=this.scrollTop=this.clientHeight=0;
  }
  append(...entries){
    for(const item of entries){item.remove();item.parentNode=this;this.children.push(item);}
  }
  before(item){
    const parent=this.parentNode;
    item.remove();item.parentNode=parent;
    parent.children.splice(parent.children.indexOf(this),0,item);
  }
  remove(){
    if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(child=>child!==this);
    this.parentNode=null;
  }
  replaceChildren(...entries){while(this.children.length)this.children[0].remove();this.append(...entries);}
  setAttribute(key,value){this.attributes[key]=value;}
  toggleAttribute(key,set){if(set)this.attributes[key]='';else delete this.attributes[key];}
  addEventListener(name,callback){this.listeners[name]=callback;}
  dispatch(name){return this.listeners[name]?.();}
  get value(){return this._value??this.children[0]?.value??'';}
  set value(value){this._value=value;}
  get text(){return [this.textContent,...this.children.map(el=>el.text)].join(' ');}
  all(tag){return [...(this.tagName===tag?[this]:[]),...this.children.flatMap(el=>el.all(tag))];}
  button(label){return this.all('button').find(el=>el.textContent===label);}
}

function fixture({enabled=true,native=true,automatic=false,inspect=false,automaticSources=null,
  initiallyOpen=false,waitForTarget,bindRecording,writeClipboard,targets=connected.targets,enrollment=false,allowAnyTarget=false}={}){
  const requests=[],opened=[],recordings=[],copied=[];
  const head=new Element('head'),main=new Element('main'),menu=new Element('nav');
  const stage=new Element('section'),toolbar=new Element('div'),footer=new Element('footer'),composer=new Element('div');
  main.append(toolbar,stage,composer,footer);
  const docEvents=new Map();
  const doc={head,createElement:tag=>new Element(tag),getElementById:()=>null,
    addEventListener:(event,callback)=>docEvents.set(event,callback)};
  const timers=new Map();
  let tick=0,allowed=true,fitCount=0;
  let snapshot={enabled,messages:[message],sources:[],providers:[deepseek,kimi]};
  let report={ok:true,sources:[]};
  const api={
    async cockpit_feed_snapshot(){
      requests.push(['snapshot']);
      return snapshot;
    },
    async cockpit_feed_read(params){requests.push(['read',{...params}]);return {ok:true};},
    async cockpit_feed_suggest(params){
      requests.push(['suggest',{...params}]);
      if(params.approve)return {ok:true,suggestion:'  exact suggestion\r\nsecond line  '};
      return {ok:true,revision:812,provider:deepseek,preview:'Authorized source prompt <img>'};
    },
  };
  let confirmed=true;
  if(enrollment){
    const known={source_id:'baseline',endpoint:'wss://base.example:443/',room:'known',status:'connected'};
    snapshot={...snapshot,source_enrollment:1,sources:[known],enrolled_sources:[]};
    api.cockpit_feed_enroll_source=async values=>{
      requests.push(['enroll',{...values}]);
      snapshot={...snapshot,enrolled_sources:[{source_id:'enrolled',machine:'Lab PC',endpoint:values.endpoint,room:values.room,status:'offline'}]};
      return {ok:true};
    };
    api.cockpit_feed_remove_source=async values=>{
      requests.push(['remove',{...values}]);
      snapshot={...snapshot,enrolled_sources:[]};
      return {ok:true};
    };
  }
  if(inspect)api.cockpit_feed_inspect=async(...args)=>{requests.push(['inspect',...args]);return report;};
  if(automatic){
    snapshot.automatic={enabled:false,provider:null};
    if(automaticSources){
      snapshot.automatic_scoping=1;
      snapshot.sources=automaticSources.map(source_id=>({source_id,status:'connected'}));
    }
    api.cockpit_feed_set_automatic=async params=>{
      requests.push(['automatic',{...params,...(params.sources?{sources:Array.from(params.sources)}:{})}]);
      const automatic=params.enabled?{enabled:true,provider:params.provider,model:params.model}:{enabled:false,provider:null};
      if(params.sources)automatic.sources=[...params.sources];
      snapshot={...snapshot,automatic};
      return {ok:true,automatic};
    };
  }
  const root={
    document:doc,AbortController,URL,confirm:()=>confirmed,addEventListener(){},setTimeout:callback=>{timers.set(++tick,callback);return tick;},
    clearTimeout:id=>timers.delete(id),
    smaWorkspace:{cockpitFeed:{
      initiallyOpen,
      target:item=>allowed&&(allowAnyTarget||selectTarget(item,[{...connected,targets}])),
      waitForTarget,
      openTarget:item=>{opened.push(item.id);return allowed;},
      bindTarget:bindRecording||(async item=>{recordings.push(item);return allowed;}),
      copy:async text=>{copied.push(text);await writeClipboard?.(text);},
      fit:()=>fitCount++,
    }},
    pywebview:native?{api}:undefined,
  };
  doc.getElementById=id=>({'stage':stage,'app-menu':menu})[id];
  runInNewContext(script,root);
  return {main,stage,toolbar,composer,footer,menu,requests,opened,recordings,copied,timers,
    fitCount:()=>fitCount,allow:value=>{allowed=value;},root,api,documentEvent:name=>docEvents.get(name)?.(),
    confirm:value=>{confirmed=value;},
    snapshot:value=>{snapshot=value;},
    inspection:value=>{report=value;},
    tick(){const [id,callback]=timers.entries().next().value;timers.delete(id);callback();}};
}

test('source details identify incompatible computers and clear on authorization loss',async()=>{
  const state=fixture({initiallyOpen:true});
  const old={source_id:'old-relay-host',room:'Archive PC',status:'unsupported',endpoint:'wss://fixture.invalid/ws'};
  const ready={source_id:'local-source',machine:'Work PC',status:'connected'};
  await flush();
  state.snapshot({enabled:true,messages:[message],sources:[old,ready],providers:[]});
  state.tick();
  await flush();
  const [dock]=state.main.all('aside');
  await dock.button('设置').dispatch('click');
  const details=dock.all('details').find(node=>node.all('ul').some(list=>list.attributes['aria-label']==='群聊来源状态'));
  assert.equal(details.hidden,false);
  assert.equal(details.all('summary')[0].textContent,'旧版后台 1 · 已接入 1');
  assert.match(details.text,/Archive PC · 旧版后台，需升级这台电脑的后台才能收取最终回复。/u);
  assert.match(details.text,/Work PC · 已接入/u);
  assert.doesNotMatch(details.text,/fixture\.invalid/u);
  assert.match(dock.text,/Known <img/u);

  state.snapshot({error:'permission_denied'});
  state.tick();
  await flush();
  assert.equal(details.hidden,true);
  assert.doesNotMatch(dock.text,/Archive PC|Work PC|Known <img/u);
});

test('unread count covers older pages and the unread view can return to the full timeline',async()=>{
  const state=fixture({initiallyOpen:true});
  const older={...message,id:'older-unread',event_id:'older-event',timestamp:1,text:'Older unread fixture'};
  const oldest={...older,id:'oldest-unread',event_id:'oldest-event',text:'Oldest unread fixture'};
  const seen={...message,id:'read',event_id:'seen-event',text:'Already read fixture',read:true};
  state.snapshot({enabled:true,messages:[message,seen],unread_count:42,providers:[],history_epoch:'scope'});
  state.api.cockpit_feed_history=async params=>{
    state.requests.push(['history',{...params}]);
    return params.before===null?
      {ok:true,messages:[older],history_epoch:'scope',history_before:'unread-cursor'}:
      {ok:true,messages:[oldest],history_epoch:'scope',history_before:null};
  };
  await flush();
  const [dock]=state.main.all('aside');
  await dock.button('42 未读').dispatch('click');
  await flush();
  assert.match(dock.text,/Older unread fixture/u);
  assert.doesNotMatch(dock.text,/Already read fixture/u);
  assert.equal(state.requests.filter(([action])=>action==='read').length,0);
  await dock.button('查看较早未读').dispatch('click');
  await flush();
  assert.match(dock.text,/Oldest unread fixture/u);
  assert.deepEqual(state.requests.filter(([action])=>action==='history'),[
    ['history',{before:null,epoch:'scope',unread:true}],
    ['history',{before:'unread-cursor',epoch:'scope',unread:true}],
  ]);
  await dock.button('显示全部').dispatch('click');
  assert.match(dock.text,/Already read fixture/u);
  assert.equal(dock.button('42 未读').attributes['aria-pressed'],'false');
});

test('automatic progress and failure are visible and retry still needs confirmation',async()=>{
  const state=fixture({initiallyOpen:true});
  const suggest=state.api.cockpit_feed_suggest;
  state.api.cockpit_feed_suggest=async params=>{
    const response=await suggest(params);
    return params.approve?response:{...response,attempt:'fixture-retry'};
  };
  const snapshot={enabled:true,sources:[],providers:[deepseek]};
  state.snapshot({...snapshot,messages:[{...message,auto_suggestion:'running'}]});
  await flush();
  const [dock]=state.main.all('aside');
  assert.match(dock.text,/正在生成自动建议/);
  assert.equal(dock.button('生成建议'),undefined);
  state.snapshot({...snapshot,messages:[{...message,auto_suggestion:'interrupted'}]});
  state.tick();await flush();
  assert.match(dock.text,/自动建议已中断/);
  state.snapshot({...snapshot,messages:[{...message,auto_suggestion:'failed'}]});
  state.tick();await flush();
  assert.match(dock.text,/自动建议失败/);
  dock.button('重新生成建议').dispatch('click');await flush();
  assert.ok(dock.button('确认发送给模型'));
  assert.equal(state.requests.filter(([kind,params])=>kind==='suggest'&&params.approve).length,0);
  dock.button('确认发送给模型').dispatch('click');await flush();
  assert.deepEqual(state.requests.filter(([kind,params])=>kind==='suggest'&&params.approve).map(([,params])=>params),
    [{id:message.id,provider:deepseek.provider,approve:true,revision:812,attempt:'fixture-retry'}]);
  assert.ok(dock.button('复制建议并打开窗口'));
});

test('only new authorized routes can be enrolled and offline enrollment is removable from settings',async()=>{
  const state=fixture({enrollment:true});
  await flush();
  const feed=state.root.SmaCockpitFeed;
  const info={endpoint:'wss://other.example/ws',room:'other',token:'fixture-token',installation:'fixture-installation'};
  assert.equal(feed.sourceEnrollment('wss://base.example/ws','known').kind,'baseline');
  assert.equal(feed.sourceEnrollment(info.endpoint,info.room).kind,'available');
  assert.equal(feed.enrollSource({...info,endpoint:'wss://base.example/ws',room:'known'},()=>true),null);
  assert.equal(await feed.enrollSource(info,()=>false),null);
  assert.equal(state.requests.filter(([kind])=>kind==='enroll').length,0);
  assert.equal((await feed.enrollSource(info,()=>true)).ok,true);
  await flush();
  assert.equal(feed.sourceEnrollment(info.endpoint,info.room).source_id,'enrolled');
  assert.equal(feed.enrollSource(info,()=>true),null);
  state.menu.button('终端群聊').dispatch('click');await flush();
  const [dock]=state.main.all('aside');
  dock.button('设置').dispatch('click');
  const stop=dock.all('button').find(button=>button.attributes['aria-label']==='停止监听 Lab PC');
  assert.ok(stop);
  assert.match(dock.text,/Lab PC · 离线/);
  state.confirm(false);stop.dispatch('click');await flush();
  assert.equal(state.requests.filter(([kind])=>kind==='remove').length,0);
  state.confirm(true);stop.dispatch('click');await flush();
  assert.deepEqual(state.requests.filter(([kind])=>kind==='remove'),[['remove',{source_id:'enrolled'}]]);
  assert.equal(feed.sourceEnrollment(info.endpoint,info.room).kind,'available');
  assert.doesNotMatch(dock.text,/fixture-token/);
});

test('authorized target selection uses route, generation and strong installation for a local mirror',()=>{
  assert.equal(selectTarget(message,[connected]),connected);
  for(const patch of [{room:'elsewhere'},{generation:'later'},{session_id:'other'},
    {window_id:'other'},{host_installation_id:'different'},{endpoint:'wss://wrong.example/ws'}]){
    assert.equal(selectTarget({...message,...patch},[connected]),null);
  }
  const alias={...connected,endpoint:'ws://127.0.0.1:6769/ws',room:'',localAlias:true};
  assert.equal(selectTarget(message,[alias]),alias);
  assert.equal(selectTarget({...message,host_installation_id:''},[alias]),null);
  assert.equal(selectTarget({...message,generation:'wrong'},[alias]),null);
  assert.equal(selectTarget(message,[alias,connected]),connected);
});

test('one click waits for a configured target and marks read only after opening it',async()=>{
  let resolveTarget;
  const state=fixture({initiallyOpen:true,waitForTarget:(item, signal)=>{
    assert.equal(item.id,message.id);
    assert.equal(signal.aborted,false);
    return new Promise(resolve=>{resolveTarget=resolve;});
  }});
  state.allow(false);await flush();
  const [dock]=state.main.all('aside');
  const jump=dock.all('button').find(item=>item.className==='cockpit-feed-message');
  jump.dispatch('click');await flush();
  assert.match(dock.text,/正在等待目标窗口连接/);
  assert.deepEqual(state.opened,[]);
  assert.deepEqual(state.requests.filter(([kind])=>kind==='read'),[]);
  state.allow(true);resolveTarget(true);await flush();
  assert.deepEqual(state.opened,[message.id]);
  assert.deepEqual(state.requests.filter(([kind])=>kind==='read'),[['read',{id:message.id}]]);
});

test('interacting elsewhere cancels a pending navigation before an alternate connects',async()=>{
  let resolveTarget,request;
  const state=fixture({initiallyOpen:true,waitForTarget:(item,signal)=>{
    request=signal;
    return new Promise(resolve=>{resolveTarget=resolve;});
  }});
  state.allow(false);await flush();
  const [dock]=state.main.all('aside');
  dock.all('button').find(item=>item.className==='cockpit-feed-message').dispatch('click');await flush();
  state.documentEvent('pointerdown');
  assert.equal(request.aborted,true);
  state.allow(true);resolveTarget(true);await flush();
  assert.deepEqual(state.opened,[]);
  assert.deepEqual(state.requests.filter(([kind])=>kind==='read'),[]);
  assert.doesNotMatch(dock.text,/正在等待目标窗口连接/);
});

test('a slow clipboard write cannot switch away from a more recently selected window',async()=>{
  let finishCopy;
  const otherTarget={window_id:'window-b',session_id:'session-b',generation:'generation-b'};
  const other={...message,...otherTarget,id:'message-b',event_id:'event-two',seq:2,text:'Second terminal result'};
  const advice='Copy this advice verbatim.';
  const state=fixture({initiallyOpen:true,targets:[target,otherTarget],
    writeClipboard:()=>new Promise(resolve=>{finishCopy=resolve;})});
  state.snapshot({enabled:true,messages:[{...message,suggestion:{text:advice}},other],sources:[],providers:[]});
  await flush();
  const [dock]=state.main.all('aside');
  dock.button('复制建议并打开窗口').dispatch('click');await flush();
  assert.deepEqual(state.copied,[advice]);
  assert.deepEqual(state.opened,[]);
  dock.all('button').find(item=>item.className==='cockpit-feed-message'&&item.text.includes(other.text)).dispatch('click');
  await flush();
  assert.deepEqual(state.opened,[other.id]);
  finishCopy();await flush();
  assert.deepEqual(state.opened,[other.id]);
  assert.deepEqual(state.requests.filter(([kind])=>kind==='read'),[['read',{id:other.id}]]);
});

test('a rejected clipboard write still opens the exact window and saves read',async()=>{
  const advice='Copy failure fixture with selectable text.';
  const state=fixture({initiallyOpen:true,writeClipboard:async()=>{throw Error('clipboard_unavailable');}});
  state.snapshot({enabled:true,messages:[{...message,suggestion:{text:advice}}],sources:[],providers:[]});
  await flush();
  const [dock]=state.main.all('aside');
  await dock.button('复制建议并打开窗口').dispatch('click');
  await flush();
  assert.deepEqual(state.copied,[advice]);
  assert.deepEqual(state.opened,[message.id]);
  assert.deepEqual(state.requests.filter(([action])=>action==='read'),[['read',{id:message.id}]]);
  assert.match(dock.text,/已打开目标窗口。复制未成功/u);
  assert.doesNotMatch(dock.text,/建议已复制/u);
  assert.match(dock.text,/Copy failure fixture with selectable text/u);
});

test('recording source inspection is optional and opens an exact window with no read or input side effects',async()=>{
  const legacy=fixture();
  await flush();
  legacy.menu.button('终端群聊').dispatch('click');
  await flush();
  const legacyPanel=legacy.main.all('section').find(item=>item.id==='cockpit-feed-inspection');
  assert.equal(legacyPanel.hidden,true);
  legacyPanel.button('检查记录源').dispatch('click');
  assert.equal(legacy.requests.filter(([action])=>action==='inspect').length,0);

  const state=fixture({inspect:true});
  await flush();
  state.menu.button('终端群聊').dispatch('click');
  await flush();
  const panel=state.main.all('section').find(item=>item.id==='cockpit-feed-inspection');
  const inspect=panel.button('检查记录源');
  assert.equal(panel.hidden,false);
  assert.equal(inspect.attributes['aria-expanded'],'false');
  state.tick();
  await flush();
  assert.equal(state.requests.filter(([action])=>action==='inspect').length,0);
  state.inspection({ok:true,sources:[
    {source_id:'primary',endpoint:message.endpoint,room:message.room,status:'connected',live_count:4,windows:[
      {...target,id:'window-proof',machine:message.machine,window:message.window,state:'bound',provider:'codex'},
      {...target,session_id:'new-window',journal_id:'new-journal',machine:message.machine,window:'New CLI',state:'unbound'},
      {...target,journal_id:message.journal_id,machine:message.machine,window:'Bindable CLI',state:'unbound'},
      {...target,session_id:'unknown-window',machine:message.machine,window:'Uncertain CLI',state:'unverified'},
      {...target,journal_id:message.journal_id,machine:message.machine,window:'Interrupted CLI',state:'capture_gap'},
    ]},
    {source_id:'older',status:'unsupported',live_count:0,windows:[]},
    {source_id:'slow',status:'timeout',live_count:0,windows:[]},
  ]});
  inspect.dispatch('click');
  inspect.dispatch('click');
  await flush();
  assert.deepEqual(state.requests.filter(([action])=>action==='inspect'),[['inspect']]);
  assert.equal(inspect.attributes['aria-expanded'],'true');
  assert.match(panel.text,/仅检查本机已配置、已授权的记录来源/);
  assert.match(panel.text,/primary · 已接入 · 4 个运行中会话/);
  assert.match(panel.text,/older · 旧版后台/);
  assert.match(panel.text,/slow · 检查超时/);
  assert.match(panel.text,/New CLI · 尚未绑定记录/);
  assert.match(panel.text,/Uncertain CLI · 记录待核实/);
  const unknown=panel.button('Fixture PC · New CLI · 尚未绑定记录');
  unknown.dispatch('click');
  assert.match(panel.text,/对应窗口暂时不可用/);
  assert.deepEqual(state.opened,[]);
  panel.button('Fixture PC · Fixture CLI · 已核实绑定 · codex').dispatch('click');
  assert.deepEqual(state.opened,['window-proof']);
  assert.match(panel.text,/已打开对应窗口/);
  const chooser=label=>panel.all('button').find(item=>item.attributes['aria-label']===label);
  await chooser('为 New CLI 选择记录源').dispatch('click');
  assert.deepEqual(state.recordings,[]);
  await chooser('为 Bindable CLI 选择记录源').dispatch('click');
  assert.equal(state.recordings[0].session_id,target.session_id);
  assert.equal(state.recordings[0].journal_id,message.journal_id);
  assert.match(panel.text,/已打开记录源选择/);
  assert.match(panel.text,/Interrupted CLI · 记录有缺口/);
  await chooser('为 Interrupted CLI 新建可采集会话').dispatch('click');
  assert.equal(state.recordings[1].state,'capture_gap');
  assert.equal(state.recordings[1].journal_id,message.journal_id);
  assert.match(panel.text,/已打开新建对话记录模式/);
  assert.equal(chooser('为 Interrupted CLI 选择记录源'),undefined);
  assert.equal(chooser('为 Fixture CLI 选择记录源'),undefined);
  assert.deepEqual(state.copied,[]);
  assert.deepEqual(state.requests.filter(([action])=>['read','automatic','suggest'].includes(action)),[]);
  panel.button('收起检查').dispatch('click');
  assert.equal(inspect.attributes['aria-expanded'],'false');
  state.inspection({ok:false,error:'timeout'});
  inspect.dispatch('click');
  await flush();
  assert.match(panel.text,/检查记录源超时/);
});

const inspectionSources=[{source_id:'primary',endpoint:message.endpoint,room:message.room,status:'connected',live_count:2,windows:[
  {...target,id:'inspection-window',journal_id:message.journal_id,machine:message.machine,window:'Inspected CLI',state:'unbound'},
  {...target,id:'inspection-gap',journal_id:message.journal_id,machine:message.machine,window:'Gap CLI',state:'capture_gap'},
]}];

async function pendingInspection({bindRecording}={}){
  let resolve;
  const waits=[];
  const state=fixture({inspect:true,initiallyOpen:true,bindRecording,waitForTarget:(item,signal)=>{
    waits.push({item,signal});
    return new Promise(done=>{resolve=done;});
  }});
  state.snapshot({enabled:true,history_epoch:'inspection-scope',messages:[message],sources:[],providers:[]});
  state.inspection({ok:true,sources:inspectionSources});
  await flush();
  const panel=state.main.all('section').find(item=>item.id==='cockpit-feed-inspection');
  panel.button('检查记录源').dispatch('click');
  await flush();
  state.allow(false);
  return {state,panel,waits,finish:(ready,available=ready)=>{state.allow(available);resolve(ready);}};
}

for(const [text,recordState,result] of [
  ['Fixture PC · Inspected CLI · 尚未绑定记录',null,'已打开对应窗口'],
  ['为 Inspected CLI 选择记录源','unbound','已打开记录源选择'],
  ['为 Gap CLI 新建可采集会话','capture_gap','已打开新建对话记录模式'],
]){
  test('inspection waits for a known target before opening '+text,async()=>{
    const {state,panel,waits,finish}=await pendingInspection();
    const button=panel.all('button').find(item=>item.textContent===text||item.attributes['aria-label']===text);
    const action=button.dispatch('click');
    assert.equal(waits.length,1);
    assert.match(panel.text,/正在等待目标窗口连接/);
    assert.equal(waits[0].item.session_id,target.session_id);
    assert.equal(waits[0].item.endpoint,message.endpoint);
    assert.equal(waits[0].item.room,message.room);
    assert.deepEqual(state.opened,[]);
    assert.deepEqual(state.recordings,[]);
    finish(true);
    await action;
    assert.match(panel.text,new RegExp(result));
    assert.deepEqual(state.opened,recordState?[]:['inspection-window']);
    assert.deepEqual(state.recordings.map(item=>item.state),recordState?[recordState]:[]);
    assert.deepEqual(state.requests.filter(([action])=>!['snapshot','inspect'].includes(action)),[]);
  });
}

for(const cancel of ['newer interaction','panel closes','dock closes','inspection refreshed','authority changes','permission revoked','bridge replaced']){
  test('inspection target does not open after '+cancel,async()=>{
    const {state,panel,waits,finish}=await pendingInspection();
    const action=panel.all('button').find(item=>item.attributes['aria-label']==='为 Inspected CLI 选择记录源').dispatch('click');
    assert.equal(waits.length,1);
    if(cancel==='newer interaction')state.documentEvent('pointerdown');
    if(cancel==='panel closes')panel.button('收起检查').dispatch('click');
    if(cancel==='dock closes')state.menu.button('终端群聊').dispatch('click');
    if(cancel==='inspection refreshed')panel.button('检查记录源').dispatch('click');
    if(cancel==='authority changes'){
      state.snapshot({enabled:true,history_epoch:'different-scope',messages:[],sources:[],providers:[]});
      await state.root.SmaCockpitFeed.refresh();
    }
    if(cancel==='permission revoked'){
      state.snapshot({ok:false,error:'permission_denied'});
      await state.root.SmaCockpitFeed.refresh();
    }
    if(cancel==='bridge replaced'){
      state.root.pywebview.api={...state.api};
      await state.root.SmaCockpitFeed.refresh();
    }
    assert.equal(waits[0].signal.aborted,true);
    finish(true);
    await action;
    assert.deepEqual(state.opened,[]);
    assert.deepEqual(state.recordings,[]);
    assert.doesNotMatch(panel.text,/已打开记录源选择/);
    assert.deepEqual(state.requests.filter(([action])=>!['snapshot','inspect'].includes(action)),[]);
  });
}

test('inspection refuses a replacement target after the original connection wait fails',async()=>{
  const {state,panel,waits,finish}=await pendingInspection();
  const action=panel.button('Fixture PC · Inspected CLI · 尚未绑定记录').dispatch('click');
  assert.equal(waits.length,1);
  finish(false,true);
  await action;
  assert.match(panel.text,/对应窗口暂时不可用/);
  assert.deepEqual(state.opened,[]);
  assert.deepEqual(state.recordings,[]);
});

test('a delayed binding lookup loses its pre-dialog permission when inspection closes',async()=>{
  let current,resolve;
  const {state,panel,finish}=await pendingInspection({bindRecording:(item,isCurrent)=>{
    assert.equal(item.journal_id,message.journal_id);
    current=isCurrent;
    return new Promise(done=>{resolve=()=>done(current());});
  }});
  const action=panel.all('button').find(item=>item.attributes['aria-label']==='为 Inspected CLI 选择记录源').dispatch('click');
  finish(true);
  await flush();
  assert.equal(current(),true);
  assert.match(panel.text,/正在读取可选记录源/);
  panel.button('收起检查').dispatch('click');
  assert.equal(current(),false);
  resolve();
  await action;
  assert.doesNotMatch(panel.text,/已打开记录源选择/);
  assert.deepEqual(state.requests.filter(([action])=>!['snapshot','inspect'].includes(action)),[]);
});

test('automatic advice is off until a disclosed provider is confirmed and changes independently of manual advice',async()=>{
  const state=fixture({automatic:true});
  await flush();
  state.menu.button('终端群聊').dispatch('click');
  await flush();
  const [dock]=state.main.all('aside');
  const panel=dock.all('section').find(element=>element.id==='cockpit-feed-automatic');
  const [models]=dock.all('select');
  const settings=()=>state.requests.filter(([action])=>action==='automatic');
  assert.equal(panel.hidden,false);
  assert.match(panel.text,/自动建议已关闭/);
  models.value=kimi.provider;models.dispatch('change');
  assert.deepEqual(settings(),[]);
  panel.button('启用自动建议').dispatch('click');
  assert.match(panel.text,/已配置且已授权来源中，新收的确认回复节选将发送至 Kimi/);
  assert.match(panel.text,/可能产生 API 调用费用/);
  assert.deepEqual(settings(),[]);
  models.value=deepseek.provider;models.dispatch('change');
  panel.button('确认启用自动建议').dispatch('click');
  assert.deepEqual(settings(),[]);
  panel.button('启用自动建议').dispatch('click');
  panel.button('确认启用自动建议').dispatch('click');
  await flush();
  assert.deepEqual(settings(),[['automatic',{enabled:true,provider:deepseek.provider,model:deepseek.model,confirmed:true}]]);
  assert.match(panel.text,/自动建议已开启 · DeepSeek/);
  models.value=kimi.provider;models.dispatch('change');
  assert.match(panel.text,/自动建议已开启 · DeepSeek/);
  assert.equal(settings().length,1);
  panel.button('更换自动建议模型').dispatch('click');
  assert.equal(settings().length,1);
  panel.button('确认更换自动建议模型').dispatch('click');
  await flush();
  assert.deepEqual(settings().at(-1),['automatic',{enabled:true,provider:kimi.provider,model:kimi.model,confirmed:true}]);
  assert.match(panel.text,/自动建议已开启 · Kimi/);
  panel.button('关闭自动建议').dispatch('click');
  await flush();
  assert.deepEqual(settings().at(-1),['automatic',{enabled:false}]);
  assert.match(panel.text,/自动建议已关闭/);
  assert.equal(state.requests.filter(([action])=>action==='suggest').length,0);
});

test('automatic advice hides on old bridges and recovers backend state without replaying changes',async()=>{
  const legacy=fixture();
  await flush();
  legacy.menu.button('终端群聊').dispatch('click');
  await flush();
  assert.equal(legacy.main.all('section').find(item=>item.id==='cockpit-feed-automatic').hidden,true);

  const state=fixture({automatic:true});
  await flush();
  state.menu.button('终端群聊').dispatch('click');
  await flush();
  const panel=state.main.all('section').find(item=>item.id==='cockpit-feed-automatic');
  const commit=state.api.cockpit_feed_set_automatic;
  state.api.cockpit_feed_set_automatic=async params=>{await commit(params);throw Error('lost ACK');};
  panel.button('启用自动建议').dispatch('click');
  panel.button('确认启用自动建议').dispatch('click');
  await flush();
  assert.match(panel.text,/自动建议已开启 · DeepSeek/);
  assert.equal(state.requests.filter(([action])=>action==='automatic').length,1);
  state.snapshot({ok:false,error:'unavailable'});
  state.tick();
  await flush();
  assert.match(panel.text,/自动建议已开启 · DeepSeek/);
  state.snapshot({enabled:true,messages:[message],sources:[],providers:[deepseek,kimi],
    automatic:{enabled:false,provider:null}});
  state.tick();
  await flush();
  assert.match(panel.text,/自动建议已关闭/);
  assert.equal(state.requests.filter(([action])=>action==='automatic').length,1);
});

test('scoped automatic advice needs checked sources and can change scope without changing model',async()=>{
  const state=fixture({automatic:true,automaticSources:['remote','deepseek-pilot']});
  await flush();
  state.menu.button('终端群聊').dispatch('click');
  await flush();
  const panel=state.main.all('section').find(element=>element.id==='cockpit-feed-automatic');
  const settings=()=>state.requests.filter(([action])=>action==='automatic');
  panel.button('启用自动建议').dispatch('click');
  const approve=panel.button('确认启用自动建议');
  assert.equal(approve.disabled,true);
  const option=id=>panel.all('input').find(input=>input.value===id);
  option('deepseek-pilot').checked=true;
  option('deepseek-pilot').dispatch('change');
  assert.equal(approve.disabled,false);
  assert.match(panel.text,/仅在选中的来源中/);
  assert.deepEqual(settings(),[]);
  await approve.dispatch('click');await flush();
  assert.deepEqual(settings().at(-1),['automatic',
    {enabled:true,provider:deepseek.provider,model:deepseek.model,confirmed:true,sources:['deepseek-pilot']}]);
  assert.match(panel.text,/自动建议已开启.*deepseek-pilot/);
  panel.button('调整自动建议范围').dispatch('click');
  assert.equal(option('deepseek-pilot').checked,true);
  assert.equal(option('remote').checked,false);
  const adjust=panel.button('确认调整自动建议范围');
  assert.equal(adjust.disabled,true);
  option('deepseek-pilot').checked=false;
  option('deepseek-pilot').dispatch('change');
  option('remote').checked=true;
  option('remote').dispatch('change');
  assert.equal(adjust.disabled,false);
  await adjust.dispatch('click');await flush();
  assert.deepEqual(settings().at(-1)[1].sources,['remote']);
});

test('a scope change while reviewing invalidates automatic advice approval',async()=>{
  const state=fixture({automatic:true,automaticSources:['remote','deepseek-pilot']});
  await flush();
  state.menu.button('终端群聊').dispatch('click');
  await flush();
  const panel=state.main.all('section').find(element=>element.id==='cockpit-feed-automatic');
  panel.button('启用自动建议').dispatch('click');
  const approve=panel.button('确认启用自动建议');
  const selected=panel.all('input').find(input=>input.value==='deepseek-pilot');
  selected.checked=true;
  selected.dispatch('change');
  assert.equal(approve.disabled,false);
  state.snapshot({enabled:true,messages:[message],sources:[{source_id:'remote',status:'connected'}],
    providers:[deepseek,kimi],automatic:{enabled:false,provider:null},automatic_scoping:1});
  state.main.button('刷新').dispatch('click');
  await flush();
  await approve.dispatch('click');await flush();
  assert.deepEqual(state.requests.filter(([action])=>action==='automatic'),[]);
});

test('reloading a changed model leaves automatic advice pending until fresh confirmation',async()=>{
  const state=fixture({automatic:true});
  const profile={...deepseek,model:'new-model'};
  state.snapshot({enabled:true,messages:[message],sources:[],providers:[profile],
    automatic:{enabled:true,provider:deepseek.provider,model:'reviewed-model'}});
  await flush();
  state.menu.button('终端群聊').dispatch('click');
  await flush();
  const panel=state.main.all('section').find(item=>item.id==='cockpit-feed-automatic');
  assert.match(panel.text,/自动建议待恢复.*reviewed-model/);
  assert.equal(state.requests.filter(([action])=>action==='automatic').length,0);
  panel.button('更换自动建议模型').dispatch('click');
  assert.match(panel.text,/新收的确认回复节选将发送至 DeepSeek · new-model/);
  panel.button('确认更换自动建议模型').dispatch('click');
  await flush();
  assert.deepEqual(state.requests.filter(([action])=>action==='automatic'),
    [['automatic',{enabled:true,provider:profile.provider,model:profile.model,confirmed:true}]]);
});

test('snapshot de-duplicates source events and retains distinct journal replies',()=>{
  const other={...message,id:'different',journal_id:'different'};
  const duplicate={...message,id:'duplicate'};
  assert.deepEqual(orderedMessages([message,duplicate,other,{...other,kind:'tool'},other]),[message,other]);
});

test('history pages preserve unread messages and discard a late page after an authority change',async()=>{
  const state=fixture({initiallyOpen:true});
  const recent={enabled:true,messages:[message],providers:[],history_epoch:'epoch-one',history_before:'cursor-one'};
  state.snapshot(recent);
  const older={...message,id:'old',event_id:'old-event',text:'Earlier terminal reply',timestamp:message.timestamp-1};
  let release;
  state.api.cockpit_feed_history=async params=>{
    state.requests.push(['history',{...params}]);
    if(params.before==='cursor-one')return {ok:true,messages:[older],history_epoch:'epoch-one',history_before:'cursor-two'};
    return new Promise(resolve=>{release=resolve;});
  };
  await flush();
  const [dock]=state.main.all('aside');
  dock.button('查看更早消息').dispatch('click');await flush();
  assert.match(dock.text,/Earlier terminal reply/);
  assert.equal(dock.all('span').filter(el=>el.attributes['aria-label']==='未读').length,2);
  assert.deepEqual(state.requests.filter(([name])=>name==='history'),[['history',{before:'cursor-one',epoch:'epoch-one'}]]);
  dock.button('查看更早消息').dispatch('click');await flush();
  state.snapshot({...recent,history_epoch:'epoch-two',history_before:null});
  state.tick();await flush();
  release({ok:true,messages:[{...older,text:'Late private reply'}],history_epoch:'epoch-one',history_before:null});
  await flush();
  assert.doesNotMatch(dock.text,/Earlier terminal reply|Late private reply/);
  assert.equal(dock.button('查看更早消息').hidden,true);
  assert.deepEqual(state.requests.filter(([name])=>name==='read'),[]);
});

test('an open history page picks up another window’s read mark and advice',async()=>{
  const state=fixture({initiallyOpen:true});
  const history={...message,id:'older',source_id:'historical-source',event_id:'old-event',read:false,text:'Background reply'};
  const current={enabled:true,messages:[message],providers:[],history_epoch:'scope',history_before:'older-page',history_sync:true};
  state.snapshot(current);
  state.api.cockpit_feed_history=async()=>({ok:true,messages:[history],history_epoch:'scope',history_before:null});
  state.api.cockpit_feed_history_updates=async params=>{
    state.requests.push(['history_updates',{ids:Array.from(params.ids),epoch:params.epoch}]);
    return {ok:true,history_epoch:'scope',messages:[{id:history.id,read:true,
      source_id:history.source_id,endpoint:history.endpoint,room:history.room,
      suggestion:{text:'Advice from the other window.',provider:'DeepSeek'}}]};
  };
  await flush();
  const [dock]=state.main.all('aside');
  dock.button('查看更早消息').dispatch('click');await flush();
  assert.match(dock.text,/Background reply/);
  state.tick();await flush();
  assert.match(dock.text,/Advice from the other window/);
  assert.deepEqual(state.requests.filter(([name])=>name==='history_updates'),[['history_updates',{ids:['older'],epoch:'scope'}]]);
  assert.deepEqual(state.requests.filter(([name])=>name==='read'),[]);
  dock.button('收起').dispatch('click');
  assert.doesNotMatch(dock.text,/Background reply|Advice from the other window/);
});

test('missing bridge or disabled local setting leaves original stage and footer untouched',async()=>{
  for(const settings of [{native:false},{enabled:false}]){
    const state=fixture(settings);
    await flush();
    assert.equal(state.menu.button('终端群聊').hidden,true);
    assert.deepEqual(state.main.children,[state.toolbar,state.stage,state.composer,state.footer]);
    assert.equal(state.timers.size,0);
  }
});

test('a profile opens the authorized cockpit once and respects a later close',async()=>{
  const state=fixture({initiallyOpen:true});
  await flush();
  const [dock]=state.main.all('aside');
  assert.equal(dock.hidden,false);
  assert.match(dock.text,/Known <img src=never> text/);
  dock.button('收起').dispatch('click');
  await state.root.SmaCockpitFeed.configure();
  await flush();
  assert.equal(dock.hidden,true);
  assert.equal(state.requests.some(([action])=>['read','suggest','automatic'].includes(action)),false);
});

test('dock keeps the bottom controls outside its layout and marks read only after an exact window opens',async()=>{
  const state=fixture();
  await flush();
  const toggle=state.menu.button('终端群聊');
  assert.equal(toggle.hidden,false);
  assert.equal(state.timers.size,0);
  toggle.dispatch('click');
  await flush();
  const [,layout,composer,footer]=state.main.children;
  const [stage,dock]=layout.children;
  assert.equal(stage,state.stage);
  assert.equal(composer,state.composer);
  assert.equal(footer,state.footer);
  assert.equal(dock.id,'cockpit-feed');
  assert.equal(dock.hidden,false);
  const jump=()=>dock.all('button').find(el=>el.className==='cockpit-feed-message');
  const check=()=>dock.all('span').find(el=>el.className==='cockpit-feed-read');
  assert.equal(check().attributes['aria-label'],'未读');
  assert.match(jump().text,/Known <img src=never> text/);
  assert.equal(dock.all('img').length,0);
  state.allow(false);
  jump().dispatch('click');
  await flush();
  assert.equal(check().attributes['aria-label'],'未读');
  assert.deepEqual(state.requests.filter(([action])=>action==='read'),[]);
  state.allow(true);
  jump().dispatch('click');
  await flush();
  assert.deepEqual(state.opened,[message.id]);
  assert.deepEqual(state.requests.at(-1),['read',{id:message.id}]);
  assert.equal(check().attributes['aria-label'],'已读');
  assert.equal(state.timers.size,1);
  dock.button('收起').dispatch('click');
  assert.equal(dock.hidden,true);
  assert.equal(state.timers.size,0);
  assert.equal(state.fitCount(),2);
});

test('turn status cards open the exact window without exposing detail or offering suggestions',async()=>{
  const state=fixture();
  const messages=['turn_failed','turn_interrupted','turn_blocked','interrupted'].map((kind,index)=>({
    ...message,id:'outcome-'+index,event_id:'status-'+index,kind:'state',state:kind,
    text:'ATTEMPTED_FAILURE_DETAIL',suggestion:{text:'ATTEMPTED_STATUS_ADVICE'}
  }));
  state.snapshot({enabled:true,messages,sources:[],providers:[deepseek,kimi]});
  await flush();
  state.menu.button('终端群聊').dispatch('click');
  await flush();
  const [dock]=state.main.all('aside');
  for(const label of ['轮次失败','轮次已中断','轮次受阻','终端已中断'])
    assert.match(dock.text,new RegExp(label));
  assert.doesNotMatch(dock.text,/ATTEMPTED_FAILURE_DETAIL|ATTEMPTED_STATUS_ADVICE/);
  assert.equal(dock.button('生成建议'),undefined);
  assert.equal(dock.button('复制建议并打开窗口'),undefined);
  const failed=dock.all('button').find(item=>item.className==='cockpit-feed-message'&&item.text.includes('轮次失败'));
  await failed.dispatch('click');await flush();
  assert.deepEqual(state.opened,['outcome-0']);
  assert.deepEqual(state.requests.filter(([action])=>action==='read'),[['read',{id:'outcome-0'}]]);
  assert.equal(state.requests.filter(([action])=>action==='suggest').length,0);
});

test('background restart retains the open dock and menu until an explicit disable',async()=>{
  const state=fixture();
  await flush();
  const toggle=state.menu.button('终端群聊');
  toggle.dispatch('click');
  await flush();
  const [dock]=state.main.all('aside');
  const first=dock.all('article')[0];
  state.snapshot({ok:false,error:'unavailable'});
  state.tick();
  await flush();
  assert.equal(dock.hidden,false);
  assert.equal(toggle.hidden,false);
  assert.equal(dock.all('article')[0],first);
  assert.match(dock.text,/暂时无法读取群聊/);
  assert.equal(state.timers.size,1);

  dock.button('收起').dispatch('click');
  await state.root.SmaCockpitFeed.configure();
  assert.equal(toggle.hidden,false);
  toggle.dispatch('click');
  await flush();
  assert.equal(dock.hidden,false);
  assert.equal(dock.all('article')[0],first);

  const next={...message,id:'message-b',event_id:'event-two',text:'Recovered'};
  state.snapshot({enabled:true,messages:[message,next],sources:[],providers:[]});
  state.tick();
  await flush();
  assert.match(dock.text,/Recovered/);
  assert.doesNotMatch(dock.text,/暂时无法读取群聊/);
  state.snapshot({enabled:false});
  state.tick();
  await flush();
  assert.equal(dock.hidden,true);
  assert.equal(toggle.hidden,true);
  assert.equal(state.timers.size,0);
});

test('suggestion requires the reviewed provider revision and copies exact text without submitting input',async()=>{
  const state=fixture();
  await flush();
  state.menu.button('终端群聊').dispatch('click');
  await flush();
  const [dock]=state.main.all('aside');
  const [models]=dock.all('select');
  dock.button('生成建议').dispatch('click');
  await flush();
  assert.deepEqual(state.requests.at(-1),['suggest',{id:message.id,provider:deepseek.provider,approve:false}]);
  assert.match(dock.text,/Authorized source prompt <img>/);
  const oldConfirmation=dock.button('确认发送给模型');
  models.value=kimi.provider;models.dispatch('change');
  oldConfirmation.dispatch('click');
  await flush();
  assert.equal(state.requests.filter(([action,params])=>action==='suggest'&&params.approve).length,0);
  models.value=deepseek.provider;models.dispatch('change');
  dock.button('生成建议').dispatch('click');
  await flush();
  dock.button('确认发送给模型').dispatch('click');
  await flush();
  assert.deepEqual(state.requests.at(-1),['suggest',{
    id:message.id,provider:deepseek.provider,approve:true,revision:812,
  }]);
  assert.deepEqual(state.opened,[]);
  assert.deepEqual(state.copied,[]);
  dock.button('复制建议并打开窗口').dispatch('click');
  await flush();
  assert.deepEqual(state.copied,['  exact suggestion\r\nsecond line  ']);
  assert.deepEqual(state.opened,[message.id]);
  assert.deepEqual(state.requests.at(-1),['read',{id:message.id}]);
});

test('speaker headers show machine id and window name and Chinese digest folds raw English text',async()=>{
  const ewanEnded={...message,id:'ewan-ended',event_id:'ewan-event',kind:'state',state:'ended',
    machine:'Ewan',room:'804e8e',window:'窗口 11',session_id:'session-ewan',window_id:'win-ewan',text:'',timestamp:10};
  const localFinal={...message,id:'local-final',event_id:'local-event',kind:'final',state:'completed',
    machine:'redmi-16-2026',endpoint:'ws://127.0.0.1:6769/ws',room:'',window:'后端窗口',timestamp:20,
    text:'Build succeeded in 14.2s with 28 passed tests.',
    suggestion:{
      provider:'deepseek_api · deepseek-flash',
      profile:{provider:'deepseek_api',model:'deepseek-flash'},
      text:'最新结果：已完成构建并通过全部 28 项测试。\n下一步建议：请检查构建产物后确认发布。',
    }};
  const state=fixture({initiallyOpen:true,allowAnyTarget:true});
  state.snapshot({enabled:true,messages:[ewanEnded,localFinal],sources:[],providers:[deepseek]});
  await flush();
  const [dock]=state.main.all('aside');
  assert.match(dock.text,/Ewan \(804e8e\) · 窗口 11/u);
  assert.match(dock.text,/已结束/u);
  assert.match(dock.text,/会话已结束/u);
  assert.match(dock.text,/redmi-16-2026 \(本机\) · 后端窗口/u);
  assert.match(dock.text,/已完成构建并通过全部 28 项测试/u);
  const rawDetails=dock.all('details').find(el=>el.className==='cockpit-feed-raw');
  assert.ok(rawDetails);
  assert.equal(rawDetails.all('summary')[0].textContent,'查看终端原文');
  assert.match(rawDetails.text,/Build succeeded in 14\.2s/u);
  await dock.button('复制建议并打开窗口').dispatch('click');
  await flush();
  assert.deepEqual(state.copied,['请检查构建产物后确认发布。']);
});

test('live windows mode lists working left-sidebar windows chronologically with Chinese summaries',async()=>{
  const liveOpened=[],askRequests=[];
  let liveRows=[
    {sid:'ewan:s1',machine:'Ewan',room:'804e8e',isLocal:false,connected:true,window:'窗口 1',agent:'Claude Code',
      streaming:false,timestamp:1764700200000,screenText:'❯ Fix auth bug\n⏺ All tests passed.\n> '},
    {sid:'local:s2',machine:'redmi-16-2026',room:'',isLocal:true,connected:true,window:'项目申报',agent:'AGY',
      streaming:false,timestamp:1764700100000,screenText:'正在编写申报书预算章节...\n已完成初稿生成。'},
  ];
  const state=fixture({initiallyOpen:true});
  const baseInit=state.root.smaWorkspace.cockpitFeed;
  // Re-mount in a fresh context with liveWindows + cockpit_feed_ask
  const head=new Element('head'),main=new Element('main'),menu=new Element('nav');
  const stage=new Element('section'),toolbar=new Element('div'),footer=new Element('footer'),composer=new Element('div');
  main.append(toolbar,stage,composer,footer);
  const doc={head,createElement:tag=>new Element(tag),getElementById:id=>({'stage':stage,'app-menu':menu})[id],addEventListener(){}};
  const api={
    async cockpit_feed_snapshot(){return {enabled:true,messages:[],sources:[],providers:[deepseek]};},
    async cockpit_feed_read(){return {ok:true};},
    async cockpit_feed_ask(params){
      askRequests.push(params);
      if(!params.approve)return {ok:true,revision:101,provider:deepseek,preview:params.question};
      const isEwan=params.question.includes('Ewan (804e8e)');
      return {
        ok:true,provider:deepseek,request_id:'r1',
        answer:isEwan?
          '当前状态：已完成等待指令\n情况总结：已完成鉴权缺陷修复并通过全部测试，等待下一步指令。':
          '当前状态：初稿已完成\n情况总结：已完成项目申报书预算章节初稿编写。',
      };
    },
  };
  let monitoring=false;
  const liveTimers=new Map();let nextTid=0;
  const drainShortTimers=async()=>{
    for(let round=0;round<8;round++){
      await flush();
      for(const [id,{cb,ms}] of [...liveTimers])if(ms<1000){liveTimers.delete(id);cb();}
    }
    await flush();
  };
  let liveChangeCb=null;
  const root={
    document:doc,AbortController,URL,addEventListener(){},
    setTimeout:(cb,ms=0)=>{const id=++nextTid;liveTimers.set(id,{cb,ms});return id;},
    clearTimeout:id=>liveTimers.delete(id),
    smaWorkspace:{cockpitFeed:{
      ...baseInit,initiallyOpen:true,
      liveWindows:()=>liveRows,
      openLiveWindow:sid=>{liveOpened.push(sid);return true;},
      setLiveMonitoring:(on,cb)=>{monitoring=on;if(on&&cb)liveChangeCb=cb;},
    }},
    pywebview:{api},
  };
  runInNewContext(script,root);
  await drainShortTimers();
  assert.equal(monitoring,true);
  const [dock]=main.all('aside');
  assert.equal(dock.button('实时窗口').attributes['aria-pressed'],'true');
  const liveSection=dock.all('section').find(s=>s.attributes['aria-label']==='实时窗口状态');
  assert.equal(liveSection.hidden,false);
  const tab=prefix=>liveSection.all('button').find(b=>b.attributes.role==='tab'&&b.textContent.startsWith(prefix));
  // Per-computer tabs: with no active window the local computer comes first and is selected
  assert.deepEqual(liveSection.all('button').filter(b=>b.attributes.role==='tab').map(b=>b.textContent),
    ['redmi-16-2026 (本机) (1)','Ewan (1)']);
  let cards=liveSection.all('article');
  assert.equal(cards.length,1);
  const localCard=cards[0];
  assert.match(localCard.text,/redmi-16-2026 \(本机\) · 项目申报/u);
  assert.equal(localCard.all('span').find(s=>s.className==='cockpit-feed-avatar').attributes['data-tool'],'gemini');
  assert.match(localCard.text,/初稿已完成/u);
  assert.match(localCard.text,/已完成项目申报书预算章节初稿编写/u);
  assert.equal('data-live-streaming' in localCard.attributes,false);
  tab('Ewan').dispatch('click');
  cards=liveSection.all('article');
  assert.equal(cards.length,1);
  const ewanCard=cards[0];
  assert.match(ewanCard.text,/Ewan \(804e8e\) · 窗口 1/u);
  assert.equal(ewanCard.all('span').find(s=>s.className==='cockpit-feed-avatar').attributes['data-tool'],'claude');
  assert.match(ewanCard.text,/已完成等待指令/u);
  assert.match(ewanCard.text,/已完成鉴权缺陷修复并通过全部测试/u);
  assert.equal('data-live-streaming' in ewanCard.attributes,false);
  // Ensure history_question was never sent (assistant history remains clean)
  assert.equal(askRequests.some(r=>'history_question' in r),false);
  // Clicking the card opens live window ewan:s1 directly
  ewanCard.all('button').find(b=>b.className==='cockpit-feed-message').dispatch('click');
  assert.deepEqual(liveOpened,['ewan:s1']);
  // Activity lights up the corresponding card with breathing-light attribute
  liveRows=[
    {...liveRows[0],streaming:false,timestamp:1764700000000},
    {...liveRows[1],streaming:true,timestamp:1764700999000},
  ];
  liveChangeCb();
  await drainShortTimers();
  assert.equal('data-live-streaming' in ewanCard.attributes,false);
  tab('redmi').dispatch('click');
  assert.strictEqual(liveSection.all('article')[0],localCard);
  assert.equal('data-live-streaming' in localCard.attributes,true);
});

test('live windows group conversations into per-computer tabs, preserve open details, track unread, and retry failed cards smoothly',async()=>{
  const liveOpened=[];
  let liveChangeCb=null, failEwan=true;
  let liveRows=[
    {sid:'codex:s1',machine:'redmi-16-2026',hostName:'Local Codex',room:'',isLocal:true,connected:true,active:true,
      window:'窗口 1',agent:'Codex',streaming:false,timestamp:1764700100000,screenText:'Task done.\n> '},
    {sid:'ewan:s2',machine:'Ewan',hostName:'Ewan',room:'804e8e',isLocal:false,connected:true,active:false,
      window:'Agent演化',agent:'powershell',streaming:false,timestamp:1764700200000,screenText:'Traceback: ERROR in step 2'},
  ];
  const head=new Element('head'),main=new Element('main'),menu=new Element('nav');
  const stage=new Element('section'),toolbar=new Element('div'),footer=new Element('footer'),composer=new Element('div');
  main.append(toolbar,stage,composer,footer);
  const doc={head,createElement:tag=>new Element(tag),getElementById:id=>({'stage':stage,'app-menu':menu})[id],addEventListener(){}};
  const api={
    async cockpit_feed_snapshot(){return {enabled:true,messages:[],sources:[],providers:[deepseek]};},
    async cockpit_feed_read(){return {ok:true};},
    async cockpit_feed_ask(params){
      if(!params.approve)return {ok:true,revision:202,provider:deepseek,preview:params.question};
      if(params.question.includes('Ewan (804e8e)')){
        if(failEwan)return {ok:false};
        return {ok:true,provider:deepseek,request_id:'r-ewan',
          answer:'当前状态：运行出现报错\n情况总结：脚本在第二步抛出异常，等待排查。'};
      }
      return {ok:true,provider:deepseek,request_id:'r-codex',
        answer:'当前状态：已完成等待指令\n情况总结：已完成本机 Codex 任务，等待下一步指令。'};
    },
  };
  const liveTimers=new Map();let nextTid=0;
  const drainShortTimers=async()=>{
    for(let round=0;round<8;round++){
      await flush();
      for(const [id,{cb,ms}] of [...liveTimers])if(ms<1000){liveTimers.delete(id);cb();}
    }
    await flush();
  };
  const root={
    document:doc,AbortController,URL,addEventListener(){},
    setTimeout:(cb,ms=0)=>{const id=++nextTid;liveTimers.set(id,{cb,ms});return id;},
    clearTimeout:id=>liveTimers.delete(id),
    smaWorkspace:{cockpitFeed:{
      initiallyOpen:true,fit(){},
      target:()=>null,openTarget:async()=>false,openArchive:async()=>false,copy:async()=>{},
      liveWindows:()=>liveRows,
      openLiveWindow:sid=>{
        liveOpened.push(sid);
        liveRows=liveRows.map(r=>({...r,active:r.sid===sid}));
        return true;
      },
      setLiveMonitoring:(on,cb)=>{liveChangeCb=on?cb:null;},
      refreshLiveWindows(){},
    }},
    pywebview:{api},
  };
  runInNewContext(script,root);
  await drainShortTimers();
  const [dock]=main.all('aside');
  const liveSection=dock.all('section').find(s=>s.attributes['aria-label']==='实时窗口状态');
  const tabs=()=>liveSection.all('button').filter(b=>b.attributes.role==='tab');
  const tab=prefix=>tabs().find(b=>b.textContent.startsWith(prefix));
  // One tab per computer; old status filters are gone; active window's computer is selected first
  assert.deepEqual(tabs().map(b=>b.textContent),['redmi-16-2026 (本机) (1)','Ewan (1)']);
  assert.equal(liveSection.all('button').some(b=>/^(全部|需关注|运行中|未读)/u.test(b.textContent)),false);
  assert.equal(tab('redmi').attributes['aria-selected'],'true');
  let cards=liveSection.all('article');
  assert.equal(cards.length,1);
  const localCard=cards[0];
  // Distinct local workspace name & active highlight on codex:s1 (title shows machine + window only, tool is icon)
  assert.match(localCard.text,/Local Codex \(本机\) · 窗口 1/u);
  assert.equal(localCard.all('span').find(s=>s.className==='cockpit-feed-avatar').attributes['data-tool'],'codex');
  assert.equal('data-live-active' in localCard.attributes,true);

  // Open <details> on the local card and verify DOM node & open state survive tab switches
  const rawDetails=localCard.all('details')[0];
  rawDetails.open=true;
  rawDetails.dispatch('toggle');

  // Switch to Ewan: its failed card shows 重试总结; retry succeeds
  tab('Ewan').dispatch('click');
  assert.equal(tab('Ewan').attributes['aria-selected'],'true');
  cards=liveSection.all('article');
  assert.equal(cards.length,1);
  const ewanCard=cards[0];
  assert.match(ewanCard.text,/Ewan \(804e8e\) · Agent演化/u);
  assert.equal('data-alert' in tab('Ewan').attributes,true);
  const retryBtn=ewanCard.all('button').find(b=>b.className==='cockpit-live-retry');
  assert.equal(retryBtn.textContent,'重试总结');
  failEwan=false;
  retryBtn.dispatch('click');
  await drainShortTimers();
  assert.match(ewanCard.text,/运行出现报错/u);
  assert.match(ewanCard.text,/脚本在第二步抛出异常/u);

  // Back to the local computer keeps the same card node and open details
  tab('redmi').dispatch('click');
  assert.strictEqual(liveSection.all('article')[0],localCard);
  assert.equal(rawDetails.open,true);

  // Background output on ewan:s2 marks its tab unread; opening the card marks it read
  liveRows[1]={...liveRows[1],screenText:'Traceback: ERROR in step 3',timestamp:1764700300000};
  liveChangeCb();
  await drainShortTimers();
  assert.equal(tab('Ewan').textContent,'Ewan (1) •');
  assert.match(tab('Ewan').title,/1 个未读/u);
  tab('Ewan').dispatch('click');
  ewanCard.all('button').find(b=>b.className==='cockpit-feed-message').dispatch('click');
  assert.deepEqual(liveOpened,['ewan:s2']);
  assert.equal(tab('Ewan').textContent,'Ewan (1)');

  // Non-destructive 重新总结 keeps previous Chinese summary visible while refreshing
  tab('redmi').dispatch('click');
  liveSection.button('重新总结').dispatch('click');
  assert.match(localCard.text,/已完成本机 Codex 任务/u);
  await drainShortTimers();
});

test('live windows hide feed/assistant tabs and completed cards offer 智能建议 that switches window and fetches next-step advice',async()=>{
  const opened=[],copied=[],filled=[],askedProviders=[];
  const liveRows=[
    {sid:'local:done',machine:'redmi-16-2026',hostName:'redmi-16-2026',isLocal:true,window:'窗口 1',agent:'Claude Code',
      connected:true,active:false,streaming:false,replaying:false,timestamp:1764700100000,screenText:'All 12 tests passed.\n> '},
    {sid:'local:busy',machine:'redmi-16-2026',hostName:'redmi-16-2026',isLocal:true,window:'窗口 2',agent:'Codex',
      connected:true,active:true,streaming:true,replaying:false,timestamp:1764700200000,screenText:'Compiling project...'},
  ];
  const head=new Element('head'),main=new Element('main'),menu=new Element('nav');
  const stage=new Element('section'),toolbar=new Element('div'),footer=new Element('footer'),composer=new Element('div');
  main.append(toolbar,stage,composer,footer);
  const doc={head,createElement:tag=>new Element(tag),getElementById:id=>({'stage':stage,'app-menu':menu})[id],addEventListener(){}};
  const api={
    cockpit_feed_snapshot:async()=>({enabled:true,sources:[],messages:[],providers:[
      {provider:'deepseek_api',model:'deepseek-flash'},
      {provider:'glm_api',model:'glm-5.3'},
      {provider:'qwen_api',model:'qwen4-max'},
    ]}),
    cockpit_feed_read:async()=>({ok:true}),
    cockpit_feed_ask:async params=>{
      askedProviders.push(params.provider);
      if(params.approve===false)return {ok:true,revision:9};
      if(String(params.question).includes('metaRSI')){
        return {ok:true,answer:'请先运行 git diff 核对改动，再用独立用例证伪边界条件后再提交。',provider:{provider:'glm_api',model:'glm-5.3'}};
      }
      return {ok:true,answer:'当前状态：已完成等待指令\n情况总结：全部 12 项测试已通过，等待下一步指令。',provider:{provider:'glm_api',model:'glm-5.3'}};
    },
  };
  const liveTimers=new Map();let nextTid=0;
  const drainShortTimers=async()=>{
    for(let round=0;round<8;round++){
      await flush();
      for(const [id,{cb,ms}] of [...liveTimers])if(ms<1000){liveTimers.delete(id);cb();}
    }
    await flush();
  };
  const root={
    document:doc,AbortController,URL,addEventListener(){},removeEventListener(){},
    setTimeout:(cb,ms=0)=>{const id=++nextTid;liveTimers.set(id,{cb,ms});return id;},
    clearTimeout:id=>liveTimers.delete(id),
    SuperMonoTerminalComposer:{fillPromptAndExpand:t=>{filled.push(t);return true;}},
    smaWorkspace:{cockpitFeed:{
      initiallyOpen:true,fit(){},openTarget:async()=>false,copy:async t=>{copied.push(t);return true;},
      liveWindows:()=>liveRows,openLiveWindow:sid=>{opened.push(sid);return true;},
      setLiveMonitoring(){},refreshLiveWindows(){},
    }},
    pywebview:{api},
  };
  runInNewContext(script,root);
  await drainShortTimers();
  const [dock]=main.all('aside');
  const modesDiv=dock.all('div').find(d=>d.className==='cockpit-feed-modes');
  assert.equal(modesDiv.hidden,true);
  const liveSection=dock.all('section').find(s=>s.attributes['aria-label']==='实时窗口状态');
  assert.equal(liveSection.hidden,false);
  const cards=liveSection.all('article');
  assert.equal(cards.length,2);
  const doneSuggest=cards[0].all('button').find(b=>b.className==='cockpit-live-suggest');
  const busySuggest=cards[1].all('button').find(b=>b.className==='cockpit-live-suggest');
  assert.equal(doneSuggest.hidden,false);
  assert.equal(doneSuggest.textContent,'智能建议');
  assert.equal(busySuggest.hidden,true);

  doneSuggest.dispatch('click');
  await drainShortTimers();
  assert.deepEqual(opened,['local:done']);
  assert.match(cards[0].text,/下一步智能建议/u);
  assert.match(cards[0].text,/请先运行 git diff 核对改动/u);

  const copyBtn=cards[0].all('button').find(b=>b.textContent==='复制建议');
  copyBtn.dispatch('click');
  await drainShortTimers();
  assert.deepEqual(opened,['local:done','local:done']);
  assert.deepEqual(copied,['请先运行 git diff 核对改动，再用独立用例证伪边界条件后再提交。']);
  assert.deepEqual(filled,['请先运行 git diff 核对改动，再用独立用例证伪边界条件后再提交。']);
  assert.match(cards[0].text,/已复制提示词并展开确认框/u);
  // Qwen token plan is the default group-chat model even when listed last
  assert.equal(askedProviders.every(p=>p==='qwen_api'),true);
  assert.ok(dock.all('div').find(d=>d.className==='cockpit-feed-resizer'));

  // Settled summary vs updating summary & tone-colored subtitle
  assert.equal(cards[0].attributes['data-live-tone'],'ok');
  assert.equal(cards[1].attributes['data-live-tone'],'warn');
  const doneBody=cards[0].all('span').find(s=>s.className==='cockpit-feed-text');
  const busyBody=cards[1].all('span').find(s=>s.className==='cockpit-feed-text');
  assert.equal(doneBody.attributes['data-summary-state'],'settled');
  assert.equal(busyBody.attributes['data-summary-state'],'updating');

  // Top-right × close button hides the suggestion box
  const closeBtn=cards[0].all('button').find(b=>b.className==='cockpit-live-advice-close');
  assert.equal(closeBtn.textContent,'×');
  closeBtn.dispatch('click');
  const adviceBox=cards[0].all('div').find(d=>d.className==='cockpit-live-advice');
  assert.equal(adviceBox.hidden,true);

  // Live top bar omits static window-count filler when idle and keeps 重新总结 button
  const liveBar=liveSection.all('div').find(d=>d.className==='cockpit-live-bar');
  const liveBarSpan=liveBar.all('span')[0];
  const liveBarRefresh=liveBar.all('button').find(b=>b.textContent==='重新总结');
  assert.equal(liveBarSpan.textContent,'');
  assert.doesNotMatch(liveBar.text,/与左栏顺序一致/u);
  assert.ok(liveBarRefresh);
  // Top "设置/收起" toolbar is hidden in live mode; tabs sit at the top with inline settings/close
  const topToolbar=dock.all('div').find(d=>d.className==='cockpit-feed-toolbar');
  assert.equal(topToolbar.hidden,true);
  const tabRow=liveSection.all('div').find(d=>d.className==='cockpit-live-tabrow');
  assert.ok(tabRow);
  assert.ok(tabRow.all('button').find(b=>b.attributes['aria-label']==='群聊设置'));
  assert.ok(tabRow.all('button').find(b=>b.attributes['aria-label']==='收起'));
});

test('right-rail 聊 button toggles floating live chat overlay and stays synced',async()=>{
  const head=new Element('head'),main=new Element('main'),menu=new Element('nav');
  const stage=new Element('section'),railChat=new Element('button');
  railChat.id='rail-cockpit-chat';railChat.hidden=true;railChat.setAttribute('aria-expanded','false');
  main.append(stage,railChat);
  const doc={head,createElement:tag=>new Element(tag),
    getElementById:id=>({'stage':stage,'app-menu':menu,'rail-cockpit-chat':railChat})[id],addEventListener(){}};
  const api={
    cockpit_feed_snapshot:async()=>({enabled:true,sources:[],messages:[],providers:[{provider:'qwen_api',model:'qwen4-max'}]}),
    cockpit_feed_read:async()=>({ok:true}),
  };
  const root={
    document:doc,AbortController,URL,addEventListener(){},setTimeout:()=>1,clearTimeout(){},
    smaWorkspace:{cockpitFeed:{initiallyOpen:false,fit(){},openTarget:async()=>false,copy:async()=>{},
      liveWindows:()=>[{sid:'local:1',machine:'redmi-16-2026',hostName:'redmi-16-2026',isLocal:true,
        window:'窗口 1',agent:'Codex',connected:true,active:true,streaming:false,timestamp:1764700100000,screenText:'ok'}],
      openLiveWindow:()=>true,setLiveMonitoring(){},refreshLiveWindows(){}}},
    pywebview:{api},
  };
  runInNewContext(script,root);
  await flush();await flush();
  assert.equal(railChat.hidden,false);
  assert.equal(railChat.attributes['aria-expanded'],'false');
  railChat.dispatch('click');
  await flush();
  const [dock]=main.all('aside');
  assert.equal(dock.hidden,false);
  assert.equal(railChat.attributes['aria-expanded'],'true');
  assert.equal(dock.all('div').find(d=>d.className==='cockpit-feed-toolbar').hidden,true);
  railChat.dispatch('click');
  await flush();
  assert.equal(dock.hidden,true);
  assert.equal(railChat.attributes['aria-expanded'],'false');
});

test('group chat defaults to local Codex CLI and respects switching to Antigravity CLI in settings',async()=>{
  const askedProviders=[];
  const store=new Map();
  const localStorage={getItem:k=>store.has(k)?store.get(k):null,setItem:(k,v)=>store.set(k,String(v)),removeItem:k=>store.delete(k)};
  const head=new Element('head'),main=new Element('main'),menu=new Element('nav');
  const stage=new Element('section');
  main.append(stage);
  const doc={head,createElement:tag=>new Element(tag),getElementById:id=>({'stage':stage,'app-menu':menu})[id],addEventListener(){}};
  const liveRows=[{sid:'local:1',machine:'redmi-16-2026',hostName:'redmi-16-2026',isLocal:true,
    window:'窗口 1',agent:'Codex',connected:true,active:true,streaming:false,timestamp:1764700100000,screenText:'All tests passed.\n> '}];
  const api={
    cockpit_feed_snapshot:async()=>({enabled:true,sources:[],messages:[],providers:[
      {provider:'qwen_api',model:'qwen4-max'},
      {provider:'agy_cli',model:'CLI 1.6.2'},
      {provider:'codex_cli',model:'CLI 0.179.0'},
    ]}),
    cockpit_feed_read:async()=>({ok:true}),
    cockpit_feed_ask:async params=>{
      askedProviders.push(params.provider);
      if(params.approve===false)return {ok:true,revision:11};
      return {ok:true,answer:'当前状态：已完成\n情况总结：由 '+params.provider+' 生成。',provider:{provider:params.provider,model:'CLI'}};
    },
  };
  const liveTimers=new Map();let nextTid=0;
  const drain=async()=>{
    for(let r=0;r<6;r++){await flush();for(const [id,{cb,ms}] of [...liveTimers])if(ms<1000){liveTimers.delete(id);cb();}}
    await flush();
  };
  const root={
    document:doc,localStorage,AbortController,URL,addEventListener(){},
    setTimeout:(cb,ms=0)=>{const id=++nextTid;liveTimers.set(id,{cb,ms});return id;},
    clearTimeout:id=>liveTimers.delete(id),
    smaWorkspace:{cockpitFeed:{initiallyOpen:true,fit(){},openTarget:async()=>false,copy:async()=>{},
      liveWindows:()=>liveRows,openLiveWindow:()=>true,setLiveMonitoring(){},refreshLiveWindows(){}}},
    pywebview:{api},
  };
  runInNewContext(script,root);
  await drain();
  const [dock]=main.all('aside');
  const select=dock.all('select').find(s=>s.id==='cockpit-feed-provider');
  assert.equal(select.value,'codex_cli');
  assert.equal(askedProviders[0],'codex_cli');
  // Switch decision engine to Antigravity CLI in 群聊设置
  select.value='agy_cli';
  select.dispatch('change');
  assert.equal(store.get('sma.workspace.cockpit.decision-provider.v1'),'agy_cli');
  askedProviders.length=0;
  dock.button('重新总结').dispatch('click');
  await drain();
  assert.equal(askedProviders[0],'agy_cli');
});


