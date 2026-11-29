const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const {webcrypto}=require('node:crypto');
const MobileCore=require('../android/assets/mobile/mobile-core.js');
const TerminalClient=require('../src/supermonoagent/static/terminal-client.js');

function client({room='',directSwitch}={}){
  class Element{
    constructor(){this.value='';this.children=[];this.hidden=false;this.attributes={};this.dataset={};}
    replaceChildren(...children){this.children=children;}
    append(...children){this.children.push(...children);}
    insertBefore(child,reference){const index=this.children.indexOf(reference);this.children.splice(index<0?this.children.length:index,0,child);}
    setAttribute(name,value){this.attributes[name]=value;}
    addEventListener(){} showModal(){} close(){} reset(){} focus(){}
  }
  const nodes=new Map(),storage=new Map(),sockets=[],resizes=[];
  let now=10;
  const get=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);};
  class Socket{
    constructor(url){this.url=url;this.sent=[];this.readyState=1;sockets.push(this);}
    send(value){this.sent.push(value);} close(){this.closed=true;}
  }
  const context={document:{getElementById:get,createElement:()=>new Element(),querySelectorAll:()=>[],addEventListener(){}},
    location:{hash:'#'+encodeURIComponent(JSON.stringify({endpoint:'https://home:1234',token:'home-secret',code:room})),pathname:'/mobile/index.html'},
    addEventListener(){},history:{replaceState(){}},localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)},
    TerminalClient:{pack:(op,value)=>({op,value}),unpack:value=>value,retryDelay:()=>100,secureEndpoint:TerminalClient.secureEndpoint},MobileCore,
    TextEncoder,TextDecoder,URL,Uint8Array,Uint32Array,AbortController,crypto:webcrypto,WebSocket:Socket,performance:{now:()=>now},SmaDirectSwitch:directSwitch,
    ResizeObserver:class{constructor(callback){this.callback=callback;}observe(node){if(node===get('screen'))resizes.push(this.callback);}},
    setTimeout:()=>1,clearTimeout(){},setInterval:()=>2,clearInterval(){},cancelAnimationFrame(){}};
  context.window=context;
  vm.runInNewContext(fs.readFileSync(require('node:path').join(__dirname,'../android/assets/mobile/app.js'),'utf8'),context);
  const add=(name,token)=>{
    get('host-name').value=name;get('host-endpoint').value='https://other:5678';get('host-code').value='room';get('host-token').value=token;
    get('host-form').onsubmit({preventDefault(){}});
  };
  return {get,storage,sockets,add,terminal:context.MobileTerminal,advance:ms=>{now+=ms;},
    resize:()=>resizes.forEach(callback=>callback())};
}
test('saved computers retain independent transports and scope authentication',()=>{
  const c=client(),home=c.sockets[0];home.onopen();
  assert.equal(new URL(home.url).search,'');
  assert.equal(JSON.parse(new TextDecoder().decode(home.sent[0].value)).token,'home-secret');
  c.add('Office','office-secret');assert.ok(!home.closed);
  const first=c.sockets.filter(s=>s.binaryType==='arraybuffer').at(-1);first.onopen();assert.equal(JSON.parse(first.sent[0]).token,'office-secret');
  const saved=JSON.parse(c.storage.get('sma.mobile.hosts'));assert.equal(saved[0].name,'Office');assert.equal('token' in saved[0],false);assert.ok(!c.storage.get('sma.mobile.hosts').includes('secret'));
  c.add('Laptop','laptop-secret');const second=c.sockets.filter(s=>s.binaryType==='arraybuffer').at(-1);second.onopen();assert.equal(JSON.parse(second.sent[0]).token,'laptop-secret');assert.ok(!first.closed);assert.ok(!home.closed);
  const count=c.sockets.length;
  c.get('host-list').children[1].children[0].onclick();
  c.get('host-list').children[0].children[0].onclick();
  assert.equal(c.sockets.length,count);assert.ok(!second.closed);assert.ok(!first.closed);assert.ok(!home.closed);
  first.onclose({code:4001});assert.ok(!home.closed);assert.ok(!second.closed);
  assert.equal(c.get('host-token').value,'');
});
test('invalid endpoint cannot create a saved computer or transport',()=>{
  const c=client();c.get('host-name').value='Bad';c.get('host-endpoint').value='https://user:secret@example.test/?token=secret';
  c.get('host-form').onsubmit({preventDefault(){}});
  assert.equal(c.sockets.length,1);assert.equal(c.storage.size,0);assert.equal(c.get('host-error').hidden,false);
});

