'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {test}=require('node:test');
const vm=require('node:vm');
const framing=require('../src/supermonoagent/static/terminal-client.js');

const source=fs.readFileSync(require.resolve('../src/supermonoagent/static/direct-switch.js'),'utf8');
const direct_id='d'.repeat(32),ticket='t'.repeat(43),runtime_epoch='e'.repeat(32);
const encoder=new TextEncoder(),decoder=new TextDecoder();
const authenticated={host_installation_id:'expected-host'};
const flush=()=>new Promise(resolve=>setImmediate(resolve));

function createFixture({offerResult,respond}={}){
  const timers=new Map(),frames=[];
  let now=0,sequence=0;
  function schedule(fn,delay){
    const timer=++sequence;
    timers.set(timer,{fn,time:now+delay});
    return timer;
  }
  async function advance(ms){
    const end=now+ms;
    await flush();
    for(;;){
      const next=[...timers].filter(([,task])=>task.time<=end).sort((a,b)=>a[1].time-b[1].time)[0];
      if(!next)break;
      const [timer,task]=next;
      timers.delete(timer);
      now=task.time;
      task.fn();
      await flush();
    }
    now=end;
  }
  function deliver(op,value){
    const payload=encoder.encode(op===11?value:JSON.stringify(value));
    socket.onmessage?.({data:framing.pack(op,payload)});
  }
  const socket={readyState:1,onmessage:null,onerror:null,onclose:null,
    send(data){
      const {op,payload}=framing.unpack(data);
      const value=op===10?decoder.decode(payload):JSON.parse(decoder.decode(payload));
      frames.push({op,value,time:now});
      if(respond?.(op,value,deliver,schedule)===true)return;
      if(op===1)deliver(2,authenticated);
      if(op===10)schedule(()=>deliver(11,value),12);
      if(op===27&&value.action==='claim')deliver(27,{action:'claimed',direct_id,runtime_epoch});
      if(op===27&&value.action==='activate')deliver(27,{action:'active',direct_id});
    },
    close(){this.readyState=3;this.onclose?.({code:1000});},
  };
  const context={TerminalClient:framing,TextEncoder,TextDecoder,AbortController,
    setTimeout:schedule,clearTimeout:timer=>timers.delete(timer),performance:{now:()=>now},
    SmaDirectTransport:{async open({exchange,iceServers,signal}){
      assert.deepEqual(iceServers,['stun:example.test:3478']);
      return {socket,signal:await exchange('gathered offer',signal)};
    }}};
  vm.runInNewContext(source,context);
  function prepare(settings={}){
    return context.SmaDirectSwitch.prepare({expectedEpoch:runtime_epoch,iceServers:['stun:example.test:3478'],
      exchange:async(offer,signal)=>{
        assert.equal(offer,'gathered offer');
        assert.equal(signal.aborted,false);
        return offerResult||{request_id:'request',direct_id,ticket,sdp:'answer',runtime_epoch};
      },
      validateCatalog:value=>value.host_installation_id==='expected-host',relayRtt:30,...settings});
  }
  return {prepare,advance,deliver,socket,frames,timers,now:()=>now};
}

test('claims one ticket, uses credential-free HELLO and measures a three-second shadow connection',async()=>{
  const fixture=createFixture();
  const pending=fixture.prepare({hello:{token:'not-for-direct',account:'secret',channel:'private',bots:1},
    subscription:{sessions:['session'],managed_after:{session:{revision:1}},token:'not-for-direct'}});
  await fixture.advance(3100);
  const candidate=await pending;
  assert.deepEqual(fixture.frames.map(({op})=>op),[27,1,16,10,10,10,10]);
  assert.deepEqual(fixture.frames[0].value,{action:'claim',direct_id,ticket});
  assert.deepEqual(fixture.frames[1].value,{multiplex:true,reliable:true,bots:1});
  assert.deepEqual(fixture.frames[2].value,{sessions:['session'],managed_after:{session:{revision:1}}});
  assert.deepEqual(fixture.frames.filter(({op})=>op===10).map(({time})=>time),[0,1000,2000,3000]);
  assert.equal(candidate.directRtt,12);
  assert.equal(candidate.recommended,true);
  candidate.cancel();
  assert.equal(fixture.socket.readyState,3);
  assert.equal(fixture.timers.size,0);
});

