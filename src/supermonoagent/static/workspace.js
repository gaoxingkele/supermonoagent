/* Concurrent host directories and byte-preserving, owner-bound xterm views. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const footerTools=$('terminal-tools'),footerToggle=$('terminal-tools-toggle');
  function setFooterTools(open){
    footerTools.toggleAttribute('data-open',open);
    footerToggle.setAttribute('aria-expanded',String(open));
  }
  footerToggle?.addEventListener('click',()=>setFooterTools(!footerTools.hasAttribute('data-open')));
  document.addEventListener('pointerdown',event=>{
    if(footerTools?.hasAttribute('data-open')&&!footerTools.contains(event.target)&&!footerToggle.contains(event.target))setFooterTools(false);
  });
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&footerTools?.hasAttribute('data-open')){setFooterTools(false);footerToggle.focus();}
  });
  const C = window.TerminalClient;
  const encoder = new TextEncoder(), decoder = new TextDecoder();
  const params = new URLSearchParams(location.search);
  $('app').toggleAttribute('data-desktop-shell',params.get('shell')==='desktop');
  const agentAssetBase=new URL('agent-modes/',document.currentScript.src),agentAssetQuery=new URL(document.currentScript.src).search;
  const launch = new URLSearchParams(location.hash.slice(1));
  const explicitToken=launch.has('token')||params.has('token');
  const read = (storage, key) => { try { return storage.getItem(key) || ''; } catch { return ''; } };
  const save = (storage, key, value) => { try { value ? storage.setItem(key, value) : storage.removeItem(key); } catch {} };
  let highlightEnabled=read(localStorage,'sma.workspace.highlight')!=='off';
  let config = {relay: params.get('direct')==='1'?'':params.get('relay') || read(localStorage, 'sma.workspace.relay'),
    code: params.get('direct')==='1'?'':params.get('code') || read(localStorage, 'sma.workspace.code'),
    token: launch.get('token') || params.get('token') || read(sessionStorage, 'sma.workspace.token') || read(localStorage, 'sma.workspace.token'),
    authMode:explicitToken||params.get('direct')==='1'?'manual':read(localStorage,'sma.workspace.auth-mode')||'manual'};
  let renderer = C.rendererName(params.get('renderer') || read(localStorage, 'sma.workspace.renderer'));
  let catalog = [], panes = new Map(), openTabs = [], active = '', layout = null;
  const parkedWorkspaceViews=new WeakMap();
  let lastParkedHost=null,workspaceSelection=0,localWorkspacePreference='';
  let feedFocus=null;
  const feedTargetWaiters=new Set();
  let userConnectedOnce = false, maximized = false, ctrl = false;
  let windowOrder=read(localStorage,'sma.workspace.window-order')==='hot'?'hot':'grouped';
  let renameWindow = null, terminateSession = null, terminateSequence = 0, connectionOwner = null;
  let homeConfig={...config}, savedHosts=loadHosts(), selectedHost='local', editingHost='', homeRelays=[], primaryWorkspaceBackend='';
  let relayProfiles=loadRelayProfiles(),profileLegacy='connection',roomMenu=null;
  let nativeConnections=null,nativeConnectionWriting=false;
  const nativeRemembered=new Map();
  let runtimeDefaultToken='',prefilledTokenTarget='',defaultTokenEdited=false;
  let relayProbe=null;
  const daemonMonitor={hostID:'',timer:null,pending:null,sequence:0,denied:null};
  const hosts=new Map(), directories=new Map(), relayAccounts=new Map();
  let restoredUI=null,restoreWithoutFocus=false;
  try{const raw=read(sessionStorage,'sma.workspace.ui-state');if(raw.length<=65536){const value=JSON.parse(raw||'null');if(value&&Array.isArray(value.tabs))restoredUI=value;}}catch{}
  const restoringKeys=new Set(restoredUI?.tabs.filter(value=>{try{const pair=JSON.parse(value);return pair.length===2&&pair.every(item=>typeof item==='string');}catch{return false;}})||[]);
  function restorePaneViews(host){
    if(!restoredUI)return;
    const ids=catalog.filter(win=>win.host===host).flatMap(win=>win.sessions.map(session=>session.id));
    for(const id of ids)if(restoringKeys.has(id)){
      if(restoreWithoutFocus||localWorkspacePreference){
        if(!panes.has(id))createPane(id).el.hidden=true;
        if(!openTabs.includes(id))openTabs.push(id);
      }else openView(id,false);
      restoringKeys.delete(id);
    }
    if(!restoreWithoutFocus&&!localWorkspacePreference&&restoredUI.active&&panes.has(restoredUI.active))openView(restoredUI.active,false);
    if(!restoringKeys.size){
      const tree=(value,depth=0)=>{if(depth>16)return null;if(typeof value==='string')return panes.has(value)?value:null;
        if(!value||!['horizontal','vertical'].includes(value.direction))return null;const a=tree(value.a,depth+1),b=tree(value.b,depth+1);
        return a&&b?{direction:value.direction,ratio:Math.max(15,Math.min(85,Number(value.ratio)||50)),a,b}:a||b;};
      const restored=tree(restoredUI.layout);
      if(restoreWithoutFocus||localWorkspacePreference){
        const previous=panes.has(restoredUI.active)?restoredUI.active:firstLeaf(restored),pane=panes.get(previous);
        if(restored&&pane){lastParkedHost=pane.host;parkedWorkspaceViews.set(pane.host,{active:previous,layout:restored,maximized:false});}
      }else layout=restored||layout;
      restoredUI=null;save(sessionStorage,'sma.workspace.ui-state','');renderLayout();subscribe();
    }
  }
  let accountLogin=null,accountLoginGeneration=0,workspaceAuthorization=null,connectionAuthorization=null;
  const mobile = () => matchMedia('(max-width:600px)').matches;
  const desktopMode = () => params.get('shell') === 'desktop' || !mobile();
  const metrics = {socketsOpened:0, receivedBytes:0, transmittedBytes:0, outputFrames:0, snapshots:0, historyResumes:0, historyRecoveries:0,
    renderMilliseconds:0, parsedBytes:0, reconnects:0, rendererFallbacks:0, lastPongMs:null,
    managedStatusRequests:0,managedStatusBytes:0,managedEventsReceived:0,managedEventGaps:0,
    managedReconciles:0,managedLastEventLatency:null,
    directAttempts:0,directFailures:0,directCancellations:0,transportSwitches:0,
    transportSwitchDirections:{relayToDirect:0,directToRelay:0},lastDirectMeasurement:null,lastTransportSwitch:null};
  const key=(host,id)=>JSON.stringify([host.id,id]);
  const currentHost=()=>hosts.get(selectedHost);
  const owner=host=>({host,generation:host.generation});
  const validOwner=context=>!!context&&hosts.get(context.host.id)===context.host&&context.generation===context.host.generation;
  const livePane=pane=>!!pane&&panes.get(pane.sid)===pane&&validOwner(pane);
  function scheduleFit(pane){if(!pane)return;const context=owner(pane.host);requestAnimationFrame(()=>{if(validOwner(context)&&livePane(pane))fitPane(pane);});}
  function scheduleVisibleFit(){for(const id of visibleIDs())scheduleFit(panes.get(id));}
  class HostConnection {
    constructor(id,name,settings){
      Object.assign(this,{id,name,config:{...settings},ws:null,generation:0,retry:0,retryTimer:0,pingTimer:0,
        connected:false,supported:false,helloSent:false,catalog:[],groups:[],controls:{},capabilities:{},identity:{},activity:new Map(),agents:new Map(),
        selectedGroup:'',collapsed:read(sessionStorage,'sma.workspace.collapsed.'+id)==='true',initialCatalog:true,pendingNewSession:null,subscriptionSignature:'',
        phase:'offline',error:'',pingSentAt:null,daemonInfo:null,relayVersion:null,meter:new C.ConnectionMeter(performance.now()),rates:{tx:0,rx:0},
        managedCalibrationTail:Promise.resolve()});
    }
  }
  function aggregateCatalog(){
    catalog=[...hosts.values()].flatMap(host=>host.catalog.map(win=>({...win,host,raw:win.id,id:key(host,win.id),
      group:key(host,win.group||'default'),sessions:(win.sessions||[]).map(session=>({...session,learnedAgent:host.agents.get(session.id)||session.learnedAgent||'',raw:session.id,id:key(host,session.id)}))})));
  }
  function catalogCounts(windows){
    let terminals=0,occupied=0;
    for(const win of windows){const count=win.sessions?.length||0;terminals+=count;if(count)occupied++;}
    return {terminals,occupied,empty:windows.length-occupied};
  }
  const presets = [ ['powershell','PowerShell'], ['pwsh','PowerShell 7'], ['cmd','CMD'], ['claude','Claude'], ['codex','Codex'], ['kimi','Kimi Code'] ];
  const node = (tag, className, text) => { const el = document.createElement(tag); if(className)el.className=className;if(text!==undefined)el.textContent=text;return el; };
  const button = (text, title, action) => { const b=node('button','',text);b.type='button';b.title=title;b.setAttribute('aria-label',title);b.onclick=action;return b; };
  const sessionInfo = sid => { for(const win of catalog){const session=(win.sessions||[]).find(s=>s.id===sid);if(session)return {win,session};}return null; };
  const visibleIDs = () => { if(!layout)return [];if(mobile()||maximized)return active?[active]:[];const ids=[];const walk=n=>{if(typeof n==='string')ids.push(n);else if(n){walk(n.a);walk(n.b);}};walk(layout);return [...new Set(ids)]; };
  const notice = message => { $('notice').textContent=message;$('notice').hidden=!message; };
  const urlMenu={menu:null,pending:new Map(),seq:0};let urlMenuAnchor=null;
  document.addEventListener('pointerdown',event=>{
    if(event.target instanceof Element&&!event.target.closest('.url-menu'))closeUrlMenu();
    const paneEl=event.target instanceof Element?event.target.closest('.pane'):null;
    if(paneEl)urlMenuAnchor={x:event.clientX,y:event.clientY,paneEl};
  },true);
  document.addEventListener('keydown',event=>{if(event.key==='Escape')closeUrlMenu();},true);
  document.addEventListener('click',event=>{
    const anchor=event.target instanceof Element?event.target.closest('a[href]'):null;
    if(!anchor)return;
    const href=anchor.getAttribute('href')||'';
    if(!/^https?:\/\//i.test(href))return;
    const api=window.pywebview?.api;
    if(api&&typeof api.open_external==='function'){
      event.preventDefault();event.stopPropagation();
      api.open_external(href);
    }
  },true);
  function closeUrlMenu(){if(!urlMenu.menu)return;urlMenu.menu.remove();urlMenu.menu=null;}
  function openExternalUrl(url){
    if(typeof url!=='string'||!url)return;
    if(/^www\./i.test(url))url='https://'+url;
    let parsed;try{parsed=new URL(url);}catch{return;}
    if(parsed.protocol!=='http:'&&parsed.protocol!=='https:')return;
    showUrlMenu(url);
  }
  function showUrlMenu(url){
    closeUrlMenu();
    const menu=node('div','url-menu');menu.setAttribute('role','menu');
    const paneEl=urlMenuAnchor?.paneEl,pane=paneEl?[...panes.values()].find(p=>p.el===paneEl):null;
    const openOnHost=()=>{
      closeUrlMenu();
      const api=window.pywebview?.api;
      if(api&&typeof api.open_external==='function'){api.open_external(url);return;}
      const host=pane?.host||[...hosts.values()].find(h=>h.connected&&h.capabilities.url_open===true);
      if(!host||host.capabilities.url_open!==true){notice('此连接的后台不支持在电脑上打开链接。');return;}
      const request='url-'+(++urlMenu.seq);urlMenu.pending.set(request,performance.now());
      if(!send(owner(host),25,{request,url})){urlMenu.pending.delete(request);notice('链接请求未能发送。');}
    };
    const openOnDevice=()=>{
      closeUrlMenu();
      const api=window.pywebview?.api;
      if(api&&typeof api.open_external==='function'){api.open_external(url);return;}
      try{window.open(url,'_blank','noopener');}catch{}
    };
    menu.append(
      button('在电脑上打开','在运行此终端的电脑上用浏览器打开',openOnHost),
      button('在本设备打开','在当前正在看的设备浏览器中打开',openOnDevice)
    );
    document.body.append(menu);urlMenu.menu=menu;
    const x=Math.max(8,Math.min(urlMenuAnchor?.x??innerWidth/2,innerWidth-menu.offsetWidth-8));
    const y=Math.max(8,Math.min(urlMenuAnchor?.y??innerHeight/2,innerHeight-menu.offsetHeight-8));
    menu.style.left=x+'px';menu.style.top=y+'px';
  }
  function status(text) { $('status').textContent=text;$('status').title=text; }
  function socketSend(host,message){
    if(!host?.ws||host.ws.readyState!==WebSocket.OPEN)return false;
    host.ws.send(message);metrics.transmittedBytes+=host.meter.sent(message);return true;
  }
  function send(context,op,value,allowPartialRedraw=true){
    if(!validOwner(context))return false;
    const host=context.host;if(!host.connected||!host.supported||host.directFrozen)return false;
    if(op===16&&allowPartialRedraw&&Array.isArray(value?.sessions))markReplayRequested(host,value.sessions);
    return socketSend(host,C.pack(op,value instanceof Uint8Array?value:encoder.encode(JSON.stringify(value))));
  }
  // A subscribe/refresh request expects one replay per listed session; that replay may
  // repaint even when it is partial. Unsolicited live snapshots are rate-limited instead.
  function markReplayRequested(host,sessions){
    const now=performance.now();
    for(const pane of panes.values())if(pane.host===host&&sessions.includes(pane.raw))pane.replayRequestedAt=now;
  }
  // Journal reads have a separate negotiated RPC; they never enter the PTY parser.
  const journalPending=new Map();let journalSequence=0, feedArchive=null;
  function journalTarget(pane){
    if(!livePane(pane))throw Error('journal_target_changed');
    const host=pane.host;
    return {pane,host,ws:host.ws,generation:host.generation,token:host.config.token,relay:host.config.relay,
      room:host.config.code,auth:host.config.authMode,account:accountFor(host.config.relay)?.session};
  }
  function journalCurrent(target){
    const {pane,host}=target;
    return livePane(pane)&&host.ws===target.ws&&host.generation===target.generation
      &&host.config.token===target.token&&host.config.relay===target.relay&&host.config.code===target.room
      &&host.config.authMode===target.auth&&accountFor(host.config.relay)?.session===target.account;
  }
  function journalArchiveCurrent(target){
    const {pane,host}=target;
    return panes.get(pane.sid)===pane&&hosts.get(host.id)===host&&host.config.token===target.token
      &&host.config.relay===target.relay&&host.config.code===target.room&&host.config.authMode===target.auth
      &&accountFor(host.config.relay)?.session===target.account;
  }
  function rejectJournalHost(host){
    for(const [id,pending] of journalPending)if(pending.target.host===host){clearTimeout(pending.timer);journalPending.delete(id);pending.reject(pending.bot?botError('disconnected'):Error('journal_target_changed'));}
    if(feedArchive?.host===host){feedArchive.viewer.dispose();feedArchive=null;}
    for(const pane of panes.values())if(pane.host===host){
      let archived=false;try{archived=journalArchiveCurrent(pane.journalDialogTarget)&&!!centralJournalURL(pane.journalDialogTarget);}catch{}
      if(!archived){pane.journalDialog?.dispose();pane.journalDialog=null;}
      restoreJournalTerminal(pane,false);
    }
  }
  function receiveJournal(host,value,frameBytes){
    const pending=journalPending.get(value?.request_id);if(!pending||pending.target.host!==host)return;
    if(pending.action==='managed_status')metrics.managedStatusBytes+=frameBytes;
    clearTimeout(pending.timer);journalPending.delete(value.request_id);
    if(!(pending.isCurrent?pending.isCurrent():journalCurrent(pending.target)))pending.reject(pending.bot?botError('disconnected'):Error('journal_target_changed'));
    else if(value.ok===true)pending.resolve(value.result);
    else pending.reject(pending.bot||pending.action==='create_managed_workspace'?
      botError(value.error||'unavailable'):journalResponseError(value.error));
  }
  function journalResponseError(code){
    return Error(['invalid_project_root','invalid_provider_session_id','source_identity_ambiguous'].includes(code)?
      code:'journal_request_failed');
  }
  function botError(code){return Object.assign(new Error(code),{code});}
  const directHello={multiplex:true,reliable:true,history_context:1,history_resume:1,history_chunks:1,
    conversation_journal:1,managed_conversation:1,managed_events:1,managed_workspace_create:1,bots:1,workers:1,coordinator:1};
  const measuredMs=value=>Number.isFinite(value)&&value>=0?value:null;
  function recordTransportSwitch(host){
    const handoff=host.transportHandoff;
    if(!handoff)return;
    host.transportHandoff=null;
    metrics.transportSwitches++;metrics.transportSwitchDirections[handoff.direction]++;
    metrics.lastTransportSwitch={direction:handoff.direction,waitMs:measuredMs(performance.now()-handoff.startedAt)};
  }
  function directAvailable(host){return !!(host?.connected&&(host.directSocket||
    host.config.code&&host.config.authMode!=='account'&&host.capabilities.direct_webrtc===1&&host.directEpoch&&window.SmaDirectSwitch));}
  const automaticDirectOptions=new WeakMap();
  let backgroundDirectHost=null,directSettingsRefresh=null;
  function nativeDirectView(){return params.get('shell')==='desktop'&&!!params.get('native_window')&&location.hostname==='127.0.0.1';}
  function automaticDirectEligible(host){return nativeDirectView()&&typeof window.pywebview?.api?.direct_host_settings==='function'&&
    host?.connected&&host.journalCatalogOwner&&!!host.cockpitInstallationId&&!host.directSocket&&!host.localWorkspaceBackend&&
    host.config.authMode==='manual'&&!!host.config.code&&!!host.config.token&&!(host.id==='local'&&params.get('channel'));}
  function automaticDirectOption(host){
    const option=automaticDirectOptions.get(host);
    return option&&option.installation===host.cockpitInstallationId&&option.authority===managedAuth(host)?option:null;
  }
  function refreshDirectControl(){
    const background=backgroundDirectHost?.directAttempt;
    if(background&&!background.current()){closeDirectAttempt(backgroundDirectHost);return;}
    const attempt=currentHost()?.directAttempt,entry=$('desktop-direct-settings');
    if(entry){
      entry.hidden=!nativeDirectView();
      const ready=attempt?.automatic&&attempt.current()&&attempt.candidate?.socket.readyState===WebSocket.OPEN;
      if(ready)entry.dataset.probe='ready';else delete entry.dataset.probe;
      entry.title=ready?'直连设置 · 已探测到直连，可确认切换':'直连设置';
    }
    directSettingsRefresh?.();
  }
  function maybeProbeDirect(host){
    if(!automaticDirectEligible(host)||!directAvailable(host)||host.directAttempt||typeof window.RTCPeerConnection!=='function')return;
    const option=automaticDirectOption(host);
    if(option&&!option.used)void openDirect(true);
  }
  function directConnectionStatus(host){
    if(!host?.connected)return '当前电脑未连接。';
    if(host.directSocket)return '当前使用直连，可以切回中继。';
    if(!host.config.code)return '当前是本机连接，无需切换中继或直连。';
    if(host.config.authMode==='account')return '当前通过账号授权使用中继。尝试直连需要当前电脑的房间 Token。';
    if(!window.SmaDirectSwitch||typeof window.RTCPeerConnection!=='function')return '当前查看端无法建立 WebRTC 直连。';
    if(!directAvailable(host))return '当前使用中继。对端后台尚未提供直连，可能需要开启设置或升级。';
    return '当前使用中继。可以先探测直连，再决定是否切换。';
  }

  async function openDirectSettings(){
    const host=currentHost(),api=window.pywebview?.api;
    const dialog=node('dialog');dialog.setAttribute('aria-label','直连设置');
    const header=node('div','dialog-heading');
    const close=button('关闭','关闭直连设置',()=>dialog.close());
    header.append(node('h2',null,'直连设置'),close);
    const connection=node('p',null,directConnectionStatus(host));connection.setAttribute('role','status');
    const tryDirect=button('尝试直连','尝试直连',()=>{
      if(currentHost()!==host||!directAvailable(host)){
        connection.textContent=directConnectionStatus(currentHost());tryDirect.disabled=true;return;
      }
      dialog.close();void openDirect();
    });
    const viewer=node('fieldset'),auto=node('input');auto.type='checkbox';
    const autoLabel=node('label','check');autoLabel.append(auto,document.createTextNode('中继连接后自动探测一次'));
    const autoStatus=node('p');autoStatus.setAttribute('role','status');
    viewer.append(node('legend',null,'当前窗口的查看端'),autoLabel,
      node('p',null,'仅对当前选定的电脑生效。继续使用中继，等待你确认切换。'),autoStatus);
    const refresh=()=>{
      const attempt=host?.directAttempt,option=host&&automaticDirectOption(host);
      const action=host?.directSocket?'切回中继':attempt?.automatic&&attempt.current()?'查看直连探测':'尝试直连';
      tryDirect.textContent=tryDirect.title=action;tryDirect.setAttribute('aria-label',action);
      tryDirect.disabled=currentHost()!==host||!directAvailable(host);
      connection.textContent=directConnectionStatus(host);
      viewer.hidden=!(currentHost()===host&&automaticDirectEligible(host));
      auto.checked=!!option;
      autoStatus.textContent=!option?'':attempt?.automatic&&attempt.current()?
        (attempt.candidate?'已探测到直连，可以查看并确认切换。':'正在后台探测直连。'):
        (option.used?'本次自动探测已结束，可手动尝试。':'等对端支持直连后探测一次。');
    };
    auto.onchange=()=>{
      if(currentHost()!==host||!automaticDirectEligible(host)){refresh();return;}
      if(auto.checked){automaticDirectOptions.set(host,{authority:managedAuth(host),installation:host.cockpitInstallationId,used:false});maybeProbeDirect(host);}
      else{automaticDirectOptions.delete(host);if(host.directAttempt?.automatic)closeDirectAttempt(host);}
      refresh();
    };

    const local=node('fieldset'),description=node('p',null,'设置在这台电脑的后台下次启动时生效。');
    const enabled=node('input');enabled.type='checkbox';enabled.disabled=true;
    const label=node('label','check');label.append(enabled,document.createTextNode('允许这台电脑的后台被直连'));
    const status=node('p');status.setAttribute('role','status');
    const save=button('保存','保存本机直连设置',async()=>{
      if(save.disabled)return;
      const desired=enabled.checked;
      enabled.disabled=true;save.disabled=true;status.textContent='正在保存…';
      try{
        const result=await api.direct_host_save({enabled:desired});
        if(!dialog.open)return;
        if(result?.ok!==true||result.enabled!==desired)throw Error();
        saved=desired;status.textContent='已保存。后台下次启动时生效，现有终端继续运行。';
      }catch{if(dialog.open)status.textContent='无法保存本机直连设置。';}
      finally{if(dialog.open){enabled.disabled=false;save.disabled=enabled.checked===saved;}}
    });
    let saved=null;
    enabled.onchange=()=>{save.disabled=enabled.checked===saved;status.textContent='';};
    save.disabled=true;
    local.append(node('legend',null,'本机后台'),label,description,save,status);
    dialog.append(header,connection,tryDirect,viewer,local);
    dialog.addEventListener('close',()=>{if(directSettingsRefresh===refresh)directSettingsRefresh=null;dialog.remove();},{once:true});
    document.body.append(dialog);dialog.showModal();
    directSettingsRefresh=refresh;refresh();
    if(typeof api?.direct_host_settings!=='function'||typeof api?.direct_host_save!=='function'){
      label.hidden=true;description.hidden=true;save.hidden=true;
      status.textContent='本机后台设置可在已安装的 Windows 客户端中修改。';return;
    }
    try{
      const result=await api.direct_host_settings();
      if(!dialog.open)return;
      if(result?.ok!==true||typeof result.enabled!=='boolean')throw Error();
      saved=result.enabled;enabled.checked=saved;enabled.disabled=false;
    }catch{if(dialog.open){label.hidden=true;description.hidden=true;save.hidden=true;
      status.textContent='此客户端暂时无法修改本机后台的直连设置。';}}
  }

  function directIdle(host){return !window.SuperMonoTerminalComposer?.busy&&!window.SuperMonoTerminalComposer?.isComposing&&
    ![...journalPending.values()].some(value=>value.target.host===host)&&![...panes.values()].some(pane=>
      pane.host===host&&(pane.writing||pane.frames.length||pane.replayPending||pane.resizeRequest||pane.composing));}
  function closeDirectAttempt(host,userCancelled=false){
    const attempt=host.directAttempt;if(!attempt)return;
    if(userCancelled&&!attempt.failed)metrics.directCancellations++;
    host.directAttempt=null;if(backgroundDirectHost===host)backgroundDirectHost=null;
    clearTimeout(attempt.expires);attempt.abort.abort();attempt.candidate?.cancel();attempt.dialog.remove();refreshDirectControl();
  }
  function receiveDirectSignal(host,value){
    const attempt=host.directAttempt,signal=attempt?.request;
    if(signal&&value?.request_id===signal.id&&attempt.current())signal.resolve(value);
  }
  async function openDirect(automatic=false){
    const host=currentHost();if(!directAvailable(host))return;
    if(host.directSocket){if(directIdle(host))connect(host,null,{direction:'directToRelay',startedAt:performance.now()});else notice('请等待当前操作确认后切回中继。');return;}
    const pending=host.directAttempt,option=automaticDirectOption(host);
    if(automatic&&(!automaticDirectEligible(host)||!option||option.used||pending))return;
    if(!automatic&&pending?.automatic&&pending.current()&&(!pending.candidate||pending.candidate.socket.readyState===WebSocket.OPEN)){
      pending.show();return;
    }
    closeDirectAttempt(host);
    if(option)option.used=true;
    const context=owner(host),socket=host.ws,epoch=host.directEpoch,installation=host.cockpitInstallationId;
    const authority=managedAuth(host),selection=workspaceSelection;
    const dialog=node('dialog'),label=node('p',null,'正在尝试直连，中继可继续使用。');
    dialog.setAttribute('aria-label','直连');label.setAttribute('role','status');
    const abort=new AbortController(),attempt={abort,dialog,automatic,candidate:null,expires:0,show:()=>{
      if(!dialog.open){document.body.append(dialog);dialog.showModal();}
    },current:()=>host.directAttempt===attempt&&validOwner(context)&&currentHost()===host&&host.connected&&
      host.ws===socket&&host.directEpoch===epoch&&host.cockpitInstallationId===installation&&managedAuth(host)===authority&&
      (!automatic||workspaceSelection===selection&&automaticDirectOption(host)===option)};
    const keep=button('保留中继','关闭本次直连尝试',()=>closeDirectAttempt(host,true));
    const adopt=button('切换直连','使用已认证的直连',async()=>{
      if(!attempt.current()||!directIdle(host)||!sameTargets(host.catalog)){label.textContent='请等待当前操作完成或重新核对当前终端。';return;}
      const handoff={direction:'relayToDirect',startedAt:performance.now()};
      clearTimeout(attempt.expires);host.directFrozen=true;adopt.disabled=true;
      try{
        const next=await attempt.candidate.activate();
        if(!attempt.current()||!sameTargets(host.catalog)){next.close();return;}
        if(next.readyState!==WebSocket.OPEN){next.close();throw new Error('direct_closed');}
        host.directAttempt=null;if(backgroundDirectHost===host)backgroundDirectHost=null;
        dialog.remove();connect(host,next,handoff);
      }catch{if(attempt.current()){metrics.directFailures++;attempt.failed=true;label.textContent='直连切换失败，中继可继续使用。';}}
      finally{host.directFrozen=false;}
    });
    adopt.hidden=true;dialog.append(label,adopt,keep);
    dialog.addEventListener('cancel',event=>{event.preventDefault();closeDirectAttempt(host,true);});
    const view=openTabs.map(id=>panes.get(id)).filter(pane=>pane?.host===host&&sessionInfo(pane.sid));
    const snapshots=new Map(view.map(pane=>[pane.raw,sessionInfo(pane.sid).session.process_generation]));
    function sameTargets(windows){
      return Array.isArray(windows)&&[...snapshots].every(([id,generation])=>
        windows.some(win=>win.sessions?.some(session=>session.id===id&&session.process_generation===generation)));
    }
    const subscription={sessions:view.map(pane=>pane.raw),history_after:{}};
    for(const pane of view)if(pane.historyInitialized&&pane.historyCursor)subscription.history_after[pane.raw]={...pane.historyCursor};
    host.directAttempt=attempt;
    if(automatic){backgroundDirectHost=host;refreshDirectControl();}else attempt.show();
    const relayRtt=measuredMs(host.meter.rtt);
    metrics.directAttempts++;
    try{
      const exchange=sdp=>new Promise((resolve,reject)=>{
        const id='direct-'+crypto.randomUUID();attempt.request={id,resolve};
        abort.signal.addEventListener('abort',()=>reject(new Error('direct_aborted')),{once:true});
        if(!attempt.current()||!send(context,27,{action:'offer',request_id:id,sdp}))reject(new Error('direct_unavailable'));
      });
      const candidate=await window.SmaDirectSwitch.prepare({exchange,iceServers:host.directIceServers,
        expectedEpoch:epoch,hello:directHello,subscription,relayRtt,signal:abort.signal,
        validateCatalog:info=>attempt.current()&&(!installation||info.host_installation_id===installation)&&sameTargets(info.windows)});
      if(!attempt.current()){candidate.cancel();return;}
      attempt.candidate=candidate;adopt.hidden=false;
      if(automatic)attempt.expires=setTimeout(()=>{
        if(host.directAttempt!==attempt)return;
        if(dialog.open){candidate.cancel();attempt.failed=true;attempt.candidate=null;adopt.hidden=true;label.textContent='探测结果已过期，中继可继续使用。';refreshDirectControl();}
        else closeDirectAttempt(host);
      },25000);
      metrics.lastDirectMeasurement={relayRttMs:relayRtt,directRttMs:measuredMs(candidate.directRtt),
        historyReadyMs:measuredMs(candidate.historyReadyMs),hostSetupMs:measuredMs(candidate.hostSetupMs)};
      const relayMs=relayRtt===null?'':' · '+Math.round(relayRtt)+' ms';
      label.textContent='中继'+relayMs+' ／ 直连 · '+Math.round(candidate.directRtt)+' ms'+(candidate.recommended?' · 建议切换':'');
      refreshDirectControl();
    }catch{if(attempt.current()){
      metrics.directFailures++;attempt.failed=true;label.textContent='直连协商未完成，中继可继续使用。';
      if(automatic&&!dialog.open)closeDirectAttempt(host);
    }}
  }
  function botAvailable(host){return host?.connected&&host.supported&&host.cockpitInstallationId&&host.capabilities.bots===1&&host.capabilities.workers===1;}
  function coordinatorAvailable(host){
    return host?.connected&&host.supported&&window.SmaCoordinator?.available(host.capabilities,host.cockpitInstallationId);
  }
  function cockpitConnection(host,available,feature){
    const auth=managedAuth(host),installation=host.cockpitInstallationId,context={...owner(host),ws:host.ws};
    const current=()=>validOwner(context)&&host===currentHost()&&host.ws===context.ws&&available(host)&&
      host.cockpitInstallationId===installation&&managedAuth(host)===auth;
    const request=(action,params)=>new Promise((resolve,reject)=>{
      if(!current()){reject(botError('disconnected'));return;}
      const id='desktop-'+feature+'-'+(++journalSequence);
      const timer=setTimeout(()=>{journalPending.delete(id);reject(botError('timeout'));},30000);
      journalPending.set(id,{target:context,resolve,reject,timer,isCurrent:current,bot:true});
      try{if(send(context,24,{request_id:id,action:feature+'_'+action,params}))return;}catch{}
      clearTimeout(timer);journalPending.delete(id);reject(botError('disconnected'));
    });
    return {current,request,installation};
  }
  async function openBots(){
    const host=currentHost();if(!botAvailable(host)||!window.SmaBots)return;
    const {current,request,installation}=cockpitConnection(host,botAvailable,'bot');
    const retryScope=JSON.stringify([installation,await managedIdentity(host)]);
    if(!current())return;
    const openSession=async worker=>{
      for(let attempt=0;attempt<20&&current();attempt++){
        const found=sessionInfo(key(host,worker.session_id));
        if(found&&found.session.process_generation===worker.process_generation&&
           (!worker.journal_id||found.session.journal_id===worker.journal_id)&&
           (!worker.window_id||found.win.raw===worker.window_id)){
          openView(key(host,worker.session_id));return true;
        }
        await new Promise(resolve=>setTimeout(resolve,100));
      }
      return false;
    };
    window.SmaBots.open({request,current,openSession,retryScope});
  }
  async function openCoordinator(){
    const host=currentHost();if(!coordinatorAvailable(host))return;
    const {current,request,installation}=cockpitConnection(host,coordinatorAvailable,'coordinator');
    const scopeKey=JSON.stringify([installation,await managedIdentity(host)]);
    if(!current())return;
    const find=evidence=>{
      const found=sessionInfo(key(host,evidence.session_id));
      return found?.win.raw===evidence.window_id?found:null;
    };
    window.SmaCoordinator.open({current,request,scopeKey,source:host,
      targets:()=>host.catalog.flatMap(win=>(win.sessions||[]).map(session=>
        [session.id,win.id,session.process_generation,session.journal_id,win.group,session.cwd])),
      activeSession:panes.get(active)?.host===host?panes.get(active).raw:'',
      sessionLabel:evidence=>find(evidence)?.win.title,
      openSession:evidence=>{
        if(!current()||!find(evidence))return false;
        openView(key(host,evidence.session_id));return true;
      },
      openBots:botAvailable(host)&&window.SmaBots?
        ()=>void openBots().catch(()=>notice('暂时无法打开本地 Bot 与 Worker。')):null});
  }
  function centralJournalURL(target){
    // Central reads are opt-in and pinned to the already configured relay authority.
    const explicit=params.get('journal_url')||target.host.config.journalURL;
    if(!explicit||!target.relay||!target.room||!target.token)throw Error('journal_unavailable');
    const relay=new URL(C.socketURL(target.relay,location.origin)),url=new URL(explicit);
    if(url.host!==relay.host||url.protocol!==relay.protocol||url.pathname!=='/journals/ws'||url.search||url.hash||url.username||url.password)throw Error('journal_unavailable');
    if(url.protocol!=='wss:'&&!['127.0.0.1','localhost','[::1]'].includes(url.hostname))throw Error('journal_unavailable');
    return url.href;
  }
  function centralJournalRequest(target,action,values){
    if(!['status','list','read_page','read_content'].includes(action))return Promise.reject(Error('journal_unavailable'));
    let url;try{url=centralJournalURL(target);}catch(error){return Promise.reject(error);}
    return new Promise((resolve,reject)=>{
      const ws=new WebSocket(url),id='desktop-central-'+(++journalSequence);let settled=false,sent=false;
      const finish=(error,result)=>{if(settled)return;settled=true;clearTimeout(timer);ws.close();error?reject(error):resolve(result);};
      const timer=setTimeout(()=>finish(Error('journal_timeout')),10000);
      ws.onopen=()=>{if(!journalArchiveCurrent(target)){finish(Error('journal_target_changed'));return;}ws.send(JSON.stringify({op:'hello',protocol:'sma-journal-1',role:'viewer',token:target.token,room:target.room}));};
      ws.onmessage=event=>{try{
        if(!journalArchiveCurrent(target)||typeof event.data!=='string'||encoder.encode(event.data).length>196608)throw Error();
        const value=JSON.parse(event.data);
        if(value.op==='hello'&&value.ok===true&&!sent){sent=true;ws.send(JSON.stringify({op:'request',request_id:id,action,params:values}));}
        else if(value.op==='response'&&value.request_id===id)finish(value.ok===true?null:Error('journal_request_failed'),value.result);
        else if(value.ok===false||value.error)finish(Error('journal_unavailable'));
      }catch{finish(Error('journal_unavailable'));}};
      ws.onerror=()=>finish(Error('journal_unavailable'));ws.onclose=()=>finish(Error('journal_unavailable'));
    });
  }
  function journalRequest(target,action,values={}){
    if(!journalCurrent(target))return journalArchiveCurrent(target)?centralJournalRequest(target,action,values):Promise.reject(Error('journal_target_changed'));
    const host=target.host;
    if(!host.connected||!host.supported||![1,true].includes(host.capabilities.conversation_journal))return centralJournalRequest(target,action,values);
    return new Promise((resolve,reject)=>{
      const id='desktop-'+(++journalSequence),timer=setTimeout(()=>{journalPending.delete(id);reject(Error('journal_timeout'));},10000);
      journalPending.set(id,{target,resolve,reject,timer});
      if(!send(target.pane,24,{request_id:id,action,params:values})){clearTimeout(timer);journalPending.delete(id);reject(Error('journal_unavailable'));}
    });
  }
  function quoteJournal(target,text,source){
    if(!journalCurrent(target)||panes.get(active)!==target.pane)return false;
    return window.SuperMonoTerminalComposer?.appendQuote(text,source,{pane:target.pane,generation:target.generation})===true;
  }
  function journalOptions(target,inline=false){
    return {root:inline?target.pane.journalLayer:undefined,inline,targetKey:target.pane.sid,
      request:(action,values)=>journalRequest(target,action,values),isTargetCurrent:()=>journalCurrent(target)&&panes.get(active)===target.pane,
      onCopy:async text=>{const native=window.pywebview?.api;if(typeof native?.clipboard_write_text==='function'){await native.clipboard_write_text(text);return;}if(!navigator.clipboard?.writeText)throw Error('clipboard_unavailable');await navigator.clipboard.writeText(text);},
      onQuote:(text,source)=>quoteJournal(target,text,source),onOriginalTerminal:()=>{target.pane.journalDialog?.close();restoreJournalTerminal(target.pane);}};
  }
  function restoreJournalTerminal(pane,remember=true){
    pane.journalInline?.dispose();pane.journalInline=null;pane.journalLayer.hidden=true;pane.el.classList.remove('journal-reading');
    pane.journalHealthPending=false;pane.journalOpening=null;
    pane.journalReading=false;if(remember)pane.journalPreference=false;
    if(pane.journalToggle){pane.journalToggle.textContent='代码：显示';pane.journalToggle.setAttribute('aria-pressed','true');}
    if(pane.journalOriginal)pane.journalOriginal.hidden=true;
  }
  function usesManagedJournalEvents(pane){return isManagedPane(pane)&&supportsManagedEvents(pane.host);}
  function calibrateManagedJournal(pane,afterEvent=false){
    if(!pane||pane.sid!==active||!pane.host.connected||!usesManagedJournalEvents(pane))return;
    if(pane.journalOpening){if(afterEvent)pane.journalOpening.refresh=true;return;}
    if(pane.journalReading)void refreshPaneJournal(pane,afterEvent);
    else if(pane.journalPreference)void showPaneJournal(pane);
  }
  async function refreshPaneJournal(pane,afterEvent=false){
    if(!pane.journalReading||!pane.journalInline)return;
    if(pane.journalHealthPending){
      if(afterEvent)pane.journalHealthPending.refresh=true;
      return;
    }
    const health={refresh:false},viewer=pane.journalInline;let target;
    pane.journalHealthPending=health;
    const current=()=>pane.journalHealthPending===health&&target&&journalCurrent(target)&&
      pane.journalReading&&pane.journalInline===viewer;
    try{
      target=journalTarget(pane);const manifest=await journalRequest(target,'status',{session_id:pane.raw});
      if(!current())return;
      if(manifest?.journal_id!==pane.journalManifest?.journal_id||manifest.source?.healthy!==true||manifest.source?.bound!==true
        ||manifest.source?.supported!==true||manifest.local_error||manifest.capture_state!=='capturing'||manifest.storage?.available!==true){
        restoreJournalTerminal(pane,false);notice('记录采集不可用，已恢复原始终端。');return;
      }
      if(Number.isSafeInteger(manifest.last_seq)&&manifest.last_seq>pane.journalManifest.last_seq){
        if(await viewer.refresh()!==true||!current())return;
      }
      if(current())pane.journalManifest=manifest;
    }catch{if(current()){restoreJournalTerminal(pane,false);notice('记录连接不可用，已恢复原始终端。');}}
    finally{
      const refresh=health.refresh&&current();
      if(pane.journalHealthPending===health)pane.journalHealthPending=false;
      if(refresh&&pane.sid===active&&usesManagedJournalEvents(pane))void refreshPaneJournal(pane,true);
    }
  }
  async function showPaneJournal(pane){
    if(pane.journalReading){restoreJournalTerminal(pane);return;}
    if(pane.journalOpening)return;
    const opening={refresh:false};
    pane.journalOpening=opening;
    const current=()=>pane.journalOpening===opening&&target&&journalCurrent(target);
    let target;try{
      target=journalTarget(pane);const manifest=await journalRequest(target,'status',{session_id:pane.raw});
      if(!current())return;
      if(!manifest?.journal_id||manifest.source?.bound!==true||manifest.source?.supported!==true||manifest.source?.healthy!==true
        ||manifest.capture_state!=='capturing'||manifest.local_error||manifest.storage?.available!==true){notice('代码折叠不可用：'+(manifest?.source?.reason||'对话来源未绑定、未支持或采集不健康')+'。原始终端保持可用。');return;}
      if(pane.historyMode)exitPaneHistory(pane);
      pane.journalManifest=manifest;pane.journalPreference=true;pane.journalLayer.hidden=false;
      pane.journalInline?.dispose();pane.journalInline=C.createConversationViewer(journalOptions(target,true));
      await pane.journalInline.open({projection:'history',journalId:manifest.journal_id});
      if(!current())return;
      pane.journalInline.setCodeVisible(false);pane.journalReading=true;pane.el.classList.add('journal-reading');
      pane.journalToggle.textContent='代码：折叠';pane.journalToggle.setAttribute('aria-pressed','false');pane.journalOriginal.hidden=false;
      pane.journalOriginal.focus();
    }catch{if(pane.journalOpening===opening&&(!target||current())){restoreJournalTerminal(pane,false);notice('代码折叠不可用：当前主机未支持记录或记录服务不可用。');}}
    finally{
      if(pane.journalOpening===opening){
        pane.journalOpening=null;
        if(opening.refresh&&pane.journalReading)calibrateManagedJournal(pane);
      }
    }
  }
  function openPaneJournal(pane,projection){
    const info=sessionInfo(pane?.sid);
    if(!pane||!info){notice('请先选择终端窗口。');return;}
    try{const target=journalTarget(pane);
      if(!pane.journalDialog||!pane.journalDialogTarget||!journalCurrent(pane.journalDialogTarget)){pane.journalDialog?.dispose();pane.journalDialogTarget=target;pane.journalDialog=C.createConversationViewer(journalOptions(target));}
      const liveJournal=target.host.connected&&target.host.supported&&[1,true].includes(target.host.capabilities.conversation_journal);
      pane.journalDialog.open({projection,sessionId:pane.raw,journalId:liveJournal?undefined:info.session.journal_id||pane.journalManifest?.journal_id,
        windowTitle:info.win.title||info.session.shell});
    }catch{notice('记录不可用；请检查当前目标连接。');}
  }
  function bindingCatalog(target,manifest,current){
    const {host,pane,token,room}=target;
    const implicit=tokenlessLocal(host.config);
    const terminalKeys=['host_installation_id','journal_id','window_id','session_id','process_generation'];
    // Keep legacy and delegated views on their established transport.
    if(target.auth!=='manual'||!host.journalCatalogOwner||host.directSocket||host.directFrozen||!implicit&&!token||
       !terminalKeys.every(key=>typeof manifest?.[key]==='string'&&manifest[key]))return null;
    let address;
    try{
      address=C.socketURL(target.relay,location.origin);
      const url=new URL(address),loopback=['localhost','[::1]'].includes(url.hostname)||/^127(?:\.\d{1,3}){3}$/.test(url.hostname);
      if(target.ws?.url!==address||url.search||url.hash||url.username||url.password||
        url.protocol!=='wss:'&&!(url.protocol==='ws:'&&loopback))return null;
      // Do not forward a cached token where the main connection used the local owner facade.
      if(implicit&&(room||url.hostname!=='127.0.0.1'||url.host!==location.host||
        url.protocol!==(location.protocol==='https:'?'wss:':'ws:')))return null;
    }catch{return null;}
    const channel=host.id==='local'?params.get('channel')||undefined:undefined;
    const sameOrigin=()=>{
      const info=sessionInfo(pane.sid);
      return current()&&panes.get(active)===pane&&host.connected&&host.supported&&host.journalCatalogOwner&&!host.directSocket&&!host.directFrozen&&
        [1,true].includes(host.capabilities.conversation_journal)&&pane.raw===manifest.session_id&&
        info?.win.raw===manifest.window_id&&info.session.process_generation===manifest.process_generation&&
        (!host.cockpitInstallationId||host.cockpitInstallationId===manifest.host_installation_id);
    };
    let socket,phase='idle',queued,pending,proof,timer,scopeTimer;
    const unavailable=()=>Error('journal_catalog_unavailable');
    function close(){
      if(phase==='closed')return;
      phase='closed';clearTimeout(timer);clearInterval(scopeTimer);
      const error=unavailable();
      queued?.reject(error);pending?.reject(error);queued=pending=null;
      if(socket){
        socket.onopen=socket.onmessage=socket.onerror=socket.onclose=null;
        socket.close();
      }
    }
    function arm(){clearTimeout(timer);timer=setTimeout(()=>close(),10000);}
    function sendFrame(op,body){socket.send(C.pack(op,encoder.encode(JSON.stringify(body))));}
    function sendNext(){
      if(!sameOrigin()){close();return;}
      if(phase!=='ready'||pending||!queued)return;
      pending=queued;queued=null;
      pending.id='desktop-catalog-'+(++journalSequence);
      try{sendFrame(24,{request_id:pending.id,action:'list_sources',params:pending.params});arm();}
      catch{close();}
    }
    function hello(){phase='hello';sendFrame(1,{...(implicit?{}:{token}),multiplex:true,reliable:true,conversation_journal:1,channel});}
    function open(){
      socket=new WebSocket(address);socket.binaryType='arraybuffer';phase='opening';arm();
      scopeTimer=setInterval(()=>{if(!sameOrigin())close();},250);
      socket.onopen=()=>{
        if(!sameOrigin()){close();return;}
        try{
          if(room){phase='relay';socket.send(JSON.stringify({op:'phone',code:room,token,reliable:true}));}
          else hello();
        }catch{close();}
      };
      socket.onmessage=event=>{
        if(!sameOrigin()){close();return;}
        try{
          if(typeof event.data==='string'){
            if(phase==='relay'&&JSON.parse(event.data)?.op==='ready')hello();
            return;
          }
          const {op,payload}=C.unpack(new Uint8Array(event.data));
          if(op===2&&phase==='hello'){
            const greeting=JSON.parse(decoder.decode(payload)),installation=greeting?.host_installation_id;
            if(greeting?.service?.owner_authenticated!==true||greeting?.capabilities?.conversation_journal!==1||
               installation!==undefined&&installation!==null&&installation!==''&&installation!==manifest.host_installation_id){
              close();return;
            }
            phase='proof';proof='desktop-catalog-'+(++journalSequence);
            // Authenticate the same terminal generation even when HELLO has no installation identity.
            sendFrame(24,{request_id:proof,action:'status',params:{session_id:manifest.session_id}});
            return;
          }
          if(op!==24)return;
          if(payload.length>196608){close();return;}
          const response=JSON.parse(decoder.decode(payload));
          if(phase==='proof'&&response?.request_id===proof){
            if(response.ok!==true||!terminalKeys.every(key=>response.result?.[key]===manifest[key])){close();return;}
            clearTimeout(timer);phase='ready';sendNext();return;
          }
          if(phase!=='ready'||!pending||response?.request_id!==pending.id)return;
          clearTimeout(timer);const query=pending;pending=null;
          if(response.ok===true)query.resolve(response.result);
          else{
            query.reject(journalResponseError(response.error));
            if(['permission_denied','owner_required','not_found'].includes(response.error)){close();return;}
          }
          sendNext();
        }catch{close();}
      };
      socket.onerror=socket.onclose=()=>close();
    }
    return {close,query(params){
      return new Promise((resolve,reject)=>{
        if(phase==='closed'||!sameOrigin()){close();reject(unavailable());return;}
        queued?.reject(unavailable());queued={params,resolve,reject};
        try{if(phase==='idle')open();else sendNext();}catch{close();}
      });
    }};
  }
  async function bindJournalSource(pane,expected,sourceCurrent=()=>true){
    let target,dialog,catalog;
    const current=()=>target&&journalCurrent(target)&&(!expected||
      panes.get(active)===pane&&feedTarget(expected)===pane.host&&!isManagedPane(pane));
    try{
      target=journalTarget(pane);const manifest=await journalRequest(target,'status',{session_id:pane.raw});if(!sourceCurrent()||!current())return false;
      if(expected&&(manifest?.journal_id!==expected.journal_id||manifest.session_id!==expected.session_id||
        manifest.window_id!==expected.window_id||manifest.process_generation!==expected.generation)){
        notice('会话已变化，请重新检查记录源。');return false;
      }
      if(expected&&manifest.source?.bound===true){notice('此会话已有记录源，请重新检查。');return false;}
      dialog=node('dialog','journal-source-dialog');dialog.setAttribute('aria-label','绑定对话源');
      const heading=node('h2','','绑定对话源'),hint=node('p','','请选择确切会话 ID；不会按目录、标题或最近时间自动匹配。'),choices=node('div','journal-source-choices'),state=node('p','');state.setAttribute('role','status');
      const provider=node('select','');provider.setAttribute('aria-label','对话提供方');for(const [value,label] of [['codex','Codex'],['claude','Claude Code']]){const option=node('option','',label);option.value=value;provider.append(option);}
      let lookup={}, searchRevision=0;
      const filters=[];
      function lookupField(summary,label,field,maxLength,submitLabel){
        const details=node('details','journal-source-project');
        const form=node('form','');
        const text=node('label','',label),input=node('input','');
        input.type='text';input.maxLength=maxLength;input.autocomplete='off';input.spellcheck=false;
        input.id='journal-source-'+field;text.htmlFor=input.id;
        const submit=node('button','',submitLabel);submit.type='submit';
        form.append(text,input,submit);
        form.addEventListener('submit',event=>{
          event.preventDefault();
          const value=input.value.trim();
          lookup=value?{[field]:value}:{};
          for(const other of filters)if(other!==input)other.value='';
          void load();
        });
        filters.push(input);
        details.append(node('summary','',summary),form);
        return details;
      }
      const projectLookup=manifest?.source_project_lookup===1?
        lookupField('按项目目录查找','主机上的项目绝对路径','project_root',1024,'查找记录'):null;
      const sessionLookup=manifest?.source_session_lookup===1?
        lookupField('按会话 ID 查找','提供方的根会话 ID','provider_session_id',128,'查找会话'):null;
      const canCreate=()=>dialog.open&&current()&&panes.get(active)===pane&&
        !isManagedPane(pane)&&pane.host.capabilities.managed_conversation===1;
      const create=button('新建可采集会话','新建可采集会话',async()=>{
        if(!canCreate()||create.hidden||create.disabled)return;
        create.disabled=true;
        try{if(await createManagedDialog(pane,canCreate))dialog.close();}
        finally{create.disabled=false;}
      });
      const load=async()=>{
        const revision=++searchRevision;
        const currentSearch=()=>dialog.open&&current()&&revision===searchRevision;
        choices.replaceChildren();state.textContent='正在读取可选记录源…';
        const selected=provider.value,params={session_id:pane.raw,provider:selected,...lookup};
        try{const result=await (catalog?catalog.query(params):journalRequest(target,'list_sources',params));if(!currentSearch())return;
          if(!Array.isArray(result?.sources)||result.sources.length>256)throw Error();
          const empty=!result.sources.length,allUnsupported=!empty&&result.sources.every(source=>source?.supported===false);
          state.textContent=empty?(params.provider_session_id?'没有找到这个根会话。':'没有可绑定来源。'):
            allUnsupported?'已找到记录源，当前记录器不支持这些 CLI 版本。':'仅绑定你明确选择的根会话；原生键盘输入覆盖取决于提供方证据。';
          if(selected==='codex'&&(empty||allUnsupported)){
            const count=value=>Number.isSafeInteger(value)&&value>0?value:0;
            const roots=count(result.diagnostics?.root_records),missing=count(result.diagnostics?.unavailable),unverified=count(result.diagnostics?.unverified);
            if(missing||unverified){
              const details=[];
              if(roots)details.push('发现 '+roots+' 条根会话记录');
              if(missing)details.push(missing+' 条日志缺失或无法读取');
              if(unverified)details.push(unverified+' 条日志未通过身份校验');
              state.textContent+=' '+details.join('，')+'。';
            }
          }
          for(const source of result.sources){if(typeof source.source_ref!=='string')continue;
            const unsupported=source.supported===false, label=unsupported?' · 版本不受支持':source.supported===true?'':' · 支持待验证';
            const pick=button(String(source.provider_session_id||'未知会话')+' · '+String(source.provider_version||'版本未知')+label,unsupported?'此 CLI 版本不支持记录采集':'绑定此确切对话源',async()=>{
            if(unsupported||pick.disabled)return;
            if(!currentSearch())return;
            if(panes.get(active)!==pane){state.textContent='目标已改变，请重新打开绑定。';return;}
            pick.disabled=true;
            try{await journalRequest(target,'bind_source',{session_id:pane.raw,source_ref:source.source_ref,terminal_generation:manifest.process_generation});if(currentSearch()){state.textContent='绑定已保存；只有健康且已验证的来源支持折叠。';restoreJournalTerminal(pane);}}
            catch{if(currentSearch()){state.textContent='绑定失败；来源选择可能已过期，请重新读取。';pick.disabled=false;}}
          });pick.disabled=unsupported;choices.append(pick);}
        }catch(error){
          const reasons={invalid_project_root:'请输入主机上的项目绝对路径。',
            invalid_provider_session_id:'请输入有效的提供方根会话 ID。',
            source_identity_ambiguous:'这个会话 ID 有多个记录。请按项目目录查找并核对来源。'};
          if(currentSearch())state.textContent=reasons[error.message]||'来源选择不可用；请升级主机或检查提供方支持。';
        }
      };
      provider.onchange=load;dialog.append(heading,hint,provider);
      if(projectLookup)dialog.append(projectLookup);
      if(sessionLookup)dialog.append(sessionLookup);
      dialog.append(choices,state,create,button('关闭','关闭来源选择',()=>dialog.close()));
      dialog.addEventListener('close',()=>{catalog?.close();dialog.remove();},{once:true});
      document.body.append(dialog);dialog.showModal();catalog=bindingCatalog(target,manifest,()=>dialog.open&&current());
      create.hidden=!canCreate();
      void load();
      return true;
    }catch{catalog?.close();dialog?.remove();if(sourceCurrent())notice('绑定不可用：当前主机未支持记录或无法读取终端状态。');return false;}
  }
  // Managed mode controls always address the live source daemon, never archives.
  const managedPending=new Map(),managedCreates=new Map();
  const managedFields=['window_id','session_id','process_generation','journal_id'];
  const managedClaudeProfiles=new Map([
    ['claude_deepseek',{label:'Claude Code + DeepSeek',model:'deepseek-flash',display:'DeepSeek Flash'}],
    ['claude_glm_coding',{label:'Claude Code + GLM Coding Plan',model:'glm-5.3-flash',display:'GLM-5.3-Flash'}],
  ]);
  const managedProviders=[['codex','Codex'],['claude','Claude Code']];
  const managedProviderStates={missing:'未找到程序',unsupported:'版本不受支持',unavailable:'暂时无法检查'};
  function checkedManagedProviders(report){
    if(!Array.isArray(report?.providers)||report.providers.length!==managedProviders.length)throw Error();
    const results=new Map(report.providers.map(item=>[item?.provider,item]));
    for(const [provider] of managedProviders){
      const item=results.get(provider);
      if(item?.state==='available'&&typeof item.version==='string'&&/^\d{1,4}\.\d{1,4}\.\d{1,4}$/.test(item.version))continue;
      if(!Object.hasOwn(managedProviderStates,item?.state))throw Error();
    }
    return results;
  }
  const managedActiveStates=new Set(['unknown','starting','running','waiting_permission','interrupting','closing']);
  const managedPendingBackoff=[3000,10000,30000];
  const sameManaged=(a,b)=>!!a&&!!b&&managedFields.every(name=>a[name]===b[name]);
  function isManagedPane(pane){return sessionInfo(pane?.sid)?.session.interaction_mode==='managed';}
  function managedTuple(pane){const info=sessionInfo(pane?.sid);return info&&{window_id:info.win.raw,session_id:pane.raw,process_generation:info.session.process_generation,journal_id:info.session.journal_id};}
  function setPaneInput(pane){const managed=isManagedPane(pane);pane.term.options.disableStdin=managed||!pane.ready;if(pane.term.textarea){if(managed)pane.term.textarea.readOnly=true;else if(pane.managedReadonly)pane.term.textarea.readOnly=false;}pane.managedReadonly=managed;}
  function managedAuth(host){return JSON.stringify([host.id,host.config.relay,host.config.code,host.config.authMode,host.config.token,accountFor(host.config.relay)?.session||'']);}
  async function managedIdentity(host){const hash=await crypto.subtle.digest('SHA-256',encoder.encode(managedAuth(host)));return Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');}
  function managedRecordKey(targetKey,target){return JSON.stringify([targetKey,...managedFields.map(name=>target[name])]);}
  function saveManagedPending(targetKey,target,pending){
    const id=managedRecordKey(targetKey,target);if(pending)managedPending.set(id,pending);else managedPending.delete(id);
    try{sessionStorage.setItem('sma.workspace.managed.pending',JSON.stringify([...managedPending]));}catch{notice('待确认提交仍保留在此窗口；本地存储不可用，请保持窗口开启并检查状态。');}
  }
  function managedRequest(pane,target,action,values){
    if(!livePane(pane)||!sameManaged(managedTuple(pane),target)||!isManagedPane(pane))return Promise.reject(Error('managed_target_changed'));
    return managedSourceRequest(pane,action,values);
  }
  function managedSourceRequest(pane,action,values){
    if(!['create_managed','managed_provider_status','submit_managed','managed_status','interrupt_managed','respond_managed_permission','close_managed','submit_cockpit_feedback','cockpit_feedback_status'].includes(action))return Promise.reject(Error('managed_unavailable'));
    const providerCheck=action==='managed_provider_status';
    if(providerCheck&&pane.host.capabilities.managed_provider_readiness!==1)return Promise.reject(Error('managed_unavailable'));
    if(['submit_cockpit_feedback','cockpit_feedback_status'].includes(action)&&pane.host.capabilities.cockpit_feedback!==1)return Promise.reject(Error('cockpit_feedback_unavailable'));
    let context;try{context=journalTarget(pane);}catch{return Promise.reject(Error('managed_target_changed'));}
    if(!journalCurrent(context))return Promise.reject(Error('managed_target_changed'));
    if(!pane.host.connected||!pane.host.supported||pane.host.capabilities.managed_conversation!==1)return Promise.reject(Error('managed_unavailable'));
    return new Promise((resolve,reject)=>{
      const id='desktop-managed-'+(++journalSequence),timer=setTimeout(()=>{journalPending.delete(id);reject(Error('managed_timeout'));},providerCheck?16000:10000);
      const payload=encoder.encode(JSON.stringify({request_id:id,action,params:values}));
      journalPending.set(id,{target:context,resolve,reject,timer,action});
      if(!send(pane,24,payload)){clearTimeout(timer);journalPending.delete(id);reject(Error('managed_unavailable'));}
      else if(action==='managed_status'){metrics.managedStatusRequests++;metrics.managedStatusBytes+=payload.length+5;}
    });
  }
  async function closeManagedWindow(context,window){
    const host=context.host,auth=managedAuth(host),sessions=(window.sessions||[]).filter(session=>session.interaction_mode==='managed');
    if(!validOwner(context)||host.capabilities.managed_conversation!==1||!host.connected)throw Error('managed_unavailable');
    for(const session of sessions){
      const target={window_id:window.id,session_id:session.id,process_generation:session.process_generation,journal_id:session.journal_id};
      const pane=panes.get(key(host,session.id));
      if(pane?.managedController&&sameManaged(managedTuple(pane),target)){
        const snapshot=await pane.managedController.closeSession();if(!['closing','ended'].includes(snapshot.state))throw Error('managed_close_unknown');
      }else{
        const current=()=>validOwner(context)&&host.connected&&host.capabilities.managed_conversation===1&&managedAuth(host)===auth;
        const matches=()=>host.catalog.some(win=>win.id===target.window_id&&(win.sessions||[]).some(item=>item.id===target.session_id&&item.process_generation===target.process_generation&&item.journal_id===target.journal_id&&item.interaction_mode==='managed'));
        if(!current()||!matches())throw Error('managed_target_changed');
        const storageKey='sma.workspace.managed.close.'+await managedIdentity(host)+'.'+JSON.stringify(target);
        if(!current()||!matches())throw Error('managed_target_changed');
        const nonce=read(sessionStorage,storageKey)||crypto.randomUUID();sessionStorage.setItem(storageKey,nonce);
        const result=await new Promise((resolve,reject)=>{const id='desktop-close-'+(++journalSequence),timer=setTimeout(()=>{journalPending.delete(id);reject(Error('managed_timeout'));},10000);
          journalPending.set(id,{target:{host},isCurrent:current,resolve,reject,timer});
          if(!send(context,24,{request_id:id,action:'close_managed',params:{...target,nonce}})){clearTimeout(timer);journalPending.delete(id);reject(Error('managed_unavailable'));}
        });
        if(!current()||!sameManaged(result,target)||!['closing','ended'].includes(result.state))throw Error('managed_close_unknown');
        sessionStorage.removeItem(storageKey);
      }
    }
  }
  function managedCapture(pane){
    const controller=pane?.managedController;
    if(!controller||!livePane(pane)||!pane.host.connected||pane.host.capabilities.managed_conversation!==1||!isManagedPane(pane)||pane.managedAuth!==managedAuth(pane.host))return null;
    const snapshot=controller.snapshot(),target=managedTuple(pane);if(!sameManaged(snapshot.target,target))return null;return {pane,target,targetKey:snapshot.targetKey,auth:pane.managedAuth};
  }
  function managedCaptureCurrent(value){const capture=managedCapture(value?.pane);return !!capture&&capture.targetKey===value.targetKey&&capture.auth===value.auth&&sameManaged(capture.target,value.target);}
  function supportsManagedEvents(host){return host.capabilities.managed_events===1&&host.capabilities.managed_conversation===1;}
  function paneRuntimeCursor(pane){
    const previous=pane.managedEventCursor,target=managedTuple(pane);
    const cursor=pane.managedController?.runtimeCursor()||(previous?.auth===managedAuth(pane.host)?previous.cursor:null);
    return cursor&&target&&cursor.journal_id===target.journal_id&&cursor.process_generation===target.process_generation&&
      (!pane.host.cockpitInstallationId||cursor.host_installation_id===pane.host.cockpitInstallationId)?cursor:null;
  }
  function pauseManagedPane(pane){
    if(pane.managedController){const snap=pane.managedController.snapshot(),cursor=pane.managedController.runtimeCursor();
      if(cursor)pane.managedEventCursor={auth:pane.managedAuth,cursor};
      saveManagedPending(snap.targetKey,snap.target,pane.managedController.exportPending());pane.managedController.dispose();pane.managedController=null;}
    clearTimeout(pane.managedCalibrationTimer);pane.managedCalibrationTimer=null;pane.managedCalibrationPlan=null;
    pane.managedCalibration=null;
    pane.managedEpoch=(pane.managedEpoch||0)+1;pane.managedStarting=false;
    if(pane.managedStatus)pane.managedStatus.textContent='对话记录模式 · 连接已暂停；未确认提交保留，重连后检查状态。';
  }
  function reconcileManaged(pane){
    const controller=pane.managedController;
    if(!controller)return;
    if(!supportsManagedEvents(pane.host))return controller.reconcile();
    if(pane.managedCalibration?.controller===controller)return pane.managedCalibration.task;
    const task=pane.host.managedCalibrationTail.then(async()=>{
      if(controller!==pane.managedController||!managedCapture(pane))return;
      metrics.managedReconciles++;
      return controller.reconcile();
    });
    pane.managedCalibration={controller,task};
    pane.host.managedCalibrationTail=task.catch(()=>{});
    const clear=()=>{if(pane.managedCalibration?.task===task)pane.managedCalibration=null;};
    task.then(clear,clear);
    return task;
  }
  function planManagedCalibration(pane,snapshot){
    if(!supportsManagedEvents(pane.host))return;
    const pending=snapshot.pending&&snapshot.pending.phase!=='absent'?snapshot.pending.nonce:null;
    const key=pending||(snapshot.awaiting_runtime||managedActiveStates.has(snapshot.state)?'active':null);
    if(key!==pane.managedCalibrationPlan?.key){
      clearTimeout(pane.managedCalibrationTimer);pane.managedCalibrationTimer=null;
      pane.managedCalibrationPlan=key?{key,attempt:0}:null;
    }
    const plan=pane.managedCalibrationPlan;
    if(!plan||pane.managedCalibrationTimer)return;
    const delay=pending?managedPendingBackoff[Math.min(plan.attempt,managedPendingBackoff.length-1)]:30000;
    pane.managedCalibrationTimer=setTimeout(()=>{
      pane.managedCalibrationTimer=null;plan.attempt++;
      if(managedCapture(pane))void reconcileManaged(pane);
    },delay);
  }
  function receiveManagedEvent(host,value){
    const pane=panes.get(key(host,value?.session_id)),capture=managedCapture(pane);
    if(!capture||!sameManaged(capture.target,value)||
      host.cockpitInstallationId&&value.host_installation_id!==host.cockpitInstallationId)return;
    const started=performance.now(),controller=pane.managedController;
    const result=controller.applyRuntimeEvent(value);
    if(result==='reconcile'){metrics.managedEventGaps++;void reconcileManaged(pane);calibrateManagedJournal(pane,true);return;}
    if(result!=='applied')return;
    metrics.managedEventsReceived++;metrics.managedLastEventLatency=performance.now()-started;
    calibrateManagedJournal(pane,true);
    const snapshot=controller.snapshot();
    if(pane.managedCalibrationPlan?.key==='active'){
      clearTimeout(pane.managedCalibrationTimer);pane.managedCalibrationTimer=null;planManagedCalibration(pane,snapshot);
    }
    if(snapshot.permissions.some(permission=>permission.details_required))void reconcileManaged(pane);
  }
  function managedOutcomeText(snapshot){
    if(snapshot.pending||snapshot.error||snapshot.active_submission)return '';
    const outcome=snapshot.last_outcome;
    if(!outcome)return '';
    const messages={failed:'执行失败，请检查所选工具的接入配置与连接；原输入已保留。',blocked:'执行被阻止，原输入已保留。',ambiguous:'执行结果待核对，原输入已保留。',interrupted:'已中断，原输入已保留。'};
    const message=messages[outcome.outcome]||(outcome.outcome==='completed'&&outcome.has_final===false?'运行结束，未发现可确认结论；原输入已保留。':'');
    return message?'前次结果：'+message:'';
  }
  function renderManaged(pane,snapshot){
    if(!pane.managedPanel||!isManagedPane(pane))return;
    pane.managedPanel.hidden=false;pane.el.classList.add('managed-pane');
    if(snapshot.provider_root_id&&!pane.managedOpened){pane.managedOpened=true;void showPaneJournal(pane);}
    const info=sessionInfo(pane.sid),labels={starting:'正在启动',ready:'就绪',idle:'就绪',running:'运行中',waiting_permission:'等待权限决定',interrupting:'正在中断',closing:'正在结束',ended:'已结束',error:'发生错误',unknown:'正在检查状态'};
    pane.managedStatus.textContent='对话记录模式 · '+(snapshot.provider||info.session.provider||'CLI')+' · '+(labels[snapshot.state]||snapshot.state)+' · 记录的启动目录：'+(info.session.cwd||'未知');
    pane.managedPolicy.textContent='提供方根会话：'+(snapshot.provider_root_id||'尚未确认')+' · 权限策略：'+(snapshot.policy===null?'等待提供方确认':JSON.stringify(snapshot.policy));
    pane.managedNote.textContent=snapshot.pending?'提交回执待确认；草稿和原提交标识已保留，请检查状态。':snapshot.error?'当前操作未确认：'+snapshot.error:'';
    const previous=managedOutcomeText(snapshot);if(pane.managedOutcome.textContent!==previous)pane.managedOutcome.textContent=previous;pane.managedOutcome.hidden=!previous;
    pane.managedInterrupt.disabled=!snapshot.active_submission||!!snapshot.operation||!pane.host.connected;
    pane.managedRetry.hidden=snapshot.pending?.phase!=='absent';pane.managedRetry.disabled=!!snapshot.operation;
    pane.managedControlRetry.hidden=snapshot.operation?.phase!=='unknown';
    pane.managedControlRetry.disabled=!pane.host.connected;
    const signature=JSON.stringify([snapshot.permissions,snapshot.operation,snapshot.active_submission]);
    if(pane.managedPermissionSignature!==signature){pane.managedPermissionSignature=signature;pane.managedPermissions.replaceChildren();
      for(const permission of snapshot.permissions){const card=node('section','managed-permission'),heading=node('strong','',permission.tool_name||'CLI 权限请求'),details=node('pre','',permission.details),scope=node('p','',permission.submission_id+' · '+(permission.provider_turn_id||'等待提供方轮次关联'));
        card.append(heading,scope,details);const choices=permission.requires_user_interaction?['deny']:permission.choices;
        for(const decision of ['deny','allow_once'].filter(value=>choices.includes(value))){const action=button(decision==='deny'?'拒绝':'仅允许这一次',decision==='deny'?'拒绝此 CLI 权限请求':'仅允许此 CLI 权限请求一次',()=>{
          const current=managedCapture(pane),latest=pane.managedController?.snapshot();
          if(!current||latest.operation||latest.active_submission?.submission_id!==permission.submission_id||!latest.permissions.some(item=>item.permission_request_id===permission.permission_request_id))return;
          pane.managedController.respondPermission(permission.permission_request_id,decision);
        });action.disabled=!!snapshot.operation||!pane.host.connected;card.append(action);
          if(decision==='deny'&&active===pane.sid&&!document.querySelector('dialog[open]'))queueMicrotask(()=>{if(card.isConnected&&active===pane.sid)action.focus();});
        }pane.managedPermissions.append(card);
      }
    }
  }
  async function ensureManaged(pane){
    if(!isManagedPane(pane)){if(pane.managedController)pauseManagedPane(pane);return;}
    if(pane.managedController&&(!sameManaged(pane.managedController.snapshot().target,managedTuple(pane))||pane.managedAuth!==managedAuth(pane.host)))pauseManagedPane(pane);
    setPaneInput(pane);if(pane.managedController||pane.managedStarting||!pane.host.connected||pane.host.capabilities.managed_conversation!==1)return;
    pane.managedStarting=true;const epoch=pane.managedEpoch=(pane.managedEpoch||0)+1,auth=managedAuth(pane.host),target=managedTuple(pane);
    try{const targetKey=await managedIdentity(pane.host);
      if(!livePane(pane)||!pane.host.connected||pane.managedEpoch!==epoch||auth!==managedAuth(pane.host)||!sameManaged(managedTuple(pane),target))return;
      pane.managedAuth=auth;
      const current=()=>livePane(pane)&&pane.host.connected&&pane.managedEpoch===epoch&&auth===managedAuth(pane.host)&&sameManaged(managedTuple(pane),target);
      pane.managedController=C.createManagedController({target,targetKey,runtimeEvents:supportsManagedEvents(pane.host),runtimeCursor:paneRuntimeCursor(pane),
        hostInstallationId:pane.host.cockpitInstallationId,
        isCurrent:current,request:(action,values)=>managedRequest(pane,target,action,values),
        onState:snapshot=>{if(pane.managedEpoch!==epoch)return;saveManagedPending(targetKey,target,snapshot.pending);renderManaged(pane,snapshot);planManagedCalibration(pane,snapshot);focusFeedTarget(pane);},
        onAccepted:(receipt,record)=>{if(current())window.SuperMonoTerminalComposer?.acceptManaged?.(receipt,record);}});
      const pending=managedPending.get(managedRecordKey(targetKey,target));if(pending)pane.managedController.restorePending(pending);
      await reconcileManaged(pane);
    }catch{if(pane.managedEpoch===epoch)pane.managedNote.textContent='对话记录控制不可用，请检查状态或升级客户端。';}
    finally{if(pane.managedEpoch===epoch)pane.managedStarting=false;}
  }
  function applyManagedCreations(host){
    for(const [nonce,record] of managedCreates){if(record.host!==host||record.auth!==managedAuth(host)||!record.result)continue;const value=record.result;
      const existing=host.catalog.find(win=>win.id===value.window_id);
      if(existing?.sessions?.some(item=>item.id===value.session_id&&item.process_generation===value.process_generation)){managedCreates.delete(nonce);continue;}
      const label=managedClaudeProfiles.get(value.profile)?.label||(value.provider==='claude'?'Claude':'Codex');
      if(!existing)host.catalog.push({id:value.window_id,title:label+' · 对话记录',group:record.group,sessions:[{id:value.session_id,shell:value.provider,interaction_mode:'managed',provider:value.provider,process_generation:value.process_generation,journal_id:value.journal_id,managed_state:value.state,cwd:value.cwd}]});
    }
  }
  async function createManagedDialog(pane,sourceCurrent=()=>true){
    const info=sessionInfo(pane?.sid);if(!livePane(pane)||!info||isManagedPane(pane)||pane.host.capabilities.managed_conversation!==1){notice('请在支持此功能的原 CLI 窗口中选择新建对话记录模式。');return false;}
    const context=journalTarget(pane),generation=info.session.process_generation,dialog=node('dialog','managed-create-dialog'),status=node('p','');status.setAttribute('role','status');
    dialog.setAttribute('aria-label','新建对话记录模式');
    let storageKey;try{storageKey='sma.workspace.managed.create.'+await managedIdentity(pane.host)+'.'+pane.raw+'.'+generation;if(!journalCurrent(context)||!sourceCurrent()||sessionInfo(pane.sid)?.session.process_generation!==generation)return false;
      const saved=JSON.parse(sessionStorage.getItem(storageKey)||'null');
      const validProfile=saved?.profile==null||(saved.provider==='claude'&&managedClaudeProfiles.has(saved.profile));
      pane.managedCreation=saved&&validProfile&&saved.session_id===pane.raw&&saved.process_generation===generation&&['codex','claude'].includes(saved.provider)&&typeof saved.nonce==='string'?{...saved,host:pane.host,auth:managedAuth(pane.host)}:null;
    }catch{if(sourceCurrent())notice('无法保存创建标识；请检查本地存储后再新建记录窗口。');return false;}
    dialog.append(node('h2','','新建对话记录模式'),node('p','','创建独立窗口；保留当前 CLI。记录的启动目录：'+(info.session.cwd||'未知')));
    const actions=node('div','managed-create-actions');
    const checksSupported=pane.host.capabilities.managed_provider_readiness===1;
    const available=new Set();
    const current=()=>dialog.open&&journalCurrent(context)&&sessionInfo(pane.sid)?.session.process_generation===generation;
    const create=async(provider,profile)=>{
      if(!current()||(checksSupported&&!pane.managedCreation&&!available.has(profile||provider)))return;
      const record=pane.managedCreation||{host:pane.host,auth:managedAuth(pane.host),session_id:pane.raw,process_generation:generation,provider,profile,nonce:crypto.randomUUID(),group:pane.host.catalog.find(win=>win.id===info.win.raw)?.group||'default'};
      const request={session_id:record.session_id,process_generation:record.process_generation,provider:record.provider,nonce:record.nonce};
      if(record.profile)request.profile=record.profile;
      try{sessionStorage.setItem(storageKey,JSON.stringify({...request,group:record.group}));}catch{status.textContent='无法保存创建标识；尚未创建窗口，请检查本地存储。';return;}
      pane.managedCreation=record;managedCreates.set(record.nonce,record);actions.querySelectorAll('button').forEach(item=>{item.disabled=true;});status.textContent='正在创建独立记录窗口…';
      try{const result=await managedSourceRequest(pane,'create_managed',request);
        if(!journalCurrent(context))return;
        if(!managedFields.every(name=>typeof result?.[name]==='string'&&result[name])||result.interaction_mode!=='managed'||
          result.provider!==record.provider||(result.profile??null)!==(record.profile??null))throw Error();
        record.result=result;applyManagedCreations(pane.host);aggregateCatalog();pane.managedCreation=null;sessionStorage.removeItem(storageKey);dialog.close();openView(key(pane.host,result.session_id),false);void ensureManaged(panes.get(key(pane.host,result.session_id)));
      }catch{status.textContent='创建结果未确认。再次检查将使用同一创建标识，不会另开窗口。';actions.replaceChildren(button('检查原创建结果','检查原创建结果',()=>create(record.provider)));}
    };
    function showProviders(results,profiles){
      available.clear();
      actions.replaceChildren();
      for(const [provider,label] of managedProviders){
        const item=results?.get(provider);
        const createButton=button(label,'新建 '+provider+' 对话记录模式',()=>create(provider));
        if(!checksSupported){actions.append(createButton);continue;}
        const ready=item?.state==='available';
        if(ready)available.add(provider);
        createButton.disabled=!ready;
        const note=ready?'版本匹配 '+item.version:managedProviderStates[item?.state]||'待检查';
        const option=node('div','managed-create-option');
        option.append(createButton,node('p','',label+' · '+note));
        actions.append(option);
      }
      if(!available.has('claude')||!Array.isArray(profiles))return;
      for(const [profile,details] of managedClaudeProfiles){
        if(!profiles.some(item=>item?.profile===profile&&item.provider==='claude'&&item.state==='available'&&
          item.model===details.model&&item.version===results.get('claude').version))continue;
        available.add(profile);
        const option=node('div','managed-create-option');
        option.append(
          button(details.label,'新建 '+details.label+' 对话记录模式',()=>create('claude',profile)),
          node('p','',details.display+' · 对话模式，工具关闭')
        );
        actions.append(option);
      }
    }
    async function checkProviders(){
      if(!current())return;
      status.textContent='正在核对目标电脑上的提供方版本…';
      showProviders();
      try{
        const report=await managedSourceRequest(pane,'managed_provider_status',{session_id:pane.raw,process_generation:generation});
        if(!current())return;
        const results=checkedManagedProviders(report);
        showProviders(results,report.profiles);
        status.textContent=available.size?'版本检查完成。提供方登录状态在会话启动时确认。':'目标电脑没有通过版本检查的提供方。';
        if(!available.size||report.providers.some(item=>item.state==='unavailable'))
          actions.append(button('重试检测','重试检测',checkProviders));
      }catch{
        if(!current())return;
        status.textContent='暂时无法核对目标电脑上的提供方。';
        actions.append(button('重试检测','重试检测',checkProviders));
      }
    }
    if(pane.managedCreation){status.textContent='此前创建结果待确认；检查时保留原提供方与创建标识。';actions.append(button('检查原创建结果','检查原创建结果',()=>create(pane.managedCreation.provider)));}
    else{
      showProviders();
      if(!checksSupported)status.textContent='当前后台未提供版本检查。';
    }
    dialog.append(actions,status,button('关闭','关闭新建对话记录模式',()=>dialog.close()));dialog.addEventListener('close',()=>dialog.remove(),{once:true});document.body.append(dialog);dialog.showModal();
    if(checksSupported&&!pane.managedCreation)void checkProviders();
    return true;
  }
  function localManagedWorkspace(host){
    if(!host?.connected||!host.supported||host.directSocket||host.directFrozen||host.config.code||
      host.config.authMode!=='manual'||!host.journalCatalogOwner||host.capabilities.managed_workspace_create!==1||
      params.get('shell')!=='desktop'||!params.get('native_window')||location.hostname!=='127.0.0.1')return false;
    try{
      const url=new URL(C.socketURL(host.config.relay,location.origin));
      return url.host===location.host&&host.ws?.url===url.href&&url.protocol===(location.protocol==='https:'?'wss:':'ws:');
    }catch{return false;}
  }
  function selectedWorkspaceGroup(host){
    return host.groups.find(group=>key(host,group.id)===host.selectedGroup)?.id||host.groups[0]?.id||'default';
  }
  function managedWorkspaceRequest(context,current,action,body){
    if(!current())return Promise.reject(Error('journal_target_changed'));
    return new Promise((resolve,reject)=>{
      const id='desktop-recorded-workspace-'+(++journalSequence);
      const timer=setTimeout(()=>{journalPending.delete(id);reject(Error('journal_timeout'));},action==='managed_workspace_status'?16000:10000);
      journalPending.set(id,{target:context,isCurrent:current,resolve,reject,timer,action});
      if(!send(context,24,{request_id:id,action,params:body})){
        clearTimeout(timer);journalPending.delete(id);reject(Error('journal_unavailable'));
      }
    });
  }
  let managedWorkspaceDialog=null;
  async function createManagedWorkspaceDialog(host=currentHost()){
    if(currentHost()!==host||!localManagedWorkspace(host)||managedWorkspaceDialog?.open)return;
    const context=owner(host),socket=host.ws,auth=managedAuth(host),group=selectedWorkspaceGroup(host),selection=workspaceSelection;
    const dialog=node('dialog','managed-create-dialog'),status=node('p',''),directory=node('p','');
    const actions=node('div','managed-create-actions');
    dialog.setAttribute('aria-label','新建可采集会话');
    status.setAttribute('role','status');
    const current=()=>dialog.open&&workspaceSelection===selection&&validOwner(context)&&currentHost()===host&&host.ws===socket&&
      managedAuth(host)===auth&&localManagedWorkspace(host)&&selectedWorkspaceGroup(host)===group;
    const validScope=value=>typeof value==='string'&&/^[0-9a-f]{64}$/.test(value);
    const validDirectory=value=>typeof value==='string'&&!!value&&value.length<=4096&&!/[\x00-\x1f\x7f]/.test(value);
    const validProvider=value=>managedProviders.some(([key])=>key===value);
    const providerName=(provider,profile)=>managedClaudeProfiles.get(profile)?.label||managedProviders.find(([key])=>key===provider)?.[1];
    let storageKey,pending=null,preview=null,busy=false;
    function showPending(text,recheck=false){
      const record=pending,request=record.request;
      directory.textContent='启动目录：'+record.cwd;
      status.textContent=text;
      actions.replaceChildren(button('检查原创建结果','检查原创建结果',()=>{
        if(pending===record)void create(record);
      }));
      if(recheck)actions.append(button('重新核对工作区','重新核对工作区',()=>{
        if(!current()||busy||pending!==record)return;
        try{sessionStorage.removeItem(storageKey);}catch{status.textContent='暂时无法更新本机创建记录。';return;}
        pending=null;
        void checkWorkspace();
      }));
      actions.prepend(node('p','',providerName(request.provider,request.profile)));
    }
    async function create(record){
      if(!current()||busy)return;
      const {request,cwd}=record;
      try{sessionStorage.setItem(storageKey,JSON.stringify(record));}
      catch{status.textContent='无法保存创建标识；尚未创建窗口，请检查本地存储。';return;}
      pending=record;busy=true;
      for(const item of actions.querySelectorAll('button'))item.disabled=true;
      status.textContent='正在创建独立记录窗口…';
      try{
        const result=await managedWorkspaceRequest(context,current,'create_managed_workspace',request);
        if(!current())return;
        if(!managedFields.every(name=>typeof result?.[name]==='string'&&result[name])||
           result.interaction_mode!=='managed'||result.provider!==request.provider||
           (result.profile??null)!==(request.profile??null)||result.cwd!==cwd)throw Error();
        if(result.state==='ambiguous'){
          showPending('创建已登记，当前还无法确认记录窗口的状态。');
          return;
        }
        managedCreates.set(request.nonce,{host,auth,group,result});
        applyManagedCreations(host);aggregateCatalog();sessionStorage.removeItem(storageKey);
        pending=null;dialog.close();
        const id=key(host,result.session_id);
        openView(id,false);void ensureManaged(panes.get(id));
      }catch(error){
        if(!current())return;
        const changed=error.code==='preview_stale';
        const reason=changed?'工作区配置已变化，请重新核对。':
          error.code==='permission_denied'||error.code==='not_authorized'?'当前工作区没有创建权限。':
          error.code==='creation_conflict'?'原创建标识与这次请求不匹配。':
          error.code==='managed_provider_unavailable'||error.code==='managed_profile_unavailable'?'所选提供方暂不可用。':
          '创建结果未确认。检查原请求时会保留同一个创建标识。';
        showPending(reason,changed);
      }finally{busy=false;}
    }
    function showConfirmation(option){
      if(!current()||busy||!preview||!preview.options.includes(option))return;
      const approved=preview;
      status.textContent='将使用 '+option.label+(option.model?' · '+option.model:'')+' 新建会话。';
      actions.replaceChildren(button('确认新建可采集会话','确认新建可采集会话',()=>{
        if(!current()||busy||preview!==approved)return;
        const request={group,workspace_scope:approved.scope,provider:option.provider,nonce:crypto.randomUUID()};
        if(option.profile)request.profile=option.profile;
        void create({request,cwd:approved.cwd});
      }),button('重新选择提供方','重新选择提供方',()=>showOptions(approved)));
    }
    function showOptions(report){
      if(!current()||preview!==report)return;
      directory.textContent='启动目录：'+report.cwd;
      status.textContent=report.options.some(option=>option.ready)?'请选择提供方，确认后才会新建会话。':'当前工作区没有通过版本检查的提供方。';
      actions.replaceChildren(...report.options.map(option=>{
        const row=node('div','managed-create-option');
        const resolve=button('选择 '+option.label,'选择 '+option.label,()=>showConfirmation(option));
        resolve.disabled=!option.ready;
        row.append(resolve,node('p','',option.note));
        return row;
      }));
      actions.append(button('重新核对工作区','重新核对工作区',()=>void checkWorkspace()));
    }
    async function checkWorkspace(){
      if(!current()||busy||pending)return;
      busy=true;preview=null;actions.replaceChildren();directory.textContent='';
      status.textContent='正在核对工作区启动目录与提供方…';
      try{
        const report=await managedWorkspaceRequest(context,current,'managed_workspace_status',{group});
        if(!current())return;
        if(report?.group!==group||!validScope(report.workspace_scope)||!validDirectory(report.cwd))throw Error();
        const providers=checkedManagedProviders(report);
        const options=managedProviders.map(([provider,label])=>{
          const item=providers.get(provider),ready=item.state==='available';
          const model=typeof item.model==='string'&&item.model.length<=128&&!/[\x00-\x1f\x7f]/.test(item.model)?item.model:'';
          return {provider,label,model,ready,note:ready?'版本匹配 '+item.version+(model?' · '+model:' · 模型沿用本机 CLI 配置'):managedProviderStates[item.state]};
        });
        if(providers.get('claude').state==='available'&&Array.isArray(report.profiles)){
          for(const [profile,details] of managedClaudeProfiles){
            if(report.profiles.some(item=>item?.profile===profile&&item.provider==='claude'&&item.state==='available'&&
              item.model===details.model&&item.version===providers.get('claude').version)){
              options.push({provider:'claude',profile,label:details.label,model:details.model,ready:true,
                note:details.display+' · 对话模式，工具关闭'});
            }
          }
        }
        preview={scope:report.workspace_scope,cwd:report.cwd,options};
        showOptions(preview);
      }catch{
        if(current()){
          status.textContent='暂时无法核对本机工作区。';
          actions.replaceChildren(button('重新核对工作区','重新核对工作区',()=>void checkWorkspace()));
        }
      }finally{busy=false;}
    }
    dialog.append(node('h2','','新建可采集会话'),node('p','','目标工作区：'+workspaceHostLabel(host)),
      directory,actions,status,button('关闭','关闭新建可采集会话',()=>dialog.close()));
    dialog.addEventListener('close',()=>{dialog.remove();if(managedWorkspaceDialog===dialog)managedWorkspaceDialog=null;},{once:true});
    document.body.append(dialog);managedWorkspaceDialog=dialog;dialog.showModal();
    status.textContent='正在核对本机工作区…';
    try{
      const identity=await managedIdentity(host);
      if(!current())return;
      storageKey='sma.workspace.managed.workspace.create.'+identity+'.'+encodeURIComponent(group);
      const saved=JSON.parse(sessionStorage.getItem(storageKey)||'null');
      if(saved!==null){
        const request=saved?.request;
        if(request?.group!==group||!validScope(request.workspace_scope)||!validProvider(request.provider)||
          typeof request.nonce!=='string'||!/^[A-Za-z0-9_-]{1,64}$/.test(request.nonce)||!validDirectory(saved.cwd)||
          request.profile!==undefined&&(request.provider!=='claude'||!managedClaudeProfiles.has(request.profile)))throw Error();
        const record={group,workspace_scope:request.workspace_scope,provider:request.provider,nonce:request.nonce};
        if(request.profile!==undefined)record.profile=request.profile;
        pending={request:record,cwd:saved.cwd};
        showPending('此前创建结果待确认，请检查原创建请求。');
      }else await checkWorkspace();
    }catch{
      if(current())status.textContent='无法读取本机创建标识；请检查本地存储。';
    }
  }
  function connectionName(host){
    if(host.directSocket)return '直连';
    if(host.config.code)return '中继';
    const target=new URL(host.config.relay||location.origin,location.origin);
    return ['localhost','127.0.0.1','[::1]','::1'].includes(target.hostname)?'本机':'远端直连';
  }
  function updateConnection(){
    window.SmaCoordinator?.sync();
    const host=currentHost();if($('menu-coordinator'))$('menu-coordinator').hidden=!coordinatorAvailable(host);
    refreshDirectControl();maybeProbeDirect(host);
    if(!host)return;
    if($('menu-bots'))$('menu-bots').hidden=!botAvailable(host);
    if($('menu-direct')){$('menu-direct').hidden=!directAvailable(host);$('menu-direct').textContent=host?.directSocket?'切回中继':'尝试直连';}
    const quality=host.meter.quality(performance.now(),host.phase);
    $('connection-label').textContent=host.phase==='connected'?connectionName(host)+'已连接':{connecting:'正在连接',reconnecting:'离线 · 重连中','auth-failed':'验证失败',unsupported:'协议不兼容',invalid:'连接配置无效',offline:'离线'}[host.phase]||'离线';
    $('connection-dot').classList.toggle('online',host.connected);
    $('connection-tx').textContent='↑ '+C.formatRate(host.rates.tx);$('connection-rx').textContent='↓ '+C.formatRate(host.rates.rx);
    const bars=$('connection-quality');bars.dataset.bars=String(quality.bars);bars.setAttribute('aria-label','连接质量：'+quality.label);
    $('connect-button').title=host.name+' · '+quality.label+(host.meter.rtt===null?'':' · '+Math.round(host.meter.rtt)+' ms')+'；当前电脑应用消息字节数';
    metrics.lastPongMs=host.meter.rtt===null?null:Math.round(host.meter.rtt);
    notice(host.error);
  }
  function ping(host){host.pingSentAt=performance.now();send(owner(host),10,encoder.encode(String(host.pingSentAt)));}
  function tokenlessLocal(settings){
    if(settings.code)return false;
    try{return new URL(C.socketURL(settings.relay,location.origin)).hostname==='127.0.0.1';}catch{return false;}
  }
  function handshake(host){
    if(host.helloSent||host.ws?.readyState!==WebSocket.OPEN)return;
    host.helloSent=true;socketSend(host,C.pack(1,encoder.encode(JSON.stringify({...(host.directSocket||tokenlessLocal(host.config)||host.config.authMode==='account'?{}:{token:host.config.token}),...directHello,
      direct_webrtc:!host.directSocket&&window.SmaDirectSwitch?1:undefined,
      channel:host.id==='local'?params.get('channel')||undefined:undefined}))));
  }
  function stopHost(host){
    closeDirectAttempt(host);
    host.directSocket=false;
    host.transportHandoff=null;
    clearTimeout(host.directHandshakeTimer);
    for(const pane of panes.values())if(pane.host===host)pauseManagedPane(pane);
    rejectJournalHost(host);
    host.managedCalibrationTail=Promise.resolve();
    host.daemonInfo=null;
    invalidateDaemonMonitorHost(host);
    if(host.id==='local'){runtimeDefaultToken='';if(prefilledTokenTarget){$('relay-profile-token').value='';prefilledTokenTarget='';}}
    host.pendingNewSession=null;host.generation++;clearTimeout(host.retryTimer);clearInterval(host.pingTimer);clearTimeout(host.pingRetryTimer);host.pingRetryTimer=0;
    if(host.ws){host.ws.onclose=null;host.ws.close();host.ws=null;}host.connected=false;host.supported=false;host.activity.clear();updateSessionDots();
    for(const pane of panes.values())if(pane.host===host){pane.ready=false;pane.term.options.disableStdin=true;clearRecoveryPending(pane);clearTimeout(pane.redrawTimer);pane.redrawTimer=0;pane.redrawRestore=null;clearTimeout(pane.resizeRequest?.timer);pane.resizeRequest=null;cancelAnimationFrame(pane.followFrame);pane.followFrame=0;cancelAnimationFrame(pane.scrollIntentFrame);pane.scrollIntentFrame=0;}
  }
  const SYNC_BEGIN_BYTES=encoder.encode('\x1b[?2026h'),SYNC_END_BYTES=encoder.encode('\x1b[?2026l');
  const CLEAR_SCR_BYTES=encoder.encode('\x1b[2J'),CLEAR_SB_BYTES=encoder.encode('\x1b[3J');
  function indexOfBytes(haystack,needle,from=0){
    const n=needle.length,limit=haystack.length-n;
    outer:for(let i=from;i<=limit;i++){
      if(haystack[i]!==needle[0])continue;
      for(let j=1;j<n;j++)if(haystack[i+j]!==needle[j])continue outer;
      return i;
    }
    return -1;
  }
  function isDuplicateFullRepaint(pane,bytes){
    if(!pane||!bytes||bytes.length<2048){if(pane&&bytes?.length)pane.lastFullRepaintSig='';return false;}
    const start=indexOfBytes(bytes,SYNC_BEGIN_BYTES,0);
    if(start!==0){pane.lastFullRepaintSig='';return false;}
    const end=indexOfBytes(bytes,SYNC_END_BYTES,bytes.length-SYNC_END_BYTES.length);
    if(end!==bytes.length-SYNC_END_BYTES.length||indexOfBytes(bytes,CLEAR_SCR_BYTES,8)===-1||indexOfBytes(bytes,CLEAR_SB_BYTES,8)===-1){
      pane.lastFullRepaintSig='';return false;
    }
    let h1=2166136261>>>0,h2=2166136261>>>0;
    for(let i=0;i<bytes.length;i++){
      const b=bytes[i];
      h1=Math.imul(h1^b,16777619)>>>0;
      h2=Math.imul(h2^(b+(i&255)),2246822519)>>>0;
    }
    const sig=bytes.length+':'+h1+':'+h2,now=performance.now();
    if(pane.lastFullRepaintSig===sig&&now-(pane.lastFullRepaintAt||0)<=10000){pane.lastFullRepaintAt=now;return true;}
    pane.lastFullRepaintSig=sig;pane.lastFullRepaintAt=now;return false;
  }
  const HIDDEN_FRAME_MAX_COUNT=256,HIDDEN_FRAME_MAX_BYTES=262144,HISTORY_CHUNK_BYTES=32768;
  function isChunkedSnapshotStart(host,session,op,data){
    if(op===8||host.capabilities.history_chunks!==1||data.context?.kind!=='snapshot')return false;
    const len=data.bytes?.length||0,end=host.controls[session]?.history_end;
    // A frame larger than HISTORY_CHUNK_BYTES (32 KiB) is an unchunked full snapshot
    // (for example a local host sending <=256 KiB in a single frame), never chunk 0 of N.
    if(len>HISTORY_CHUNK_BYTES)return false;
    if(Number.isSafeInteger(end))return data.context.end_position<end;
    return len===HISTORY_CHUNK_BYTES;
  }
  function isChunkedReplayDone(host,session,replay,context,rawLength){
    if(!replay)return true;
    if(context?.kind!=='resume')return false;
    if(!rawLength)return true;
    const end=host.controls[session]?.history_end;
    return Number.isSafeInteger(end)&&context.end_position>=end&&rawLength<HISTORY_CHUNK_BYTES;
  }
  function isPaneRendered(pane){
    return Boolean(pane&&livePane(pane)&&!pane.el.hidden&&!document.hidden);
  }
  function clearRecoveryPending(pane){
    pane.recoveryPending=false;
    if(pane.recoveryTimer){clearTimeout(pane.recoveryTimer);pane.recoveryTimer=0;}
  }
  function updatePaneReady(pane){
    pane.ready=Boolean(pane.host.connected&&!pane.writing&&!pane.frames.length&&!pane.replayPending&&!pane.chunkedReplay&&!pane.recoveryPending);
    setPaneInput(pane);
  }
  function wakeRenderedPane(pane){
    if(!isPaneRendered(pane))return;
    if(pane.deferredSnapshot){
      pane.deferredSnapshot=false;
      pane.frames=[];pane.hiddenBufferedBytes=0;pane.replayPending=0;
      pane.chunkedReplay=false;pane.skippingChunkedReplay=false;clearRecoveryPending(pane);
      recoverPane(pane);
      updatePaneReady(pane);
      return;
    }
    drainPane(pane);
    if(!pane.writing&&!pane.frames.length&&!pane.replayPending&&!pane.chunkedReplay&&!pane.recoveryPending&&!pane.ready&&pane.host.connected){
      updatePaneReady(pane);
    }
  }
  let updateHint='',updateCheckPending=false;
  function receiveUpdateHint(message){
    const revision=C.updateHintRevision(message);
    if(!revision||revision===updateHint||updateCheckPending)return;
    updateHint=revision;
    if(!window.NativeUpdates?.checkHint)return;
    updateCheckPending=true;Promise.resolve(window.NativeUpdates.checkHint()).catch(()=>{}).finally(()=>{updateCheckPending=false;});
  }
  function connect(host,directSocket=null,transportHandoff=null){
    stopHost(host);const context=owner(host);
    host.directSocket=Boolean(directSocket);
    host.transportHandoff=transportHandoff;
    host.helloSent=false;host.subscriptionSignature='';host.phase='connecting';host.error='';host.meter.reset(performance.now(),host.retry);host.rates={tx:0,rx:0};host.pingSentAt=null;
    for(const pane of panes.values())if(pane.host===host){
      pane.resumeControl=pane.resumeControl||host.controls[pane.raw]?.owner===true;
      pane.generation=host.generation;pane.bindHeader();pane.bindInput();pane.bindObserver();pane.writing=false;pane.lastSize='';pane.lastAttempt='';pane.limitedSize=null;pane.resizePaused=false;pane.frames=[];pane.replayPending=0;clearRecoveryPending(pane);pane.chunkedReplay=false;pane.skippingChunkedReplay=false;pane.deferredSnapshot=false;pane.hiddenBufferedBytes=0;
    }
    let url;try{url=C.socketURL(host.config.relay,location.origin);const safe=new URL(url);safe.searchParams.delete('token');url=safe.toString();}
    catch(error){host.error=error.message;host.phase='invalid';updateConnection();renderHosts();return;}
    const local=tokenlessLocal(host.config),account=!local&&host.config.authMode==='account'?accountFor(url):null;
    if(!local&&host.config.authMode==='account'&&(!host.config.code||!account)){host.phase='auth-failed';host.error='请登录此中继账号并重新选择已授权电脑。';updateConnection();renderHosts();return;}
    host.ws=directSocket||new WebSocket(url);host.ws.binaryType='arraybuffer';metrics.socketsOpened++;renderHosts();updateConnection();
    const fallback=message=>{
      if(!validOwner(context))return;
      const relayHandoff=host.connected?{direction:'directToRelay',startedAt:performance.now()}:null;
      if(!relayHandoff)metrics.directFailures++;
      connect(host,null,relayHandoff);notice(message);
    };
    host.ws.onopen=()=>{if(!validOwner(context))return;if(host.config.code){
      if(host.config.authMode==='account'){if(!accountFor(url)||accountFor(url)!==account){stopAccountHost(host,'账号会话已过期，请重新登录。');return;}socketSend(host,JSON.stringify({op:'phone',code:host.config.code,session:account.session,reliable:true}));}
      else socketSend(host,JSON.stringify({op:'phone',code:host.config.code,token:host.config.token,reliable:true}));
    }else handshake(host);};
    host.ws.onmessage=event=>{
      if(!validOwner(context))return;
      try{
        metrics.receivedBytes+=host.meter.received(event.data);
        if(typeof event.data==='string'){
          const message=JSON.parse(event.data);if(message.op==='ready'){if(typeof message.version==='string'&&message.version)host.relayVersion=message.version;else if(!host.relayVersion)host.relayVersion=message.flow_control!==undefined?'v2 (flow-control)':'未知';handshake(host);}else if(message.op==='ui_update')receiveUpdateHint(message);else if(message.error){host.error=String(message.error);updateConnection();}return;
        }
        const {op,payload}=C.unpack(new Uint8Array(event.data));
        if(op===2||op===7){
          const catalog=JSON.parse(decoder.decode(payload));
          if(directSocket&&op===2&&!host.connected&&!catalog.capabilities?.multiplex){fallback('直连握手未完成，正在回退中继。');return;}
          sync(host,catalog,op===2);
        }
        else if(op===20)receiveDaemonLogs(host,JSON.parse(decoder.decode(payload)));
        else if(op===24&&([1,true].includes(host.capabilities.conversation_journal)||host.capabilities.managed_conversation===1)&&payload.length<=196608)receiveJournal(host,JSON.parse(decoder.decode(payload)),event.data.byteLength);
        else if(op===25){const reply=JSON.parse(decoder.decode(payload));if(typeof reply.request==='string'&&urlMenu.pending.delete(reply.request)&&reply.ok!==true)notice(reply.error||'电脑上的默认浏览器未能打开。');}
        else if(op===26&&supportsManagedEvents(host)&&payload.length<=16384){
          const runtime=JSON.parse(decoder.decode(payload));
          window.SmaCoordinator?.sourceChanged(host,runtime);
          receiveManagedEvent(host,runtime);
        }
        else if(op===27&&payload.length<=65536)receiveDirectSignal(host,JSON.parse(decoder.decode(payload)));
        else if(op===3||op===8||op===23){
          if((op===8||op===23)&&payload.length===0)return;
          if(op===23&&host.capabilities.history_context!==1)throw new Error('Unnegotiated history context');
          const data=op===23?C.historyPayload(payload):C.sessionPayload(payload),pane=panes.get(key(host,data.session));
          const replay=op===8||op===23&&['snapshot','resume'].includes(data.context.kind);
          if(!replay&&data.bytes.length){host.activity.set(data.session,performance.now());scheduleHotTree();}
          if(livePane(pane)){
            if(replay)pane.lastFullRepaintSig='';
            else if(isDuplicateFullRepaint(pane,data.bytes))return;
            const size=data.context||host.controls[data.session];
            const snapshotReset=op===8||(op===23&&data.context?.kind==='snapshot');
            const rendered=isPaneRendered(pane);
            if(!rendered){
              if(snapshotReset){
                pane.frames=[];pane.hiddenBufferedBytes=0;pane.deferredSnapshot=false;
                pane.replayPending=0;pane.chunkedReplay=false;pane.skippingChunkedReplay=false;clearRecoveryPending(pane);
              }
              if(!pane.deferredSnapshot){
                const nextBytes=(pane.hiddenBufferedBytes||0)+(data.bytes?.length||0);
                const prev=!replay&&pane.frames.length?pane.frames[pane.frames.length-1]:null;
                const canMerge=Boolean(
                  prev&&prev.op===op&&prev.op!==8&&!['snapshot','resume'].includes(prev.context?.kind)
                  &&(prev.grid?.cols||0)===(size?.cols||0)&&(prev.grid?.rows||0)===(size?.rows||0)
                  &&((prev.bytes?.length||0)+(data.bytes?.length||0)<=65536)
                  &&((!prev.context&&!data.context)||(
                    prev.context&&data.context&&prev.context.v===data.context.v
                    &&prev.context.kind===data.context.kind&&prev.context.epoch===data.context.epoch
                    &&(prev.context.v!==2||(prev.context.stream_id===data.context.stream_id
                      &&data.context.end_position-(data.bytes?.length||0)===prev.context.end_position))
                  ))
                );
                if(nextBytes>HIDDEN_FRAME_MAX_BYTES||(!canMerge&&pane.frames.length>=HIDDEN_FRAME_MAX_COUNT)){
                  pane.frames=[];pane.hiddenBufferedBytes=0;pane.replayPending=0;
                  pane.chunkedReplay=false;pane.skippingChunkedReplay=false;clearRecoveryPending(pane);
                  pane.deferredSnapshot=true;
                }else if(canMerge){
                  const merged=new Uint8Array(prev.bytes.length+data.bytes.length);
                  merged.set(prev.bytes,0);merged.set(data.bytes,prev.bytes.length);
                  prev.bytes=merged;
                  if(prev.context?.v===2)prev.context={...prev.context,end_position:data.context.end_position};
                  pane.hiddenBufferedBytes=nextBytes;
                }else{
                  pane.frames.push({op,bytes:data.bytes,context:data.context||null,grid:size?{cols:size.cols,rows:size.rows}:null});
                  pane.hiddenBufferedBytes=nextBytes;
                  if(replay){
                    pane.replayPending++;
                    if(snapshotReset)pane.chunkedReplay=isChunkedSnapshotStart(host,data.session,op,data);
                    pane.ready=false;pane.term.options.disableStdin=true;
                    if(data.context?.kind==='resume')metrics.historyResumes++;else metrics.snapshots++;
                  }
                }
              }
              metrics.outputFrames++;
            }else{
              pane.hiddenBufferedBytes=0;
              if(snapshotReset&&pane.frames.length){
                let droppedReplays=0;
                for(const queued of pane.frames)if(queued.op===8||['snapshot','resume'].includes(queued.context?.kind))droppedReplays++;
                pane.frames.length=0;
                if(droppedReplays)pane.replayPending=Math.max(0,pane.replayPending-droppedReplays);
                pane.chunkedReplay=false;pane.skippingChunkedReplay=false;
              }
              pane.frames.push({op,bytes:data.bytes,context:data.context||null,grid:size?{cols:size.cols,rows:size.rows}:null});
              if(replay){
                pane.replayPending++;
                if(snapshotReset)pane.chunkedReplay=isChunkedSnapshotStart(host,data.session,op,data);
                pane.ready=false;pane.term.options.disableStdin=true;
                if(data.context?.kind==='resume')metrics.historyResumes++;else metrics.snapshots++;
              }metrics.outputFrames++;drainPane(pane);
            }
          }
          observeLiveSessionOutput(host,data.session,data.bytes,replay,op);
        }else if(op===11){
          const reply=decoder.decode(payload),barrier=/^resize:(\d+):(.+)$/.exec(reply);
          if(barrier){const pane=panes.get(key(host,barrier[2]));if(livePane(pane)&&pane.resizeRequest?.id===Number(barrier[1])){pane.resizeRequest.barrier=true;acceptResize(pane,{},false);drainPane(pane);scheduleFit(pane);}}
          else if(Number(reply)===host.pingSentAt){const sample=performance.now()-host.pingSentAt;host.meter.pong(sample,performance.now());updateConnection();updateFooter();if(sample>1500&&!host.pingRetryTimer){host.pingRetryTimer=setTimeout(()=>{host.pingRetryTimer=0;if(validOwner(context)&&host.connected)ping(host);},3000);}}
        }
      }catch(error){if(directSocket&&!host.connected){fallback('直连握手未完成，正在回退中继。');return;}
        host.error='终端协议错误：'+error.message;updateConnection();}
    };
    host.ws.onerror=()=>{if(validOwner(context)){host.error='连接失败，正在等待重试';updateConnection();}};
    host.ws.onclose=event=>{
      if(!validOwner(context))return;
      if(directSocket){fallback('直连已断开，正在回退中继。');return;}
      host.daemonInfo=null;invalidateDaemonMonitorHost(host);
      for(const pane of panes.values())if(pane.host===host)pauseManagedPane(pane);
      rejectJournalHost(host);
      host.connected=false;host.supported=false;clearInterval(host.pingTimer);
      for(const pane of panes.values())if(pane.host===host){pane.ready=false;pane.term.options.disableStdin=true;}
      host.phase=event.code===4001?'auth-failed':'reconnecting';host.meter.reset(performance.now());host.rates={tx:0,rx:0};
      host.error=event.code===4001?(host.config.authMode==='account'?'账号未获此电脑授权，或主机尚未绑定此账号；请联系管理员。':'访问验证失败，请编辑此电脑的房间码和 Token。'):event.code===4004?'对应电脑尚未上线，正在等待。':event.reason||'连接已断开；此电脑输入已暂停';
      updateConnection();renderHosts();updateFooter();updateSessionDots();
      wakeFeedTargets();
      notifyLiveWindowsChanged();
      if(host.config.authMode==='account'&&!accountFor(url)){stopAccountHost(host,'账号会话已过期，请重新登录。');return;}
      if(event.code!==4001){metrics.reconnects++;host.retryTimer=setTimeout(()=>{if(validOwner(context))connect(host,null,host.transportHandoff);},C.retryDelay(host.retry++));}
    };
    if(directSocket){
      host.directHandshakeTimer=setTimeout(()=>{
        if(validOwner(context)&&!host.connected)fallback('直连握手未完成，正在回退中继。');
      },5000);
      handshake(host);
    }
  }
  function sync(host,info,greeting){
    const pending=terminateSession,ack=info.close_ack;
    if(ack&&pending?.request&&pending.host===host&&validOwner(pending)&&ack.request===pending.request&&
       ack.session===pending.id&&ack.window_id===pending.windowId&&ack.process_generation===pending.processGeneration)pending.ack=ack;
    const connectedNow=greeting&&!host.connected;
    if(connectedNow){
      clearTimeout(host.directHandshakeTimer);
      if(!info.capabilities?.multiplex){host.error='此电脑后台尚不支持多终端工作区，请更新后台。';host.phase='unsupported';host.ws.onclose=null;host.ws.close();updateConnection();renderHosts();return;}
      host.supported=true;host.connected=true;host.retry=0;host.initialCatalog=true;host.phase='connected';host.error='';userConnectedOnce=true;
      host.journalCatalogOwner=info.service?.owner_authenticated===true;
      recordTransportSwitch(host);
      clearInterval(host.pingTimer);ping(host);host.pingTimer=setInterval(()=>ping(host),15000);
    }
    if(!host.supported)return;
    if(info.service&&Object.hasOwn(info.service,'owner_authenticated'))host.journalCatalogOwner=info.service.owner_authenticated===true;
    if(host.id==='local'){
      if(Array.isArray(info.service?.relays))homeRelays=info.service.relays;
      if(homeRelayAccess()&&info.service?.default_relay_token_source==='token.txt'){
        runtimeDefaultToken=typeof info.service.default_relay_token==='string'?info.service.default_relay_token:'';
        prefillRuntimeToken();
      }
    }
    if(info.error)host.error=String(info.error);
    if(info.capabilities)host.capabilities=info.capabilities;
    host.directEpoch=typeof info.direct_runtime_epoch==='string'?info.direct_runtime_epoch:'';
    host.directIceServers=Array.isArray(info.direct_ice_servers)?info.direct_ice_servers:[];
    host.cockpitInstallationId=typeof info.host_installation_id==='string'?info.host_installation_id:'';
    if(info.service&&typeof info.service==='object')updateDaemonInfo(host,info.service);
    for(const field of ['machine','project'])if(typeof info[field]==='string')host.identity[field]=info[field].slice(0,40);
    if(info.controls){host.controls=info.controls;for(const pane of panes.values())if(pane.host===host){acceptResize(pane,info,greeting);if(pane.resumeControl&&host.controls[pane.raw]){pane.resumeControl=false;pane.redrawAfterReplay=true;pane.forceRedraw=true;pane.wantControl=host.controls[pane.raw].owner===true||host.controls[pane.raw].busy===false;}}}
    if(info.windows){host.catalog=info.windows;applyManagedCreations(host);const sessions=new Set(host.catalog.flatMap(win=>(win.sessions||[]).map(session=>{session.learnedAgent=host.agents.get(session.id)||'';return session.id;})));for(const cache of [host.activity,host.agents])for(const id of cache.keys())if(!sessions.has(id))cache.delete(id);}if(info.groups)host.groups=info.groups;
    if(host.autoDirectory&&isLocalRelayCopy(host)){
      const directory=directories.get(host.autoDirectory);if(directory){directory.selfRooms??=new Set();directory.selfRooms.add(host.config.code);}
      detachHost(host);renderTree();renderTabs();renderLayout();return;
    }
    aggregateCatalog();
    if(info.windows)window.SmaCoordinator?.sourceChanged(host);
    restorePaneViews(host);
    const valid=new Set(host.catalog.flatMap(win=>(win.sessions||[]).map(session=>key(host,session.id))));
    let layoutChanged=false;
    for(const [id,pane] of panes)if(pane.host===host&&!valid.has(id)){removeView(id,false);layoutChanged=true;}
    if(host.initialCatalog){host.initialCatalog=false;const existing=host.catalog.flatMap(win=>win.sessions||[]);
      if(existing.length&&(!active||!openTabs.some(id=>panes.get(id)?.host===host))){
        // Restore all initial tabs for the selected computer; other catalogs remain directory-only.
        if(host.id===selectedHost&&!localWorkspacePreference){
          const previous=parkedWorkspaceViews.get(host)?.active;
          if(previous&&sessionInfo(previous))openView(previous,false);
          else{for(const session of existing)openView(key(host,session.id),false);openView(key(host,(existing.find(session=>session.id===info.session)||existing[0]).id),false);}
        }
      }
    }
    const pendingNew=host.pendingNewSession;
    if(pendingNew){
      const created=host.catalog.flatMap(win=>win.sessions||[]).find(session=>!pendingNew.sessions.has(session.id));
      if(created){host.pendingNewSession=null;if(pendingNew.selection===workspaceSelection&&validOwner(pendingNew.context))openView(key(host,created.id));}
    }
    for(const pane of panes.values())if(pane.host===host){updatePaneReady(pane);const data=sessionInfo(pane.sid);if(data){pane.title.textContent=data.win.title+'（'+agentType(data.session,data.win.title)+'）';TabThemes.apply(pane.title.parentElement,data.win.tab_theme);updateAgentMode(pane);}drainPane(pane);void ensureManaged(pane);}
    renderTree();renderTabs();renderHosts();renderDaemonMonitor();if(layoutChanged)renderLayout();subscribe();updateConnection();updateFooter();if(greeting||host.id==='local')refreshDirectories();
    const currentPane=panes.get(active);
    if(connectedNow&&currentPane?.host===host)calibrateManagedJournal(currentPane);
    wakeFeedTargets();
    scheduleVisibleFit();
  }
  function recoverPane(pane,{resetCursor=false}={}){
    if(!livePane(pane))return;
    if(resetCursor){pane.historyCursor=null;pane.historyInitialized=false;}
    if(pane.replayPending||pane.recoveryPending)return;
    pane.recoveryPending=true;pane.recoveryGeneration=pane.host.generation;
    const sessions=[...new Set([pane.raw,...openTabs.map(id=>panes.get(id)).filter(item=>item?.host===pane.host&&sessionInfo(item.sid)).map(item=>item.raw),...(pane.host.backgroundSubscribed||[])])];
    const request=pane.host.capabilities.targeted_refresh===1?{sessions,refresh_sessions:[pane.raw]}:{sessions,refresh:true};
    if(send(pane,16,request,false)){
      metrics.historyRecoveries++;
      clearTimeout(pane.recoveryTimer);
      const context=owner(pane.host);
      pane.recoveryTimer=setTimeout(()=>{
        pane.recoveryTimer=0;
        if(!validOwner(context)||!livePane(pane)||!pane.recoveryPending)return;
        pane.recoveryPending=false;
        if(!pane.replayPending)updatePaneReady(pane);
      },5000);
      updatePaneReady(pane);
    }else{
      clearRecoveryPending(pane);
      updatePaneReady(pane);
    }
  }
  function paneHasVisibleContent(pane){
    try{
      const buf=pane?.term?.buffer?.active;
      if(!buf)return false;
      for(let r=0;r<pane.term.rows;r++){
        const line=buf.getLine(buf.baseY+r)?.translateToString(true)||'';
        if(line.trim())return true;
      }
      return false;
    }catch{return false;}
  }
  function drainPane(pane){
    if(!isPaneRendered(pane)||pane.writing||pane.resizeRequest||(!pane.host.controls[pane.raw]&&!pane.frames[0]?.grid)||!pane.frames.length)return;
    // Catalog updates can arrive while an earlier write is parsing. Keep each
    // frame on the grid confirmed when it arrived, including queued erase/cursor sequences.
    const frame=pane.frames.shift(),replay=frame.op===8||['snapshot','resume'].includes(frame.context?.kind),size=frame.grid||pane.host.controls[pane.raw],buffer=pane.term.buffer.active;
    if(!replay&&pane.frames.length){
      const batch=[frame.bytes];let total=frame.bytes.length,endPos=frame.context?.v===2?frame.context.end_position:null;
      while(pane.frames.length&&total<65536){
        const next=pane.frames[0];
        if(next.op!==frame.op||next.op===8||['snapshot','resume'].includes(next.context?.kind))break;
        if((next.grid?.cols||0)!==(frame.grid?.cols||0)||(next.grid?.rows||0)!==(frame.grid?.rows||0))break;
        if(frame.context){
          if(!next.context||next.context.v!==frame.context.v||next.context.kind!==frame.context.kind||next.context.epoch!==frame.context.epoch)break;
          if(frame.context.v===2&&(next.context.stream_id!==frame.context.stream_id||next.context.end_position-next.bytes.length!==endPos))break;
        }else if(next.context)break;
        if(total+next.bytes.length>65536)break;
        pane.frames.shift();batch.push(next.bytes);total+=next.bytes.length;
        if(frame.context?.v===2)endPos=next.context.end_position;
      }
      if(batch.length>1){
        const merged=new Uint8Array(total);let offset=0;
        for(const chunk of batch){merged.set(chunk,offset);offset+=chunk.length;}
        frame.bytes=merged;
        if(frame.context?.v===2)frame.context={...frame.context,end_position:endPos};
      }
    }
    const rawFrameLength=frame.bytes.length;
    const readingDistance=!pane.followOutput&&buffer.type==='normal'&&Number.isFinite(buffer.viewportY)?Math.max(0,buffer.baseY-buffer.viewportY):null;
    const tracked=frame.context?C.historyFrameBytes(frame.context,frame.bytes,pane.historyCursor):{bytes:frame.bytes,position:null,reset:replay};
    if(!tracked){
      if(replay)pane.replayPending=Math.max(0,pane.replayPending-1);
      pane.chunkedReplay=false;pane.skippingChunkedReplay=false;
      recoverPane(pane,{resetCursor:true});
      updatePaneReady(pane);
      drainPane(pane);return;
    }
    if(pane.skippingChunkedReplay){
      if(!replay||tracked.reset){
        pane.skippingChunkedReplay=false;
        if(!replay)pane.chunkedReplay=false;
      }else{
        pane.replayPending=Math.max(0,pane.replayPending-1);
        if(!pane.replayPending)clearRecoveryPending(pane);
        if(frame.context?.v===2&&tracked.position!==null)pane.historyCursor={position:tracked.position,epoch:frame.context.epoch,stream_id:frame.context.stream_id};
        if(isChunkedReplayDone(pane.host,pane.raw,replay,frame.context,rawFrameLength)){
          pane.chunkedReplay=false;pane.skippingChunkedReplay=false;
        }
        updatePaneReady(pane);
        drainPane(pane);return;
      }
    }
    if(tracked.reset&&readingDistance!==null&&buffer.baseY>0){
      if(replay)pane.replayPending=Math.max(0,pane.replayPending-1);
      pane.skippingChunkedReplay=Boolean(pane.chunkedReplay);
      if(!pane.chunkedReplay)clearRecoveryPending(pane);
      pane.historyInitialized=true;
      if(frame.context?.v===2&&tracked.position!==null)pane.historyCursor={position:tracked.position,epoch:frame.context.epoch,stream_id:frame.context.stream_id};
      pane.pendingRefreshOnFollow=true;pane.history.textContent='正在阅读历史，返回底部后同步当前画面';pane.history.hidden=false;
      updatePaneReady(pane);
      drainPane(pane);return;
    }
    const solicitedReplay=tracked.reset&&performance.now()-(pane.replayRequestedAt??-1e9)<15000;
    if(tracked.reset)pane.replayRequestedAt=-1e9;
    if(tracked.reset&&frame.context?.partial){
      const lease=pane.host.controls[pane.raw];
      // Every snapshot after the first PTY resize is "partial" for the session's lifetime,
      // and a redraw (resize out/back) makes full-screen TUIs such as Codex repaint enough
      // to overflow into another partial snapshot. Only replays this view asked for (attach,
      // reconnect, split, explicit refresh) auto-repaint; unsolicited live overflow/resync
      // snapshots must not bounce PTY dimensions or loop redraw -> snapshot.
      if((lease?.owner||lease?.busy===false)&&solicitedReplay){pane.redrawAfterReplay=true;pane.wantControl=true;}
    }
    frame.bytes=tracked.bytes;
    const gridChanged=!!size&&(pane.lastSize!==size.cols+'x'+size.rows||pane.term.cols!==size.cols||pane.term.rows!==size.rows);
    if(tracked.reset||(size&&(pane.term.cols!==size.cols||pane.term.rows!==size.rows)))capturePaneHistory(pane,true);
    if(tracked.reset||gridChanged)applyGrid(pane,size);
    pane.writing=true;
    pane.questions?.beforeOutput({replay});
    if(tracked.reset){
      resizeGrid(pane,size);pane.term.reset();pane.history.hidden=false;pane.historyCursor=null;pane.historyInitialized=false;
      if(frame.op===8)frame.bytes=C.snapshotBytes(frame.bytes,pane.raw,pane.host.capabilities.snapshot_sgr===true);
    }
    const before=performance.now();
    const writeGeneration=pane.generation;
    pane.term.write(frame.bytes,()=>{
      if(!livePane(pane)||pane.generation!==writeGeneration)return;
      pane.writing=false;if(replay){pane.replayPending=Math.max(0,pane.replayPending-1);pane.historyInitialized=true;if(!pane.replayPending)clearRecoveryPending(pane);}
      if(pane.chunkedReplay&&isChunkedReplayDone(pane.host,pane.raw,replay,frame.context,rawFrameLength))pane.chunkedReplay=false;
      updatePaneReady(pane);
      focusFeedTarget(pane);
      window.SuperMonoTerminalComposer?.output(pane,{replaying:replay});
      pane.followOutput=C.localHistoryPolicy('output',{following:pane.followOutput}).follow;
      if(!replay&&frame.bytes.length){
        if(!pane.followOutput){pane.unreadOutput=true;pane.history.textContent='有新输出 · 到末尾后恢复跟随';pane.history.hidden=false;}
        window.dispatchEvent(new CustomEvent('sma:window-output',{detail:{sid:pane.sid,bytes:frame.bytes.length}}));
      }
      if(replay&&!pane.replayPending&&!pane.chunkedReplay){
        if(pane.followOutput!==false){pane.followingProgrammatically=true;pane.term.scrollToBottom();pane.followingProgrammatically=false;keepFollowing(pane);}
        pane.highlighter?.request();
      }
      updateJumpBottom(pane);
      if(frame.context?.v===2&&tracked.position!==null)pane.historyCursor={position:tracked.position,epoch:frame.context.epoch,stream_id:frame.context.stream_id};
      // xterm preserves a paused viewport (including its own scrollback trim).
      // Reanchoring by distance from the growing bottom would move the reader.
      metrics.renderMilliseconds+=performance.now()-before;metrics.parsedBytes+=frame.bytes.length;
      capturePaneHistory(pane);
      if(pane.followFrame)keepFollowing(pane);
      pane.agentDetector?.request();drainPane(pane);
      if(!pane.frames.length){
        if(replay||pane.wantControl||pane.preserveGrid||!pane.lastSize)fitPane(pane);
        maybeRedrawPane(pane);
        const liveEntry=liveSessionState.get(pane.sid);
        if(liveEntry)liveEntry.tailDirty=true;
        notifyLiveWindowsChanged();
      }
    });
  }
  function createPane(sid) {
    const data=sessionInfo(sid);if(!data)return null;
    const el=node('article','pane');el.dataset.session=sid;
    const header=node('div','pane-header'),title=node('span','pane-title',data.win.title+'（'+agentType(data.session,data.win.title)+'）');
    const own=node('span','pane-control','');header.append(title,own);
    TabThemes.apply(header,data.win.tab_theme);
    const screen=node('div','terminal-screen');const history=node('div','history-note','已恢复有限输出历史 · 全屏程序画面可能需要刷新');history.hidden=true;
    const historyView=node('pre','pane-readonly-history');historyView.hidden=true;historyView.setAttribute('aria-label','只读历史画面');historyView.style.cssText='position:absolute;inset:8px;z-index:5;margin:0;overflow:auto;white-space:pre;overflow-wrap:anywhere;background:#121212;color:#dedede;font:13px/1.4 "Cascadia Mono",Consolas,monospace;padding:8px;';
    history.title=history.textContent;el.append(header,screen);screen.append(historyView);$('stage').append(el);
    const term=new Terminal({allowProposedApi:true,convertEol:false,disableStdin:!data.win.host.connected,cursorBlink:true,
      fontFamily:'"Cascadia Mono", "Cascadia Code", Consolas, monospace',fontSize:mobile()?13:14,scrollback:10000,minimumContrastRatio:4.5,
      linkHandler:{activate:(_event,text)=>openExternalUrl(text)},
      theme:{background:'#121212',foreground:'#dedede',cursor:'#ddd',selectionBackground:'#55555588'},rendererType:'dom'});
    const fit=new FitAddon.FitAddon();term.loadAddon(fit);
    if(window.Unicode11Addon?.Unicode11Addon){try{term.loadAddon(new Unicode11Addon.Unicode11Addon());term.unicode.activeVersion='11';}catch{}}
    if(window.WebLinksAddon?.WebLinksAddon){try{term.loadAddon(new WebLinksAddon.WebLinksAddon(openExternalUrl));}catch{}}
    term.open(screen);
    // Native clipboard accelerators must not also send SYN/interrupt bytes.
    // Without a selection, Ctrl+C remains the CLI's ordinary interrupt key.
    term.attachCustomKeyEventHandler(event=>{
      if(event.type!=='keydown'||!/Win/i.test(navigator.platform)||!event.ctrlKey||event.altKey||event.metaKey||event.shiftKey)return true;
      const key=event.key.toLowerCase();
      return key!=='v'&&!(key==='c'&&term.hasSelection());
    });
    // Preserve readable history when a full-screen tool clears saved lines.
    term.parser.registerCsiHandler({final:'J'},params=>params[0]===3);
    const pane={sid,host:data.win.host,raw:data.session.raw,generation:data.win.host.generation,el,screen,term,fit,history,historyView,title,own,ready:data.win.host.connected,replayPending:0,lastSize:'',renderer:'dom',webgl:null,observer:null,frames:[],writing:false,wantControl:false,redrawAfterReplay:false,redrawTimer:0,resizeRequest:null,lastAttempt:'',lastInputAt:0,repaintAt:0,composing:false,historyCursor:null,historyInitialized:false,recoveryGeneration:-1,historyMode:false,historyCapturedAt:0,appMouseTracking:false,screenArchive:C.createScreenHistory({maxFrames:128,maxBytes:4*1024*1024})};
    term.parser.registerCsiHandler({prefix:'?',final:'h'},params=>{if(params[0]===1000||params[0]===1002||params[0]===1003)pane.appMouseTracking=true;return false;});
    term.parser.registerCsiHandler({prefix:'?',final:'l'},params=>{if(params[0]===1000||params[0]===1002||params[0]===1003)pane.appMouseTracking=false;return false;});
    term.parser.registerOscHandler(7501,data=>{
      if(!livePane(pane))return false;
      if(/(?:^|[;:])state=(?:idle|completed|waiting_user)(?:[;:]|$)/i.test(data)){
        window.dispatchEvent(new CustomEvent('sma:window-stage-done',{detail:{sid:pane.sid}}));
      }
      const session=pane.host.catalog.flatMap(win=>win.sessions||[]).find(item=>item.id===pane.raw);if(!session||session.agent)return false;
      const app=/(?:^|[;:])app=([a-zA-Z0-9_-]{1,40})(?:[;:]|$)/.exec(data)?.[1];
      const clear=/(?:^|[;:])state=clear(?:[;:]|$)/.test(data);
      if(!clear&&!/^(codex|claude(?:[-_]code)?|kimi|gemini|opencode|copilot|aider)$/i.test(app||''))return false;
      const next=clear?'':app.toLowerCase().replace('_','-');if((pane.host.agents.get(pane.raw)||'')===next)return false;
      if(next)pane.host.agents.set(pane.raw,next);else pane.host.agents.delete(pane.raw);
      session.learnedAgent=next;aggregateCatalog();const info=sessionInfo(pane.sid);if(info)pane.title.textContent=info.win.title+'（'+agentType(info.session,info.win.title)+'）';renderTree();return false;
    });
    pane.localDraftRaw=data.session.interaction_mode!=='managed';
    pane.highlighter=C.createHighlighter(term,{enabled:highlightEnabled,presentationStyle:'codex',isVisible:()=>isPaneRendered(pane)&&!pane.replayPending,minIntervalMs:120});
    pane.questions=window.TerminalQuestions?.create(pane,{enabled:highlightEnabled,isCurrent:livePane});
    pane.jumpBottom=button('回到底部 ↓','立即跳转到最新屏幕内容',event=>{
      event?.stopPropagation?.();
      if(!livePane(pane))return;
      if(pane.historyMode)exitPaneHistory(pane);
      pane.unreadOutput=false;pane.history.hidden=true;pane.followOutput=true;
      if(pane.term.buffer.active.type==='alternate')pageHistory(pane,'end','button');
      else{pane.followingProgrammatically=true;pane.term.scrollToBottom();pane.followingProgrammatically=false;keepFollowing(pane);}
      updateJumpBottom(pane);
      focusPaneInput(pane,true);
    });
    pane.jumpBottom.className='pane-jump-bottom';
    pane.jumpBottom.style.cssText='position:absolute;right:16px;bottom:14px;z-index:6;padding:4px 11px;border-radius:999px;border:1px solid #49679c;background:rgba(30,46,74,0.94);color:#edf4ff;font-size:12px;font-weight:600;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,0.45);';
    pane.jumpBottom.hidden=true;
    screen.append(pane.jumpBottom);
    panes.set(sid,pane);setRenderer(pane,false);updateAgentMode(pane);watchAgentContent(pane);
    pane.journalLayer=node('div','pane-journal-layer');pane.journalLayer.hidden=true;screen.append(pane.journalLayer);
    pane.journalToggle=button('代码：显示','显示或折叠此终端的代码记录',()=>showPaneJournal(pane));pane.journalToggle.setAttribute('aria-pressed','true');
    pane.journalOriginal=button('原始终端','返回原始终端处理输入与权限确认',()=>{restoreJournalTerminal(pane);pane.localDraftRaw=true;term.focus();});pane.journalOriginal.hidden=true;
    pane.managedPanel=node('section','managed-controls');pane.managedPanel.hidden=true;
    pane.managedStatus=node('strong','managed-state');pane.managedPolicy=node('p','managed-policy');pane.managedNote=node('p','managed-note');pane.managedNote.setAttribute('role','status');pane.managedPermissions=node('div','managed-permissions');
    pane.managedOutcome=node('p','managed-outcome managed-note');pane.managedOutcome.hidden=true;pane.managedOutcome.setAttribute('role','status');
    pane.managedInterrupt=button('中断本轮','请求中断此对话记录轮次',()=>pane.managedController?.interrupt());
    pane.managedRetry=button('重试原提交','仅在确认未收到后重试原提交',()=>pane.managedController?.retry());pane.managedRetry.hidden=true;
    pane.managedControlRetry=button('重试原操作','使用原标识重试未确认操作',()=>{const capture=managedCapture(pane),operation=pane.managedController?.snapshot().operation;if(!capture||operation?.phase!=='unknown')return;
      if(operation.action==='respond_managed_permission')pane.managedController.respondPermission(operation.permission_request_id,operation.decision);
      else if(operation.action==='interrupt_managed')pane.managedController.interrupt();else if(operation.action==='close_managed')pane.managedController.closeSession();});pane.managedControlRetry.hidden=true;
    const managedActions=node('div','managed-actions');managedActions.append(button('编辑消息','编辑此对话记录消息',()=>window.SuperMonoTerminalComposer?.open()),button('检查状态','检查对话记录状态',()=>reconcileManaged(pane)),pane.managedInterrupt,pane.managedRetry,pane.managedControlRetry,button('结束记录会话','结束此独立记录会话',()=>pane.managedController?.closeSession()));
    pane.managedPanel.append(pane.managedStatus,pane.managedPolicy,pane.managedNote,pane.managedOutcome,managedActions,pane.managedPermissions);el.insertBefore(pane.managedPanel,screen);
    setPaneInput(pane);
    pane.followOutput=true;pane.followFrame=0;pane.followGeometry=viewportGeometry(pane);pane.userScrollUntil=0;
    const scrollIntent=event=>{
      const buffer=term.buffer.active;if(event.type==='wheel'&&event.deltaY>=0&&buffer.viewportY===buffer.baseY)return;
      pane.userScrollGeometry=viewportGeometry(pane);pane.userScrollUntil=performance.now()+500;cancelAnimationFrame(pane.followFrame);pane.followFrame=0;
      cancelAnimationFrame(pane.scrollIntentFrame);const context=owner(pane.host);
      pane.scrollIntentFrame=requestAnimationFrame(()=>{
        pane.scrollIntentFrame=0;if(!validOwner(context)||!livePane(pane))return;
        const buffer=term.buffer.active,normal=!pane.historyMode&&buffer.type==='normal';
        pane.followOutput=C.localHistoryPolicy(normal?'observe':'output',{following:pane.followOutput,atBottom:normal&&buffer.viewportY===buffer.baseY,userInitiated:normal}).follow;
        // A tap or downward wheel at the bottom is not a history view.
        if(pane.followOutput)keepFollowing(pane);
      });
    };
    screen.addEventListener('wheel',event=>{
      if(event.ctrlKey||event.target.closest?.('.conversation-viewer')||!event.deltaY)return;
      // An alternate-screen agent that enabled mouse tracking (Claude Code after
      // its first page key) owns the wheel: let xterm translate it to SGR mouse.
      if(term.buffer.active.type==='alternate'&&pane.appMouseTracking)return;
      event.preventDefault();event.stopImmediatePropagation();scrollIntent(event);
      if(term.buffer.active.type==='alternate')pageHistory(pane,event.deltaY<0?'up':'down','wheel');
      else{term.scrollLines(event.deltaY<0?-3:3);pane.followOutput=C.localHistoryPolicy('observe',{source:'wheel',following:pane.followOutput,atBottom:term.buffer.active.viewportY===term.buffer.active.baseY}).follow;}
    },{capture:true,passive:false});
    let historyTouch=null;
    screen.addEventListener('touchstart',event=>{const point=event.touches?.length===1?event.touches[0]:null;historyTouch=point&&!event.target.closest?.('.conversation-viewer')?{x:point.clientX,y:point.clientY}:null;},{capture:true,passive:true});
    screen.addEventListener('touchmove',event=>{
      if(!historyTouch||event.touches?.length!==1)return;const point=event.touches[0],dy=point.clientY-historyTouch.y,dx=point.clientX-historyTouch.x;
      if(Math.abs(dy)<18||Math.abs(dy)<=Math.abs(dx))return;
      event.preventDefault();event.stopImmediatePropagation();scrollIntent(event);historyTouch={x:point.clientX,y:point.clientY};
      if(term.buffer.active.type==='alternate')pageHistory(pane,dy>0?'up':'down','touch');else{term.scrollLines(dy>0?-3:3);pane.followOutput=C.localHistoryPolicy('observe',{source:'touch',following:pane.followOutput,atBottom:term.buffer.active.viewportY===term.buffer.active.baseY}).follow;}
    },{capture:true,passive:false});
    screen.addEventListener('touchend',()=>{historyTouch=null;},{capture:true,passive:true});
    screen.addEventListener('pointerdown',event=>{if(event.target.classList?.contains('xterm-viewport'))scrollIntent(event);},true);
    screen.addEventListener('keydown',event=>{if(['PageUp','PageDown','Home','End'].includes(event.key)&&event.shiftKey)scrollIntent(event);},true);
    term.onScroll(()=>{
      if(!livePane(pane)||pane.followingProgrammatically)return;
      const explicit=performance.now()<pane.userScrollUntil&&pane.userScrollGeometry===viewportGeometry(pane);
      // Zoom can generate a native DOM scroll before fit/resize sees the new geometry.
      // A stable, idle programmatic history scroll is also an intentional view change.
      const normal=!pane.historyMode&&term.buffer.active.type==='normal';
      if(normal&&(explicit||(!pane.writing&&!pane.followFrame&&pane.followGeometry===viewportGeometry(pane))))
        pane.followOutput=C.localHistoryPolicy('observe',{following:pane.followOutput,atBottom:term.buffer.active.viewportY===term.buffer.active.baseY,userInitiated:true}).follow;
      if(normal&&pane.followOutput&&pane.unreadOutput){pane.unreadOutput=false;pane.history.hidden=true;}
      updateJumpBottom(pane);
    });
    el.append(history);
    pane.bindHeader=()=>{
      const context=owner(pane.host),guard=action=>(...args)=>{if(validOwner(context)&&livePane(pane))action(...args);};
      header.replaceChildren(title,own);
      header.append(pane.journalToggle,pane.journalOriginal);
      if(!isManagedPane(pane))header.append(button('绑定源','明确选择此终端的根对话源',guard(()=>bindJournalSource(pane))));
      if(!isManagedPane(pane)&&pane.host.capabilities.managed_conversation===1)header.append(button('新建对话记录模式','从此原 CLI 新建独立对话记录模式',guard(()=>createManagedDialog(pane))));
      header.oncontextmenu=guard(event=>tabMenu(event,data.win,context));
      header.append(button('接管','接管此终端尺寸',guard(()=>takeControl(sid))),button('刷新','强制后台终端全量重绘',guard(()=>redrawPane(pane))),button('改名','重命名窗口',guard(()=>rename(data.win.id,context))),button('结束','结束后台会话',guard(()=>terminate(sid))),button('×','关闭视图（保留后台进程）',guard(()=>removeView(sid))));
    };
    pane.bindHeader();
    pane.bindInput=()=>{
      pane.inputSubscription?.dispose();const context=owner(pane.host);
      pane.questions?.reset();
      pane.inputSubscription=term.onData(text=>{if(!validOwner(context)||!livePane(pane))return;text=C.terminalInput(text,pane.replayPending>0);if(text)input(sid,text,true);});
    };
    pane.bindInput();
    term.textarea.addEventListener('focus',()=>{if(!pane.localDraftRaw&&pane.sid===active)queueMicrotask(()=>{if(livePane(pane)&&!pane.localDraftRaw&&document.activeElement===term.textarea)focusPaneInput(pane);});});
    term.textarea.addEventListener('compositionstart',()=>{pane.composing=true;});term.textarea.addEventListener('compositionend',()=>{pane.composing=false;pane.lastInputAt=performance.now();});
    el.addEventListener('pointerdown',event=>{if(livePane(pane))activate(sid,false,desktopMode()&&!event.target.closest('.pane-header button,.pane-scroll button'));});
    screen.addEventListener('pointerdown',event=>{if(event.target===screen&&livePane(pane)){event.preventDefault();activate(sid,false,desktopMode());focusPaneInput(pane);}});
    pane.bindObserver=()=>{
      pane.observer?.disconnect();const context=owner(pane.host);
      pane.observer=new ResizeObserver(()=>{if(validOwner(context)&&livePane(pane)){keepFollowing(pane);scheduleFit(pane);}});pane.observer.observe(screen);
    };
    pane.bindObserver();
    return pane;
  }
  function setRenderer(pane,preserve=true) {
    pane.preserveGrid=preserve?{geometry:viewportGeometry(pane)}:null;
    if(pane.webgl){pane.webgl.dispose();pane.webgl=null;}
    pane.renderer='dom';
    if(renderer!=='dom'&&window.WebglAddon?.WebglAddon){
      try{
        const gl=new WebglAddon.WebglAddon();pane.term.loadAddon(gl);pane.webgl=gl;pane.renderer='webgl';
        gl.onContextLoss(()=>{if(pane.webgl!==gl)return;pane.webgl=null;gl.dispose();pane.renderer='dom';pane.term.refresh(0,pane.term.rows-1);metrics.rendererFallbacks++;notice('WebGL 上下文已丢失，已切换为 DOM 渲染。');updateFooter();});
      }catch(error){pane.renderer='dom';metrics.rendererFallbacks++;if(renderer==='webgl')notice('WebGL 不可用，已使用 DOM 渲染：'+error.message);}
    }else if(renderer==='webgl'){metrics.rendererFallbacks++;notice('此浏览器不支持 WebGL 附加组件，已使用 DOM 渲染。');}
    pane.term.refresh(0,pane.term.rows-1);
  }
  const agentModeKey=pane=>'sma.workspace.agent-mode.'+JSON.stringify([endpoint(pane.host.config),pane.raw]);
  function watchAgentContent(pane){
    if(pane.agentDetector)return;
    pane.agentDetector=C.createAgentDetector(pane.term,{isUnknown:()=>livePane(pane)&&pane.agentMode==='auto'&&!pane.host.agents.get(pane.raw),onDetected:mode=>{
      if(!livePane(pane)||pane.agentMode!=='auto')return;const session=sessionInfo(pane.sid)?.session;if(!session||session.agent)return;
      session.learnedAgent=mode;pane.host.agents.set(pane.raw,mode);aggregateCatalog();const info=sessionInfo(pane.sid);
      if(info)pane.title.textContent=info.win.title+'（'+agentType({...info.session,learnedAgent:mode},info.win.title)+'）';pane.agentRequested=null;updateAgentMode(pane);renderTree();
    }});pane.agentDetector.request();
  }
  function updateAgentMode(pane){
    const info=sessionInfo(pane.sid);if(!info)return;
    const saved=read(localStorage,agentModeKey(pane)),mode=C.agentProfiles.some(profile=>profile.id===saved)?saved:'auto';
    const learned=pane.host.agents.get(pane.raw),detected=mode==='auto'?(learned||C.agentModeFromSession(info.session,info.win.title)):mode;
    pane.agentMode=mode;if(pane.agentRequested===detected)return;
    pane.agentRequested=detected;const generation=pane.agentGeneration=(pane.agentGeneration||0)+1;
    const apply=profile=>{
      if(!livePane(pane)||pane.agentGeneration!==generation)return;
      const presentation=C.presentationPolicy(profile,detected);for(const [name,value] of Object.entries(presentation.terminalOptions))pane.term.options[name]=value;
      pane.highlighter.setPresentation('codex');pane.highlighter.setProfile(presentation.profile);pane.agentProfile=profile.id;
      if(active===pane.sid)updateFooter();
    };
    if(detected==='auto'){apply(C.commonAgentProfile);return;}
    const url=new URL(detected+'.json',agentAssetBase);url.search=agentAssetQuery;
    C.loadAgentProfile(url.href,detected).then(apply).catch(()=>{
      if(!livePane(pane)||pane.agentGeneration!==generation)return;apply(C.commonAgentProfile);
      if(active===pane.sid)notice('该模式暂时无法加载，已使用默认配色。');
    });
  }
  function viewportGeometry(pane){
    const rect=pane.screen.getBoundingClientRect();return [rect.width,rect.height,devicePixelRatio].join(':');
  }
  function capturePaneHistory(pane,force=false){
    if(!livePane(pane)||pane.historyMode||!pane.ready||pane.replayPending||pane.writing||pane.resizeRequest)return false;
    const buffer=pane.term.buffer.active;
    if(buffer.type==='normal'&&buffer.baseY>0)return false;
    const now=performance.now();if(!force&&now-pane.historyCapturedAt<750)return false;
    pane.historyCapturedAt=now;
    const lines=Array.from({length:pane.term.rows},(_,row)=>buffer.getLine(buffer.baseY+row)?.translateToString(true)||'');
    if(!lines.some(line=>line.trim()))return false;
    return pane.screenArchive.record({cols:pane.term.cols,rows:pane.term.rows,lines});
  }
  function updateJumpBottom(pane){
    if(!pane?.jumpBottom)return;
    const buf=pane.term?.buffer?.active;
    const away=Boolean(pane.historyMode||pane.followOutput===false||(buf&&buf.type==='normal'&&buf.viewportY<buf.baseY));
    pane.jumpBottom.hidden=!away;
    if(away)pane.jumpBottom.textContent=pane.unreadOutput?'有新输出 · 回到底部 ↓':'回到底部 ↓';
  }
  function renderPaneHistory(pane){
    const frame=pane.screenArchive.current;if(!frame){exitPaneHistory(pane);return;}
    pane.historyMode=true;pane.followOutput=false;pane.screen.classList.add('screen-history-active');pane.historyView.hidden=false;pane.historyView.replaceChildren(document.createTextNode(frame.lines.join('\n')));
    const message='只读历史 · 画面 #'+frame.id+' · 已保留 '+pane.screenArchive.length+' 帧';pane.history.textContent=message;pane.history.title=message;pane.history.hidden=false;updateJumpBottom(pane);
  }
  function exitPaneHistory(pane){
    pane.screenArchive.bottom();pane.historyMode=false;pane.screen.classList.remove('screen-history-active');pane.historyView.hidden=true;pane.historyView.textContent='';pane.history.textContent='已退出本地历史画面';pane.history.title=pane.history.textContent;pane.history.hidden=false;updateJumpBottom(pane);
  }
  function pageHistory(pane,direction,source='button'){
    if(direction==='end'&&pane.unreadOutput){pane.unreadOutput=false;pane.history.hidden=true;}
    const buffer=pane.term.buffer.active;
    const session=sessionInfo(pane.sid)?.session||{},declared=session.agent||session.learnedAgent;
    const executable=value=>String(Array.isArray(value)?value[0]||'':value||'').trim().replace(/^"|"$/g,'').split(/[\\/]/).pop();
    const codex=declared?/^codex$/i.test(declared):[session.shell,session.command,session.argv].some(value=>/^codex(?:\.(?:exe|cmd|js))?$/i.test(executable(value)));
    const pages=codex||/^(?:claude|claude-code)$/i.test(declared||''),label=codex?'Codex':'Claude';
    const policy=C.localHistoryPolicy(direction,{source,following:pane.followOutput,atBottom:buffer.viewportY===buffer.baseY,bufferType:buffer.type,baseY:buffer.baseY,archiveAvailable:pane.screenArchive.length>0,historyActive:pane.historyMode,actualAgent:codex?'codex':declared||'auto',nativePaging:pages,ready:pane.ready&&pane.host.connected,replaying:!!pane.replayPending,managed:isManagedPane(pane)});
    pane.followOutput=policy.follow;
    if(pane.historyMode){
      if(direction==='start')pane.screenArchive.top();
      else if(direction==='end'){exitPaneHistory(pane);pane.term.scrollToBottom();pane.followOutput=true;keepFollowing(pane);return;}
      else if(direction==='up')pane.screenArchive.previous();
      else pane.screenArchive.next();
      renderPaneHistory(pane);return;
    }
    if(buffer.type==='alternate'||buffer.baseY===0){
      const canPage=policy.route==='native';
      if(!canPage){
        capturePaneHistory(pane,true);
        if(pane.screenArchive.length){
          if(direction==='end'){exitPaneHistory(pane);pane.followOutput=true;keepFollowing(pane);return;}
          pane.historyMode=true;pane.screen.classList.add('screen-history-active');pane.historyView.hidden=false;
          if(direction==='start')pane.screenArchive.top();else if(direction==='up')pane.screenArchive.previous();else pane.screenArchive.next();
          pane.followOutput=false;renderPaneHistory(pane);return;
        }
      }
      const message=pages?(canPage?`正在翻阅 ${label} 历史。`:'请等待连接和历史恢复后再翻屏。'):buffer.type==='alternate'?'此全屏程序没有本地滚动历史，请使用程序自身的历史查看功能。':'当前会话尚无可翻阅的本地历史。';
      pane.history.textContent=message;pane.history.title=message;pane.history.hidden=false;
      if(canPage){
        if(direction==='up'||direction==='start')pane.followOutput=false;
        else if(direction==='end')pane.followOutput=true;
        const keys={up:'\x1b[5~',down:'\x1b[6~',start:'\x1b[1;5H',end:'\x1b[1;5F'};
        input(pane.sid,keys[direction]);
      }
      return;
    }
    if(direction==='up'){pane.followOutput=false;pane.term.scrollPages(-1);}
    else if(direction==='start'){pane.followOutput=false;pane.term.scrollToTop();}
    else if(direction==='end'){pane.followOutput=true;keepFollowing(pane);}
    else{pane.term.scrollPages(1);pane.followOutput=buffer.viewportY===buffer.baseY;if(pane.followOutput)keepFollowing(pane);}
  }
  function keepFollowing(pane){
    if(!livePane(pane)||!pane.followOutput)return;
    if(pane.pendingRefreshOnFollow){pane.pendingRefreshOnFollow=false;recoverPane(pane);}
    updateJumpBottom(pane);
    if(pane.followFrame)return;
    const context=owner(pane.host);let settled=0;
    const follow=()=>{
      pane.followFrame=0;if(!validOwner(context)||!livePane(pane)||!pane.followOutput)return;
      pane.followingProgrammatically=true;pane.term.scrollToBottom();pane.followingProgrammatically=false;
      // Native viewport/scrollbar synchronization may finish after resize and write callbacks.
      settled=pane.writing||pane.resizeRequest||pane.frames.length||pane.replayPending?0:settled+1;
      pane.followGeometry=viewportGeometry(pane);
      if(settled<2)pane.followFrame=requestAnimationFrame(follow);
    };
    pane.followFrame=requestAnimationFrame(follow);
  }
  function resizeGrid(pane,size){
    const term=pane.term,buffer=term.buffer.active,distance=!pane.followOutput&&buffer.type==='normal'&&Number.isFinite(buffer.viewportY)?Math.max(0,buffer.baseY-buffer.viewportY):null;
    if(term.cols!==size.cols||term.rows!==size.rows){
      pane.followingProgrammatically=true;term.resize(size.cols,size.rows);
      if(distance!==null&&term.buffer.active.type==='normal')term.scrollToLine(Math.max(0,term.buffer.active.baseY-distance));
      pane.followingProgrammatically=false;keepFollowing(pane);
    }else if(pane.followGeometry!==viewportGeometry(pane))keepFollowing(pane);
  }
  function applyGrid(pane,grid=null){
    const size=grid||pane.host.controls[pane.raw];if(!size||pane.writing||(!grid&&pane.frames.length))return;
    resizeGrid(pane,size);
    pane.lastSize=size.cols+'x'+size.rows;
    if(!visibleIDs().includes(pane.sid))return;
    const cell=pane.term._core?._renderService?.dimensions?.css?.cell;if(!cell?.width||!cell?.height)return;
    const style=getComputedStyle(pane.term.element),bar=pane.term._core.viewport?.scrollBarWidth||0;
    const width=size.cols*cell.width+parseFloat(style.paddingLeft)+parseFloat(style.paddingRight)+bar;
    const height=size.rows*cell.height+parseFloat(style.paddingTop)+parseFloat(style.paddingBottom);
    const scale=Math.min(1,pane.screen.clientWidth/width,pane.screen.clientHeight/height);
    Object.assign(pane.term.element.style,{width:width+'px',height:height+'px',transformOrigin:'top left',transform:scale<.999?'scale('+scale+')':''});
  }
  let resizeSequence=0;
  function requestResize(pane,size,takeover=false,stage='fit',attempt=0){
    if(!livePane(pane)||pane.resizeRequest||!pane.ready)return false;
    keepFollowing(pane);
    const request={...size,id:++resizeSequence,stage,attempt};pane.resizeRequest=request;
    if(!send(pane,5,{session:pane.raw,cols:size.cols,rows:size.rows,request:request.id,...(takeover?{take_control:true}:{})})){pane.resizeRequest=null;return false;}
    if(!pane.host.capabilities.resize_ack)send(pane,10,encoder.encode('resize:'+request.id+':'+pane.raw));
    request.timer=setTimeout(()=>{
      if(!livePane(pane)||pane.resizeRequest!==request)return;
      pane.resizeRequest=null;pane.lastAttempt='';
      const restore=pane.redrawRestore;pane.redrawRestore=null;
      if(pane.host.controls[pane.raw]?.owner&&((request.stage==='redraw-out'&&restore)||(request.stage==='redraw-back'&&request.attempt<1))){
        requestResize(pane,restore||{cols:request.cols,rows:request.rows},false,'redraw-back',1);
      }else{
        pane.resizePaused=true;pane.timedOutRequest=request.id;pane.redrawAfterReplay=false;applyGrid(pane);drainPane(pane);
        notice('尺寸确认超时；已暂停此终端的自动调整，可点击刷新重试。');
      }
    },3000);
    return true;
  }
  function acceptResize(pane,info,greeting){
    const request=pane.resizeRequest,ack=info.resize_ack;if(!request){if(ack?.session===pane.raw&&ack?.request===pane.timedOutRequest){pane.resizePaused=false;pane.timedOutRequest=null;}return;}
    if(pane.host.capabilities.resize_ack?ack?.session!==pane.raw||ack?.request!==request.id:!request.barrier)return;
    clearTimeout(request.timer);pane.resizeRequest=null;pane.lastAttempt='';
    const size=pane.host.controls[pane.raw];if(!size)return;
    pane.lastSize=size.cols+'x'+size.rows;
    if(request.stage==='fit')pane.limitedSize=size.owner&&(size.cols!==request.cols||size.rows!==request.rows)?{wanted:{cols:request.cols,rows:request.rows},actual:{cols:size.cols,rows:size.rows}}:null;
    if(request.stage==='redraw-out'){
      const restore=pane.redrawRestore;
      if(restore&&size.owner){
        clearTimeout(pane.redrawTimer);
        const context=owner(pane.host);
        // Wait past full-screen TUI / ConPTY resize debounce (~500ms) so the app observes
        // the intermediate size and repaints instead of coalescing out->back into a no-op.
        pane.redrawTimer=setTimeout(()=>{
          pane.redrawTimer=0;
          const target=pane.redrawRestore;pane.redrawRestore=null;
          if(!validOwner(context)||!livePane(pane)||!target||!pane.host.controls[pane.raw]?.owner)return;
          if(!requestResize(pane,target,false,'redraw-back')){pane.wantControl=true;fitPane(pane,true);}
        },650);
      }else pane.redrawRestore=null;
    }else if(request.stage==='redraw-back'){pane.history.textContent='终端画面已同步';scheduleFit(pane);}
  }
  function fitPane(pane, takeover=false) {
    if(!pane||!livePane(pane)||pane.writing||pane.replayPending||!pane.host.controls[pane.raw]||!visibleIDs().includes(pane.sid)||pane.screen.clientWidth<20||pane.screen.clientHeight<20)return;
    if(pane.frames.length){drainPane(pane);return;}
    if(pane.preserveGrid){
      if(pane.preserveGrid.geometry===viewportGeometry(pane)&&!takeover&&!pane.wantControl){applyGrid(pane);updateFooter();return;}
      pane.preserveGrid=null;
    }
    applyGrid(pane);if(pane.resizeRequest||pane.resizePaused||pane.redrawRestore)return;
    let proposed;try{proposed=pane.fit.proposeDimensions();}catch{return;}if(!proposed)return;
    const desired=C.terminalSize(proposed.cols,proposed.rows),lease=pane.host.controls[pane.raw];
    takeover=takeover||pane.wantControl;
    const unchanged=desired.cols===lease.cols&&desired.rows===lease.rows;
    const limited=pane.limitedSize;
    if(limited&&limited.wanted.cols===desired.cols&&limited.wanted.rows===desired.rows&&limited.actual.cols===lease.cols&&limited.actual.rows===lease.rows&&(lease.owner||!takeover)){pane.wantControl=false;maybeRedrawPane(pane);return;}
    const key=desired.cols+'x'+desired.rows+'@'+lease.cols+'x'+lease.rows+':'+lease.owner+':'+takeover;
    if((lease.owner||lease.busy===false||takeover)&&(!unchanged||(takeover&&!lease.owner))&&pane.lastAttempt!==key){
      if(requestResize(pane,desired,takeover)){pane.lastAttempt=key;pane.wantControl=false;}
    }else if(unchanged)pane.wantControl=false;
    updateFooter();maybeRedrawPane(pane);
  }
  function repaintPane(pane) {
    // WebGL incremental redraw can leave stale glyph overlays on cells whose
    // content changed while the pane was hidden; a full row refresh clears
    // them. DOM rendering repaints cells individually, so skip it.
    try{if(pane&&pane.renderer==='webgl'&&pane.ready)pane.term.refresh(0,pane.term.rows-1);}catch{}
  }
  function redrawPane(pane) {
    if(!livePane(pane)||!pane.ready||!visibleIDs().includes(pane.sid))return;
    pane.redrawAfterReplay=true;pane.forceRedraw=true;pane.wantControl=true;pane.lastAttempt='';pane.resizePaused=false;fitPane(pane,true);
  }
  function maybeRedrawPane(pane) {
    if(!livePane(pane)||!pane.ready||!pane.redrawAfterReplay||pane.resizeRequest||pane.writing||pane.replayPending||pane.frames.length||pane.sid!==active||!pane.host.controls[pane.raw]?.owner)return;
    if(!pane.forceRedraw&&paneHasVisibleContent(pane)){pane.redrawAfterReplay=false;return;}
    const now=performance.now(),delay=Math.max(0,700-(now-(pane.lastInputAt||-10000)),2000-(now-(pane.repaintAt||-10000)));
    if(pane.composing||delay>0){clearTimeout(pane.redrawTimer);pane.redrawTimer=setTimeout((context=>()=>{if(!validOwner(context)||!livePane(pane))return;pane.redrawTimer=0;maybeRedrawPane(pane);})(owner(pane.host)),Math.max(100,delay));return;}
    pane.redrawAfterReplay=false;pane.forceRedraw=false;pane.repaintAt=now;
    const size=pane.host.controls[pane.raw],[temporary,restore]=C.redrawSizes(size.cols,size.rows,pane.host.capabilities.resize_ack?2:20);
    pane.redrawRestore=restore;requestResize(pane,temporary,false,'redraw-out');
  }
  function input(sid,text,applyControl=false) {
    const pane=panes.get(sid);
    if(isManagedPane(pane))return false;
    if(!livePane(pane)||!pane.ready||!pane.host.connected||!pane.host.supported||!visibleIDs().includes(sid))return false;
    if(applyControl&&ctrl&&text.length===1){text=String.fromCharCode(text.toUpperCase().charCodeAt(0)&31);setCtrl(false);}
    if(!pane.localDraftSubmitting)window.SuperMonoTerminalComposer?.abortNativeInput?.(pane);
    pane.lastInputAt=performance.now();const frame=C.targetFrame(17,pane.raw,text);
    if(socketSend(pane.host,frame)){pane.questions?.observeAcceptedInput(text);return true;}return false;
  }
  function focusPaneInput(pane,focus=true){if(!pane||pane.sid!==active)return;const composer=window.SuperMonoTerminalComposer;if(composer)composer.bindActive({focus});else if(focus)pane.term.focus();}
  function takeControl(sid=active){const pane=panes.get(sid);if(pane){pane.wantControl=true;pane.lastAttempt='';pane.redrawAfterReplay=true;pane.forceRedraw=true;pane.resizePaused=false;fitPane(pane,true);}}
  function parkWorkspaceView(){
    const pane=panes.get(active);
    if(pane&&layout){lastParkedHost=pane.host;parkedWorkspaceViews.set(pane.host,{active,layout,maximized});}
    active='';layout=null;maximized=false;
  }
  function restoreWorkspaceView(host){
    const parked=parkedWorkspaceViews.get(host);
    if(!parked||panes.get(active)?.host===host)return;
    parkedWorkspaceViews.delete(host);
    const available=tree=>{
      if(typeof tree==='string')return panes.has(tree)?tree:null;
      const a=available(tree.a),b=available(tree.b);
      return a&&b?{...tree,a,b}:a||b;
    };
    const restored=available(parked.layout);
    if(!restored)return;
    parkWorkspaceView();layout=restored;active=panes.has(parked.active)?parked.active:firstLeaf(restored);maximized=parked.maximized;
  }
  function openView(sid, takeover=false, focus=true) {
    const info=sessionInfo(sid);if(!info)return;
    localWorkspacePreference='';
    const changed=active!==sid||!panes.has(sid);
    if(changed)workspaceSelection++;
    restoreWorkspaceView(info.win.host);
    const bgEntry=!panes.has(sid)&&info.win.host.backgroundSubscribed?.has(info.session.raw)?liveSessionState.get(sid):null;
    if(!panes.has(sid))createPane(sid);
    if(!openTabs.includes(sid))openTabs.push(sid);
    if(!layout)layout=sid;
    else if(!visibleIDs().includes(sid)){layout=replaceLeaf(layout,active,sid);}
    active=sid;selectedHost=info.win.host.id;info.win.host.selectedGroup=info.win.group;updateConnection();renderHosts();
    if(takeover&&(changed||!panes.get(sid).host.controls[panes.get(sid).raw]?.owner)){const pane=panes.get(sid);pane.wantControl=true;pane.lastAttempt='';if(!pane.historyInitialized)pane.redrawAfterReplay=true;pane.resizePaused=false;}
    if(bgEntry?.rawChunks?.length){
      const pane=panes.get(sid);
      const chunks=bgEntry.rawChunks.slice();
      bgEntry.rawChunks=[];bgEntry.rawBytes=0;
      if(bgEntry.term){bgEntry.term.dispose();bgEntry.term=null;}
      const size=pane.host.controls[pane.raw];
      if(size)resizeGrid(pane,size);
      for(const chunk of chunks)pane.term.write(chunk);
      pane.historyInitialized=true;
      pane.ready=pane.host.connected&&!pane.writing&&!pane.frames.length&&!pane.replayPending&&!pane.chunkedReplay;
      setPaneInput(pane);
    }
    renderTree();renderTabs();renderLayout();subscribe();
    focusPaneInput(panes.get(sid),focus);
    if(changed){notifyLiveWindowsChanged();window.dispatchEvent(new CustomEvent('sma:active-window-changed',{detail:{sid}}));}
    if(changed)calibrateManagedJournal(panes.get(sid));
    $('app').classList.remove('mobile-sidebar');
  }
  function feedAddress(host,url){
    const [address,room]=JSON.parse(endpoint(host.config));
    if(host.localWorkspaceBackend)return [host.localWorkspaceBackend,room];
    if(host.id==='local'&&!room&&primaryWorkspaceBackend===url&&address===C.socketURL('',location.origin)){
      // The same-origin facade declares the exact daemon behind its main socket.
      return [primaryWorkspaceBackend,room];
    }
    return [address,room];
  }
  function feedTarget(message){
    const feed=window.SmaCockpitFeed;
    if(!feed||typeof message?.endpoint!=='string'||!/^(?:wss?|https?):\/\//i.test(message.endpoint))return null;
    let url;
    try{url=C.socketURL(message.endpoint,location.origin);}catch{return null;}
    const routes=[];
    for(const host of hosts.values()){
      if(!host.connected||!host.supported)continue;
      let address,room;
      try{[address,room]=feedAddress(host,url);}catch{continue;}
      if(host.localWorkspaceBackend&&(!host.cockpitInstallationId||host.cockpitInstallationId!==message.host_installation_id))continue;
      const found=sessionInfo(key(host,message.session_id));
      if(!found)continue;
      let localAlias=false;
      if(host.id==='local'&&!room){
        const name=new URL(address).hostname;
        localAlias=['localhost','127.0.0.1','[::1]'].includes(name);
      }
      routes.push({host,endpoint:address,room,active:host===currentHost(),localAlias,
        installation:host.cockpitInstallationId,targets:[
          {window_id:found.win.raw,session_id:found.session.raw,generation:found.session.process_generation},
        ]});
    }
    const selected=feed.selectTarget({...message,endpoint:url},routes)?.host;
    if(selected)return selected;
    for(const alternate of (Array.isArray(message.routes)?message.routes:[]).slice(0,1)){
      if(typeof alternate?.endpoint!=='string'||typeof alternate.room!=='string')continue;
      const host=feedTarget({...message,endpoint:alternate.endpoint,room:alternate.room,routes:undefined});
      if(host)return host;
    }
    return null;
  }
  function wakeFeedTargets(){for(const waiter of feedTargetWaiters)waiter();}
  function waitForFeedTarget(message,signal){
    const pending=host=>host.phase==='connecting'||host.phase==='reconnecting';
    const addresses=[message,...(Array.isArray(message.routes)?message.routes.slice(0,1):[])];
    const candidates=new Map();
    for(const host of hosts.values()){
      if(!pending(host))continue;
      for(const route of addresses){
        if(typeof route?.endpoint!=='string'||typeof route.room!=='string')continue;
        try{
          const url=C.socketURL(route.endpoint,location.origin),[address,room]=feedAddress(host,url);
          if(address===url&&room===route.room)candidates.set(host,managedAuth(host));
        }catch{}
      }
    }
    if(!candidates.size||signal.aborted)return null;
    const unchanged=host=>hosts.get(host.id)===host&&candidates.get(host)===managedAuth(host);
    return new Promise(resolve=>{
      const finish=value=>{
        clearTimeout(timer);feedTargetWaiters.delete(check);signal.removeEventListener('abort',cancel);resolve(value);
      };
      const cancel=()=>finish(false);
      const check=()=>{
        const host=feedTarget(message);
        if(host&&unchanged(host))finish(true);
        else if(![...candidates.keys()].some(candidate=>unchanged(candidate)&&pending(candidate)))finish(false);
      };
      const timer=setTimeout(cancel,8000);
      signal.addEventListener('abort',cancel,{once:true});feedTargetWaiters.add(check);check();
    });
  }
  function focusFeedTarget(pane){
    const intent=feedFocus;
    if(!intent||intent.pane!==pane)return;
    if(!livePane(pane)||pane.sid!==active||performance.now()>intent.expires||
       document.activeElement!==intent.origin&&document.activeElement!==document.body||
       feedTarget(intent.message)!==pane.host){feedFocus=null;return;}
    const canSubmit=isManagedPane(pane)?pane.managedController?.snapshot().canSubmit:!pane.term.options.disableStdin;
    if(pane.ready&&canSubmit){feedFocus=null;focusPaneInput(pane);}
  }
  function openFeedTarget(message,focus=true){
    const host=feedTarget(message);
    if(!host)return false;
    const sid=key(host,message.session_id),origin=document.activeElement;
    feedFocus=null;
    host.collapsed=false;
    save(sessionStorage,'sma.workspace.collapsed.'+host.id,'false');
    if(!mobile()&&$('app').classList.contains('sidebar-hidden'))$('sidebar-toggle').click();
    openView(sid,false,false);
    const pane=panes.get(sid);
    if(!livePane(pane)||active!==sid)return false;
    if(focus){
      feedFocus={pane,message,origin,expires:performance.now()+2500};
      focusFeedTarget(pane);
    }
    return true;
  }
  function archiveFeedHost(message){
    if(!['journal_id','window_id','session_id','generation','host_installation_id'].every(field=>
      typeof message?.[field]==='string'&&message[field]))return null;
    for(const route of [message,...(Array.isArray(message.routes)?message.routes.slice(0,1):[])]){
      if(typeof route?.endpoint!=='string'||!/^(?:wss?|https?):\/\//i.test(route.endpoint)||typeof route.room!=='string')continue;
      let url;try{url=C.socketURL(route.endpoint,location.origin);}catch{continue;}
      const matching=[...hosts.values()].filter(host=>{
        if(!host.connected||!host.supported||host.directFrozen||host.capabilities.conversation_journal!==1||
          host.cockpitInstallationId&&host.cockpitInstallationId!==message.host_installation_id)return false;
        try{const [address,room]=feedAddress(host,url);return address===url&&room===route.room;}
        catch{return false;}
      });
      const selected=matching.find(host=>host===currentHost())||(matching.length===1?matching[0]:null);
      if(selected)return selected;
    }
    return null;
  }
  async function openFeedArchive(message,signal){
    const host=archiveFeedHost(message);
    if(!host||signal.aborted)return false;
    const context=owner(host),connection=host.ws,auth=managedAuth(host);
    const connected=()=>validOwner(context)&&host.ws===connection&&host.connected&&host.supported&&
      managedAuth(host)===auth&&host.capabilities.conversation_journal===1&&
      (!host.cockpitInstallationId||host.cockpitInstallationId===message.host_installation_id);
    const matches=manifest=>manifest?.terminal_state&&['ended','interrupted'].includes(manifest.terminal_state)&&
      manifest.host_installation_id===message.host_installation_id&&manifest.journal_id===message.journal_id&&
      manifest.window_id===message.window_id&&manifest.session_id===message.session_id&&manifest.process_generation===message.generation;
    function request(action,params){
      if(!connected()||!['status','read_page','read_content'].includes(action)||params.journal_id!==message.journal_id||
        action==='read_page'&&params.projection!=='conversation')return Promise.reject(Error('journal_target_changed'));
      return new Promise((resolve,reject)=>{
        const id='desktop-archive-'+(++journalSequence);
        const timer=setTimeout(()=>{journalPending.delete(id);reject(Error('journal_timeout'));},10000);
        journalPending.set(id,{target:context,isCurrent:connected,resolve,reject,timer});
        if(!send(context,24,{request_id:id,action,params})){
          clearTimeout(timer);journalPending.delete(id);reject(Error('journal_unavailable'));
        }
      }).then(result=>{
        if((action==='status'&&!matches(result))||(action==='read_page'&&!matches(result?.journal)))throw Error('journal_target_changed');
        return result;
      });
    }
    let initial;
    try{initial=await request('read_page',{journal_id:message.journal_id,projection:'conversation',cursor:null,limit:100});}
    catch{return false;}
    if(signal.aborted||!connected())return false;
    if(feedArchive){feedArchive.viewer.dispose();feedArchive=null;}
    const dispose=()=>{viewer.dispose();if(feedArchive?.viewer===viewer)feedArchive=null;};
    const manifest=initial.journal;
    const viewer=C.createConversationViewer({readOnly:true,targetKey:message.journal_id,onClose:dispose,onCopy:copyWorkspaceText,
      request:(action,fields)=>{
        if(action==='status')return Promise.resolve(manifest);
        if(action==='read_page'&&fields.cursor===null&&initial){
          const page=initial;initial=null;return Promise.resolve(page);
        }
        return request(action,fields);
      }});
    feedArchive={host,viewer};
    signal.addEventListener('abort',dispose,{once:true});
    try{
      const opened=await viewer.open({projection:'conversation',layout:'dialog',journalId:message.journal_id,
        windowTitle:(message.window||message.machine||'窗口')+' · 已结束'});
      if(!opened||signal.aborted||!connected()){dispose();return false;}
      if(selectedHost!==host.id)workspaceSelection++;
      localWorkspacePreference='';selectedHost=host.id;host.collapsed=false;
      save(sessionStorage,'sma.workspace.activeHost',host.id);
      save(sessionStorage,'sma.workspace.collapsed.'+host.id,'false');
      if(!mobile()&&$('app').classList.contains('sidebar-hidden'))$('sidebar-toggle').click();
      renderTree();renderHosts();updateConnection();
      return true;
    }finally{signal.removeEventListener('abort',dispose);}
  }
  function bindFeedTarget(source,sourceCurrent=()=>true){
    if(!sourceCurrent()||!['unbound','capture_gap'].includes(source.state)||!source.journal_id||!openFeedTarget(source,false))return false;
    const pane=panes.get(active);
    if(isManagedPane(pane))return false;
    if(source.state==='capture_gap')return createManagedDialog(pane,()=>sourceCurrent()&&panes.get(active)===pane&&feedTarget(source)===pane.host);
    return bindJournalSource(pane,source,sourceCurrent);
  }
  function replaceLeaf(tree,find,replacement){if(typeof tree==='string')return tree===find?replacement:tree;if(!tree)return replacement;return {...tree,a:replaceLeaf(tree.a,find,replacement),b:replaceLeaf(tree.b,find,replacement)};}
  function prune(tree,sid){if(typeof tree==='string')return tree===sid?null:tree;if(!tree)return null;const a=prune(tree.a,sid),b=prune(tree.b,sid);return a&&b?{...tree,a,b}:a||b;}
  function firstLeaf(tree){return typeof tree==='string'?tree:tree?firstLeaf(tree.a):'';}
  function removeView(sid, redraw=true){
    const wasActive=active===sid;
    const managedPane=panes.get(sid);if(managedPane)pauseManagedPane(managedPane);
    const journalPane=panes.get(sid);journalPane?.journalDialog?.dispose();journalPane?.journalInline?.dispose();
    openTabs=openTabs.filter(id=>id!==sid);layout=prune(layout,sid);
    if(wasActive){workspaceSelection++;active=firstLeaf(layout)||openTabs[openTabs.length-1]||'';}
    if(!layout&&active)layout=active;
    // Closed views unsubscribe and release GPU/parser resources. Reopen requests bounded history.
    const closingPane=panes.get(sid);if(closingPane)clearRecoveryPending(closingPane);
    cancelAnimationFrame(closingPane?.followFrame);cancelAnimationFrame(closingPane?.scrollIntentFrame);C.disposePane(panes,sid);
    if(active&&panes.has(active)){selectedHost=panes.get(active).host.id;updateConnection();renderHosts();}
    if(wasActive){calibrateManagedJournal(panes.get(active));window.dispatchEvent(new CustomEvent('sma:active-window-changed',{detail:{sid:active}}));}
    if(redraw){renderTree();renderTabs();renderLayout();subscribe();}
  }
  function activate(sid,focus=true,takeover=false){
    const pane=panes.get(sid);if(!pane||!visibleIDs().includes(sid))return;
    const changed=active!==sid;
    if(changed){
      workspaceSelection++;active=sid;selectedHost=pane.host.id;updateConnection();renderHosts();renderTree();renderTabs();
      if(mobile()||maximized)renderLayout();else for(const p of panes.values())p.el.classList.toggle('active',p.sid===active);
      updateFooter();focusPaneInput(pane,focus);repaintPane(pane);pane.highlighter?.request();calibrateManagedJournal(pane);
    }
    if(takeover&&!pane.host.controls[pane.raw]?.owner){pane.wantControl=true;pane.lastAttempt='';pane.redrawAfterReplay=true;pane.resizePaused=false;fitPane(pane,true);}
  }
  function split(direction){
    const candidate=openTabs.find(id=>id!==active&&!visibleIDs().includes(id))||catalog.flatMap(w=>w.sessions||[]).find(s=>s.id!==active&&!visibleIDs().includes(s.id))?.id;
    if(!active||!candidate){notice('先新建另一个终端，再使用分屏。');return;}
    const candInfo=sessionInfo(candidate);
    const needSplitSnapshot=!panes.has(candidate)&&Boolean(candInfo?.win.host.backgroundSubscribed?.has(candInfo.session.raw));
    if(!panes.has(candidate))createPane(candidate);if(!openTabs.includes(candidate))openTabs.push(candidate);
    workspaceSelection++;layout=replaceLeaf(layout,active,{direction,ratio:50,a:active,b:candidate});maximized=false;active=candidate;selectedHost=panes.get(candidate).host.id;updateConnection();renderHosts();
    renderTabs();renderTree();renderLayout();subscribe();
    if(needSplitSnapshot&&candInfo)send(owner(candInfo.win.host),16,{sessions:[candInfo.session.raw],refresh:true});
    focusPaneInput(panes.get(candidate),false);
    calibrateManagedJournal(panes.get(candidate));
  }
  function renderLayout(){
    for(const p of panes.values()){p.el.hidden=true;p.el.classList.toggle('active',p.sid===active);}
    for(const el of [...$('stage').children])if(el.classList.contains('split'))el.remove();
    $('maximize').setAttribute('aria-pressed',String(maximized));
    $('empty').hidden=!!layout;
    if(!layout){updateFooter();return;}
    const draw=(tree,parent)=>{
      if(typeof tree==='string'){const p=panes.get(tree);if(p){parent.append(p.el);p.el.hidden=false;}return;}
      const box=node('div','split '+(tree.direction==='vertical'?'vertical':''));const a=node('div','split-child'),b=node('div','split-child'),divider=node('div','divider');
      a.style.flex='0 0 calc('+tree.ratio+'% - 2.5px)';b.style.flex='1';box.append(a,divider,b);parent.append(box);draw(tree.a,a);draw(tree.b,b);
      divider.setAttribute('role','separator');divider.setAttribute('aria-orientation',tree.direction==='vertical'?'horizontal':'vertical');divider.tabIndex=0;
      const apply=ratio=>{tree.ratio=Math.max(15,Math.min(85,ratio));a.style.flexBasis='calc('+tree.ratio+'% - 2.5px)';};
      divider.onkeydown=e=>{if(['ArrowLeft','ArrowUp','ArrowRight','ArrowDown'].includes(e.key)){e.preventDefault();apply(tree.ratio+(['ArrowLeft','ArrowUp'].includes(e.key)?-3:3));}};
      divider.onpointerdown=e=>{e.preventDefault();divider.setPointerCapture(e.pointerId);divider.classList.add('dragging');divider.onpointermove=event=>{const rect=box.getBoundingClientRect();apply(tree.direction==='vertical'?(event.clientY-rect.top)/rect.height*100:(event.clientX-rect.left)/rect.width*100);};divider.onpointerup=()=>{divider.onpointermove=null;divider.classList.remove('dragging');};};
    };
    draw(mobile()||maximized?active:layout,$('stage'));
    scheduleVisibleFit();updateFooter();
    for(const p of panes.values())if(!p.el.hidden){
      // Showing or reparenting the pane can reset the browser scrollbar while
      // xterm still holds the user's scrollback row. Sync before accepting input.
      p.term._core?.viewport?.syncScrollArea(true);
      wakeRenderedPane(p);
      repaintPane(p);p.highlighter?.request();
    }
  }
  function isInternalPilotHost(host){
    return /^local-workspace:(?:deepseek-pilot|codex-pilot|project-records)$/.test(host?.id||'');
  }
  function subscribe(){
    for(const host of hosts.values()){
      const panesForHost=openTabs.map(id=>panes.get(id)).filter(pane=>pane?.host===host&&sessionInfo(pane.sid));
      panesForHost.sort((a,b)=>(b.sid===active)-(a.sid===active));
      const tabSessions=panesForHost.map(pane=>pane.raw);
      const extra=cockpitLiveMonitoring&&host.connected&&!isInternalPilotHost(host)?
        host.catalog.flatMap(win=>(win.sessions||[]).map(s=>s.id)).filter(id=>!tabSessions.includes(id)).slice(0,24):[];
      const sessions=[...tabSessions,...extra];
      host.backgroundSubscribed=new Set(extra);
      const signature=JSON.stringify(sessions),body={sessions};
      if(host.capabilities.history_resume===1){
        const historyAfter={};
        for(const pane of panesForHost)if(pane.historyInitialized&&pane.historyCursor)historyAfter[pane.raw]={...pane.historyCursor};
        if(Object.keys(historyAfter).length)body.history_after=historyAfter;
      }
      if(supportsManagedEvents(host)){
        const managedAfter={};
        for(const pane of panesForHost){const cursor=paneRuntimeCursor(pane);if(cursor)managedAfter[pane.raw]=cursor;}
        if(Object.keys(managedAfter).length)body.managed_after=managedAfter;
      }
      if(signature!==host.subscriptionSignature&&send(owner(host),16,body))host.subscriptionSignature=signature;
    }
  }
  function renderTabs(){
    $('tabs').replaceChildren();
    for(const id of openTabs){const info=sessionInfo(id);if(!info)continue;const context=owner(info.win.host),guard=action=>()=>{if(validOwner(context))action();};const tab=node('div','tab');tab.dataset.current=String(id===active);tab.setAttribute('role','presentation');
      const pick=button(info.win.title||info.session.shell,'切换到 '+(info.win.title||info.session.shell),guard(()=>openView(id,desktopMode())));pick.setAttribute('role','tab');pick.setAttribute('aria-selected',String(id===active));
      TabThemes.apply(tab,info.win.tab_theme);
      tab.oncontextmenu=event=>tabMenu(event,info.win,context);
      tab.append(pick,button('×','关闭视图（保留后台进程）',guard(()=>removeView(id))));$('tabs').append(tab);
    }
    renderTabPicker();
    const current=$('tabs').querySelector('[aria-selected="true"]')?.parentElement;
    if(current){const tabs=$('tabs'),a=tabs.getBoundingClientRect(),b=current.getBoundingClientRect();if(b.left<a.left)tabs.scrollLeft+=b.left-a.left;else if(b.right>a.right)tabs.scrollLeft+=b.right-a.right;}
    updateTabNavigation();
  }
  function updateTabNavigation(){const tabs=$('tabs');if(!$('tabs-scroll-left'))return;$('tabs-scroll-left').disabled=tabs.scrollLeft<=1;$('tabs-scroll-right').disabled=tabs.scrollLeft+tabs.clientWidth>=tabs.scrollWidth-1;positionTabPicker();}
  function positionTabPicker(){const menu=$('tabs-overflow-menu');if(!menu||menu.hidden)return;const anchor=$('tabs-overflow-toggle').getBoundingClientRect(),size=menu.getBoundingClientRect();menu.style.position='fixed';menu.style.right='auto';menu.style.left=Math.max(8,Math.min(anchor.right-size.width,innerWidth-size.width-8))+'px';menu.style.top=Math.max(8,Math.min(anchor.bottom+6,innerHeight-size.height-8))+'px';}
  function closeTabPicker(focus=false){const menu=$('tabs-overflow-menu');if(!menu)return;menu.hidden=true;$('tabs-overflow-toggle').setAttribute('aria-expanded','false');if(focus)$('tabs-overflow-toggle').focus();}
  function renderTabPicker(){
    const menu=$('tabs-overflow-menu');if(!menu)return;menu.replaceChildren();
    const groups=new Map();for(const id of openTabs){const info=sessionInfo(id);if(!info)continue;const host=info.win.host;if(!groups.has(host))groups.set(host,[]);groups.get(host).push({id,info});}
    $('tabs-overflow-toggle').textContent='已开页签 ('+[...groups.values()].reduce((n,items)=>n+items.length,0)+') ▾';
    for(const [host,items] of groups){
      menu.append(node('div','tab-picker-heading',(host.identity.machine||host.name)+(host.config.code?' · '+host.config.code:'')));
      for(const {id,info} of items){
        const context=owner(host),row=button('','切换到 '+(info.win.title||info.session.shell),()=>{closeTabPicker();if(validOwner(context)&&sessionInfo(id))openView(id,desktopMode());});
        row.className='tab-picker-row';row.setAttribute('role','menuitemradio');row.setAttribute('aria-checked',String(id===active));row.dataset.host=host.id;row.dataset.session=info.session.raw;
        row.append(node('span','session-dot'),node('span','tab-picker-title',info.win.title||info.session.shell),node('span','',id===active?'✓':''));menu.append(row);
      }
    }
    if(!groups.size)menu.append(node('p','muted','尚未打开窗口'));
    updateSessionDots();positionTabPicker();
  }
  function tabMenu(event,win,context){
    if(context&&!validOwner(context))return;
    win=catalog.find(item=>item.id===win.id);if(!win)return;
    context=context||owner(win.host);
    TabThemes.open(event,{theme:win.tab_theme,rename:()=>rename(win.id,context),
      select:theme=>send(context,15,{action:'tab-theme',window:win.raw,theme})});
  }
  function updateSessionDots(){
    const now=performance.now(),labels={disconnected:'已断开',waiting:'等待输入（暂未收到新输出）',refreshing:'正在刷新'};
    for(const row of document.querySelectorAll('#tree .session-row,#tabs-overflow-menu .tab-picker-row')){
      const host=hosts.get(row.dataset.host),last=host?.activity.get(row.dataset.session);
      const state=!host?.connected?'disconnected':last!==undefined&&now-last<1800?'refreshing':'waiting';
      if(row.dataset.state===state)continue;
      row.dataset.state=state;const dot=row.querySelector('.session-dot');
      dot.title=labels[state];dot.setAttribute('aria-label','状态：'+labels[state]);
    }
  }
  function agentType(session,windowTitle=''){
    for(const [pattern,label] of [[/\bgemini\b/i,'Gemini'],[/\bopen[ -]?code\b/i,'OpenCode'],[/\bcopilot\b/i,'Copilot'],[/\baider\b/i,'Aider']])if(pattern.test(String(session.agent||'')))return label;
    const profile=C.agentProfiles.find(profile=>profile.id===C.agentModeFromSession(session,windowTitle));if(profile)return profile.label;
    const values=[session.agent,session.learnedAgent,session.command,session.argv,session.title,windowTitle,session.shell];
    for(const value of values){
      const text=Array.isArray(value)?value.join(' '):String(value||'');
      for(const [pattern,label] of [[/\bcodex\b/i,'Codex'],[/\bclaude(?:[ _-]code)?\b/i,'Claude Code'],[/\bkimi\b/i,'Kimi'],[/\bgemini\b/i,'Gemini'],[/\bopen[ -]?code\b/i,'OpenCode'],[/\bcopilot\b/i,'Copilot'],[/\baider\b/i,'Aider']])if(pattern.test(text))return label;
    }
    return '其他';
  }
  function updateWindowOrderButton(){const button=$('window-order');if(!button)return;button.textContent=windowOrder==='hot'?'分组':'热模式';button.title=windowOrder==='hot'?'恢复电脑-窗口分组':'按最新输出排列全部窗口';button.setAttribute('aria-pressed',String(windowOrder==='hot'));}
  let hotTreeTimer=0;
  function scheduleHotTree(){if(windowOrder!=='hot'||hotTreeTimer)return;hotTreeTimer=setTimeout(()=>{hotTreeTimer=0;if(windowOrder==='hot')renderTree();},500);}
  function renderTree(){
    const tree=$('tree');tree.replaceChildren();tree.dataset.order=windowOrder;let count=0;
    const appendEntry=(parent,host,win,session)=>{
      count++;const context=owner(host),row=node('div','session-row');row.dataset.current=String(session.id===active);row.dataset.host=host.id;row.dataset.session=session.raw;
      const type=agentType(session,win.title),machine=windowOrder==='hot'?' · '+(host.identity.machine||host.name):'';
      const open=button('','打开 '+win.title+'（'+type+machine+'）',()=>{if(validOwner(context))openView(session.id,desktopMode());});open.className='session-open';const text=node('span','session-label',win.title),agent=node('span','session-shell','（'+type+machine+'）');agent.title=type;const dot=node('i','session-dot');dot.setAttribute('role','img');open.append(dot,text,agent);
      row.append(open,button('···','重命名窗口',()=>rename(win.id,context)));TabThemes.apply(row,win.tab_theme);row.oncontextmenu=event=>tabMenu(event,win,context);parent.append(row);
    };
    if(windowOrder==='hot'){
      const entries=catalog.flatMap(win=>win.sessions.map(session=>({win,session,host:win.host,at:win.host.activity.get(session.raw)||0})));
      entries.sort((a,b)=>b.at-a.at);const windows=node('div','computer-windows hot-window-list');
      for(const {win,session,host} of entries)appendEntry(windows,host,win,session);tree.append(windows);
    }else for(const host of hosts.values()){
      const computer=node('section','computer-tree');computer.dataset.host=host.id;
      computer.append(hostRow(host));
      const windows=node('div','computer-windows');windows.id='host-windows-'+encodeURIComponent(host.id);windows.hidden=host.collapsed;computer.append(windows);
      for(const win of catalog.filter(win=>win.host===host))for(const session of win.sessions)appendEntry(windows,host,win,session);
      tree.append(computer);
    }
    if(count===0)tree.append(node('p','muted small','暂无会话。新建终端开始工作。'));
    $('session-count').textContent=count+' 个终端';
    updateWindowOrderButton();updateSessionDots();
  }
  if($('window-order'))$('window-order').onclick=()=>{windowOrder=windowOrder==='hot'?'grouped':'hot';save(localStorage,'sma.workspace.window-order',windowOrder);updateWindowOrderButton();renderTree();};
  const railPageButtons=[['rail-page-up','up'],['rail-page-down','down'],['rail-page-start','start'],['rail-page-end','end']];
  for(const [id,direction] of railPageButtons){
    const btn=$(id);
    if(!btn)continue;
    btn.onclick=()=>{
      const pane=panes.get(active);
      if(!livePane(pane))return;
      pane.userScrollGeometry=viewportGeometry(pane);pane.userScrollUntil=performance.now()+500;
      cancelAnimationFrame(pane.followFrame);pane.followFrame=0;
      pageHistory(pane,direction);
    };
  }
  function updateFooter(){
    const pane=panes.get(active),info=sessionInfo(active),host=currentHost();
    $('dimensions').textContent=pane?pane.term.cols+' × '+pane.term.rows:'—';$('effective-renderer').textContent=pane?pane.renderer.toUpperCase():'—';
    if(host?.connected)status((info?.session.cwd?'启动目录：'+info.session.cwd:'工作区已连接')+(host.meter.rtt===null?'':' · '+Math.round(host.meter.rtt)+' ms'));
    for(const pane of panes.values()){const lease=pane.host.controls[pane.raw];pane.own.textContent=lease?(lease.owner?'尺寸主控':'共享观看'):'';}
    $('take-control').disabled=!pane||!pane.host.connected;
    $('ctrl-key').disabled=!pane;
    for(const [id] of railPageButtons)if($(id))$(id).disabled=!pane;
    if($('rail-advice-modal'))$('rail-advice-modal').disabled=!pane;
    for(const id of ['journal-history','journal-conversation'])if($(id))$(id).disabled=!pane;
    $('agent-mode').value=pane?.agentMode||'auto';$('agent-mode').disabled=!pane;
    for(const id of ['new-session','empty-new'])$(id).disabled=!host?.connected;
    for(const id of ['empty-recorded','menu-managed-workspace'])if($(id))$(id).hidden=!localManagedWorkspace(host);
  }
  function newSession(){newSessionFor(currentHost());}
  function newSessionFor(host){
    if(!host?.connected)return;
    const context=owner(host);
    host.pendingNewSession={context,selection:workspaceSelection,sessions:new Set(host.catalog.flatMap(win=>win.sessions||[]).map(session=>session.id))};
    const group=selectedWorkspaceGroup(host);
    if(!send(context,6,{shell:$('preset').value,group}))host.pendingNewSession=null;
  }
  function rename(id,context){
    const win=catalog.find(win=>win.id===id);if(!win)return;context=context||owner(win.host);if(!validOwner(context))return;
    renameWindow={...context,id:win.raw};$('rename-value').value=win.title;$('rename-dialog').showModal();$('rename-value').focus();$('rename-value').select();
  }
  function terminate(sid){
    const pane=panes.get(sid),info=sessionInfo(sid);if(!livePane(pane)||!info)return;
    if(isManagedPane(pane)){pane.managedController?.closeSession();return;}
    terminateSession={...owner(pane.host),id:pane.raw,windowId:info.win.raw,title:info.win.title,processGeneration:info.session.process_generation};
    $('terminate-form').querySelector('.danger').disabled=false;
    $('terminate-dialog').querySelector('p').textContent='结束 '+(pane.host.identity.machine||pane.host.name)+' 上「'+info.win.title+'」的 '+(info.session.shell||'终端')+' 进程（会话 '+pane.raw+'）？所有连接此会话的客户端都会断开。';
    $('terminate-dialog').showModal();
  }
  function setCtrl(value){ctrl=value;$('ctrl-key').setAttribute('aria-pressed',String(value));}
  function endpoint(settings){
    const url=new URL(C.socketURL(settings.relay,location.origin));url.searchParams.delete('token');url.hash='';
    return JSON.stringify([url.toString(),settings.code.trim()]);
  }
  function showConnection(){
    cancelAccountLogin();
    const host=currentHost();if(!host)return;
    if(host.localWorkspaceBackend){notice('此工作区使用本机配置的连接。');return;}
    connectionOwner={...owner(host),target:endpoint(host.config),token:host.config.token};
    connectionAuthorization=host.config.authMode==='account'?{...owner(host),target:endpoint(host.config),url:relayURL(host.config.relay),account:accountFor(host.config.relay)}:null;
    $('connection-auth').value=host.config.authMode||'manual';
    $('relay-url').value=host.config.relay;$('relay-code').value=host.config.code;$('access-token').value=host.config.token;
    $('remember-token').checked=!!(host.id==='local'?read(localStorage,'sma.workspace.token'):rememberedHostToken(host.id,host.config));
    $('connection-error').textContent='';$('account-relay-url').value=host.config.relay||$('default-relay').value;renderAccountPanel();renderAuthField('connection');$('connection-dialog').showModal();$('relay-url').focus();
  }
  function loadHosts(){
    try{return workspaceRecords(JSON.parse(read(localStorage,'sma.workspace.hosts')||'[]'));}catch{return [];}
  }
  function workspaceRecords(rows){
    const seen=new Set(['local']);
    return rows.filter(host=>{
      if(!host||typeof host.id!=='string'||!host.id||seen.has(host.id)||typeof host.name!=='string'||typeof host.code!=='string'||!host.code.trim()||host.code.length>128||typeof host.relay!=='string'||!host.relay.trim())return false;
      try{C.socketURL(host.relay,location.origin);seen.add(host.id);return true;}catch{return false;}
    }).slice(0,31).map(({id,name,code,relay,authMode})=>({id,name:name.slice(0,40),code,relay,authMode:authMode==='account'?'account':'manual'}));
  }
  function profileToken(profile){
    const key=profileTokenKey(profile.id);
    return readProfileToken(sessionStorage,profile)||
      (nativeConnections?nativeRememberedToken(key,profileBinding(profile)):readProfileToken(localStorage,profile));
  }
  const profileTokenKey=id=>'sma.workspace.profile-token.'+id;
  function profileBinding(profile){return JSON.stringify([profile.endpoint,profile.code||'',...(profile.excludedRooms?.length?[profile.excludedRooms]:[])]);}
  function readProfileToken(storage,profile){
    const key=profileTokenKey(profile.id),binding=read(storage,key+'.target');
    return binding===profileBinding(profile)||(!profile.code&&!profile.excludedRooms?.length&&binding===profile.endpoint)?
      read(storage,key):'';
  }
  function roomAllowed(scope,code){return (!scope.onlyRoom||scope.code===code)&&!scope.excludedRooms?.includes(code);}
  function loadRelayProfiles(){
    try{return relayProfileRecords(JSON.parse(read(localStorage,'sma.workspace.relay-profiles')||'[]'));}catch{return [];}
  }
  function relayProfileRecords(rows){
    return rows.filter((profile,index,all)=>{
      if(!profile||typeof profile.id!=='string'||!profile.id||profile.id.length>128||typeof profile.endpoint!=='string'||all.findIndex(item=>item?.id===profile.id)!==index)return false;
      if(profile.code!==undefined&&(typeof profile.code!=='string'||profile.code.length>128||/[\x00-\x1f\x7f]/.test(profile.code)))return false;
      if(profile.excludedRooms!==undefined&&(!Array.isArray(profile.excludedRooms)||profile.excludedRooms.length>64||profile.excludedRooms.some(code=>typeof code!=='string'||!code||code.length>128||/[\x00-\x1f\x7f]/.test(code))))return false;
      try{return C.socketURL(profile.endpoint,location.origin)===profile.endpoint;}catch{return false;}
    }).slice(0,32).map(({id,endpoint,code,excludedRooms})=>({id,endpoint,code:code||'',excludedRooms:[...new Set(excludedRooms||[])]}));
  }
  function nativeRememberedToken(key,binding){
    const saved=nativeRemembered.get(key);
    return saved?.binding===binding?saved.token:'';
  }
  function nativeConnectionRecord(entry,token){
    const row={...entry};
    if('relay' in row)row.relay=C.socketURL(row.relay,location.origin);
    if(token)row.remembered_token=token;
    return row;
  }
  function rememberNativeConnection(kind,entry){
    const host=kind==='workspace',key=host?hostTokenKey(entry.id):profileTokenKey(entry.id);
    if(typeof entry.remembered_token==='string'&&entry.remembered_token&&(!host||entry.authMode==='manual')){
      nativeRemembered.set(key,{token:entry.remembered_token,binding:host?endpoint(entry):profileBinding(entry)});
    }else nativeRemembered.delete(key);
  }
  async function saveNativeConnection(change,errorId){
    if(!nativeConnections)return true;
    if(nativeConnectionWriting)return false;
    const error=$(errorId),api=nativeConnections;
    nativeConnectionWriting=true;
    try{
      const result=await api.workspace_connections_update(change);
      if(result?.ok!==true||window.pywebview?.api!==api)throw Error();
      if(change.entry)rememberNativeConnection(change.kind,change.entry);
      else nativeRemembered.delete(change.kind==='workspace'?hostTokenKey(change.remove):profileTokenKey(change.remove));
      return true;
    }catch{
      if(error)error.textContent='无法保存本机连接设置，请重试。';else notice('无法保存本机连接设置，请重试。');
      return false;
    }finally{nativeConnectionWriting=false;}
  }
  function profileEndpoint(address,port){
    address=address.trim();if(!address)throw new Error('请填写 IP 或服务器地址。');
    if(port&&(!/^\d+$/.test(port)||Number(port)<1||Number(port)>65535))throw new Error('端口应为 1～65535。');
    const explicit=/^[a-z]+:\/\//i.test(address);
    if(!explicit&&!address.startsWith('[')&&address.split('/')[0].split(':').length>2){const slash=address.indexOf('/');address='['+(slash<0?address:address.slice(0,slash))+']'+(slash<0?'':address.slice(slash));}
    const embedded=address.match(/^(?:[a-z]+:\/\/)?(?:\[[^\]]+\]|[^/?#:]+):(\d+)(?:[/?#]|$)/i),url=new URL(explicit?address:'https://'+address);
    if(!explicit&&['localhost','127.0.0.1','[::1]'].includes(url.hostname))url.protocol='http:';
    if(embedded)url.port=embedded[1];else if(port)url.port=port;
    if(url.hostname==='117.50.48.22'&&url.port==='8817'&&!explicit)url.protocol='http:';
    return C.socketURL(url.toString(),location.origin);
  }
  function renderRelayProfiles(){
    const list=$('relay-profile-list');if(!list)return;list.replaceChildren();
    relayProfiles.forEach((profile,index)=>{
      const directory=directories.get(profile.endpoint),token=profileToken(profile);
      const count=(directory?.hosts||[]).filter(host=>host.online&&directory.tokens[host.token_index]===token&&(!profile.code||host.code===profile.code)&&!profile.excludedRooms?.includes(host.code)).length;
      const row=node('div','relay-profile-row');row.append(node('span','',profile.endpoint),node('small','muted','凭据 '+(index+1)+' · '+(!token?'需要填写 Token':directory?.phase==='connected'?count+' 个房间':directory?.phase==='unsupported'?'中继暂不支持此凭据的自动发现':'正在连接…')));
      row.append(button('移除','移除连接 '+(index+1),async()=>{
        if(nativeConnections&&!await saveNativeConnection({kind:'profile',remove:profile.id},'relay-profile-error'))return;
        relayProfiles=relayProfiles.filter(item=>item.id!==profile.id);save(localStorage,'sma.workspace.relay-profiles',JSON.stringify(relayProfiles));
        for(const storage of [localStorage,sessionStorage])for(const suffix of ['', '.target'])save(storage,profileTokenKey(profile.id)+suffix,'');
        refreshDirectories();renderRelayProfiles();
      }));
      if(token)for(const room of (directory?.availableHosts||directory?.hosts||[]).filter(room=>room.online&&directory.tokens[room.token_index]===token&&(!profile.code||profile.code===room.code))){
        const label=node('label','check relay-room-choice'),check=node('input');check.type='checkbox';check.checked=!profile.excludedRooms?.includes(room.code);
        check.onchange=async()=>{
          if(!check.checked&&(profile.excludedRooms||[]).length>=64&&!profile.excludedRooms.includes(room.code)){check.checked=true;return;}
          const excluded=new Set(profile.excludedRooms||[]);check.checked?excluded.delete(room.code):excluded.add(room.code);
          const entry={...profile,excludedRooms:[...excluded]},key=profileTokenKey(profile.id);
          if(nativeConnections){
            const payload=nativeConnectionRecord(entry,nativeRememberedToken(key,profileBinding(profile)));
            const sessionToken=readProfileToken(sessionStorage,profile);
            if(!await saveNativeConnection({kind:'profile',entry:payload},'relay-profile-error')){
              check.checked=!profile.excludedRooms?.includes(room.code);return;
            }
            save(sessionStorage,key,sessionToken);
            save(sessionStorage,key+'.target',sessionToken?profileBinding(entry):'');
            save(localStorage,key,'');save(localStorage,key+'.target','');
          }else for(const storage of [sessionStorage,localStorage])if(read(storage,key))save(storage,key+'.target',profileBinding(entry));
          profile.excludedRooms=entry.excludedRooms;
          save(localStorage,'sma.workspace.relay-profiles',JSON.stringify(relayProfiles));refreshDirectories();renderRelayProfiles();
        };
        label.append(check,node('span','',(room.machine||room.code)+' · '+room.code));row.append(label);
      }
      list.append(row);
    });
    $('relay-profile-status').textContent=relayProfiles.length?'房间会自动显示在左侧，无需填写房间号。':'添加连接后，将自动显示此 Token 有权访问的房间。';
  }
  function showRelayProfiles(legacy='connection'){
    profileLegacy=legacy;closeAppMenu();cancelRelayProbe();$('relay-profile-error').textContent='';
    $('relay-profiles-dialog').querySelector('details').open=false;
    let url;try{url=new URL(C.socketURL(currentHost()?.config.code?currentHost().config.relay:relayProfiles.at(-1)?.endpoint||homeRelays[0]?.url||$('default-relay').value,location.origin));}catch{url=new URL(C.socketURL($('default-relay').value,location.origin));}
    $('relay-profile-address').value=['/','/ws','/ws/'].includes(url.pathname)?url.hostname:url.toString();$('relay-profile-port').value=url.port||(url.protocol==='wss:'?'443':'80');$('relay-profile-room').value='';$('relay-profile-token').value='';$('relay-profile-remember').checked=read(localStorage,'sma.workspace.profile-remember')!=='off';prefilledTokenTarget='';defaultTokenEdited=false;
    const stored=[...relayProfiles].reverse().find(profile=>profile.endpoint===url.toString()&&!profile.code&&profileToken(profile));
    if(stored){$('relay-profile-token').value=profileToken(stored);prefilledTokenTarget=stored.endpoint;defaultTokenEdited=true;}
    renderRelayProfiles();$('relay-profiles-dialog').showModal();prefillRuntimeToken();$('relay-profile-address').focus();
    const local=hosts.get('local');if(local?.connected&&homeRelayAccess())send(owner(local),16,{sessions:openTabs.map(id=>panes.get(id)).filter(pane=>pane?.host===local).map(pane=>pane.raw)});
  }
  function prefillRuntimeToken(){
    if(defaultTokenEdited||!$('relay-profiles-dialog').open)return;
    let target;try{target=profileEndpoint($('relay-profile-address').value,$('relay-profile-port').value);}catch{return;}
    const local=hosts.get('local'),isDefault=target===C.socketURL($('default-relay').value,location.origin);
    const configured=homeRelayAccess()&&local?.connected&&homeRelays.some(relay=>{try{return C.socketURL(relay.url,location.origin)===target;}catch{return false;}});
    const token=(isDefault?runtimeDefaultToken:'')||(configured?local.config.token:'');
    if(!isDefault&&!configured)return;
    $('relay-profile-token').value=token;prefilledTokenTarget=token?target:'';
    $('relay-profile-token').title=token?(isDefault&&runtimeDefaultToken?'默认来自本机 token.txt，可手动替换':'来自本机已配置的中继连接，可手动替换'):'';
  }
  function closeAppMenu(){const menu=$('app-menu');if(menu)menu.hidden=true;$('app-menu-toggle')?.setAttribute('aria-expanded','false');}
  function updateDaemonInfo(host,info){
    const pid=Number.isInteger(info.pid)&&info.pid>0&&info.pid<=2147483647?info.pid:null;
    const uptime=typeof info.uptime_seconds==='number'&&Number.isFinite(info.uptime_seconds)&&info.uptime_seconds>=0&&info.uptime_seconds<=Number.MAX_SAFE_INTEGER?info.uptime_seconds:null;
    const version=typeof info.version==='string'&&info.version.trim()?info.version.trim():(host.daemonInfo?.version||null);
    host.daemonInfo={pid,uptime,version,receivedAt:performance.now()};
  }
  function invalidateDaemonMonitorHost(host){
    if(daemonMonitor.pending?.context.host===host)daemonMonitor.pending=null;
    if(daemonMonitor.denied?.host===host)daemonMonitor.denied=null;
    if(daemonMonitor.hostID===host.id){$('daemon-monitor-log').textContent='';$('daemon-monitor-status').textContent='连接已变更，等待重新读取运行日志。';}
  }
  function daemonUptime(host){
    const info=host.daemonInfo;if(info?.uptime===null||info?.uptime===undefined)return '运行时长未知';
    const seconds=Math.floor(info.uptime+Math.max(0,performance.now()-info.receivedAt)/1000);
    return '已运行 '+(seconds>=86400?Math.floor(seconds/86400)+'天 ':'')+Math.floor(seconds%86400/3600)+'时 '+Math.floor(seconds%3600/60)+'分 '+seconds%60+'秒';
  }
  function renderDaemonMonitor(){
    if(!$('daemon-monitor-dialog').open)return;
    if(!hosts.has(daemonMonitor.hostID)){
      daemonMonitor.hostID=hosts.has(selectedHost)?selectedHost:hosts.keys().next().value||'';
      daemonMonitor.pending=null;daemonMonitor.denied=null;$('daemon-monitor-log').textContent='';
    }
    const list=$('daemon-monitor-list'),select=$('daemon-monitor-select'),options=[];list.replaceChildren();
    for(const host of hosts.values()){
      const label=host.identity.machine||host.name,room=host.config.code||'本机直连';
      const phase=host.connected?'已连接':({'auth-failed':'验证失败',connecting:'连接中',reconnecting:'重连中',offline:'已断开',invalid:'连接无效',unsupported:'后台版本不兼容'}[host.phase]||'未连接');
      const row=node('div','daemon-monitor-row');row.setAttribute('role','listitem');row.dataset.host=host.id;row.dataset.current=String(host.id===daemonMonitor.hostID);
      const counts=catalogCounts(host.catalog);
      const inventory=counts.occupied+' 个窗口 / '+counts.terminals+' 个终端'+(counts.empty?'（另有 '+counts.empty+' 个空窗口）':'');
      row.append(node('strong','',label+' · '+room),node('span','',phase+' · '+inventory),node('span','',(host.daemonInfo?.pid?'PID '+host.daemonInfo.pid:'PID 未知')+' · '+daemonUptime(host)));
      list.append(row);const option=node('option','',label+' · '+room);option.value=host.id;options.push(option);
    }
    if(select.options.length!==options.length||options.some((option,index)=>select.options[index].value!==option.value||select.options[index].textContent!==option.textContent))select.replaceChildren(...options);
    select.value=daemonMonitor.hostID;select.disabled=!hosts.size;
  }
  function requestDaemonLogs(){
    if(!$('daemon-monitor-dialog').open)return;
    renderDaemonMonitor();const host=hosts.get(daemonMonitor.hostID);
    if(!host?.connected){daemonMonitor.pending=null;daemonMonitor.denied=null;$('daemon-monitor-log').textContent='';$('daemon-monitor-status').textContent='此电脑未连接，连接恢复后自动读取日志。';return;}
    if(host.capabilities.daemon_logs!==true){daemonMonitor.pending=null;daemonMonitor.denied=null;$('daemon-monitor-log').textContent='';$('daemon-monitor-status').textContent='此电脑的后台版本不支持运行日志，请升级对应电脑的后台；窗口和终端状态仍可查看。';return;}
    if(daemonMonitor.denied&&validOwner(daemonMonitor.denied)&&daemonMonitor.denied.host===host)return;
    const pending=daemonMonitor.pending;
    if(pending&&validOwner(pending.context)&&pending.context.host===host&&performance.now()<pending.deadline)return;
    daemonMonitor.pending=null;
    const context=owner(host),request='daemon-log-'+(++daemonMonitor.sequence)+'-'+Date.now().toString(36);
    if(send(context,20,{request,lines:80})){
      daemonMonitor.pending={context,request,deadline:performance.now()+6000};
      $('daemon-monitor-status').textContent='正在读取 '+(host.identity.machine||host.name)+' 的运行日志…';
    }else $('daemon-monitor-status').textContent='日志连接暂不可用，稍后自动重试。';
  }
  function receiveDaemonLogs(host,info){
    const pending=daemonMonitor.pending;
    if(!$('daemon-monitor-dialog').open||!pending||!validOwner(pending.context)||pending.context.host!==host||host.id!==daemonMonitor.hostID||performance.now()>pending.deadline||!info||info.request!==pending.request)return;
    daemonMonitor.pending=null;
    if(info.error){daemonMonitor.denied=info.error_code==='owner_required'?pending.context:null;$('daemon-monitor-status').textContent=String(info.error).slice(0,300);$('daemon-monitor-log').textContent='';return;}
    if(typeof info.text!=='string'){$('daemon-monitor-status').textContent='后台返回的日志内容无效，稍后自动重试。';return;}
    if(info.pid!==undefined||info.uptime_seconds!==undefined)updateDaemonInfo(host,info);
    const bytes=encoder.encode(info.text);let start=Math.max(0,bytes.length-32768);while(start<bytes.length&&(bytes[start]&0xc0)===0x80)start++;
    const text=decoder.decode(bytes.subarray(start)).split('\n').slice(-80).join('\n'),log=$('daemon-monitor-log');
    const follow=log.scrollHeight-log.clientHeight-log.scrollTop<=4,position=log.scrollTop;
    log.textContent=text;if(follow)log.scrollTop=log.scrollHeight;else log.scrollTop=position;
    $('daemon-monitor-status').textContent='每 2 秒更新所选电脑 · 最多 80 行';renderDaemonMonitor();
  }
  function closeDaemonMonitor(){clearInterval(daemonMonitor.timer);daemonMonitor.timer=null;daemonMonitor.pending=null;daemonMonitor.denied=null;}
  function showDaemonMonitor(){
    closeAppMenu();closeDaemonMonitor();daemonMonitor.hostID=hosts.has(selectedHost)?selectedHost:hosts.keys().next().value||'';
    $('daemon-monitor-log').textContent='';$('daemon-monitor-status').textContent='';$('daemon-monitor-dialog').showModal();requestDaemonLogs();daemonMonitor.timer=setInterval(requestDaemonLogs,2000);
  }
  function cancelRelayProbe(clear=true){
    const probe=relayProbe;relayProbe=null;if(probe){clearTimeout(probe.timer);if(probe.socket){probe.socket.onclose=null;probe.socket.close();}}
    $('relay-profile-connect').disabled=true;$('relay-profile-connect').textContent='连接所选房间';$('relay-profile-form').querySelector('button[type=submit]').disabled=false;
    if(clear){$('relay-probe-rooms').replaceChildren();$('relay-probe-status').textContent='';}
  }
  function renderRelayProbe(probe){
    const list=$('relay-probe-rooms');list.replaceChildren();
    for(const [code,selected] of probe.selected)if(selected&&!probe.rooms.some(room=>room.code===code))probe.selected.delete(code);
    for(const room of probe.rooms){
      if(!probe.selected.has(room.code))probe.selected.set(room.code,true);
      const label=node('label','check relay-room-choice'),check=node('input');check.type='checkbox';check.checked=probe.selected.get(room.code);
      check.onchange=()=>{if(!check.checked&&[...probe.selected.values()].filter(value=>!value).length>=64){check.checked=true;return;}probe.selected.set(room.code,check.checked);$('relay-profile-connect').disabled=!probe.rooms.some(room=>probe.selected.get(room.code));};
      label.append(check,node('span','',(room.machine||room.code)+' · '+room.code));list.append(label);
    }
    $('relay-profile-connect').disabled=probe.rooms.length>0&&!probe.rooms.some(room=>probe.selected.get(room.code));
    $('relay-profile-connect').textContent=probe.rooms.length?'连接所选房间':'保存中继';
    $('relay-probe-status').textContent=probe.rooms.length?'测试成功，发现 '+probe.rooms.length+' 个房间；'+(probe.restoredSelection?'已保留上次勾选。':'默认全选。'):'服务器已连接，当前没有授权的在线房间；可保存中继，等待房间上线。';
  }
  function closeRoomMenu(){roomMenu?.remove();roomMenu=null;}
  function roomFeedAction(context){
    const {host}=context,feed=window.SmaCockpitFeed;
    if(typeof feed?.sourceEnrollment!=='function'||host.config.authMode!=='manual'||host.localWorkspaceBackend)return null;
    const route=()=>JSON.parse(endpoint(host.config));
    let address,room;
    try{[address,room]=route();}catch{return null;}
    if(!address.startsWith('wss://')||!room)return null;
    const membership=feed.sourceEnrollment(address,room);
    if(!membership)return null;
    const label=host.identity.machine||host.name;
    if(membership.kind==='baseline')return {label:'已在终端群聊中',disabled:true};
    const currentRoute=()=>{
      if(!validOwner(context)||window.SmaCockpitFeed!==feed||host.config.authMode!=='manual')return false;
      try{const [nextAddress,nextRoom]=route();return nextAddress===address&&nextRoom===room;}
      catch{return false;}
    };
    if(membership.kind==='enrolled'){
      const {source_id}=membership;
      return {label:'停止群聊监听',disabled:membership.busy,async run(){
        if(!currentRoute()||feed.sourceEnrollment(address,room)?.source_id!==source_id||
          !confirm('停止在群聊中监听「'+label+' · '+room+'」？'))return;
        if(!currentRoute()||feed.sourceEnrollment(address,room)?.source_id!==source_id)return;
        const result=await feed.removeSource(source_id);
        if(currentRoute())notice(result?.ok===true?'已停止群聊监听。':'暂时无法停止群聊监听，请重试。');
      }};
    }
    const token=host.config.token,installation=host.cockpitInstallationId,socket=host.ws;
    const current=()=>currentRoute()&&host.connected&&host.supported&&host.ws===socket&&
      host.config.token===token&&host.cockpitInstallationId===installation;
    if(!current()||typeof token!=='string'||!token||host.capabilities.conversation_journal!==1)return null;
    return {label:'加入终端群聊',disabled:membership.busy,async run(){
      if(!current()||feed.sourceEnrollment(address,room)?.kind!=='available'||
        !confirm('在本机终端群聊中监听「'+label+' · '+room+'」的确认回复？本机收集器将保存这个房间的连接授权。'))return;
      if(!current())return;
      const fields={endpoint:address,room,token};
      if(installation)fields.installation=installation;
      const result=await feed.enrollSource(fields,current);
      if(!current())return;
      const errors={
        source_unsupported:'这台电脑的后台尚未支持会话记录。',
        source_unauthorized:'电脑拒绝了群聊监听授权。',
        permission_denied:'当前连接没有群聊监听权限。',
        source_identity_unknown:'暂时无法核实这台电脑的记录身份。',
        source_identity_changed:'这台电脑的记录身份已变化，请重新连接后再试。',
        source_limit:'终端群聊来源已达上限。',
      };
      notice(result?.ok===true?'已加入终端群聊。':errors[result?.error]||'暂时无法加入终端群聊，请重试。');
    }};
  }
  async function closeRoomWindows(context,windows){
    const host=context.host;
    for(const id of windows){
      if(!validOwner(context)||!host.connected)return;
      const window=host.catalog.find(win=>win.id===id);if(!window)continue;
      if((window.sessions||[]).some(session=>session.interaction_mode==='managed')){
        try{await closeManagedWindow(context,window);}catch{notice('记录会话的结束操作尚未确认；原生窗口仍可使用，请检查记录会话状态后重试。');return;}
      }else if(!send(context,9,{window:id}))return;
      const deadline=performance.now()+10000;
      while(validOwner(context)&&host.connected&&host.catalog.some(win=>win.id===id)&&performance.now()<deadline)await new Promise(resolve=>setTimeout(resolve,40));
      if(host.catalog.some(win=>win.id===id)){notice('部分窗口暂未确认关闭，请检查连接后重试。');return;}
    }
  }
  function showRoomMenu(event,host){
    closeRoomMenu();closeAppMenu();const context=owner(host),windows=host.catalog.map(win=>win.id);
    const menu=node('div','room-menu');menu.setAttribute('role','menu');roomMenu=menu;
    const add=(label,action,disabled=false,requiresConnection=true)=>{const item=button(label,label,()=>{closeRoomMenu();if(validOwner(context)&&(!requiresConnection||host.connected))action?.();});item.setAttribute('role','menuitem');item.disabled=disabled;menu.append(item);};
    add('新增窗口',()=>newSessionFor(host),!host.connected);
    if(localManagedWorkspace(host))add('新建可采集会话',()=>{
      if(!localManagedWorkspace(host))return;
      if(currentHost()!==host)switchHost(host.id);
      void createManagedWorkspaceDialog(host);
    });
    add('刷新所有窗口',()=>{
      const sessions=openTabs.map(id=>panes.get(id)).filter(pane=>pane?.host===host).map(pane=>pane.raw);
      send(context,16,{sessions,refresh:true});for(const pane of panes.values())if(pane.host===host)pane.term.refresh(0,pane.term.rows-1);
    },!host.connected);
    const monitoring=roomFeedAction(context);
    if(monitoring)add(monitoring.label,monitoring.run,monitoring.disabled,false);
    add('关闭所有窗口',()=>{
      if(!confirm('关闭 '+(host.identity.machine||host.name)+' 的这 '+windows.length+' 个窗口？其中运行的终端进程也会结束。'))return;
      if(!validOwner(context)||!host.connected)return;
      closeRoomWindows(context,windows);
    },!host.connected||!windows.length);
    if(host.id!=='local'&&!host.autoDirectory&&!host.localWorkspaceBackend)add('编辑工作区 '+host.name,()=>showWorkspace(host.id),false,false);
    document.body.append(menu);const rect=event.currentTarget.getBoundingClientRect();Object.assign(menu.style,{position:'fixed',left:Math.max(4,Math.min(rect.left,innerWidth-menu.offsetWidth-4))+'px',top:Math.max(4,Math.min(rect.bottom,innerHeight-menu.offsetHeight-4))+'px'});menu.querySelector('button:not(:disabled)')?.focus();
  }
  const hostTokenKey=id=>'sma.workspace.host-token.'+id;
  function rememberedHostToken(id,settings){
    const key=hostTokenKey(id);
    return nativeConnections?nativeRememberedToken(key,endpoint(settings)):read(localStorage,key);
  }
  function boundToken(id,settings){
    const tokenKey=id==='local'?'sma.workspace.token':hostTokenKey(id),target=endpoint(settings);
    if(id!=='local'&&nativeConnections){
      return (read(sessionStorage,tokenKey+'.target')===target&&read(sessionStorage,tokenKey))||
        nativeRememberedToken(tokenKey,target);
    }
    for(const storage of [sessionStorage,localStorage]){
      const token=read(storage,tokenKey),binding=read(storage,tokenKey+'.target');
      if(token&&binding===target)return token;
      if(token&&!binding){save(storage,tokenKey+'.target',target);return token;} // Migrate established per-host credentials once.
      if(token){save(storage,tokenKey,'');save(storage,tokenKey+'.target','');}
    }
    return '';
  }
  function saveHostToken(id,token,remember){const settings=savedHosts.find(host=>host.id===id);save(sessionStorage,hostTokenKey(id),token);save(localStorage,hostTokenKey(id),remember&&!nativeConnections?token:'');for(const storage of [sessionStorage,localStorage])save(storage,hostTokenKey(id)+'.target',token&&settings&&(storage===sessionStorage||!nativeConnections)?endpoint(settings):'');}
  function workspaceHostLabel(host){return host.localWorkspaceBackend?host.name:host.identity.machine||host.name;}
  function hostRow(host){
      const row=node('div','workspace-host');row.dataset.current=String(host.id===selectedHost);row.dataset.host=host.id;row.dataset.phase=host.phase;
      const label=workspaceHostLabel(host);
      const toggle=button('', '',()=>{
        host.collapsed=!host.collapsed;save(sessionStorage,'sma.workspace.collapsed.'+host.id,String(host.collapsed));
        const windows=$('host-windows-'+encodeURIComponent(host.id));if(windows)windows.hidden=host.collapsed;
        updateToggle();
      });toggle.className='workspace-host-toggle';toggle.setAttribute('aria-controls','host-windows-'+encodeURIComponent(host.id));
      function updateToggle(){toggle.textContent=host.collapsed?'▸':'▾';toggle.setAttribute('aria-expanded',String(!host.collapsed));toggle.title=(host.collapsed?'展开':'收起')+'窗口列表';toggle.setAttribute('aria-label',toggle.title+' '+label);}
      updateToggle();row.append(toggle);
      const pick=button('','切换到'+(host.id==='local'?host.name:' '+host.name),()=>switchHost(host.id));pick.className='workspace-host-pick';pick.setAttribute('aria-current',String(host.id===selectedHost));
      const terminals=catalogCounts(host.catalog).terminals;
      pick.append(node('span','workspace-host-name',label+'（'+terminals+' 个终端）'));
      pick.append(node('small','host-rates workspace-host-status',(host.connected?'已连接':host.phase)+' · '+(host.meter.rtt===null?'—':Math.round(host.meter.rtt)+' ms')+' · ↑ '+C.formatRate(host.rates.tx)+' ↓ '+C.formatRate(host.rates.rx)));row.append(pick);
      const actions=button('···','房间菜单 '+label,event=>showRoomMenu(event,host));actions.className='workspace-host-edit';row.append(actions);return row;
  }
  function renderHosts(){
    for(const computer of $('tree').querySelectorAll('.computer-tree')){
      const host=hosts.get(computer.dataset.host);if(host)computer.querySelector('.workspace-host')?.replaceWith(hostRow(host));
    }
  }
  function switchHost(id){
    const host=hosts.get(id);if(!host)return;
    localWorkspacePreference='';workspaceSelection++;
    selectedHost=id;save(sessionStorage,'sma.workspace.activeHost',id);TabThemes.close();
    const previous=parkedWorkspaceViews.get(host)?.active;
    const existing=previous&&sessionInfo(previous)?previous:openTabs.find(key=>panes.get(key)?.host===host);
    if(existing)openView(existing,false);
    else{
      const sessions=host.catalog.flatMap(win=>win.sessions||[]);
      if(sessions.length){for(const session of sessions)openView(key(host,session.id),false);openView(key(host,sessions[0].id),false);}
      else{parkWorkspaceView();setCtrl(false);renderTabs();renderLayout();window.SuperMonoTerminalComposer?.bindActive();}
    }
    renderTree();renderHosts();updateConnection();updateFooter();
  }
  function showWorkspace(id=''){
    const host=savedHosts.find(item=>item.id===id);editingHost=host?.id||'';
    $('workspace-dialog-title').textContent=host?'编辑工作区':'增加工作区';$('workspace-name').value=host?.name||'';$('workspace-code').value=host?.code||'';
    $('workspace-relay').value=host?.relay||currentHost()?.config.relay||homeRelays.find(item=>item.up)?.url||homeRelays[0]?.url||savedHosts.find(item=>item.relay)?.relay||$('default-relay').value;
    workspaceAuthorization=host?.authMode==='account'?{target:endpoint(host),url:relayURL(host.relay),code:host.code,account:accountFor(host.relay)}:null;
    $('workspace-auth').value=host?.authMode||'manual';
    $('workspace-token').value=host?(nativeConnections?boundToken(host.id,host):read(sessionStorage,hostTokenKey(host.id))||read(localStorage,hostTokenKey(host.id))):'';
    $('workspace-remember').checked=!!(host&&rememberedHostToken(host.id,host));$('workspace-remove').hidden=!host;$('workspace-error').textContent='';
    $('workspace-dialog').showModal();renderDiscovery();renderAuthField('workspace');$('workspace-code').focus();
  }
  function clearChangedCredential(prefix,original){
    try{if(original&&endpoint({relay:$(prefix==='workspace'?'workspace-relay':'relay-url').value,code:$(prefix==='workspace'?'workspace-code':'relay-code').value})!==endpoint(original))$(prefix==='workspace'?'workspace-token':'access-token').value='';}catch{}
  }
  for(const id of ['workspace-relay','workspace-code'])$(id).addEventListener('input',()=>{
    const original=savedHosts.find(host=>host.id===editingHost);clearChangedCredential('workspace',original);clearAccountSelection('workspace');$('workspace-verification').textContent='';renderDiscovery();
  });
  for(const id of ['relay-url','relay-code'])$(id).addEventListener('input',()=>{clearChangedCredential('connection',connectionOwner?.host.config);clearAccountSelection('connection');});
  function detachHost(host){
    stopHost(host);for(const [id,pane] of [...panes])if(pane.host===host)removeView(id,false);hosts.delete(host.id);aggregateCatalog();
  }
  $('workspace-form').onsubmit=async event=>{
    event.preventDefault();const code=$('workspace-code').value.trim(),relay=$('workspace-relay').value.trim();
    if(!code||!relay||code.length>128){$('workspace-error').textContent='请填写有效房间码和中继地址。';return;}
    if(!editingHost&&hosts.size>=32){$('workspace-error').textContent='最多保存 32 台电脑。';return;}
    try{endpoint({relay,code});}catch(error){$('workspace-error').textContent=error.message;return;}
    const id=editingHost||(typeof crypto.randomUUID==='function'?crypto.randomUUID():'host-'+Date.now().toString(36)+'-'+Math.random().toString(36).slice(2));
    const previous=savedHosts.find(host=>host.id===id),old=hosts.get(id),settings={id,name:($('workspace-name').value.trim()||'电脑 '+code).slice(0,40),relay,code};
    const authMode=$('workspace-auth').value;
    if(authMode==='account'&&!authorizedSelection('workspace',{relay,code})){$('workspace-error').textContent='请登录并从授权电脑列表重新选择目标。';return;}
    settings.authMode=authMode;let token=authMode==='account'?'':$('workspace-token').value.trim();if(previous&&endpoint(previous)!==endpoint(settings)&&token===old?.config.token)token='';
    const remember=$('workspace-remember').checked;
    if(nativeConnections&&!await saveNativeConnection({kind:'workspace',entry:nativeConnectionRecord(settings,remember?token:'')},'workspace-error'))return;
    const index=savedHosts.findIndex(host=>host.id===id);if(index<0)savedHosts.push(settings);else savedHosts[index]=settings;
    save(localStorage,'sma.workspace.hosts',JSON.stringify(savedHosts));saveHostToken(id,token,remember);
    if(old)detachHost(old);const host=new HostConnection(id,settings.name,{relay,code,token,authMode});hosts.set(id,host);
    $('workspace-dialog').close();switchHost(id);connect(host);refreshDirectories();
  };
  $('workspace-close').onclick=$('workspace-cancel').onclick=()=>$('workspace-dialog').close();
  $('workspace-remove').onclick=async()=>{
    const id=editingHost,host=hosts.get(id);if(!host)return;
    if(nativeConnections&&!await saveNativeConnection({kind:'workspace',remove:id},'workspace-error'))return;
    detachHost(host);
    savedHosts=savedHosts.filter(host=>host.id!==id);save(localStorage,'sma.workspace.hosts',JSON.stringify(savedHosts));saveHostToken(id,'',false);
    $('workspace-dialog').close();if(selectedHost===id)switchHost('local');refreshDirectories();renderHosts();renderTree();renderTabs();renderLayout();subscribe();
  };
  $('connection-form').onsubmit=async event=>{
    event.preventDefault();if(!validOwner(connectionOwner)){$('connection-error').textContent='此连接已改变，请重新打开设置。';return;}
    const host=connectionOwner.host,relay=$('relay-url').value.trim(),code=$('relay-code').value.trim(),authMode=$('connection-auth').value;let token=authMode==='account'?'':$('access-token').value.trim();
    if(authMode==='account'&&!authorizedSelection('connection',{relay,code})){$('connection-error').textContent='请登录并重新选择此中继授权电脑。';return;}
    if(host.id!=='local'&&(!relay||!code)){$('connection-error').textContent='此工作区需要中继地址和房间码。';return;}
    try{if(endpoint({relay,code})!==connectionOwner.target&&token===connectionOwner.token)token='';}catch(error){$('connection-error').textContent=error.message;return;}
    if(host.id==='local'){
      homeConfig={relay,code,token,authMode};config={...homeConfig};save(localStorage,'sma.workspace.auth-mode',authMode);save(localStorage,'sma.workspace.relay',relay);save(localStorage,'sma.workspace.code',code);
      save(sessionStorage,'sma.workspace.token',token);save(localStorage,'sma.workspace.token',$('remember-token').checked?token:'');for(const storage of [sessionStorage,localStorage])save(storage,'sma.workspace.token.target',token?endpoint({relay,code}):'');
    }else{
      const saved=savedHosts.find(item=>item.id===host.id),remember=$('remember-token').checked;
      if(!saved){$('connection-error').textContent='请从工作区设置编辑这台电脑。';return;}
      const entry={...saved,relay,code,authMode};
      if(nativeConnections&&!await saveNativeConnection({kind:'workspace',entry:nativeConnectionRecord(entry,remember?token:'')},'connection-error'))return;
      Object.assign(saved,entry);save(localStorage,'sma.workspace.hosts',JSON.stringify(savedHosts));saveHostToken(host.id,token,remember);
    }
    // A different endpoint is a different authority: discard old directory and views.
    if(endpoint(host.config)!==endpoint({relay,code})){
      for(const [id,pane] of [...panes])if(pane.host===host)removeView(id,false);host.catalog=[];host.groups=[];host.controls={};host.identity={};aggregateCatalog();
    }
    host.config={relay,code,token,authMode};$('connection-dialog').close();connect(host);refreshDirectories();renderTree();renderTabs();renderLayout();
  };
  $('connection-close').onclick=()=>{cancelAccountLogin();returnToWorkspace=false;$('connection-dialog').close();};$('connect-button').onclick=()=>showRelayProfiles();
  $('rename-cancel').onclick=()=>$('rename-dialog').close();$('rename-form').onsubmit=e=>{e.preventDefault();send(renameWindow,15,{action:'title',window:renameWindow?.id,title:$('rename-value').value.trim()});$('rename-dialog').close();};
  $('terminate-cancel').onclick=()=>$('terminate-dialog').close();$('terminate-form').onsubmit=async e=>{
    e.preventDefault();const context=terminateSession,host=context?.host,dialog=$('terminate-dialog'),message=dialog.querySelector('p'),submit=dialog.querySelector('.danger');
    if(!validOwner(context)){dialog.close();return;}
    const info=sessionInfo(key(host,context.id));
    if(!info||info.win.raw!==context.windowId||info.win.title!==context.title||info.session.process_generation!==context.processGeneration||info.session.interaction_mode==='managed'){
      message.textContent='目标窗口已变更，请关闭此对话框并重新选择要结束的终端。';return;
    }
    if(submit.disabled)return;
    const precise=host.capabilities.close_ack===1;
    if(precise&&!context.processGeneration){message.textContent='缺少进程代次，请刷新目录后重新确认。';return;}
    const payload={session:context.id};context.ack=null;
    if(precise){context.request='end-'+(++terminateSequence);Object.assign(payload,{request:context.request,window_id:context.windowId,process_generation:context.processGeneration});}
    if(!host.connected||!send(context,9,payload)){message.textContent='当前电脑未连接，结束指令未发送。请恢复连接后重试。';return;}
    submit.disabled=true;message.textContent='正在等待后台确认结束会话…';
    try{
      const exists=()=>host.catalog.some(win=>(win.sessions||[]).some(session=>session.id===context.id)),deadline=performance.now()+8000;
      while(terminateSession===context&&dialog.open&&validOwner(context)&&host.connected&&
            (precise?!context.ack:exists())&&performance.now()<deadline)await new Promise(resolve=>setTimeout(resolve,40));
      if(terminateSession!==context||!dialog.open)return;
      if(context.ack?.error==='process_still_alive')message.textContent='后台尚未确认进程退出，会话仍保留。';
      else if(context.ack?.closed===false)message.textContent='后台拒绝结束该会话，请重新核对目标。';
      else if(validOwner(context)&&host.connected&&(precise?context.ack?.closed===true:!exists()))dialog.close();
      else message.textContent='尚未收到后台结束确认，请检查连接后重试。';
    }finally{if(terminateSession===context)submit.disabled=false;}
  };
  $('new-project').onclick=()=>showRelayProfiles('workspace');
  const tabPicker=node('div','tab-picker'),tabPickerToggle=button('全部窗口 ▾','查看全部已打开窗口',()=>{const menu=$('tabs-overflow-menu'),show=menu.hidden;closeRoomMenu();closeAppMenu();renderTabPicker();menu.hidden=!show;positionTabPicker();tabPickerToggle.setAttribute('aria-expanded',String(show));if(show)(menu.querySelector('[aria-checked="true"]')||menu.querySelector('button'))?.focus();});
  tabPickerToggle.id='tabs-overflow-toggle';tabPickerToggle.setAttribute('aria-haspopup','menu');tabPickerToggle.setAttribute('aria-expanded','false');tabPickerToggle.setAttribute('aria-controls','tabs-overflow-menu');
  const tabPickerMenu=node('div');tabPickerMenu.id='tabs-overflow-menu';tabPickerMenu.hidden=true;tabPickerMenu.setAttribute('role','menu');tabPickerMenu.setAttribute('aria-label','全部已打开窗口');tabPicker.append(tabPickerToggle,tabPickerMenu);
  const titlebar=document.querySelector('.titlebar');titlebar.querySelector('.header-spacer').before(tabPicker);
  for(const [direction,label,arrow] of [[-1,'向左滚动页签','‹'],[1,'向右滚动页签','›']]){const control=button(arrow,label,()=>$('tabs').scrollBy({left:direction*Math.max(120,$('tabs').clientWidth*.7),behavior:'smooth'}));control.className='tab-scroll';control.id=direction<0?'tabs-scroll-left':'tabs-scroll-right';if(direction<0)$('tabs').before(control);else $('tabs').after(control);}
  $('tabs').addEventListener('scroll',updateTabNavigation,{passive:true});addEventListener('resize',updateTabNavigation);
  const titlebarObserver=new ResizeObserver(()=>{document.documentElement.style.setProperty('--workspace-titlebar-height',titlebar.getBoundingClientRect().height+'px');updateTabNavigation();});titlebarObserver.observe(titlebar);addEventListener('beforeunload',()=>titlebarObserver.disconnect(),{once:true});
  $('app-menu-toggle').onclick=()=>{
    closeTabPicker();closeRoomMenu();const menu=$('app-menu');menu.hidden=!menu.hidden;
    $('app-menu-toggle').setAttribute('aria-expanded',String(!menu.hidden));
    if(!menu.hidden){menu.querySelector('button')?.focus();}
  };
  async function openLocalAgy(){return {ok:false,error:'agy_unavailable'};}
  const directMenu=button('尝试直连','手动协商直连',()=>{closeAppMenu();void openDirect();});
  directMenu.id='menu-direct';directMenu.hidden=true;directMenu.setAttribute('role','menuitem');$('app-menu').append(directMenu);
  const directSettings=button('直连设置','直连设置',()=>{closeAppMenu();void openDirectSettings();});
  directSettings.id='menu-direct-settings';directSettings.setAttribute('role','menuitem');$('app-menu').append(directSettings);
  $('desktop-direct-settings')?.addEventListener('click',()=>{closeAppMenu();void openDirectSettings();});
  addEventListener('pywebviewready',()=>{refreshDirectControl();maybeProbeDirect(currentHost());});
  $('menu-connect').onclick=()=>showRelayProfiles();
  $('menu-daemon-monitor').onclick=showDaemonMonitor;
  async function showAbout(){
    closeAppMenu();
    const dlg=$('about-dialog');if(!dlg)return;
    let desktopVer=document.documentElement.dataset.appVersion||'未知';
    let uiRev='';
    try{
      const r=await fetch('/__frontend-info',{cache:'no-store'});
      if(r.ok){
        const info=await r.json();
        if(typeof info.app_version==='string'&&info.app_version)desktopVer=info.app_version;
        if(typeof info.revision==='string'&&info.revision)uiRev=info.revision;
      }
    }catch{}
    $('about-desktop-version').textContent='v'+desktopVer.replace(/^v/,'')+(uiRev?' ('+uiRev+')':'');
    const localHost=hosts.get('local');
    const localVer=localHost?.daemonInfo?.version;
    const localPid=localHost?.daemonInfo?.pid;
    $('about-daemon-version').textContent=localVer?('v'+localVer.replace(/^v/,'')+(localPid?' · PID '+localPid:'')):(localHost?.connected?(localPid?'旧版后台 · PID '+localPid:'已连接（旧版未上报版本号）'):'未连接');
    const relayHosts=[...hosts.values()].filter(h=>h.config?.relay);
    const knownRelay=relayHosts.find(h=>h.relayVersion)?.relayVersion;
    const relayUrl=relayHosts[0]?.config?.relay||'';
    $('about-relay-version').textContent=knownRelay?(knownRelay+(relayUrl?' · '+relayUrl:'')):(relayHosts.length?('已配置 ('+relayUrl+') · 旧版中继未上报版本号'):'未连接中继');
    const list=$('about-hosts-list');list.replaceChildren();
    for(const host of hosts.values()){
      const label=host.identity.machine||host.name,room=host.config.code||'本机直连';
      const dVer=host.daemonInfo?.version?('v'+host.daemonInfo.version.replace(/^v/,'')):(host.connected?'旧版后台（未上报）':'未连接');
      const pidText=host.daemonInfo?.pid?' · PID '+host.daemonInfo.pid:'';
      const row=node('div','daemon-monitor-row');row.setAttribute('role','listitem');
      row.append(node('strong','',label+' · '+room),node('span','',dVer+pidText));
      list.append(row);
    }
    if(!dlg.open)dlg.showModal();
  }
  if($('menu-about'))$('menu-about').onclick=()=>{void showAbout();};
  if($('about-close'))$('about-close').onclick=()=>$('about-dialog')?.close();
  if($('about-ok'))$('about-ok').onclick=()=>$('about-dialog')?.close();
  $('daemon-monitor-close').onclick=()=>$('daemon-monitor-dialog').close();
  $('daemon-monitor-dialog').addEventListener('close',closeDaemonMonitor);
  $('daemon-monitor-select').onchange=()=>{daemonMonitor.hostID=$('daemon-monitor-select').value;daemonMonitor.pending=null;daemonMonitor.denied=null;$('daemon-monitor-log').textContent='';requestDaemonLogs();};
  $('refresh-relays').onclick=()=>refreshRelayCatalogs();
  $('relay-profiles-close').onclick=()=>$('relay-profiles-dialog').close();
  $('relay-profiles-dialog').addEventListener('close',()=>cancelRelayProbe());
  $('relay-profiles-advanced').onclick=()=>{$('relay-profiles-dialog').close();profileLegacy==='workspace'?showWorkspace():showConnection();};
  $('relay-profile-form').onsubmit=event=>{
    event.preventDefault();cancelRelayProbe();$('relay-profile-error').textContent='';try{
      const target=profileEndpoint($('relay-profile-address').value,$('relay-profile-port').value.trim()),token=$('relay-profile-token').value.trim(),code=$('relay-profile-room').value.trim();
      if(code.length>128||/[\x00-\x1f\x7f]/.test(code))throw new Error('房间号格式无效。');
      if(!token||token.length>4096)throw new Error('请填写有效的 Token。');
      const previous=relayProfiles.find(profile=>profile.endpoint===target&&(profile.code||'')===code&&profileToken(profile)===token);
      const excluded=previous?.excludedRooms||[];
      const socket=new WebSocket(target),probe={target,token,code,socket,timer:0,rooms:[],selected:new Map(excluded.map(code=>[code,false])),restoredSelection:excluded.length>0};relayProbe=probe;
      const live=()=>relayProbe===probe&&$('relay-profiles-dialog').open;
      const failed=message=>{if(!live())return;cancelRelayProbe();$('relay-profile-error').textContent=message;};
      $('relay-profile-form').querySelector('button[type=submit]').disabled=true;$('relay-probe-status').textContent='正在测试连接并获取全部授权房间…';
      probe.timer=setTimeout(()=>failed('测试连接超时，请检查服务器地址、端口和 Token。'),5000);
      socket.onopen=()=>{if(live())socket.send(JSON.stringify({op:'watch',rooms:code?[{code,token}]:[],tokens:[token]}));};
      socket.onmessage=event=>{
        if(!live()||typeof event.data!=='string'||event.data.length>1048576)return;
        try{
          const data=JSON.parse(event.data);if(data.op!=='directory'||!Array.isArray(data.hosts)||data.hosts.length>64)return;
          if(Number.isSafeInteger(data.revision)&&data.revision>=0)probe.snapshot=event.data;
          clearTimeout(probe.timer);$('relay-profile-form').querySelector('button[type=submit]').disabled=false;
          const seen=new Set();probe.rooms=data.hosts.filter(room=>room&&room.online===true&&typeof room.code==='string'&&room.code.length>0&&room.code.length<=128&&!/[\x00-\x1f\x7f]/.test(room.code)&&(!code||room.code===code)&&(data.capabilities?.token_discovery===true?room.token_index===0:!!code&&room.code===code)).filter(room=>{if(seen.has(room.code))return false;seen.add(room.code);return true;}).map(room=>({code:room.code,machine:String(room.machine||'').slice(0,40)}));
          renderRelayProbe(probe);
        }catch{failed('服务器返回了无效的房间列表。');}
      };
      socket.onerror=()=>failed('测试连接失败，请检查加密入口、地址和端口。');socket.onclose=()=>failed('目录连接已关闭，请重新测试连接。');
    }catch(error){$('relay-profile-error').textContent=error.message;}
  };
  $('relay-profile-connect').onclick=async()=>{
    const probe=relayProbe;if(!probe)return;
    try{
      const {target,token,code}=probe;
      if(target!==profileEndpoint($('relay-profile-address').value,$('relay-profile-port').value.trim())||token!==$('relay-profile-token').value.trim()||code!==$('relay-profile-room').value.trim())throw new Error('连接信息已修改，请重新测试。');
      if(probe.rooms.length&&!probe.rooms.some(room=>probe.selected.get(room.code)))throw new Error('请至少勾选一个房间。');
      let profile=relayProfiles.find(item=>item.endpoint===target&&(item.code||'')===code&&(profileToken(item)===token||!profileToken(item)));
      if(!profile&&relayProfiles.length>=32)throw new Error('最多添加 32 组连接。');
      const entry={id:profile?.id||crypto.randomUUID(),endpoint:target,code,
        excludedRooms:[...probe.selected].filter(([,selected])=>!selected).map(([code])=>code)};
      const remember=$('relay-profile-remember').checked;
      const runtimePrefill=!defaultTokenEdited&&prefilledTokenTarget===target;
      if(nativeConnections&&!await saveNativeConnection({kind:'profile',
        entry:nativeConnectionRecord(entry,remember&&!runtimePrefill?token:'')},'relay-profile-error'))return;
      if(profile)Object.assign(profile,entry);else{profile=entry;relayProfiles.push(profile);}
      const binding=profileBinding(profile),key=profileTokenKey(profile.id);save(sessionStorage,key,token);save(sessionStorage,key+'.target',binding);
      save(localStorage,key,remember&&!nativeConnections?token:'');save(localStorage,key+'.target',remember&&!nativeConnections?binding:'');
      save(localStorage,'sma.workspace.profile-remember',remember?'on':'off');
      save(localStorage,'sma.workspace.relay-profiles',JSON.stringify(relayProfiles));prefilledTokenTarget=target;defaultTokenEdited=true;$('relay-profile-error').textContent='';refreshDirectories(probe);cancelRelayProbe();renderRelayProfiles();
    }catch(error){$('relay-profile-error').textContent=error.message;}
  };
  $('relay-profile-token').addEventListener('input',()=>{prefilledTokenTarget='';defaultTokenEdited=true;});
  for(const id of ['relay-profile-address','relay-profile-port','relay-profile-room','relay-profile-token'])$(id).addEventListener('input',()=>cancelRelayProbe());
  for(const id of ['relay-profile-address','relay-profile-port'])$(id).addEventListener('input',()=>{
    if(!prefilledTokenTarget)return;let same=false;try{same=profileEndpoint($('relay-profile-address').value,$('relay-profile-port').value)===prefilledTokenTarget;}catch{}
    if(!same){$('relay-profile-token').value='';prefilledTokenTarget='';defaultTokenEdited=true;$('relay-profile-token').title='';}
  });
  document.addEventListener('click',event=>{if(!event.target.closest('.tab-picker'))closeTabPicker();if(!event.target.closest('#app-menu,#app-menu-toggle')||event.target.closest('#app-menu button'))closeAppMenu();if(roomMenu&&!event.target.closest('.room-menu,.workspace-host-edit'))closeRoomMenu();});
  document.addEventListener('keydown',event=>{
    const pickerOpen=!$('tabs-overflow-menu').hidden;
    const menu=roomMenu||(pickerOpen?$('tabs-overflow-menu'):!$('app-menu').hidden?$('app-menu'):null);if(!menu)return;
    if(event.key==='Escape'){event.preventDefault();closeRoomMenu();closeAppMenu();if(pickerOpen)closeTabPicker(true);else $('app-menu-toggle').focus();}
    if(['ArrowDown','ArrowUp','Home','End'].includes(event.key)){event.preventDefault();const items=[...menu.querySelectorAll('button:not(:disabled)')];if(!items.length)return;const index=items.indexOf(document.activeElement);items[event.key==='Home'?0:event.key==='End'?items.length-1:(index+(event.key==='ArrowUp'?-1:1)+items.length)%items.length].focus();}
  });
  for(const [command,label] of presets){const option=node('option','',label);option.value=command;$('preset').append(option);}
  $('new-session').onclick=newSession;$('empty-new').onclick=newSession;
  for(const id of ['empty-recorded','menu-managed-workspace'])if($(id))$(id).onclick=()=>void createManagedWorkspaceDialog();
  $('split-horizontal').onclick=()=>split('horizontal');$('split-vertical').onclick=()=>split('vertical');
  $('maximize').onclick=()=>{if(!active)return;maximized=!maximized;$('maximize').setAttribute('aria-pressed',String(maximized));renderLayout();};
  $('take-control').onclick=()=>takeControl();$('renderer').value=renderer;
  $('agent-mode').onchange=()=>{const pane=panes.get(active);if(!pane)return;save(localStorage,agentModeKey(pane),$('agent-mode').value);pane.agentRequested=null;updateAgentMode(pane);};
  $('highlight-toggle').setAttribute('aria-pressed',String(highlightEnabled));
  if(!window.NativeUpdates)$('check-updates').onclick=()=>alert('此窗口未接入本机更新服务。请从 Windows 桌面版的启动入口打开，再检查更新。');
  $('highlight-toggle').onclick=()=>{
    highlightEnabled=!highlightEnabled;save(localStorage,'sma.workspace.highlight',highlightEnabled?'on':'off');
    $('highlight-toggle').setAttribute('aria-pressed',String(highlightEnabled));
    for(const pane of panes.values()){pane.highlighter?.setEnabled(highlightEnabled);pane.questions?.setEnabled(highlightEnabled);}
  };
  $('renderer').onchange=()=>{renderer=C.rendererName($('renderer').value);save(localStorage,'sma.workspace.renderer',renderer);for(const pane of panes.values())setRenderer(pane);updateFooter();};
  $('sidebar-toggle').onclick=()=>{if(mobile())$('app').classList.toggle('mobile-sidebar');else {$('app').classList.toggle('sidebar-hidden');$('app').style.gridTemplateColumns=$('app').classList.contains('sidebar-hidden')?'0 minmax(0,1fr)':($('sidebar').style.width||'240px')+' minmax(0,1fr)';}scheduleVisibleFit();};
  const sidebarObserver=new ResizeObserver(()=>{if(!$('app').classList.contains('sidebar-hidden')&&!mobile())$('app').style.gridTemplateColumns=$('sidebar').getBoundingClientRect().width+'px minmax(0,1fr)';});sidebarObserver.observe($('sidebar'));
  $('ctrl-key').onclick=()=>{setCtrl(!ctrl);panes.get(active)?.term.focus();};
  const keys={escape:'\x1b',tab:'\t',up:'\x1b[A',down:'\x1b[B',left:'\x1b[D',right:'\x1b[C'};
  for(const b of document.querySelectorAll('[data-key]')){b.onpointerdown=e=>e.preventDefault();b.onclick=()=>{const term=panes.get(active)?.term;input(active,C.cursorKey?.(term,b.dataset.key)||keys[b.dataset.key]);term?.focus();};}
  addEventListener('resize',()=>{if(mobile())$('app').style.gridTemplateColumns='';renderLayout();});
  addEventListener('keydown',e=>{if(e.ctrlKey&&e.altKey&&e.key.toLowerCase()==='n'){e.preventDefault();newSession();}if(e.key==='Escape')$('app').classList.remove('mobile-sidebar');});
  function relayURL(value){return C.socketURL(value,location.origin);}
  function accountTransport(value){
    const url=new URL(relayURL(value)),local=['localhost','[::1]','::1'].includes(url.hostname)||/^127(?:\.\d{1,3}){3}$/.test(url.hostname);
    if(url.protocol!=='wss:'&&!local)throw new Error('请先为中继配置 HTTPS/WSS；公网 ws 不可发送密码或账号会话。');
    return url.toString();
  }
  function accountFor(value){
    try{const account=relayAccounts.get(accountTransport(value));return account?.session&&account.expires*1000>Date.now()?account:null;}catch{return null;}
  }
  function saveRelayAccounts(){
    save(sessionStorage,'sma.workspace.relay-accounts',JSON.stringify([...relayAccounts.values()].filter(account=>accountFor(account.url)===account).map(({url,session,expires,account})=>({url,session,expires,account}))));
  }
  function loadRelayAccounts(){
    try{const stored=JSON.parse(read(sessionStorage,'sma.workspace.relay-accounts')||'[]');if(!Array.isArray(stored))return;
      for(const item of stored.slice(0,32)){
        if(!item||typeof item.url!=='string'||typeof item.session!=='string'||!item.session||item.session.length>4096||!Number.isFinite(item.expires)||item.expires*1000<=Date.now()||typeof item.account?.id!=='string')continue;
        let url;try{url=accountTransport(item.url);}catch{continue;}if(url!==item.url)continue;
        const account={url,session:item.session,expires:item.expires,account:{id:item.account.id,email:String(item.account.email||'').slice(0,254)},generation:0,ws:null,retry:0,retryTimer:0,expiryTimer:0,hosts:[],phase:'connecting',revision:0};
        relayAccounts.set(url,account);scheduleAccountExpiry(account);
      }
    }catch{}saveRelayAccounts();
  }
  function scheduleAccountExpiry(account){
    clearTimeout(account.expiryTimer);account.expiryTimer=setTimeout(()=>{
      if(relayAccounts.get(account.url)!==account)return;
      if(account.expires*1000<=Date.now())forgetAccount(account,'账号会话已过期，请重新登录。');else scheduleAccountExpiry(account);
    },Math.min(2147483647,Math.max(1,account.expires*1000-Date.now())));
  }
  function stopAccountDirectory(account){
    account.generation++;clearTimeout(account.retryTimer);if(account.ws){account.ws.onclose=null;account.ws.close();account.ws=null;}
  }
  function stopAccountHost(host,message){
    stopHost(host);host.phase='auth-failed';host.error=message;host.catalog=[];host.groups=[];host.controls={};host.identity={};
    for(const [id,pane] of [...panes])if(pane.host===host)removeView(id,false);
    aggregateCatalog();renderTree();renderTabs();renderLayout();renderHosts();updateConnection();updateFooter();
  }
  function forgetAccount(account,message){
    if(relayAccounts.get(account.url)!==account)return;
    stopAccountDirectory(account);clearTimeout(account.expiryTimer);relayAccounts.delete(account.url);account.hosts=[];account.session='';saveRelayAccounts();
    for(const host of hosts.values())if(host.config.authMode==='account'&&relayURL(host.config.relay)===account.url)stopAccountHost(host,message);
    if(workspaceAuthorization?.url===account.url)clearAccountSelection('workspace');
    if(connectionAuthorization?.url===account.url)clearAccountSelection('connection');
    renderDiscovery();renderAccountPanel();
    $('relay-account-status').textContent=message;
  }
  function connectAccountDirectory(account){
    if(accountFor(account.url)!==account)return;
    stopAccountDirectory(account);const generation=account.generation,session=account.session;
    const live=()=>relayAccounts.get(account.url)===account&&account.generation===generation&&accountFor(account.url)===account;
    account.phase='connecting';account.hosts=[];account.revision=0;
    const socket=new WebSocket(accountTransport(account.url));account.ws=socket;
    socket.onopen=()=>{if(live())socket.send(JSON.stringify({op:'watch',session}));};
    socket.onmessage=event=>{
      if(!live()||typeof event.data!=='string'||event.data.length>1048576)return;
      try{
        const data=JSON.parse(event.data);
        if(data.op!=='directory'||!data.capabilities?.relay_accounts||!Array.isArray(data.hosts)||data.hosts.length>64||!Number.isSafeInteger(data.revision)||data.revision<account.revision)return;
        account.hosts=data.hosts.filter(host=>host&&typeof host.code==='string'&&host.code.length<=128&&typeof host.endpoint==='string'&&accountTransport(host.endpoint)===account.url).map(host=>({code:host.code,endpoint:account.url,online:host.online===true,
          ...(host.online===true?{machine:String(host.machine||'').slice(0,40),project:String(host.project||'').slice(0,40)}:{})}));
        account.revision=data.revision;account.phase='connected';account.retry=0;
        const granted=new Set(account.hosts.map(host=>host.code));
        if(workspaceAuthorization?.account===account&&!granted.has(workspaceAuthorization.code))clearAccountSelection('workspace');
        if(connectionAuthorization?.account===account){const code=JSON.parse(connectionAuthorization.target)[1];if(!granted.has(code))clearAccountSelection('connection');}
        for(const host of hosts.values())if(host.config.authMode==='account'&&relayURL(host.config.relay)===account.url&&!granted.has(host.config.code))stopAccountHost(host,'此电脑的账号授权已撤销。');
        renderDiscovery();renderAccountPanel();
      }catch{account.hosts=[];account.phase='unsupported';renderDiscovery();renderAccountPanel();}
    };
    socket.onerror=()=>{};
    socket.onclose=event=>{
      if(relayAccounts.get(account.url)!==account||account.generation!==generation)return;
      if(event.code===4001||!accountFor(account.url)){forgetAccount(account,'账号会话已失效，请重新登录。');return;}
      account.hosts=[];account.phase=event.code===4000?'unsupported':'offline';renderDiscovery();renderAccountPanel();
      if(account.phase!=='unsupported')account.retryTimer=setTimeout(()=>{if(live())connectAccountDirectory(account);},C.retryDelay(account.retry++));
    };
  }
  function clearAccountSelection(prefix){
    const auth=$(prefix==='workspace'?'workspace-auth':'connection-auth');
    const wasAccount=auth.value==='account';
    if(prefix==='workspace')workspaceAuthorization=null;else connectionAuthorization=null;
    if(wasAccount){auth.value='manual';$(prefix==='workspace'?'workspace-token':'access-token').value='';}
    renderAuthField(prefix);
  }
  function authorizedSelection(prefix,settings){
    try{
      const selection=prefix==='workspace'?workspaceAuthorization:connectionAuthorization,account=accountFor(settings.relay);
      return !!account&&!!selection&&selection.account===account&&selection.target===endpoint(settings)&&account.hosts.some(host=>host.code===settings.code&&host.online);
    }catch{return false;}
  }
  function renderAuthField(prefix){
    const workspace=prefix==='workspace',auth=$(workspace?'workspace-auth':'connection-auth'),input=$(workspace?'workspace-token':'access-token'),remember=$(workspace?'workspace-remember':'remember-token');
    const settings={relay:$(workspace?'workspace-relay':'relay-url').value,code:$(workspace?'workspace-code':'relay-code').value},account=accountFor(settings.relay),using=auth.value==='account';
    const local=tokenlessLocal(settings)&&(!workspace?endpoint(settings)===connectionOwner?.target:true);
    input.closest('label').hidden=local;remember.closest('label').hidden=local;auth.closest('label').hidden=local;
    if(!workspace)$('relay-code').closest('label').hidden=local;
    if(local){$(workspace?'workspace-account-status':'connection-account-status').textContent='本机 127.0.0.1 直连无需 Token 和房间号。';return;}
    input.readOnly=using;remember.disabled=using;if(using){input.value=account?'••••••••':'';remember.checked=false;}else if(input.value==='••••••••')input.value='';
    $(workspace?'workspace-account-status':'connection-account-status').textContent=using?(account?'中继账号：'+account.account.email+'；凭据仅用于此中继，不作为电脑 Token。':'请先登录此中继，并选择账号授权的电脑。'):'手动 Token 只用于所填电脑；账号登录单独管理。';
  }
  $('workspace-auth').onchange=()=>{if($('workspace-auth').value==='manual')workspaceAuthorization=null;renderAuthField('workspace');};
  $('connection-auth').onchange=()=>{
    if($('connection-auth').value==='account'){
      const settings={relay:$('relay-url').value,code:$('relay-code').value},account=accountFor(settings.relay);
      connectionAuthorization=account&&account.hosts.some(host=>host.code===settings.code&&host.online)?{target:endpoint(settings),url:account.url,account}:null;
    }else connectionAuthorization=null;
    renderAuthField('connection');
  };
  $('relay-url').addEventListener('input',()=>renderAuthField('connection'));
  function renderAccountPanel(){
    let account=null,message='';try{const url=accountTransport($('account-relay-url').value||$('default-relay').value);account=accountFor(url);message=account?'已登录 '+account.account.email+' · '+(account.phase==='connected'?'授权电脑目录已连接':account.phase):'登录后仅显示管理员授予此账号的电脑。';}catch(error){message=error.message;}
    $('relay-account-status').textContent=message;$('relay-account-logout').disabled=!account;$('relay-account-computers').disabled=!account?.hosts.some(host=>host.online);
    if(account&&!$('relay-account-email').value)$('relay-account-email').value=account.account.email;
  }
  function cancelAccountLogin(){
    accountLoginGeneration++;if(accountLogin){clearTimeout(accountLogin.timer);accountLogin.socket.onclose=null;accountLogin.socket.close();accountLogin=null;}
    $('relay-account-password').value='';$('relay-account-login').disabled=false;
  }
  $('account-relay-url').addEventListener('input',()=>{cancelAccountLogin();renderAccountPanel();});
  $('connection-dialog').addEventListener('cancel',()=>{cancelAccountLogin();returnToWorkspace=false;});
  for(const id of ['relay-account-email','relay-account-password'])$(id).addEventListener('keydown',event=>{
    if(event.key==='Enter'){event.preventDefault();$('relay-account-login').click();}
  });
  let returnToWorkspace=false;
  $('workspace-account-login').onclick=()=>{
    const relay=$('workspace-relay').value;returnToWorkspace=true;$('workspace-dialog').close();showConnection();$('account-relay-url').value=relay||$('default-relay').value;renderAccountPanel();$('relay-account-email').focus();
  };
  $('relay-account-computers').onclick=()=>{returnToWorkspace=false;$('connection-dialog').close();showWorkspace();};
  $('relay-account-login').onclick=()=>{
    const email=$('relay-account-email').value.trim(),password=$('relay-account-password').value;let url;
    try{url=accountTransport($('account-relay-url').value||$('default-relay').value);}catch(error){$('relay-account-status').textContent=error.message;$('relay-account-password').value='';return;}
    if(!email||!password){$('relay-account-status').textContent='请填写中继账号邮箱和密码。';return;}
    if(!relayAccounts.has(url)&&relayAccounts.size>=32){$('relay-account-status').textContent='最多登录 32 个中继。';return;}
    cancelAccountLogin();const generation=accountLoginGeneration,socket=new WebSocket(url);
    const request={socket,url,generation,timer:0};accountLogin=request;$('relay-account-login').disabled=true;$('relay-account-status').textContent='正在登录…';
    const live=()=>accountLogin===request&&accountLoginGeneration===generation&&relayURL($('account-relay-url').value||$('default-relay').value)===url;
    const finish=message=>{const current=live();clearTimeout(request.timer);if(accountLogin===request){accountLogin=null;$('relay-account-login').disabled=false;}socket.onclose=null;socket.close();if(current)$('relay-account-status').textContent=message;};
    request.timer=setTimeout(()=>finish('账号登录超时，请检查中继地址与加密配置。'),5000);
    socket.onopen=()=>{if(live())socket.send(JSON.stringify({op:'relay_login',email,password}));else finish('');};
    socket.onmessage=event=>{
      if(!live()){finish('');return;}if(typeof event.data!=='string'||event.data.length>1048576)return;
      try{
        const data=JSON.parse(event.data);if(data.op!=='relay_auth')return;
        if(data.error){finish('登录失败：'+String(data.error));return;}
        if(typeof data.session!=='string'||!data.session||data.session.length>4096||!Number.isFinite(data.expires)||data.expires*1000<=Date.now()||typeof data.account?.id!=='string'){finish('中继返回了无效账号会话。');return;}
        finish('登录成功，正在获取授权电脑。');const previous=relayAccounts.get(url);
        if(previous){
          if(previous.account.id!==data.account.id)forgetAccount(previous,'已切换中继账号；旧账号视图已清除。');
          else{stopAccountDirectory(previous);clearTimeout(previous.expiryTimer);}
        }
        const account={url,session:data.session,expires:data.expires,account:{id:data.account.id,email:String(data.account.email||email).slice(0,254)},generation:0,ws:null,retry:0,retryTimer:0,expiryTimer:0,hosts:[],phase:'connecting',revision:0};
        relayAccounts.set(url,account);saveRelayAccounts();scheduleAccountExpiry(account);connectAccountDirectory(account);renderAccountPanel();
        for(const host of hosts.values())if(host.config.authMode==='account'&&relayURL(host.config.relay)===url)connect(host);
        if(returnToWorkspace){returnToWorkspace=false;$('connection-dialog').close();showWorkspace(editingHost);}
      }catch{finish('无法解析中继账号响应。');}
    };
    socket.onerror=()=>finish('账号连接失败，请检查 HTTPS/WSS 和证书。');socket.onclose=()=>finish('账号连接已关闭，登录未完成。');
  };
  $('relay-account-logout').onclick=()=>{
    const account=accountFor($('account-relay-url').value);if(!account)return;
    const url=accountTransport(account.url),session=account.session;forgetAccount(account,'已注销；相关账号连接已停止。');
    const socket=new WebSocket(url),timer=setTimeout(()=>socket.close(),2000);
    socket.onopen=()=>{socket.send(JSON.stringify({op:'relay_logout',session}));};socket.onmessage=()=>socket.close();socket.onclose=()=>clearTimeout(timer);socket.onerror=()=>socket.close();
  };
  function stopDirectory(directory){
    directory.generation++;clearTimeout(directory.retryTimer);
    if(directory.ws){directory.ws.onclose=null;directory.ws.close();directory.ws=null;}
  }
  let lastRelayRefresh=-Infinity;
  function refreshRelayCatalogs(){
    const now=performance.now();if(now-lastRelayRefresh<1000)return;lastRelayRefresh=now;
    refreshDirectories();
    for(const directory of directories.values()){
      if(directory.ws?.readyState===WebSocket.OPEN){
        directory.ws.send(JSON.stringify({op:'watch',rooms:directory.rooms,tokens:directory.tokens}));
      }else if(directory.ws?.readyState!==WebSocket.CONNECTING){
        directory.revision=0;connectDirectory(directory);
      }
    }
    for(const account of relayAccounts.values()){
      if(account.ws?.readyState===WebSocket.OPEN){
        account.ws.send(JSON.stringify({op:'watch',session:account.session}));
      }else if(account.ws?.readyState!==WebSocket.CONNECTING)connectAccountDirectory(account);
    }
    for(const host of hosts.values()){
      if(host.connected){
        const sessions=openTabs.map(id=>panes.get(id)).filter(pane=>pane?.host===host&&sessionInfo(pane.sid)).map(pane=>pane.raw);
        send(owner(host),16,{sessions});
      }else if((host.config.token||accountFor(host.config.relay))&&(!host.ws||host.ws.readyState>=WebSocket.CLOSING))connect(host);
    }
    const count=directories.size+relayAccounts.size;
    status(count?'已请求刷新 '+count+' 个中继的授权房间及窗口列表。':'尚未配置可用中继，请先连接工作区。');
  }
  function refreshDirectories(probe=null){
    const wanted=new Map();
    // Invalid saved scope bindings must not reopen a broader implicit home scope.
    const explicitScope=(url,token)=>relayProfiles.some(profile=>profile.endpoint===url&&(profileToken(profile)===token||[sessionStorage,localStorage].some(storage=>read(storage,'sma.workspace.profile-token.'+profile.id)===token)));
    for(const profile of relayProfiles){const token=profileToken(profile);if(!token)continue;if(!wanted.has(profile.endpoint))wanted.set(profile.endpoint,[]);wanted.get(profile.endpoint).push({code:profile.code||'',token,onlyRoom:!!profile.code,excludedRooms:profile.excludedRooms||[]});}
    for(const host of [...hosts.values()].sort((a,b)=>Number(b.connected)-Number(a.connected)))if(!host.autoDirectory&&host.config.authMode!=='account'&&host.config.code&&host.config.token){
      const url=JSON.parse(endpoint(host.config))[0];if(explicitScope(url,host.config.token))continue;if(!wanted.has(url))wanted.set(url,[]);
      const rooms=wanted.get(url);if(!rooms.some(room=>room.code===host.config.code)&&rooms.length<64)rooms.push({code:host.config.code,token:host.config.token});
    }
    const local=hosts.get('local');
    if(homeRelayAccess()&&local?.config.token)for(const relay of homeRelays){
      if(typeof relay.url!=='string')continue;
      const code=typeof relay.code==='string'?relay.code:'';
      let url;try{url=JSON.parse(endpoint({relay:relay.url,code}))[0];}catch{continue;}
      if(explicitScope(url,local.config.token))continue;
      if(!wanted.has(url))wanted.set(url,[]);const rooms=wanted.get(url);
      if(!rooms.some(room=>room.code===code&&room.token===local.config.token)&&rooms.length<64)rooms.push({code,token:local.config.token});
    }
    for(const [url,directory] of directories)if(!wanted.has(url)){stopDirectory(directory);syncDiscoveredHosts(directory,[]);directories.delete(url);}
    for(const [url,rooms] of wanted){
      let directory=directories.get(url);
      if(!directory){directory={url,rooms:[],generation:0,ws:null,retry:0,retryTimer:0,signature:'',hosts:[],phase:'connecting',revision:0};directories.set(url,directory);}
      const oldTokens=directory.tokens||[],tokens=[...new Set(rooms.map(room=>room.token))].slice(0,32);
      const watchRooms=rooms.filter((room,index)=>room.code&&rooms.findIndex(item=>item.code===room.code)===index).map(({code,token})=>({code,token}));
      const reuse=probe?.target===url&&probe.snapshot&&probe.socket?.readyState===WebSocket.OPEN&&
        tokens.length===1&&tokens[0]===probe.token&&
        (probe.code?watchRooms.length===1&&watchRooms[0].code===probe.code&&watchRooms[0].token===probe.token:watchRooms.length===0);
      const signature=JSON.stringify(rooms);if(directory.signature===signature&&!reuse)continue;
      const retained=(directory.hosts||[]).filter(host=>Number.isInteger(host.token_index)&&tokens.includes(oldTokens[host.token_index])&&rooms.some(scope=>scope.token===oldTokens[host.token_index]&&roomAllowed(scope,host.code))).map(host=>({...host,token_index:tokens.indexOf(oldTokens[host.token_index])}));
      directory.availableHosts=(directory.availableHosts||directory.hosts||[]).filter(host=>tokens.includes(oldTokens[host.token_index])&&rooms.some(scope=>scope.token===oldTokens[host.token_index]&&(!scope.onlyRoom||scope.code===host.code))).map(host=>({...host,token_index:tokens.indexOf(oldTokens[host.token_index])}));
      directory.rooms=watchRooms;directory.scopes=rooms;directory.tokens=tokens;directory.signature=signature;directory.hosts=retained;directory.selfRooms??=new Set();directory.revision=0;
      syncDiscoveredHosts(directory,retained);
      // A successful probe already watches this exact authority and request.
      connectDirectory(directory,reuse?probe:null);
    }
    renderDiscovery();
  }
  function connectDirectory(directory,probe=null){
    stopDirectory(directory);const generation=directory.generation;directory.revision=0;directory.phase='connecting';
    const live=()=>directories.get(directory.url)===directory&&directory.generation===generation;
    const socket=probe?probe.socket:new WebSocket(directory.url);directory.ws=socket;
    socket.onopen=probe?null:()=>{if(live())socket.send(JSON.stringify({op:'watch',rooms:directory.rooms,tokens:directory.tokens}));};
    socket.onmessage=event=>{
      if(!live()||typeof event.data!=='string'||event.data.length>1048576)return;
      try{
        const data=JSON.parse(event.data);
        if(data.op!=='directory'||!Array.isArray(data.hosts)||data.hosts.length>64||!Number.isSafeInteger(data.revision)||data.revision<directory.revision)return;
        const known=new Set(directory.rooms.map(room=>room.code));
        const discovery=data.capabilities?.token_discovery===true;
        directory.hosts=data.hosts.filter(host=>typeof host.code==='string'&&host.code.length>0&&host.code.length<=128&&(known.has(host.code)||(discovery&&Number.isInteger(host.token_index)&&host.token_index>=0&&host.token_index<directory.tokens.length))).map(host=>({code:host.code,online:host.online===true,
          ...(discovery&&Number.isInteger(host.token_index)&&host.token_index>=0&&host.token_index<directory.tokens.length?{token_index:host.token_index}:{}),
          ...(host.online===true?{machine:String(host.machine||'').slice(0,40),project:String(host.project||'').slice(0,40)}:{})}));
        directory.availableHosts=directory.hosts.map(host=>Number.isInteger(host.token_index)?host:{...host,token_index:directory.tokens.indexOf(directory.rooms.find(room=>room.code===host.code)?.token)}).filter(host=>directory.scopes.some(scope=>scope.token===directory.tokens[host.token_index]&&(!scope.onlyRoom||scope.code===host.code)));
        directory.hosts=directory.availableHosts.filter(host=>directory.scopes.some(scope=>scope.token===directory.tokens[host.token_index]&&roomAllowed(scope,host.code)));
        directory.revision=data.revision;directory.phase='connected';directory.retry=0;syncDiscoveredHosts(directory,directory.hosts);renderDiscovery();
      }catch{directory.phase='unsupported';directory.hosts=[];directory.availableHosts=[];syncDiscoveredHosts(directory,[]);renderDiscovery();}
    };
    socket.onerror=()=>{};
    socket.onclose=event=>{
      if(!live())return;directory.hosts=[];directory.availableHosts=[];directory.phase=[4000,4001,4003].includes(event.code)?'unsupported':'offline';syncDiscoveredHosts(directory,[]);renderDiscovery();
      if(directory.phase!=='unsupported')directory.retryTimer=setTimeout(()=>{if(live())connectDirectory(directory);},C.retryDelay(directory.retry++));
    };
    if(probe){
      probe.socket=null;
      socket.onmessage({data:probe.snapshot});
    }
  }
  function homeRelayAccess(){
    const local=hosts.get('local');if(!local||local.config.code||local.config.authMode==='account')return false;
    try{return ['localhost','127.0.0.1','[::1]','::1'].includes(new URL(C.socketURL(local.config.relay,location.origin)).hostname);}catch{return false;}
  }
  function isLocalRelayCopy(host){
    // Frozen hosts omitted their room code. Recognize the same authenticated
    // terminal inventory rather than treating a matching computer name as proof.
    const local=hosts.get('local');if(!homeRelayAccess()||!local?.connected||!host.catalog.length)return false;
    if(!homeRelays.some(relay=>{try{return JSON.parse(endpoint({relay:relay.url,code:''}))[0]===host.autoDirectory;}catch{return false;}}))return false;
    if(!local.identity.machine||host.identity.machine!==local.identity.machine||host.identity.project!==local.identity.project)return false;
    const inventory=value=>JSON.stringify(value.map(win=>[win.id,(win.sessions||[]).map(session=>session.id).sort()]).sort((a,b)=>a[0].localeCompare(b[0])));
    return inventory(host.catalog)===inventory(local.catalog);
  }
  function syncDiscoveredHosts(directory,items){
    const wanted=new Set();let changed=false;
    for(const item of items){
      if(!item.online||directory.selfRooms?.has(item.code)||!Number.isInteger(item.token_index)||!directory.tokens?.[item.token_index])continue;
      const token=directory.tokens[item.token_index],target=JSON.stringify([directory.url,item.code]);
      if([...hosts.values()].some(host=>!host.autoDirectory&&endpoint(host.config)===target))continue;
      if(homeRelayAccess()&&homeRelays.some(relay=>{try{return endpoint({relay:relay.url,code:relay.code})===target;}catch{return false;}}))continue;
      const id='discovered:'+target;wanted.add(id);let host=hosts.get(id);
      if(!host){if(hosts.size>=64)continue;host=new HostConnection(id,item.machine||item.code,{relay:directory.url,code:item.code,token,authMode:'manual'});host.autoDirectory=directory.url;hosts.set(id,host);changed=true;connect(host);}
      else if(host.config.token!==token||host.phase==='offline'){host.config.token=token;connect(host);}
      host.name=item.machine||item.code;host.identity={machine:item.machine,project:item.project};
    }
    for(const host of [...hosts.values()])if(host.autoDirectory===directory.url&&!wanted.has(host.id)){
      detachHost(host);changed=true;if(selectedHost===host.id){selectedHost='local';save(sessionStorage,'sma.workspace.activeHost','local');}
    }
    if(changed){aggregateCatalog();renderTree();renderTabs();renderLayout();subscribe();updateConnection();updateFooter();}
  }
  function renderDiscovery(){
    renderRelayProfiles();
    const list=$('workspace-known');if(!list)return;const selected=list.value;list.replaceChildren();
    const placeholder=node('option','','选择已授权电脑');placeholder.value='';list.append(placeholder);
    for(const account of relayAccounts.values())if(accountFor(account.url)===account)for(const host of account.hosts)if(host.online){
      const option=node('option','',[account.account.email,host.project,host.machine,host.code].filter(Boolean).join(' / '));option.value=JSON.stringify(['account',account.url,host.code]);list.append(option);
    }
    for(const directory of directories.values())for(const host of directory.hosts)if(host.online){
      const option=node('option','',[host.project,host.machine,host.code].filter(Boolean).join(' / '));option.value=JSON.stringify([directory.url,host.code]);list.append(option);
    }
    if([...list.options].some(option=>option.value===selected))list.value=selected;
    $('workspace-directory-status').textContent=relayAccounts.size?'已登录账号的授权在线电脑会自动列出；手动 Token 目录独立保留。':[...directories.values()].some(directory=>directory.phase==='connected')?'仅显示此设备已授权的已知电脑；不会公开其他房间。':directories.size?'目录暂不可用；各电脑的终端连接独立工作。':'登录中继账号自动发现授权电脑，或手填房间码和 Token。';
  }
  $('workspace-known').onchange=()=>{
    const value=$('workspace-known').value;if(!value)return;
    const choice=JSON.parse(value);
    if(choice[0]==='account'){
      const [,url,code]=choice,account=accountFor(url),host=account?.hosts.find(host=>host.code===code&&host.online);if(!host)return;
      $('workspace-name').value=host.machine||host.project||'电脑 '+code;$('workspace-relay').value=host.endpoint;$('workspace-code').value=host.code;
      $('workspace-auth').value='account';workspaceAuthorization={target:endpoint({relay:host.endpoint,code}),url,code,account};renderAuthField('workspace');
      $('workspace-verification').textContent='账号授权在线电脑：'+[host.machine,host.project].filter(Boolean).join(' / ');return;
    }
    const [url,code]=choice,directory=directories.get(url),host=directory?.hosts.find(host=>host.code===code&&host.online);
    const enrolled=[...hosts.values()].find(host=>host.config.authMode!=='account'&&host.config.code===code&&relayURL(host.config.relay)===url);
    if(!host||!enrolled)return;
    if(enrolled.autoDirectory){$('workspace-dialog').close();switchHost(enrolled.id);return;}
    showWorkspace(enrolled.id);$('workspace-verification').textContent='已授权在线电脑：'+[host.machine,host.project].filter(Boolean).join(' / ');
  };
  $('workspace-verify').onclick=()=>{
    const code=$('workspace-code').value.trim(),token=$('workspace-token').value.trim(),relay=$('workspace-relay').value.trim();let url;
    if($('workspace-auth').value==='account'){$('workspace-verification').textContent=authorizedSelection('workspace',{relay,code})?'账号已授权此在线电脑。':'请登录并重新选择授权电脑。';return;}
    try{url=JSON.parse(endpoint({relay,code}))[0];}catch(error){$('workspace-verification').textContent=error.message;return;}
    const directory=directories.get(url),known=directory?.rooms.find(room=>room.code===code&&room.token===token),identity=known&&directory.hosts.find(host=>host.code===code&&host.online);
    if(identity){$('workspace-verification').textContent='已验证在线电脑：'+[identity.machine,identity.project].filter(Boolean).join(' / ');return;}
    // An explicit verification can authenticate one candidate; it never asks for a roster.
    if(!code||!token){$('workspace-verification').textContent='请填写此电脑的房间码和 Token。';return;}
    const request=JSON.stringify([url,code,token]),socket=new WebSocket(url);let complete=false;
    $('workspace-verification').textContent='正在验证已知电脑…';
    const finish=message=>{if(complete)return;complete=true;clearTimeout(timer);socket.close();
      let current='';try{current=JSON.stringify([JSON.parse(endpoint({relay:$('workspace-relay').value.trim(),code:$('workspace-code').value.trim()}))[0],$('workspace-code').value.trim(),$('workspace-token').value.trim()]);}catch{}
      if($('workspace-dialog').open&&request===current)$('workspace-verification').textContent=message;
    };
    const timer=setTimeout(()=>finish('未能验证；电脑未上线、凭据无效或中继不支持目录。'),2500);
    socket.onopen=()=>socket.send(JSON.stringify({op:'watch',rooms:[{code,token}]}));
    socket.onmessage=event=>{try{const data=JSON.parse(event.data),host=data.op==='directory'&&data.hosts?.find(host=>host.code===code&&host.online);finish(host?'已验证在线电脑：'+[String(host.machine||'').slice(0,40),String(host.project||'').slice(0,40)].filter(Boolean).join(' / '):'无法验证此电脑的在线身份。');}catch{finish('中继不支持已知电脑目录。');}};
    socket.onerror=()=>finish('无法连接电脑目录。');socket.onclose=()=>finish('无法验证此电脑的在线身份。');
  };
  for(const [id,projection] of [['journal-history','history'],['journal-conversation','conversation']])if($(id))$(id).onclick=()=>openPaneJournal(panes.get(active),projection);
  let journalHealthTick=0;
  const journalHealthTimer=setInterval(()=>{if(document.hidden)return;journalHealthTick++;for(const pane of panes.values()){
    if(!usesManagedJournalEvents(pane)){if(pane.sid===active&&journalHealthTick%5===0)void refreshPaneJournal(pane);}
    if(isManagedPane(pane)){void ensureManaged(pane);if(!supportsManagedEvents(pane.host))void reconcileManaged(pane);}
  }},3000);
  addEventListener('beforeunload',()=>clearInterval(journalHealthTimer),{once:true});
  const meterTimer=setInterval(()=>{if(document.hidden)return;for(const host of hosts.values())host.rates=host.meter.sample(performance.now());updateConnection();renderHosts();},1000);
  const activityTimer=setInterval(()=>{if(!document.hidden)updateSessionDots();},300);
  const repaintTimer=setInterval(()=>{if(!document.hidden)repaintPane(panes.get(active));},15000);
  document.addEventListener('visibilitychange',()=>{
    document.documentElement.toggleAttribute('data-page-hidden',document.hidden);
    if(!document.hidden){
      for(const p of panes.values())if(!p.el.hidden){wakeRenderedPane(p);repaintPane(p);p.highlighter?.request();}
      updateSessionDots();updateConnection();renderHosts();
      if(cockpitLiveMonitoring)scheduleAllPendingLiveMonitors();
    }
  });
  addEventListener('beforeunload',()=>{closeDaemonMonitor();cancelRelayProbe();clearInterval(meterTimer);clearInterval(activityTimer);clearInterval(repaintTimer);for(const host of hosts.values())stopHost(host);for(const directory of directories.values())stopDirectory(directory);cancelAccountLogin();for(const account of relayAccounts.values()){stopAccountDirectory(account);clearTimeout(account.expiryTimer);}});
  // Launch secrets are consumed once. Fragments never reach HTTP access logs.
  if(params.has('token')||launch.has('token')){
    save(sessionStorage,'sma.workspace.token',config.token);const clean=new URL(location.href);clean.searchParams.delete('token');launch.delete('token');clean.hash=launch.toString();history.replaceState(null,'',clean);
  }
  async function copyWorkspaceText(text){
    const api=window.pywebview?.api;
    if(typeof api?.clipboard_write_text==='function'){
      if(await api.clipboard_write_text(text)===false)throw Error('clipboard_unavailable');
    }else if(navigator.clipboard?.writeText)await navigator.clipboard.writeText(text);
    else throw Error('clipboard_unavailable');
  }
  let cockpitLiveMonitoring=false,liveNotifyTimer=0,liveClockSeq=0;
  const liveSessionState=new Map(),liveListeners=new Set();
  function notifyLiveWindowsChanged(){
    if(!cockpitLiveMonitoring||liveNotifyTimer)return;
    const typing=performance.now()-(panes.get(active)?.lastInputAt||-1e9)<1500;
    liveNotifyTimer=setTimeout(()=>{liveNotifyTimer=0;for(const fn of liveListeners){try{fn();}catch{}}},typing?900:500);
  }
  function extractTerminalTail(term){
    const buf=term?.buffer?.active;if(!buf)return '';
    const lines=[];let prevDivider=false;
    const end=buf.baseY+term.rows-1;
    for(let i=Math.max(0,end-80);i<=end;i++){
      const raw=buf.getLine(i)?.translateToString(true)||'';
      const trimmed=raw.replace(/[ \t]+$/,'');
      if(!trimmed.trim())continue;
      const isDivider=/^[─═━\-_=╭╰┌└]{8,}[╮╯┐┘]?$/.test(trimmed.trim());
      if(isDivider&&prevDivider)continue;
      prevDivider=isDivider;
      lines.push(trimmed);
    }
    return lines.slice(-26).join('\n').slice(-920);
  }
  function maybeLearnBackgroundAgent(host,raw,term){
    if(!term||host.agents.get(raw))return;
    const text=extractTerminalTail(term);if(!text)return;
    const detected=C.inferAgentContent?.(text);
    if(detected&&detected!=='auto'){
      host.agents.set(raw,detected);aggregateCatalog();renderTree();
    }
  }
  const LIVE_MONITOR_FLUSH_MS=1500,LIVE_MONITOR_MAX_BYTES=65536;
  function flushLiveMonitorEntry(host,raw,entry){
    if(!entry)return;
    entry.flushTimer=0;
    if(!cockpitLiveMonitoring||document.hidden||panes.has(key(host,raw)))return;
    const chunks=entry.pendingChunks;
    if(!chunks?.length&&!entry.pendingReset)return;
    if(typeof window.Terminal!=='function')return;
    if(!entry.term){
      const detached=[...liveSessionState.entries()].filter(([,v])=>v.term);
      if(detached.length>=48){const [oldKey,oldVal]=detached[0];clearTimeout(oldVal.flushTimer);oldVal.term.dispose();oldVal.term=null;oldVal.rawChunks=[];oldVal.rawBytes=0;oldVal.pendingChunks=[];oldVal.pendingBytes=0;liveSessionState.delete(oldKey);}
      const size=host.controls[raw]||{cols:100,rows:36};
      entry.term=new window.Terminal({allowProposedApi:true,convertEol:false,disableStdin:true,cols:size.cols||100,rows:size.rows||36,scrollback:30});
    }
    if(entry.pendingReset){entry.term.reset();entry.pendingReset=false;}
    let total=0;for(const c of chunks)total+=c.length||0;
    const merged=new Uint8Array(total);let off=0;
    for(const c of chunks){merged.set(c,off);off+=c.length||0;}
    entry.pendingChunks=[];entry.pendingBytes=0;
    if(!merged.length)return;
    entry.writing=true;
    entry.term.write(merged,()=>{entry.writing=false;entry.tailDirty=true;maybeLearnBackgroundAgent(host,raw,entry.term);notifyLiveWindowsChanged();});
  }
  function scheduleAllPendingLiveMonitors(){
    for(const [sid,entry] of liveSessionState.entries()){
      if(entry.pendingChunks?.length&&!entry.flushTimer&&entry.host&&entry.raw&&!panes.has(sid)){
        entry.flushTimer=setTimeout(()=>flushLiveMonitorEntry(entry.host,entry.raw,entry),250);
      }
    }
  }
  function observeLiveSessionOutput(host,raw,bytes,isReplay,op){
    const sid=key(host,raw);
    let entry=liveSessionState.get(sid);
    if(!entry){
      const session=host.catalog.flatMap(w=>w.sessions||[]).find(s=>s.id===raw);
      const age=Number.isFinite(session?.output_age_ms)&&session.output_age_ms>=0?session.output_age_ms:(++liveClockSeq)*1000;
      entry={host,raw,term:null,lastActivityMs:Date.now()-age,lastLiveAt:-1e9,writing:false,tailText:'',tailDirty:true,rawChunks:[],rawBytes:0,pendingChunks:[],pendingBytes:0,pendingReset:false,flushTimer:0};
      liveSessionState.set(sid,entry);
    }else{entry.host=host;entry.raw=raw;}
    if(!isReplay&&bytes?.length){
      entry.lastActivityMs=Date.now();
      entry.lastLiveAt=performance.now();
    }
    if(bytes?.length)entry.tailDirty=true;
    if(panes.has(sid)){
      if(entry.flushTimer){clearTimeout(entry.flushTimer);entry.flushTimer=0;}
      if(entry.term){entry.term.dispose();entry.term=null;}
      if(entry.rawChunks?.length){entry.rawChunks=[];entry.rawBytes=0;}
      if(entry.pendingChunks?.length){entry.pendingChunks=[];entry.pendingBytes=0;entry.pendingReset=false;}
      return;
    }
    if(!cockpitLiveMonitoring||typeof window.Terminal!=='function'||!bytes?.length)return;
    if(isReplay){
      if(op===8)bytes=C.snapshotBytes(bytes,raw,host.capabilities.snapshot_sgr===true);
      entry.rawChunks=[];entry.rawBytes=0;
      entry.pendingChunks=[];entry.pendingBytes=0;entry.pendingReset=true;
    }
    if(!entry.rawChunks){entry.rawChunks=[];entry.rawBytes=0;}
    if(!entry.pendingChunks){entry.pendingChunks=[];entry.pendingBytes=0;}
    const copy=bytes instanceof Uint8Array?new Uint8Array(bytes):bytes;
    entry.rawChunks.push(copy);entry.rawBytes+=copy.length||0;
    while(entry.rawBytes>LIVE_MONITOR_MAX_BYTES&&entry.rawChunks.length>1){const dropped=entry.rawChunks.shift();entry.rawBytes-=dropped.length||0;}
    entry.pendingChunks.push(copy);entry.pendingBytes+=copy.length||0;
    while(entry.pendingBytes>LIVE_MONITOR_MAX_BYTES&&entry.pendingChunks.length>1){const dropped=entry.pendingChunks.shift();entry.pendingBytes-=dropped.length||0;}
    if(!document.hidden&&!entry.flushTimer){
      entry.flushTimer=setTimeout(()=>flushLiveMonitorEntry(host,raw,entry),isReplay?200:LIVE_MONITOR_FLUSH_MS);
    }
  }
  function getLiveWindowsSnapshot(){
    const activeIds=new Set();const items=[];
    for(const host of hosts.values()){
      if(isInternalPilotHost(host)&&!openTabs.some(id=>panes.get(id)?.host===host))continue;
      const machine=host.identity.machine||host.name||'';
      const room=host.config.code||'';
      let isLocal=false;
      try{isLocal=!room&&/^ws:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::|\/|$)/i.test(C.socketURL(host.config.relay,location.origin));}catch{}
      for(const win of host.catalog){
        for(const session of win.sessions||[]){
          const sid=key(host,session.id);activeIds.add(sid);
          let entry=liveSessionState.get(sid);
          if(!entry){
            const age=Number.isFinite(session.output_age_ms)&&session.output_age_ms>=0?session.output_age_ms:(++liveClockSeq)*1000;
            entry={term:null,lastActivityMs:Date.now()-age,lastLiveAt:-1e9,tailText:'',tailDirty:true};
            liveSessionState.set(sid,entry);
          }
          const pane=panes.get(sid),term=pane?.term||entry.term||null;
          const replaying=Boolean(pane?(pane.replayPending>0||pane.writing||pane.frames.length>0):entry.writing);
          if(term&&(entry.tailDirty||entry.tailTerm!==term)){entry.tailText=extractTerminalTail(term);entry.tailTerm=term;entry.tailDirty=false;}
          else if(!term){entry.tailText='';entry.tailTerm=null;}
          const screenText=entry.tailText||'';
          const learned=host.agents.get(session.id)||session.learnedAgent||'';
          const detectedAgent=agentType({...session,learnedAgent:learned},win.title);
          const lastPerf=Math.max(host.activity.get(session.id)??-1e9,entry.lastLiveAt);
          const streaming=host.connected&&(performance.now()-lastPerf<2400);
          items.push({
            sid,hostId:host.id,hostName:host.name||'',windowId:win.id,sessionId:session.id,
            machine,room,isLocal,connected:host.connected,replaying,active:sid===active,
            window:win.title||session.shell||'未命名窗口',
            agent:detectedAgent==='其他'?(session.shell||''):detectedAgent,
            streaming,timestamp:entry.lastActivityMs,screenText,
          });
        }
      }
    }
    for(const [sid,entry] of liveSessionState)if(!activeIds.has(sid)){entry.term?.dispose();liveSessionState.delete(sid);}
    return items;
  }
  function openLiveFeedWindow(sid){
    const info=sessionInfo(sid);if(!info)return false;
    info.win.host.collapsed=false;
    save(sessionStorage,'sma.workspace.collapsed.'+info.win.host.id,'false');
    if(!mobile()&&$('app').classList.contains('sidebar-hidden'))$('sidebar-toggle').click();
    openView(sid,false,true);
    return active===sid;
  }
  function setCockpitLiveMonitoring(enabled,onChange){
    const next=Boolean(enabled);
    if(typeof onChange==='function'){if(next)liveListeners.add(onChange);else liveListeners.delete(onChange);}
    if(cockpitLiveMonitoring!==next){
      cockpitLiveMonitoring=next;
      if(!next){for(const entry of liveSessionState.values())if(entry.term){entry.term.dispose();entry.term=null;}}
      subscribe();
    }
  }
  function refreshLiveWindows(){
    for(const host of hosts.values()){
      if(!host.connected||isInternalPilotHost(host))continue;
      const sessions=host.catalog.flatMap(w=>(w.sessions||[]).map(s=>s.id)).slice(0,24);
      if(sessions.length)send(owner(host),16,{sessions,refresh:true},false);
    }
  }
  function collectLiveWindowDialogue(sid,maxTurns=10){
    const info=sessionInfo(sid);if(!info)return Promise.resolve([]);
    const host=info.win.host,session=info.session;
    if(!host.connected||!host.supported||![1,true].includes(host.capabilities.conversation_journal))return Promise.resolve([]);
    const rpc=(action,params)=>new Promise((resolve,reject)=>{
      const id='desktop-advice-'+(++journalSequence),timer=setTimeout(()=>{journalPending.delete(id);reject(Error('timeout'));},8000);
      const target={host};
      journalPending.set(id,{target,isCurrent:()=>host.connected,resolve,reject,timer});
      if(!send(owner(host),24,{request_id:id,action,params})){clearTimeout(timer);journalPending.delete(id);reject(Error('disconnected'));}
    });
    return (async()=>{
      try{
        const manifest=await rpc('status',{session_id:session.id});
        const jid=manifest?.journal_id||session.journal_id||'';
        if(!jid)return [];
        let cursor=null,collected=[],guard=0;
        while(guard<8){
          guard++;
          const page=await rpc('read_page',{journal_id:jid,cursor,limit:50,projection:'conversation'});
          for(const ev of (Array.isArray(page?.items)?page.items:[])){
            if(ev?.kind==='user_input'||ev?.kind==='assistant_final')collected.push(ev);
          }
          if(!page?.next_cursor)break;
          cursor=page.next_cursor;
        }
        const recent=collected.slice(-maxTurns),turns=[];
        for(const ev of recent){
          const role=ev.kind==='user_input'?'user':'assistant';
          let text=String(ev.preview||'');
          if(ev.content_id&&Number(ev.content_bytes||0)>text.length){
            try{
              const res=await rpc('read_content',{journal_id:jid,content_id:ev.content_id,offset:0,limit:12288});
              if(res?.data_b64){
                const raw=atob(res.data_b64),bytes=new Uint8Array(raw.length);
                for(let i=0;i<raw.length;i++)bytes[i]=raw.charCodeAt(i);
                text=new TextDecoder('utf-8',{fatal:false}).decode(bytes).slice(-3000);
              }
            }catch{}
          }
          if(text.trim())turns.push({role,content:text,source_key:String(ev.event_id||ev.seq||''),created_at:String(ev.observed_at||'')});
        }
        return turns;
      }catch{return [];}
    })();
  }
  function renameLiveWindow(sid,newTitle){
    const info=sessionInfo(sid);
    const title=String(newTitle||'').trim().slice(0,40);
    if(!info||!title||!info.win.host.connected)return false;
    return send(owner(info.win.host),15,{action:'title',window:info.win.id,title});
  }
  window.smaWorkspace={get activeSession(){return active;},get terminal(){return panes.get(active)?.term;},get panes(){return panes;},metrics,
    cockpitFeed:{target:feedTarget,waitForTarget:waitForFeedTarget,openTarget:openFeedTarget,
      openArchive:openFeedArchive,bindTarget:bindFeedTarget,openLocalAgy,
      liveWindows:getLiveWindowsSnapshot,openLiveWindow:openLiveFeedWindow,
      collectLiveDialogue:collectLiveWindowDialogue,renameLiveWindow,
      setLiveMonitoring:setCockpitLiveMonitoring,refreshLiveWindows,
      initiallyOpen:params.get('cockpit')==='1',fit:scheduleVisibleFit,copy:copyWorkspaceText},
    cockpitFeedbackRequest:(capture,action,fields)=>{
      if(!managedCaptureCurrent(capture)||!['submit_cockpit_feedback','cockpit_feedback_status'].includes(action))return Promise.reject(Error('cockpit_target_changed'));
      return managedRequest(capture.pane,capture.target,action,{...fields,...capture.target});
    },
    sendComposerEnter:(pane,generation)=>{if(panes.get(active)!==pane||!livePane(pane)||pane.host.generation!==generation||isManagedPane(pane))return false;pane.localDraftSubmitting=true;try{return input(pane.sid,'\r');}finally{pane.localDraftSubmitting=false;}},
    managed:{isPane:isManagedPane,captureTarget:managedCapture,isCurrent:managedCaptureCurrent,get pending(){return managedPending.size>0;},
      snapshot:value=>managedCaptureCurrent(value)?value.pane.managedController.snapshot():null,
      submit:(value,text)=>managedCaptureCurrent(value)?value.pane.managedController.submit(text):Promise.reject(Error('managed_target_changed'))},
    get activePane(){return panes.get(active);},get activeHost(){return currentHost();},get connections(){return hosts;},get directories(){return directories;},get relayAccounts(){return relayAccounts;},
    get isComposing(){return [...panes.values()].some(pane=>pane.composing)||window.SuperMonoTerminalComposer?.isComposing===true;},
    captureUIState:()=>{
      const parked=!active&&parkedWorkspaceViews.get(lastParkedHost);
      return {selectedHost,active:active||parked?.active||'',tabs:[...openTabs],layout:layout||parked?.layout||null,renderer};
    },
    pauseForUIUpdate:()=>{
      const states=[...panes.values()].map(pane=>({pane,disabled:pane.term.options.disableStdin,readonly:pane.term.textarea.readOnly}));
      for(const {pane} of states){pane.term.options.disableStdin=true;pane.term.textarea.readOnly=true;}
      return ()=>{for(const {pane,disabled,readonly} of states)if(livePane(pane)){pane.term.options.disableStdin=disabled;pane.term.textarea.readOnly=readonly;}};
    },
    get effectiveRenderer(){return panes.get(active)?.renderer;},get connected(){return !!currentHost()?.connected;},get layout(){return layout;},
    openSession:(id,takeover=true)=>openView(sessionInfo(id)?id:key(currentHost(),id),takeover),openHostSession:(hostID,id,takeover=true)=>{const host=hosts.get(hostID);if(host)openView(key(host,id),takeover);},switchHost,split,
    closeView:id=>removeView(panes.has(id)?id:key(currentHost(),id)),takeControl,redraw:()=>redrawPane(panes.get(active)),setRenderer:value=>{$('renderer').value=C.rendererName(value);$('renderer').onchange();},
    get controls(){return Object.fromEntries([...hosts.values()].flatMap(host=>Object.entries(host.controls).map(([id,value])=>[key(host,id),value])));}};
  const hasLocalWorkspaceCatalog=()=>params.get('shell')==='desktop'&&location.protocol==='http:'&&location.hostname==='127.0.0.1';
  async function addLocalWorkspaces(){
    if(!hasLocalWorkspaceCatalog())return;
    try{
      const response=await fetch('/__local-workspaces',{cache:'no-store'});
      if(!response.ok)return;
      const report=await response.json();
      if(!Array.isArray(report?.workspaces)||report.workspaces.length>8)return;
      if(typeof report.primary_backend==='string'&&
        /^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::[1-9][0-9]{0,4})?$/.test(report.primary_backend))
        primaryWorkspaceBackend=C.socketURL(report.primary_backend,location.origin);
      for(const row of report.workspaces){
        if(!row||typeof row.id!=='string'||!/^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/.test(row.id)||
            typeof row.name!=='string'||!row.name||Array.from(row.name).length>64||
            row.path!=='/__local-workspaces/'+row.id+'/ws'||typeof row.backend!=='string'||
            !/^ws:\/\/127\.0\.0\.1:[1-9][0-9]{0,4}\/ws$/.test(row.backend))continue;
        const id='local-workspace.'+row.id;
        if(hosts.has(id))continue;
        const relay=new URL(row.path,location.origin).toString();
        const host=new HostConnection(id,row.name,{relay,code:'',token:'',authMode:'manual'});
        host.localWorkspaceBackend=C.socketURL(row.backend,location.origin);
        hosts.set(id,host);
        connect(host);
      }
      renderTree();renderHosts();
    }catch{} // Older frontends keep the existing connection list.
    finally{if(localWorkspacePreference)switchHost(hosts.has(localWorkspacePreference)?localWorkspacePreference:'local');}
  }
  function bootstrap(){
    try{const rows=JSON.parse(read(sessionStorage,'sma.workspace.managed.pending')||'[]');if(Array.isArray(rows))for(const row of rows)if(Array.isArray(row)&&typeof row[0]==='string'&&row[1]?.schema===1)managedPending.set(row[0],row[1]);}catch{}
    loadRelayAccounts();
    if(!explicitToken){
      const established={relay:read(localStorage,'sma.workspace.relay'),code:read(localStorage,'sma.workspace.code')};
      const target=endpoint(homeConfig),bound=[sessionStorage,localStorage].some(storage=>read(storage,'sma.workspace.token.target')===target);
      homeConfig.token=bound||endpoint(established)===target?boundToken('local',homeConfig):'';config.token=homeConfig.token;
    }
    else save(sessionStorage,'sma.workspace.token.target',endpoint(homeConfig));
    const home=new HostConnection('local',homeConfig.code?'当前连接':'本机',homeConfig);hosts.set(home.id,home);
    for(const saved of savedHosts)hosts.set(saved.id,new HostConnection(saved.id,saved.name,{relay:saved.relay,code:saved.code,token:saved.authMode==='account'?'':boundToken(saved.id,saved),authMode:saved.authMode}));
    const selected=restoredUI?.selectedHost||read(sessionStorage,'sma.workspace.activeHost');selectedHost=hosts.has(selected)?selected:'local';
    if(hasLocalWorkspaceCatalog()&&/^local-workspace\.[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/.test(selected))localWorkspacePreference=selected;
    if(restoredUI){
      let restoredHost='';try{restoredHost=JSON.parse(restoredUI.active)?.[0]||'';}catch{}
      restoreWithoutFocus=!restoredUI.active||!!localWorkspacePreference&&restoredHost!==selected;
    }
    for(const host of hosts.values())connect(host);for(const account of relayAccounts.values())connectAccountDirectory(account);refreshDirectories();renderTree();updateFooter();
    void addLocalWorkspaces();
    if(!tokenlessLocal(config)&&!config.token&&!config.code)setTimeout(()=>{if(!userConnectedOnce)showRelayProfiles();},1500);
  }
  function waitForNativeConnections(){
    return new Promise(resolve=>{
      const finish=()=>{
        clearTimeout(timer);removeEventListener('pywebviewready',finish);
        const api=window.pywebview?.api;
        resolve(typeof api?.workspace_connections_load==='function'&&typeof api.workspace_connections_update==='function'?api:null);
      };
      const timer=setTimeout(finish,2500);
      if(window.pywebview?.api)finish();
      else addEventListener('pywebviewready',finish,{once:true});
    });
  }
  async function loadNativeConnections(api){
    const timeout=new Error('native connection storage unavailable');
    async function bounded(operation){
      let timer;
      try{return await Promise.race([operation(),new Promise((_,reject)=>{timer=setTimeout(()=>reject(timeout),3500);})]);}
      finally{clearTimeout(timer);}
    }
    try{
      let data=await bounded(()=>api.workspace_connections_load());
      if(data?.ok!==true||window.pywebview?.api!==api)throw timeout;
      if(data.initialized===false){
        const primary=new Set([homeConfig.token,read(localStorage,'sma.workspace.token'),read(sessionStorage,'sma.workspace.token')]);
        const nonPrimary=token=>token&&!primary.has(token)?token:'';
        const workspaces=savedHosts.map(entry=>{
          const key=hostTokenKey(entry.id);
          const remembered=entry.authMode==='manual'&&read(localStorage,key+'.target')===endpoint(entry)?read(localStorage,key):'';
          return nativeConnectionRecord(entry,nonPrimary(remembered));
        });
        const profiles=relayProfiles.map(entry=>nativeConnectionRecord(entry,nonPrimary(readProfileToken(localStorage,entry))));
        const seeded=await bounded(()=>api.workspace_connections_update({seed:{workspaces,profiles}}));
        if(seeded?.ok!==true||window.pywebview?.api!==api)throw timeout;
        data=await bounded(()=>api.workspace_connections_load());
      }
      if(data?.ok!==true||data.initialized!==true||window.pywebview?.api!==api||
        !Array.isArray(data.workspaces)||!Array.isArray(data.profiles))throw timeout;
      const workspaces=workspaceRecords(data.workspaces),profiles=relayProfileRecords(data.profiles);
      if(workspaces.length!==data.workspaces.length||profiles.length!==data.profiles.length)throw timeout;
      nativeRemembered.clear();
      for(const entry of data.workspaces)rememberNativeConnection('workspace',entry);
      for(const entry of data.profiles)rememberNativeConnection('profile',entry);
      savedHosts=workspaces;relayProfiles=profiles;nativeConnections=api;
      // The old origin cache can still restore labels when running older assets.
      save(localStorage,'sma.workspace.hosts',JSON.stringify(savedHosts));
      save(localStorage,'sma.workspace.relay-profiles',JSON.stringify(relayProfiles));
    }catch{notice('暂时无法读取本机连接设置，继续使用当前页面的连接。');}
  }
  function startWorkspace(){bootstrap();window.NativeUpdates?.uiReady();}
  const nativeWindow=params.has('native_window')&&['http:','https:'].includes(location.protocol)&&
    ['127.0.0.1','localhost','[::1]'].includes(location.hostname);
  if(nativeWindow)void (async()=>{
    const api=await waitForNativeConnections();
    if(api)await loadNativeConnections(api);
    startWorkspace();
  })();
  else startWorkspace();
})();