function relayFixture(directSwitch){
  const epoch='daemon-generation',installation='signed-host';
  const catalog={windows:[],host_installation_id:installation,
    capabilities:{multiplex:true,direct_webrtc:1},direct_runtime_epoch:epoch,direct_ice_servers:['stun:fixture.invalid:3478']};
  const c=client({room:'room',directSwitch}),relay=c.sockets[0],encoder=new TextEncoder(),decoder=new TextDecoder();
  const frame=(socket,op,value)=>socket.onmessage({data:{op,payload:encoder.encode(typeof value==='string'?value:JSON.stringify(value))}});
  const flush=()=>new Promise(resolve=>setImmediate(resolve));
  const handshake=socket=>{socket.onopen();socket.onmessage({data:'{"op":"ready"}'});frame(socket,2,catalog);};
  const payload=(socket,op)=>JSON.parse(decoder.decode(socket.sent.findLast(packet=>packet.op===op).value));
  const attempt=()=>{button.onclick();c.advance(12);frame(relay,11,decoder.decode(relay.sent.findLast(packet=>packet.op===10).value));};
  const lastRelay=()=>c.sockets.filter(socket=>socket.binaryType==='arraybuffer').at(-1);
  handshake(relay);
  c.get('options').onclick();
  const setting=id=>c.get('settings-dialog').children.find(child=>child.id==='mobile-direct-'+id);
  const button=setting('primary');
  return {c,relay,epoch,catalog,frame,flush,handshake,payload,attempt,lastRelay,button,setting};
}

for(const stoppedBy of ['transport loss','backgrounding'])test(`Android keeps Relay through preparation and adopts explicitly before ${stoppedBy}`,async()=>{
  const direct={readyState:1,sent:[],send(value){this.sent.push(value);},close(){this.readyState=3;}};
  let prepared=0,activated=0;
  const directSwitch={async prepare(input){
    prepared++;
    assert.equal(input.expectedEpoch,epoch);
    assert.deepEqual(Array.from(input.iceServers),catalog.direct_ice_servers);
    assert.ok(input.validateCatalog(catalog));
    assert.ok(!input.validateCatalog({...catalog,host_installation_id:'different-host'}));
    const answer=await input.exchange('v=0\r\n');
    assert.equal(answer.runtime_epoch,epoch);
    return {socket:direct,directRtt:3,historyReadyMs:7,hostSetupMs:15,recommended:true,
      cancel(){direct.close();},async activate(){activated++;return direct;}};
  }};
  const {c,relay,epoch,catalog,frame,flush,handshake,payload,attempt,lastRelay,button}=relayFixture(directSwitch);
  assert.equal(button.textContent,'尝试直连');assert.equal(prepared,0);
  const stats=c.terminal.metrics;
  assert.equal(stats.directAttempts,0);assert.equal(stats.transportSwitches,0);
  assert.equal(payload(relay,1).direct_webrtc,1);
  attempt();await flush();
  const offer=payload(relay,27);
  assert.equal(offer.action,'offer');
  frame(relay,27,{request_id:offer.request_id,direct_id:'a'.repeat(32),ticket:'B'.repeat(43),sdp:'v=0\r\n',runtime_epoch:epoch});
  await flush();
  assert.equal(button.textContent,'切换直连');assert.equal(prepared,1);assert.equal(activated,0);assert.ok(!relay.closed);
  assert.equal(stats.directAttempts,1);assert.equal(stats.transportSwitches,0);
  assert.deepEqual({...stats.lastDirectMeasurement},{relayRttMs:12,directRttMs:3,historyReadyMs:7,hostSetupMs:15});
  button.onclick();await flush();
  assert.equal(activated,1);assert.ok(relay.closed);assert.equal(c.terminal.transport,'direct');
  const hello=payload(direct,1);
  assert.equal(direct.sent[0].op,1);assert.ok(!Object.hasOwn(hello,'token'));
  assert.equal(stats.transportSwitches,0);
  c.advance(18);
  frame(direct,2,{...catalog,capabilities:{multiplex:true}});
  assert.equal(c.terminal.connected,true);
  assert.deepEqual({...stats.lastTransportSwitch},{direction:'relayToDirect',waitMs:18});
  assert.equal(stats.transportSwitches,1);
  frame(direct,7,{...catalog,capabilities:{multiplex:true}});
  assert.equal(stats.transportSwitches,1);
  c.resize();assert.equal(c.terminal.transport,'direct');assert.equal(prepared,1);
  if(stoppedBy==='backgrounding'){
    const before=c.sockets.length;
    c.terminal.pause();assert.equal(direct.readyState,3);assert.equal(c.terminal.connected,false);
    assert.equal(c.sockets.length,before);c.terminal.resume();
  }else direct.onclose({code:4000});
  const fallback=lastRelay();
  assert.notEqual(fallback,relay);assert.equal(c.terminal.transport,'relay');
  assert.equal(stats.transportSwitches,1);
  c.advance(27);
  handshake(fallback);
  assert.equal(c.terminal.connected,true);assert.equal(c.terminal.transport,'relay');assert.equal(prepared,1);
  assert.equal(fallback.sent.some(packet=>packet.op===27),false);
  assert.equal(stats.directFailures,0);assert.equal(stats.directCancellations,0);
  const expectedFallback=Number(stoppedBy==='transport loss');
  assert.equal(stats.transportSwitches,1+expectedFallback);
  assert.deepEqual({...stats.transportSwitchDirections},{relayToDirect:1,directToRelay:expectedFallback});
  if(expectedFallback)assert.deepEqual({...stats.lastTransportSwitch},{direction:'directToRelay',waitMs:27});
  if(stoppedBy==='transport loss')assert.match(c.get('notice').textContent,/已回退中继/);
});