test('requires explicit activation, returns the adopted socket and releases abort handling',async()=>{
  const fixture=createFixture();
  const abort=new AbortController();
  const pending=fixture.prepare({relayRtt:14,signal:abort.signal,subscription:{sessions:['session']}});
  await fixture.advance(3100);
  const candidate=await pending;
  assert.equal(candidate.recommended,false);
  assert.equal(fixture.frames.filter(({value})=>value.action==='activate').length,0);
  const active=candidate.activate();
  assert.equal(candidate.activate(),active);
  assert.equal(await active,fixture.socket);
  assert.deepEqual(fixture.frames.at(-2).value,{sessions:[]});
  assert.deepEqual(fixture.frames.at(-1).value,{action:'activate',direct_id,runtime_epoch});
  assert.equal(fixture.frames.filter(({value})=>value.action==='activate').length,1);
  assert.equal(fixture.socket.onmessage,null);
  assert.equal(fixture.socket.onclose,null);
  assert.equal(fixture.socket.onerror,null);
  assert.equal(fixture.timers.size,0);
  abort.abort();
  candidate.cancel();
  assert.equal(fixture.socket.readyState,1);
});

test('rejects a mismatched signaling epoch before sending any direct frames',async()=>{
  const fixture=createFixture({offerResult:{direct_id,ticket,sdp:'answer',runtime_epoch:'old'}});
  await assert.rejects(fixture.prepare(),{code:'direct_invalid_signal'});
  assert.deepEqual(fixture.frames,[]);
});

test('rejects a wrong ticket acknowledgment without proceeding to HELLO',async()=>{
  const fixture=createFixture({respond(op,_value,deliver){
    if(op!==27)return false;
    deliver(27,{action:'claimed',direct_id:'wrong',runtime_epoch});
    return true;
  }});
  await assert.rejects(fixture.prepare(),{code:'direct_invalid_response'});
  assert.deepEqual(fixture.frames.map(({op})=>op),[27]);
  assert.equal(fixture.socket.readyState,3);
  assert.equal(fixture.timers.size,0);
});

test('rejects a changed catalog during probing and clears all candidate timers',async()=>{
  const fixture=createFixture();
  const result=assert.rejects(fixture.prepare(),{code:'direct_scope_changed'});
  await fixture.advance(1500);
  fixture.deliver(7,{host_installation_id:'unexpected'});
  await result;
  assert.equal(fixture.socket.readyState,3);
  assert.equal(fixture.timers.size,0);
});

test('aborts while waiting between pings, without sending an activate command',async()=>{
  const fixture=createFixture();
  const abort=new AbortController();
  const result=assert.rejects(fixture.prepare({signal:abort.signal}),{code:'direct_aborted'});
  await fixture.advance(20);
  abort.abort();
  await result;
  assert.deepEqual(fixture.frames.map(({op})=>op),[27,1,10]);
  assert.equal(fixture.socket.readyState,3);
  assert.equal(fixture.timers.size,0);
});

test('a dropped PONG cannot yield a usable candidate',async()=>{
  const fixture=createFixture({respond(op){return op===10;}});
  const result=assert.rejects(fixture.prepare(),{code:'direct_timeout'});
  await fixture.advance(1100);
  await result;
  assert.equal(fixture.socket.readyState,3);
  assert.equal(fixture.timers.size,0);
});

test('a prepared but unused candidate expires and cannot activate',async()=>{
  const fixture=createFixture();
  const pending=fixture.prepare();
  await fixture.advance(3100);
  const candidate=await pending;
  await fixture.advance(30000);
  await assert.rejects(candidate.activate(),{code:'direct_closed'});
  assert.equal(fixture.socket.readyState,3);
  assert.equal(fixture.frames.filter(({value})=>value.action==='activate').length,0);
});

test('activation refuses an unrelated acknowledgement and closes only the candidate',async()=>{
  const fixture=createFixture({respond(op,value,deliver){
    if(op!==27||value.action!=='activate')return false;
    deliver(27,{action:'active',direct_id:'wrong'});
    return true;
  }});
  const pending=fixture.prepare();
  await fixture.advance(3100);
  const candidate=await pending;
  await assert.rejects(candidate.activate(),{code:'direct_invalid_response'});
  assert.equal(fixture.socket.readyState,3);
  assert.equal(fixture.timers.size,0);
});
