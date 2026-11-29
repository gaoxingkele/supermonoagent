'use strict';
(function(root){
  const CHUNK_BYTES=16*1024;
  const RECORD_BYTES=1024*1024;
  const HEADER_BYTES=4;
  const BUFFERED_BYTES=2*(RECORD_BYTES+HEADER_BYTES);
  const SIGNAL_BYTES=64*1024;
  const OPEN_TIMEOUT=10000;

  function error(code){
    return Object.assign(new Error(code),{code});
  }

  function bytes(value){
    if(value instanceof ArrayBuffer)return new Uint8Array(value);
    if(value instanceof Uint8Array)return value;
    throw error('direct_invalid_frame');
  }

  function createSocket(peer,channel,terminateOpening,removeAbort){
    const header=new Uint8Array(HEADER_BYTES);
    const headerView=new DataView(header.buffer);
    let headerSize=0,body=null,bodySize=0,state=0;
    let receiver=null,pending=[],pendingBytes=0;
    const messageListeners=[new Map(),new Map()];

    function captureFor(options){return typeof options==='boolean'?options:!!options?.capture;}

    class Socket extends EventTarget{
      binaryType='arraybuffer';
      onclose=null;
      onerror=null;

      get readyState(){return state;}
      get bufferedAmount(){return channel.bufferedAmount;}
      get onmessage(){return receiver;}
      set onmessage(handler){
        receiver=handler;
        if(typeof receiver==='function')queueMicrotask(drain);
      }

      addEventListener(type,listener,options){
        if(type!=='message')return super.addEventListener(type,listener,options);
        if(!listener||options?.signal?.aborted)return;
        const capture=captureFor(options),registry=messageListeners[Number(capture)];
        if(registry.has(listener))return;
        const forget=()=>this.removeEventListener(type,listener,capture);
        const wrapped=event=>{
          if(options?.once)forget();
          if(typeof listener==='function')listener.call(this,event);
          else listener.handleEvent?.(event);
        };
        super.addEventListener(type,wrapped,options);
        registry.set(listener,{wrapped,signal:options?.signal,forget});
        options?.signal?.addEventListener('abort',forget,{once:true});
        queueMicrotask(drain);
      }

      removeEventListener(type,listener,options){
        if(type!=='message')return super.removeEventListener(type,listener,options);
        const capture=captureFor(options),registry=messageListeners[Number(capture)];
        const registration=registry.get(listener);
        if(!registration)return;
        registry.delete(listener);
        registration.signal?.removeEventListener('abort',registration.forget);
        super.removeEventListener(type,registration.wrapped,capture);
      }

      send(value){
        if(state!==1)throw error('direct_closed');
        const payload=bytes(value);
        if(!payload.length||payload.length>RECORD_BYTES)throw error('direct_invalid_frame');
        const size=HEADER_BYTES+payload.length;
        if(channel.bufferedAmount+size>BUFFERED_BYTES){
          fail('direct_backpressure');
          throw error('direct_backpressure');
        }
        const record=new Uint8Array(size);
        new DataView(record.buffer).setUint32(0,payload.length,true);
        record.set(payload,HEADER_BYTES);
        try{
          for(let offset=0;offset<size;offset+=CHUNK_BYTES){
            channel.send(record.subarray(offset,offset+CHUNK_BYTES));
          }
        }catch{
          fail('direct_failed');
          throw error('direct_failed');
        }
      }
      close(){finish(1000);}
    }

    const socket=new Socket();

    function dispatch(type,detail){
      const handler=socket['on'+type];
      try{if(typeof handler==='function')handler.call(socket,detail);}
      finally{socket.dispatchEvent(Object.assign(new Event(type),detail));}
    }

    function drain(){
      while(state===1&&pending.length&&(typeof receiver==='function'||messageListeners.some(registry=>registry.size))){
        const data=pending.shift();
        pendingBytes-=data.byteLength;
        dispatch('message',{data});
      }
    }

    function receive(event){
      if(state!==1)return;
      let chunk;
      try{chunk=bytes(event.data);}catch{fail('direct_invalid_frame');return;}
      if(!chunk.length||chunk.length>CHUNK_BYTES){fail('direct_invalid_frame');return;}
      let offset=0;
      while(offset<chunk.length){
        if(body===null){
          const count=Math.min(HEADER_BYTES-headerSize,chunk.length-offset);
          header.set(chunk.subarray(offset,offset+count),headerSize);
          offset+=count;
          headerSize+=count;
          if(headerSize<HEADER_BYTES)break;
          const size=headerView.getUint32(0,true);
          if(!size||size>RECORD_BYTES){fail('direct_invalid_frame');return;}
          body=new Uint8Array(size);
        }
        const count=Math.min(body.length-bodySize,chunk.length-offset);
        body.set(chunk.subarray(offset,offset+count),bodySize);
        offset+=count;
        bodySize+=count;
        if(bodySize<body.length)continue;
        pending.push(body.buffer);
        pendingBytes+=body.length;
        body=null;
        bodySize=headerSize=0;
        if(pendingBytes>BUFFERED_BYTES||pending.length>256){fail('direct_backpressure');return;}
      }
      drain();
    }

    let resolveOpen;
    const opened=new Promise(resolve=>{resolveOpen=resolve;});
    function markOpen(){
      if(state!==0)return;
      state=1;
      resolveOpen();
    }
    function remoteClose(){finish(1006,'direct_closed');}
    function channelError(){fail('direct_failed');}
    function peerChanged(){
      if(['failed','closed'].includes(peer.connectionState)||peer.connectionState==='disconnected'&&state===1){
        fail('direct_failed');
      }
    }
    function ignoreAdditionalChannel(event){event.channel.close();}
    function fail(code){finish(1006,code,true);}
    function finish(code,reason='',failed=false){
      if(state===3)return;
      const wasOpen=state===1;
      state=3;
      body=null;
      pending=[];
      pendingBytes=0;
      for(const [capture,registry] of messageListeners.entries()){
        for(const listener of registry.keys())socket.removeEventListener('message',listener,Boolean(capture));
      }
      removeAbort();
      channel.removeEventListener('open',markOpen);
      channel.removeEventListener('close',remoteClose);
      channel.removeEventListener('error',channelError);
      channel.removeEventListener('message',receive);
      peer.removeEventListener('connectionstatechange',peerChanged);
      peer.removeEventListener('datachannel',ignoreAdditionalChannel);
      channel.close();
      peer.close();
      terminateOpening(reason||'direct_closed');
      if(wasOpen)queueMicrotask(()=>{
        try{if(failed)dispatch('error',{error:error(reason)});}
        finally{dispatch('close',{code,reason,wasClean:code===1000});}
      });
    }

    channel.binaryType='arraybuffer';
    channel.addEventListener('open',markOpen);
    channel.addEventListener('close',remoteClose);
    channel.addEventListener('error',channelError);
    channel.addEventListener('message',receive);
    peer.addEventListener('connectionstatechange',peerChanged);
    peer.addEventListener('datachannel',ignoreAdditionalChannel);
    if(channel.readyState==='open')markOpen();
    return {socket,opened,fail};
  }

  function validSDP(sdp){return typeof sdp==='string'&&sdp.length>0&&sdp.length<=SIGNAL_BYTES;}

  async function open({exchange,iceServers=[],rtcFactory=config=>new root.RTCPeerConnection(config),
                       signal,timeout=OPEN_TIMEOUT}={}){
    if(signal?.aborted)throw error('direct_aborted');
    if(typeof exchange!=='function'||!Number.isFinite(timeout)||timeout<=0||timeout>OPEN_TIMEOUT||
      !Array.isArray(iceServers)||iceServers.length>4||iceServers.some(url=>
        typeof url!=='string'||url.length>256||!/^stuns?:[^\s/?#@]+$/i.test(url))){
      throw error('direct_invalid_signal');
    }
    const attempt=new AbortController();
    let peer,link,opening=true,removeGatherListener=()=>{};
    const abort=()=>{
      const failure=error('direct_aborted');
      if(opening)attempt.abort(failure);
      else link.fail(failure.code);
    };
    const removeAbort=()=>signal?.removeEventListener('abort',abort);
    const rejected=new Promise((_,reject)=>{
      attempt.signal.addEventListener('abort',()=>reject(attempt.signal.reason),{once:true});
    });
    rejected.catch(()=>{});
    // The same deadline covers gathering, the authenticated exchange and channel open.
    const wait=promise=>Promise.race([promise,rejected]);
    const timer=setTimeout(()=>attempt.abort(error('direct_timeout')),timeout);
    signal?.addEventListener('abort',abort,{once:true});
    try{
      try{
        peer=rtcFactory({iceServers:iceServers.map(urls=>({urls}))});
        const channel=peer.createDataChannel('sma-direct',{ordered:true});
        link=createSocket(peer,channel,code=>{if(opening)attempt.abort(error(code));},removeAbort);
      }catch{throw error('direct_unavailable');}
      const offer=await wait(peer.createOffer());
      await wait(peer.setLocalDescription(offer));
      if(peer.iceGatheringState!=='complete'){
        await wait(new Promise(resolve=>{
          function gathered(){if(peer.iceGatheringState==='complete')resolve();}
          peer.addEventListener('icegatheringstatechange',gathered);
          removeGatherListener=()=>peer.removeEventListener('icegatheringstatechange',gathered);
          gathered();
        }));
        removeGatherListener();
      }
      const sdp=peer.localDescription?.sdp;
      if(!validSDP(sdp))throw error('direct_invalid_signal');
      const answer=await wait(exchange(sdp,attempt.signal));
      if(!validSDP(answer?.sdp))throw error('direct_invalid_signal');
      await wait(peer.setRemoteDescription({type:'answer',sdp:answer.sdp}));
      await wait(link.opened);
      if(link.socket.readyState!==1)throw error('direct_closed');
      opening=false;
      return {socket:link.socket,signal:answer};
    }catch(failure){
      const reason=attempt.signal.aborted?attempt.signal.reason:failure;
      opening=false;
      attempt.abort(error('direct_failed'));
      removeAbort();
      if(link)link.socket.close();
      else peer?.close();
      if(['direct_aborted','direct_timeout','direct_unavailable','direct_closed','direct_invalid_signal',
          'direct_failed','direct_invalid_frame','direct_backpressure'].includes(reason?.code)){
        throw error(reason.code);
      }
      throw error('direct_failed');
    }finally{
      clearTimeout(timer);
      removeGatherListener();
    }
  }

  const api={open};
  if(typeof module==='object'&&module.exports)module.exports=api;
  else root.SmaDirectTransport=api;
})(globalThis);
