'use strict';
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {open}=require('../src/supermonoagent/static/direct-transport.js');

function emit(target,type,fields={}){
  target.dispatchEvent(Object.assign(new Event(type),fields));
}

function tick(){return new Promise(resolve=>setImmediate(resolve));}

class Channel extends EventTarget{
  readyState='connecting';
  bufferedAmount=0;
  chunks=[];

  send(chunk){
    this.chunks.push(Uint8Array.from(chunk));
    this.bufferedAmount+=chunk.byteLength;
  }

  close(){this.readyState='closed';emit(this,'close');}
}

class Peer extends EventTarget{
  connectionState='new';
  iceGatheringState='new';
  channel=new Channel();

  createDataChannel(label,options){
    assert.equal(label,'sma-direct');
    assert.deepEqual(options,{ordered:true});
    return this.channel;
  }

  async createOffer(){return {type:'offer',sdp:'offer without ICE'};}

  async setLocalDescription(offer){
    this.localDescription=offer;
    this.iceGatheringState='gathering';
  }

  gather(){
    this.localDescription={type:'offer',sdp:'offer with gathered candidates'};
    this.iceGatheringState='complete';
    emit(this,'icegatheringstatechange');
  }

  async setRemoteDescription(answer){
    this.remoteDescription=answer;
    this.channel.readyState='open';
    emit(this.channel,'open');
  }

  close(){this.connectionState='closed';emit(this,'connectionstatechange');}
}

function start({exchange=async()=>({sdp:'answer'}),iceServers=[],...options}={}){
  let peer,configuration;
  const result=open({exchange,iceServers,...options,rtcFactory:config=>{
    configuration=config;
    return peer=new Peer();
  }});
  return {get peer(){return peer;},get configuration(){return configuration;},result};
}

async function connected(opts){
  const attempt=start(opts);
  await tick();
  attempt.peer.gather();
  return {...await attempt.result,peer:attempt.peer};
}

function frame(data){
  const output=Buffer.alloc(data.length+4);
  output.writeUInt32LE(data.length);
  Buffer.from(data).copy(output,4);
  return output;
}

test('manual open exchanges only the gathered offer, configures ordered delivery and returns metadata',async()=>{
  const configuration=['stun:example.test:3478','stuns:[2001:db8::1]:5349'];
  const sent=[];
  const metadata={sdp:'answer',direct_id:'connection-id',ticket:'test-ticket'};
  const attempt=start({iceServers:configuration,exchange:async(sdp,signal)=>{
    assert.equal(signal.aborted,false);
    sent.push(sdp);
    return metadata;
  }});
  await tick();
  assert.deepEqual(sent,[]);
  attempt.peer.gather();
  const {socket,signal}=await attempt.result;
  assert.deepEqual(sent,['offer with gathered candidates']);
  assert.deepEqual(attempt.configuration,{iceServers:configuration.map(urls=>({urls}))});
  assert.deepEqual(attempt.peer.remoteDescription,{type:'answer',sdp:'answer'});
  assert.deepEqual(signal,metadata);
  assert.equal(socket.readyState,1);
  assert.equal(attempt.peer.channel.binaryType,'arraybuffer');
  const closed=new Promise(resolve=>{socket.onclose=resolve;});
  socket.close();
  socket.close();
  assert.deepEqual(await closed,{code:1000,reason:'',wasClean:true});
  assert.equal(attempt.peer.connectionState,'closed');
});

test('fragments records of up to 1 MiB and handles split headers, coalesced records and early arrivals',async()=>{
  const {socket,peer}=await connected();
  const payload=new Uint8Array(1024*1024);
  payload[0]=17;
  payload[payload.length-1]=42;
  socket.send(payload.buffer);
  socket.send(Uint8Array.of(1,2,3).subarray(1));
  assert(peer.channel.chunks.every(chunk=>chunk.byteLength<=16*1024));
  const output=Buffer.concat(peer.channel.chunks);
  assert.equal(output.readUInt32LE(),payload.length);
  assert.equal(output.subarray(4,4+payload.length).compare(Buffer.from(payload)),0);
  assert.deepEqual(output.subarray(4+payload.length),frame([2,3]));
  assert.throws(()=>socket.send(new Uint8Array(payload.length+1)),{code:'direct_invalid_frame'});

  const input=Buffer.concat([frame([6,7,8]),frame([9,10]),frame([11])]);
  for(const chunk of [input.subarray(0,2),input.subarray(2,5),input.subarray(5)]){
    emit(peer.channel,'message',{data:chunk});
  }
  const received=[];
  socket.onmessage=event=>received.push(Array.from(new Uint8Array(event.data)));
  await tick();
  assert.deepEqual(received,[[6,7,8],[9,10],[11]]);
  socket.close();
});

test('stops a malformed frame and never publishes its bytes',async()=>{
  const {socket,peer}=await connected();
  const errors=[];
  socket.onerror=event=>errors.push(event.error.code);
  const closed=new Promise(resolve=>{socket.onclose=resolve;});
  socket.onmessage=()=>assert.fail('malformed data must not be forwarded');
  const prefix=Buffer.alloc(4);
  prefix.writeUInt32LE(1024*1024+1);
  emit(peer.channel,'message',{data:prefix});
  assert.equal(socket.readyState,3);
  assert.deepEqual(await closed,{code:1006,reason:'direct_invalid_frame',wasClean:false});
  assert.deepEqual(errors,['direct_invalid_frame']);
});

