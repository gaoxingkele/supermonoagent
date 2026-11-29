'use strict';
(function(root){
  const MAX_RESPONSE_MS=2500;
  const PING_RESPONSE_MS=1000;
  const PROBE_INTERVAL_MS=1000;
  const PROBE_LIMIT_MS=5000;
  const READY_LIMIT_MS=30000;
  const HEX_ID=/^[a-f0-9]{32}$/;
  const TICKET=/^[A-Za-z0-9_-]{43}$/;
  const HELLO_FLAGS=['history_context','history_resume','history_chunks','conversation_journal',
    'managed_conversation','managed_events','bots','workers','direct_webrtc'];
  const OPEN_ERRORS=['direct_aborted','direct_timeout','direct_unavailable','direct_invalid_signal','direct_closed'];

  function failure(code){return Object.assign(new Error(code),{code});}

  async function prepare({exchange,iceServers=[],expectedEpoch,hello={},subscription,validateCatalog,relayRtt,signal}={}){
    if(typeof exchange!=='function'||typeof validateCatalog!=='function'||
      typeof expectedEpoch!=='string'||!expectedEpoch.length||expectedEpoch.length>128){
      throw failure('direct_invalid_signal');
    }
    if(signal?.aborted)throw failure('direct_aborted');
    const node=typeof module==='object'&&module.exports;
    const transport=node?require('./direct-transport.js'):root.SmaDirectTransport;
    const framing=node?require('./terminal-client.js'):root.TerminalClient;
    if(!transport||!framing)throw failure('direct_unavailable');
    const encoder=new TextEncoder();
    const decoder=new TextDecoder('utf-8',{fatal:true});
    const attempt=new AbortController();
    let socket,pending,delay,deadline,activatePromise,shadowReplay;
    let state='opening';

    function detach(){
      signal?.removeEventListener('abort',abort);
      if(socket)socket.onmessage=socket.onerror=socket.onclose=null;
    }

    function stop(code){
      if(state==='closed'||state==='adopted')return;
      state='closed';
      clearTimeout(deadline);
      detach();
      attempt.abort();
      if(pending){
        clearTimeout(pending.timer);
        pending.reject(failure(code));
        pending=null;
      }
      if(delay){
        clearTimeout(delay.timer);
        delay.reject(failure(code));
        delay=null;
      }
      if(shadowReplay){
        const replay=shadowReplay;
        shadowReplay=null;
        clearTimeout(replay.timer);
        replay.reject(failure(code));
      }
      socket?.close();
    }

    function abort(){stop('direct_aborted');}
    function closed(){stop('direct_closed');}
    function expired(){stop('direct_timeout');}
    function send(op,payload){socket.send(framing.pack(op,payload));}
    function encode(value){return encoder.encode(JSON.stringify(value));}

    function request(op,payload,reply,check,timeout=MAX_RESPONSE_MS){
      if(state==='closed')return Promise.reject(failure('direct_closed'));
      return new Promise((resolve,reject)=>{
        pending={reply,check,resolve,reject,timer:setTimeout(expired,timeout)};
        try{send(op,payload);}catch{closed();}
      });
    }

    function sleep(ms){
      if(ms<=0)return Promise.resolve();
      return new Promise((resolve,reject)=>{
        delay={reject,timer:setTimeout(()=>{delay=null;resolve();},ms)};
      });
    }

    function checkCatalog(payload){return validateCatalog(JSON.parse(decoder.decode(payload)))===true;}

    function receiveHistory(payload){
      const {session,context,bytes}=framing.historyPayload(payload);
      const track=shadowReplay.waiting.get(session);
      if(!track)return;
      if(context.kind==='output'&&!track.gotReplay)return;
      if(context.v!==2||track.cursor&&context.stream_id!==track.cursor.stream_id||
          !track.cursor&&context.kind!=='snapshot')return stop('direct_scope_changed');
      const frame=framing.historyFrameBytes(context,bytes,track.cursor);
      if(!frame||frame.position===null)return stop('direct_invalid_response');
      track.cursor={position:frame.position,epoch:context.epoch,stream_id:context.stream_id};
      track.gotReplay=true;
      settleHistory();
    }

    function settleHistory(){
      for(const [session,track] of shadowReplay.waiting){
        if(track.end!==null&&track.gotReplay&&track.cursor.position>=track.end)shadowReplay.waiting.delete(session);
      }
      if(!shadowReplay.waiting.size){
        const replay=shadowReplay;
        shadowReplay=null;
        clearTimeout(replay.timer);
        replay.resolve(performance.now()-replay.started);
      }
    }

    function receiveHistoryCatalog(payload){
      const catalog=JSON.parse(decoder.decode(payload));
      if(validateCatalog(catalog)!==true)return stop('direct_scope_changed');
      for(const [id,track] of shadowReplay.waiting){
        const end=catalog.controls?.[id]?.history_end;
        if(!Number.isSafeInteger(end)||end<0||track.originalPosition>end)return stop('direct_scope_changed');
        track.end=end;
      }
      settleHistory();
    }

    function verifyHistory(){
      if(!subscription?.sessions?.length)return Promise.resolve(0);
      const {sessions,history_after,managed_after}=subscription;
      const waiting=new Map();
      for(const id of sessions){
        const cursor=history_after?.[id]||null;
        waiting.set(id,{end:null,cursor,originalPosition:cursor?.position??0,gotReplay:false});
      }
      return new Promise((resolve,reject)=>{
        shadowReplay={waiting,resolve,reject,started:performance.now(),timer:setTimeout(expired,MAX_RESPONSE_MS)};
        try{send(16,encode({sessions,history_after,managed_after}));}catch{closed();}
      });
    }

    function receive(event){
      try{
        const {op,payload}=framing.unpack(event.data);
        if(op===7){
          if(!checkCatalog(payload))stop('direct_scope_changed');
          return;
        }
        if(op===23&&shadowReplay){receiveHistory(payload);return;}
        if(op===2&&shadowReplay){receiveHistoryCatalog(payload);return;}
        if(!pending||pending.reply!==op)return;
        if(!pending.check(payload)){
          stop(op===2?'direct_scope_changed':'direct_invalid_response');
          return;
        }
        const {timer,resolve}=pending;
        clearTimeout(timer);
        pending=null;
        // Subsequent frames belong to the application once activation is acknowledged.
        if(state==='activating')socket.onmessage=null;
        resolve();
      }catch{stop('direct_invalid_response');}
    }

    async function offer(sdp,abortSignal){
      const result=await exchange(sdp,abortSignal);
      if(!result||typeof result.direct_id!=='string'||!HEX_ID.test(result.direct_id)||
        typeof result.ticket!=='string'||!TICKET.test(result.ticket)||result.runtime_epoch!==expectedEpoch){
        throw failure('direct_invalid_signal');
      }
      return result;
    }

    function responseMatches(payload,expected){
      const response=JSON.parse(decoder.decode(payload));
      return !!response&&typeof response==='object'&&Object.keys(response).length===Object.keys(expected).length&&
        Object.entries(expected).every(([key,value])=>response[key]===value);
    }

    async function measure(){
      deadline=setTimeout(expired,PROBE_LIMIT_MS);
      const start=performance.now(),rtts=[];
      for(let probe=0;probe<4;probe++){
        await sleep(start+probe*PROBE_INTERVAL_MS-performance.now());
        const sent=performance.now();
        const value=`direct:${probe}:${sent}`;
        await request(10,encoder.encode(value),11,body=>decoder.decode(body)===value,PING_RESPONSE_MS);
        rtts.push(performance.now()-sent);
      }
      clearTimeout(deadline);
      rtts.sort((a,b)=>a-b);
      return (rtts[1]+rtts[2])/2;
    }

    signal?.addEventListener('abort',abort,{once:true});
    try{
      const connection=await transport.open({exchange:offer,iceServers,signal:attempt.signal});
      socket=connection.socket;
      if(state==='closed'||socket.readyState!==1)throw failure('direct_closed');
      socket.onmessage=receive;
      socket.onerror=closed;
      socket.onclose=closed;
      const {direct_id,ticket}=connection.signal;
      await request(27,encode({action:'claim',direct_id,ticket}),27,
        body=>responseMatches(body,{action:'claimed',direct_id,runtime_epoch:expectedEpoch}));
      const capabilities={multiplex:true,reliable:true};
      for(const flag of HELLO_FLAGS)if(hello?.[flag]===1)capabilities[flag]=1;
      if(subscription?.sessions?.length)Object.assign(capabilities,{history_context:1,history_resume:1,history_chunks:1});
      await request(1,encode(capabilities),2,checkCatalog);
      const historyReadyMs=await verifyHistory();
      const directRtt=await measure();
      if(state==='closed'||socket.readyState!==1)throw failure('direct_closed');
      state='ready';
      deadline=setTimeout(expired,READY_LIMIT_MS);
      const recommended=Number.isFinite(relayRtt)&&relayRtt>0&&directRtt<=relayRtt*.8;
      function activate(){
        if(activatePromise)return activatePromise;
        if(state!=='ready')return Promise.reject(failure('direct_closed'));
        clearTimeout(deadline);
        state='activating';
        activatePromise=Promise.resolve().then(()=>{
          // Clear the shadow subscription so the adopted client can replay
          // from its newer Relay cursor, including output during the handoff.
          if(subscription?.sessions?.length)send(16,encode({sessions:[]}));
          return request(27,encode({action:'activate',direct_id,runtime_epoch:expectedEpoch}),27,
            body=>responseMatches(body,{action:'active',direct_id}));
        }).then(()=>{
          if(state==='closed'||socket.readyState!==1)throw failure('direct_closed');
          state='adopted';
          detach();
          return socket;
        }).catch(reason=>{
          stop(reason.code);
          throw reason;
        });
        return activatePromise;
      }
      const hostSetupMs=connection.signal.host_setup_ms;
      return {socket,directRtt,historyReadyMs,hostSetupMs:Number.isFinite(hostSetupMs)&&hostSetupMs>=0?hostSetupMs:null,
        recommended,activate,cancel:abort};
    }catch(reason){
      stop('direct_closed');
      if(state==='closed'&&socket?.readyState===1)socket.close();
      const known=OPEN_ERRORS.includes(reason?.code)||reason?.code==='direct_invalid_response'||reason?.code==='direct_scope_changed';
      throw failure(known?reason.code:'direct_failed');
    }
  }

  const api={prepare};
  if(typeof module==='object'&&module.exports)module.exports=api;
  else root.SmaDirectSwitch=api;
})(globalThis);