test('Android keeps Relay after ICE failure and abandons a manually retried offer when backgrounded',async()=>{
  let calls=0,retriedSignal,acceptedAnswer=false;
  const {c,relay,epoch,frame,flush,handshake,payload,attempt,lastRelay,button,setting}=relayFixture({
    async prepare(input){
      if(++calls===1)throw Error('private STUN diagnostics');
      retriedSignal=input.signal;
      await input.exchange('v=0\r\n');
      acceptedAnswer=true;
      assert.fail('an offer cancelled by backgrounding cannot produce an answer');
    }
  });
  attempt();await flush();
  assert.equal(calls,1);assert.equal(c.terminal.connected,true);assert.equal(relay.closed,undefined);
  const stats=c.terminal.metrics;
  assert.equal(stats.directAttempts,1);assert.equal(stats.directFailures,1);
  assert.equal(button.textContent,'尝试直连');
  assert.match(setting('status').textContent,/中继仍在使用/);
  assert.doesNotMatch(setting('status').textContent,/private|STUN/);
  assert.equal(relay.sent.some(packet=>packet.op===27),false);
  attempt();await flush();
  assert.equal(calls,2);assert.equal(retriedSignal.aborted,false);
  const offer=payload(relay,27);
  c.resize();assert.equal(calls,2);assert.equal(retriedSignal.aborted,false);
  c.terminal.pause();await flush();
  assert.equal(retriedSignal.aborted,true);assert.ok(relay.closed);
  c.terminal.resume();const fallback=lastRelay();handshake(fallback);
  frame(relay,27,{request_id:offer.request_id,direct_id:'a'.repeat(32),ticket:'B'.repeat(43),sdp:'v=0\r\n',runtime_epoch:epoch});
  await flush();
  assert.equal(c.terminal.connected,true);assert.equal(c.terminal.transport,'relay');assert.equal(calls,2);assert.equal(acceptedAnswer,false);
  assert.equal(button.textContent,'尝试直连');assert.equal(fallback.sent.some(packet=>packet.op===27),false);
  assert.equal(stats.directAttempts,2);assert.equal(stats.directFailures,1);
  assert.equal(stats.directCancellations,0);assert.equal(stats.transportSwitches,0);
});

test('Android counts a user cancellation separately from negotiation failures and path changes',async()=>{
  const {c,relay,flush,attempt,button}=relayFixture({
    async prepare(input){await input.exchange('v=0\r\n');assert.fail('user cancellation should reject the offer');}
  });
  attempt();await flush();
  assert.equal(button.textContent,'取消');
  button.onclick();await flush();
  const stats=c.terminal.metrics;
  assert.equal(c.terminal.connected,true);assert.ok(!relay.closed);
  assert.equal(stats.directAttempts,1);assert.equal(stats.directCancellations,1);
  assert.equal(stats.directFailures,0);assert.equal(stats.transportSwitches,0);
});