test('WebSocket listeners get early messages once and preserve later records until adoption',async()=>{
  const {socket,peer}=await connected();
  const events=[];
  emit(peer.channel,'message',{data:Buffer.concat([frame([1]),frame([2])])});
  const removed=()=>assert.fail('removed listener received a message');
  socket.addEventListener('message',removed);
  socket.removeEventListener('message',removed);
  const observe=event=>{
    assert.equal(event.target,socket);
    events.push(new Uint8Array(event.data)[0]);
  };
  socket.addEventListener('message',observe,{once:true});
  socket.addEventListener('message',observe);
  await tick();
  assert.deepEqual(events,[1]);
  socket.onmessage=event=>events.push(new Uint8Array(event.data)[0]);
  await tick();
  assert.deepEqual(events,[1,2]);
  const abort=new AbortController();
  socket.addEventListener('message',removed,{signal:abort.signal});
  abort.abort();
  socket.addEventListener('message',observe);
  emit(peer.channel,'message',{data:frame([3])});
  assert.deepEqual(events,[1,2,3,3]);
  socket.close();
});

test('WebSocket close and error listeners coexist with onclose and onerror',async()=>{
  const {socket,peer}=await connected();
  const observed=[];
  const removed=()=>assert.fail('removed listener saw close');
  socket.addEventListener('close',removed);
  socket.removeEventListener('close',removed);
  socket.addEventListener('error',event=>observed.push(event.error.code),{once:true});
  socket.addEventListener('close',event=>observed.push(event.code),{once:true});
  socket.onerror=event=>observed.push(event.error.code);
  socket.onclose=event=>observed.push(event.code);
  emit(peer.channel,'message',{data:'invalid'});
  socket.close();
  await tick();
  assert.deepEqual(observed,['direct_invalid_frame','direct_invalid_frame',1006,1006]);
});

test('bounded backpressure rejects a record before sending any fragments',async()=>{
  const {socket,peer}=await connected();
  socket.send(new Uint8Array(1024*1024));
  socket.send(new Uint8Array(1024*1024));
  const count=peer.channel.chunks.length;
  assert.throws(()=>socket.send(Uint8Array.of(1)),{code:'direct_backpressure'});
  assert.equal(peer.channel.chunks.length,count);
  assert.equal(socket.readyState,3);
  assert.throws(()=>socket.send(Uint8Array.of(2)),{code:'direct_closed'});
});

test('cancel before start does not construct a peer or contact STUN',async()=>{
  const control=new AbortController();
  control.abort();
  let called=0;
  await assert.rejects(open({signal:control.signal,iceServers:['stun:example.test'],
    rtcFactory:()=>{called++;},exchange:async()=>{called++;}}),{code:'direct_aborted'});
  assert.equal(called,0);
});

test('timeout closes an unfinished gather and does not exchange a partial offer',async()=>{
  const attempt=start({timeout:20,exchange:async()=>assert.fail('gather did not complete')});
  await assert.rejects(attempt.result,{code:'direct_timeout'});
  assert.equal(attempt.peer.connectionState,'closed');
  assert.equal(attempt.peer.channel.readyState,'closed');
});

test('abort cancels signaling and ignores a stale result after closing the peer',async()=>{
  let finishExchange,receivedSignal;
  const control=new AbortController();
  const attempt=start({signal:control.signal,exchange:(_offer,signal)=>{
    receivedSignal=signal;
    return new Promise(resolve=>{finishExchange=resolve;});
  }});
  await tick();
  attempt.peer.gather();
  await tick();
  control.abort(new Error('private detail'));
  await assert.rejects(attempt.result,{code:'direct_aborted',message:'direct_aborted'});
  assert.equal(receivedSignal.aborted,true);
  finishExchange({sdp:'late answer'});
  await tick();
  assert.equal(attempt.peer.remoteDescription,undefined);
  assert.equal(attempt.peer.connectionState,'closed');
});

test('unavailable peers and broken signaling do not expose internal reasons',async()=>{
  await assert.rejects(open({exchange:async()=>{},rtcFactory:()=>{throw Error('private RTC exception');}}),
    {code:'direct_unavailable',message:'direct_unavailable'});
  await assert.rejects(connected({exchange:async()=>{throw Error('private relay token');}}),
    {code:'direct_failed',message:'direct_failed'});
});

test('on open, abort or peer disconnection causes one application close event',async()=>{
  const control=new AbortController();
  const {socket,peer}=await connected({signal:control.signal});
  const closed=[];
  socket.onclose=event=>closed.push(event.code);
  peer.connectionState='disconnected';
  emit(peer,'connectionstatechange');
  control.abort();
  socket.close();
  await tick();
  assert.deepEqual(closed,[1006]);
  assert.equal(socket.readyState,3);
});
