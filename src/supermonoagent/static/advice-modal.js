'use strict';
(function(root){
  const doc=root.document;
  if(!doc)return;

  const styles=`
.sma-auto-advice-bar{flex:none;display:flex;align-items:center;gap:8px;padding:5px 12px;background:#162030;border-bottom:1px solid #2b3f5c;color:#e4eefb;font-size:12px;min-height:32px;box-sizing:border-box}
.sma-auto-advice-bar[hidden]{display:none}
.sma-auto-advice-bar[data-state=loading]{background:#141d2c;border-bottom-color:#35527d}
.sma-auto-advice-badge{flex:none;display:inline-flex;align-items:center;gap:4px;padding:1px 7px;border-radius:10px;background:#243856;color:#9ec5fe;font-size:11px;font-weight:650;white-space:nowrap}
.sma-auto-advice-bar[data-state=loading] .sma-auto-advice-badge{background:#1f334f;color:#b8d7ff}
.sma-auto-advice-summary{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#dce8f7}
.sma-auto-advice-summary strong{color:#fff;font-weight:620;margin-right:6px}
.sma-auto-advice-actions{flex:none;display:flex;align-items:center;gap:5px}
.sma-auto-advice-actions button{min-height:23px;padding:2px 8px;border-radius:6px;border:1px solid #3f587c;background:#22324a;color:#e7f0ff;font-size:11px;white-space:nowrap}
.sma-auto-advice-actions button:hover:enabled{background:#2d4363;border-color:#6185b8}
.sma-auto-advice-actions .is-primary{background:#d8eadf;color:#11261a;border-color:#b5d6c1;font-weight:600}
.sma-auto-advice-actions .is-primary:hover:enabled{background:#c5e1d0}
.sma-auto-advice-actions .is-close{min-width:24px;padding:0 6px;border-color:transparent;background:transparent;color:#94a7c2}
.sma-auto-advice-actions .is-close:hover{background:#ffffff14;color:#fff}
#rail-advice-modal[data-has-advice=true]{color:#9ec5fe}
#rail-advice-modal[data-has-advice=true]::after{content:"";position:absolute;top:4px;right:4px;width:6px;height:6px;border-radius:50%;background:#5edc8b;box-shadow:0 0 0 1.5px var(--sidebar,#171c24)}
.cockpit-advice-backdrop{position:fixed;inset:0;z-index:95;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(6,10,18,.72);backdrop-filter:blur(3px)}
.cockpit-advice-backdrop[hidden]{display:none}
.cockpit-advice-dialog{width:min(760px,94vw);max-height:88vh;display:flex;flex-direction:column;background:#161d27;color:#e7eef7;border:1px solid #3c4f69;border-radius:12px;box-shadow:0 24px 64px rgba(0,0,0,.65);overflow:hidden}
.cockpit-advice-head{flex:none;display:flex;align-items:center;justify-content:space-between;gap:10px;padding:12px 16px;background:#1b2432;border-bottom:1px solid #314157;flex-wrap:wrap}
.cockpit-advice-head-title{min-width:0;flex:1}
.cockpit-advice-head-title h3{margin:0;font-size:15px;font-weight:650;color:#eef4ff}
.cockpit-advice-head-title p{margin:2px 0 0;font-size:11px;color:#9eb0c9;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cockpit-advice-head-tools{display:flex;align-items:center;gap:6px;flex:none}
.cockpit-advice-head-tools select,.cockpit-advice-head-tools button{border:1px solid #3e526e;border-radius:7px;background:#222e40;color:#e7eef7;font-size:12px;min-height:29px;padding:3px 9px}
.cockpit-advice-head-tools button:hover:enabled{background:#2d3e57;border-color:#5f83b5}
.cockpit-advice-close{min-width:30px;font-size:16px;line-height:1;padding:0 7px}
.cockpit-advice-status-wrap{flex:none;padding:8px 16px 0}
.cockpit-advice-status-box{padding:6px 10px;border:1px solid #304159;border-radius:8px;background:#101620;height:4.9em;min-height:4.9em;max-height:4.9em;overflow-y:auto;scroll-behavior:smooth}
.cockpit-advice-status-box[data-state=loading]{border-color:#4b74b8;background:#111a2b}
.cockpit-advice-status-box[data-state=ok]{border-color:#2f6348}
.cockpit-advice-status-box[data-state=err]{border-color:#8a434d;background:#241619}
.cockpit-advice-status-log{display:flex;flex-direction:column;gap:2px;font-size:11px;line-height:1.45;color:#b8c7dc}
.cockpit-advice-status-line{display:flex;align-items:flex-start;gap:6px;overflow-wrap:anywhere}
.cockpit-advice-status-line.is-active{color:#dbeafe;font-weight:500}
.cockpit-advice-status-line.is-ok{color:#9be7b9}
.cockpit-advice-status-line.is-err{color:#fca5a5}
.cockpit-advice-dot{flex:none;width:6px;height:6px;margin-top:5px;border-radius:50%;background:#60a5fa}
@keyframes cockpit-advice-pulse{50%{opacity:.25}}
.cockpit-advice-status-box[data-state=loading] .cockpit-advice-status-line:last-child .cockpit-advice-dot{background:#5edc8b;animation:cockpit-advice-pulse .9s ease-in-out infinite}
.cockpit-advice-status-line.is-ok .cockpit-advice-dot{background:#5edc8b}
.cockpit-advice-status-line.is-err .cockpit-advice-dot{background:#f87171}
.cockpit-advice-body{flex:1;min-height:0;overflow-y:auto;padding:10px 16px 14px;display:grid;gap:10px;align-content:start}
.cockpit-advice-card{border:1px solid #2e3d52;border-radius:9px;background:#1b2431;padding:9px 11px;display:grid;gap:6px}
.cockpit-advice-card label{font-size:11px;color:#9eb0c9;font-weight:600}
.cockpit-advice-title-row{display:flex;align-items:center;gap:8px}
.cockpit-advice-title-row input{flex:1;min-width:0;padding:6px 9px;border:1px solid #3a4c66;border-radius:6px;background:#111720;color:#eef4ff;font-size:13px}
.cockpit-advice-title-row button{flex:none;min-height:31px;padding:4px 12px;border:1px solid #4a689c;border-radius:6px;background:#263b5e;color:#e6f0ff;font-size:12px;font-weight:600}
.cockpit-advice-title-row button:hover:enabled{background:#314d7b}
.cockpit-advice-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
@media (max-width:620px){.cockpit-advice-grid{grid-template-columns:1fr}}
.cockpit-advice-kv{border:1px solid #2c3a4e;border-radius:8px;background:#151d28;padding:7px 9px;display:grid;gap:3px}
.cockpit-advice-kv.is-wide{grid-column:1/-1}
.cockpit-advice-kv.is-discussion{border-color:#445a82;background:#1a2436}
.cockpit-advice-kv.is-native{border-color:#3a5f58;background:#152524}
.cockpit-advice-kv strong{font-size:11px;color:#9ec5fe;font-weight:600}
.cockpit-advice-kv.is-native strong{color:#8be4c7}
.cockpit-advice-kv p{margin:0;font-size:12px;line-height:1.5;color:#e8eff9;white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}
.cockpit-advice-research summary{cursor:pointer;font-size:12px;font-weight:600;color:#b8d7ff}
.cockpit-advice-list{margin:6px 0 0;padding-left:18px;display:grid;gap:5px;font-size:12px;line-height:1.45;color:#dce8f7}
.cockpit-advice-list li{overflow-wrap:anywhere;user-select:text}
.cockpit-advice-list strong{color:#f3f7ff}
.cockpit-advice-list a{color:#8cc2ff;text-decoration:underline}
.cockpit-advice-graph summary{cursor:pointer;font-size:12px;font-weight:600;color:#9be7b9}
.cockpit-advice-charter{border:1px solid #4e7d63;background:linear-gradient(180deg,#162620 0%,#141f24 100%);box-shadow:inset 0 1px 0 rgba(155,231,185,.12)}
.cockpit-advice-charter-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.cockpit-advice-charter-head label{font-size:12px;color:#b7f4cf;font-weight:700}
.cockpit-advice-charter-badge{font-size:11px;padding:1px 8px;border-radius:10px;background:#203f32;color:#9be7b9;border:1px solid #356951;white-space:nowrap}
.cockpit-advice-charter-badge[data-set=false]{background:#222c3c;color:#9eb0c9;border-color:#35465e}
.cockpit-advice-charter-input{width:100%;min-height:78px;max-height:22vh;resize:vertical;padding:7px 9px;border:1px solid #3b6351;border-radius:7px;background:#0e1619;color:#eef8f2;font:12.5px/1.5 inherit;box-sizing:border-box}
.cockpit-advice-charter-input:focus{outline:none;border-color:#68c493}
.cockpit-advice-charter-actions{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.cockpit-advice-charter-hint{font-size:11px;color:#95b5a5;margin:0}
.cockpit-advice-charter-btns{display:flex;align-items:center;gap:6px;flex:none}
.cockpit-advice-charter-btns button{min-height:28px;padding:3px 11px;border:1px solid #3e755c;border-radius:6px;background:#1d3b2e;color:#d8f5e5;font-size:11.5px;font-weight:600}
.cockpit-advice-charter-btns button:hover:enabled{background:#254c3b}
.cockpit-advice-charter-btns .is-primary{background:#9be7b9;color:#0e2418;border-color:#7cd9a2}
.cockpit-advice-charter-btns .is-primary:hover:enabled{background:#82dfa8}
.cockpit-advice-graph-meta{margin:4px 0 0;font-size:11px;color:#9eb8d6}
.cockpit-advice-graph-list{margin:6px 0 0;padding-left:16px;display:grid;gap:4px;font-size:11.5px;line-height:1.45;color:#d8e6f7}
.cockpit-advice-graph-list li.is-ok{color:#a8ecc2}
.cockpit-advice-graph-list li.is-rej{color:#fca5a5}
.cockpit-advice-graph-list li.is-blk{color:#fcd34d}
.cockpit-advice-graph-list li.is-rsi{color:#c4b5fd}
.cockpit-advice-prompt-box{display:grid;gap:5px}
.cockpit-advice-prompt-box label{font-size:12px;color:#b6c6dc;font-weight:600}
.cockpit-advice-prompt-box textarea{width:100%;min-height:120px;max-height:30vh;resize:vertical;padding:8px 10px;border:1px solid #3d506b;border-radius:8px;background:#101620;color:#eef4ff;font:13px/1.55 inherit;box-sizing:border-box}
.cockpit-advice-foot{flex:none;display:flex;align-items:center;justify-content:flex-end;gap:8px;padding:10px 16px;background:#1b2432;border-top:1px solid #314157;flex-wrap:wrap}
.cockpit-advice-foot button{min-height:33px;padding:5px 14px;border-radius:7px;border:1px solid #485e7e;background:#243349;color:#e8f0ff;font-size:12px;font-weight:600}
.cockpit-advice-foot button:hover:enabled{background:#2f4463}
.cockpit-advice-foot .cockpit-advice-send{background:#d8eadf;color:#11261a;border-color:#b5d6c1}
.cockpit-advice-foot .cockpit-advice-send:hover:enabled{background:#c5e1d0}
.cockpit-advice-foot button:disabled,.cockpit-advice-head-tools button:disabled,.cockpit-advice-title-row button:disabled{opacity:.55}
`;

  function node(tag,text,cls){
    const el=doc.createElement(tag);
    if(cls)el.className=cls;
    if(text!==undefined)el.textContent=text;
    return el;
  }
  function button(text,onClick,cls=''){
    const el=node('button',text,cls||undefined);
    el.type='button';
    el.addEventListener('click',onClick);
    return el;
  }
  function sanitizeText(raw,budget){
    let text=String(raw||'').replace(/[\x00-\x08\x0b-\x1f\x7f\r]/g,'\n').trim();
    if(budget>0&&text.length>budget)text=text.slice(-budget);
    text=text.replace(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g,'').trim();
    return text;
  }
  function hashText(value){
    let h1=0x811c9dc5,h2=0x01000193;
    for(let i=0;i<value.length;i++){
      const c=value.charCodeAt(i);
      h1=Math.imul(h1^c,0x01000193)>>>0;
      h2=Math.imul(h2^(c+(i&255)),0x85ebca6b)>>>0;
    }
    return h1.toString(16).padStart(8,'0')+h2.toString(16).padStart(8,'0');
  }
  function normalizeScreen(text){
    return String(text||'').replace(/\b\d+(?:\.\d+)?s\b/g,'').replace(/[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏✻✽✶✢]/g,'').replace(/[ \t]+/g,' ').trim();
  }
  function extractBufferTail(term,maxLines=90){
    try{
      const buf=term?.buffer?.active;
      if(!buf)return '';
      const total=buf.length||0;
      const start=Math.max(0,total-maxLines);
      const lines=[];
      for(let i=start;i<total;i++){
        const line=buf.getLine(i)?.translateToString(true)||'';
        if(line.trim()||lines.length)lines.push(line);
      }
      return lines.join('\n').trim();
    }catch{return '';}
  }
  function readStore(getter,key){try{return getter()?.getItem?.(key)||'';}catch{return '';}}

  function resolveRelayAdviceEndpoint(item){
    const ws=root.smaWorkspace;
    let relayOrigin='',token='',room=String(item?.room||'').trim();
    const baseOrigin=/^https?:\/\//i.test(String(root.location?.origin||''))?root.location.origin:'https://127.0.0.1';
    if(ws?.connections){
      const preferredHost=ws.connections.get?.(item?.hostId);
      if(!room&&preferredHost){
        room=String(preferredHost.config?.code||preferredHost.identity?.room||preferredHost.daemonInfo?.relays?.[0]?.code||preferredHost.identity?.machine||'').trim();
      }
      const ordered=preferredHost?[preferredHost,...ws.connections.values()]:[...ws.connections.values()];
      for(const host of ordered){
        if(!host?.config?.relay||!host?.config?.token)continue;
        try{
          const u=new URL(host.config.relay,baseOrigin);
          if(!['localhost','127.0.0.1','[::1]','::1'].includes(u.hostname)){
            relayOrigin=(u.protocol==='ws:'?'http:':'https:')+'//'+u.host;
            token=host.config.token;
            if(!room&&host===preferredHost)room=String(host.config.code||host.identity?.room||'').trim();
            break;
          }
        }catch{}
      }
    }
    if(!relayOrigin){
      const def=doc.getElementById('default-relay')?.value||'';
      if(def){
        try{
          const u=new URL(def,baseOrigin);
          relayOrigin=(u.protocol==='ws:'?'http:':'https:')+'//'+u.host;
        }catch{}
      }
    }
    if(!token){
      token=readStore(()=>root.sessionStorage,'sma.workspace.token')||readStore(()=>root.localStorage,'sma.workspace.token');
    }
    if(!token){
      try{
        const profiles=JSON.parse(readStore(()=>root.localStorage,'sma.workspace.relay-profiles')||'[]');
        for(const p of profiles){
          const t=readStore(()=>root.sessionStorage,'sma.workspace.profile-token.'+p.id)||readStore(()=>root.localStorage,'sma.workspace.profile-token.'+p.id);
          if(t){token=t;break;}
        }
      }catch{}
    }
    if(!relayOrigin||!token)return null;
    return {
      base:relayOrigin+'/advice/api/v1',
      url:relayOrigin+'/advice/api/v1/suggest',
      autoUrl:relayOrigin+'/advice/api/v1/auto-trigger',
      latestUrl:relayOrigin+'/advice/api/v1/latest',
      feedbackUrl:relayOrigin+'/advice/api/v1/feedback',
      anchorUrl:relayOrigin+'/advice/api/v1/anchor',
      token,
      room:room||'desktop-local',
    };
  }

  function install(){
    if(!doc.getElementById('sma-advice-modal-styles')&&doc.head){
      const styleEl=doc.createElement('style');
      styleEl.id='sma-advice-modal-styles';
      styleEl.textContent=styles;
      doc.head.append(styleEl);
    }
    const PROVIDER_KEY='sma.desktop.advice.provider.v1';
    const IDLE_TRIGGER_MS=12000;
    const STAGE_DONE_MS=2500;
    const cache=new Map();       // sid -> {cKey,text,suggestedTitle,provider,raw,updatedAt}
    const graphCache=new Map();  // sid -> compact reasoning graph (incl. charter)
    const busySids=new Set();    // sid actively generating via modal
    const pendingSids=new Set(); // sid generating in relay background
    const errors=new Map();
    const idleTimers=new Map();
    const pollTimers=new Map();
    const lastAutoKey=new Map(); // sid -> last cKey auto-triggered
    const dismissedKey=new Map();// sid -> dismissed signature
    let modal=null,modalSid='',progressTimer=null,startedAt=0;

    const ws=()=>root.smaWorkspace;
    const feed=()=>root.smaWorkspace?.cockpitFeed;

    function getTargetItem(sid){
      const list=feed()?.liveWindows?.()||[];
      let item=list.find(r=>r.sid===sid)||null;
      const pane=ws()?.panes?.get?.(sid);
      const liveTail=pane?.term?extractBufferTail(pane.term):'';
      if(item){
        if(liveTail&&(!item.screenText||liveTail.length>=item.screenText.length)){
          item={...item,screenText:liveTail};
        }
        return item;
      }
      if(!pane)return null;
      return {
        sid,
        hostId:pane.host?.id||'',
        hostName:pane.host?.name||'',
        machine:pane.host?.identity?.machine||pane.host?.name||'',
        room:pane.host?.config?.code||'',
        windowId:pane.raw,
        sessionId:pane.raw,
        window:pane.title?.textContent||sid,
        agent:'',
        screenText:liveTail,
      };
    }

    function normalizeRecord(sid,data,cKey=''){
      const nextPrompt=data.next_prompt||data.recommended_prompt||'';
      if(!nextPrompt)return null;
      const suggestedTitle=data.suggested_title||(Array.isArray(data.title_suggestions)?data.title_suggestions[0]:'')||'';
      const label='中继3智能体 · '+(data.provider_label||data.provider||data.provider_used||'Kimi 编程模型')+(data.model||data.model_used?' / '+(data.model||data.model_used):'');
      return {cKey:cKey||String(data.updated_at||''),text:nextPrompt,suggestedTitle,provider:label,raw:data,updatedAt:Date.now()};
    }

    // ---- Compact non-occluding Auto-Advice Bar (visible on opening a window) ----
    let bar=null;
    function ensureBar(){
      if(bar)return bar;
      const stageShell=doc.getElementById('workspace-stage-shell');
      if(!stageShell?.parentElement)return null;
      const el=node('div',undefined,'sma-auto-advice-bar');
      el.id='sma-auto-advice-bar';
      el.hidden=true;
      el.setAttribute('role','region');
      el.setAttribute('aria-label','窗口自动智能建议');
      const badge=node('span','✦ 智能建议','sma-auto-advice-badge');
      const summary=node('div',undefined,'sma-auto-advice-summary');
      const actions=node('div',undefined,'sma-auto-advice-actions');
      const detailBtn=button('查看详情',()=>{const sid=ws()?.activeSession;if(sid)void openModal(sid,{force:false});});
      const fillBtn=button('填入',()=>{
        const sid=ws()?.activeSession;
        const entry=sid?cache.get(sid):null;
        if(entry?.text)fillPromptIntoComposer(sid,entry.text,false);
      },'is-primary');
      const regenBtn=button('重新生成',()=>{const sid=ws()?.activeSession;if(sid)void openModal(sid,{force:true});});
      const closeBtn=button('×',()=>{
        const sid=ws()?.activeSession;
        if(sid){
          const entry=cache.get(sid);
          dismissedKey.set(sid,entry?(entry.raw?.updated_at||entry.text.slice(0,48)):'pending');
        }
        el.hidden=true;
        feed()?.fit?.();
      },'is-close');
      closeBtn.setAttribute('aria-label','暂时收起建议条');
      actions.append(detailBtn,fillBtn,regenBtn,closeBtn);
      el.append(badge,summary,actions);
      stageShell.parentElement.insertBefore(el,stageShell);
      bar={el,badge,summary,detailBtn,fillBtn,regenBtn,closeBtn};
      return bar;
    }

    function updateRailIndicator(sid){
      const railBtn=doc.getElementById('rail-advice-modal');
      if(!railBtn)return;
      const has=Boolean(sid&&cache.get(sid)?.text);
      railBtn.dataset.hasAdvice=has?'true':'false';
    }

    function renderAutoBar(sid){
      const activeSid=ws()?.activeSession||'';
      if(sid&&sid!==activeSid)return;
      updateRailIndicator(activeSid);
      const b=ensureBar();
      if(!b)return;
      if(!activeSid){b.el.hidden=true;return;}
      const entry=cache.get(activeSid);
      const isPending=pendingSids.has(activeSid)||busySids.has(activeSid);
      const sig=entry?(entry.raw?.updated_at||entry.text.slice(0,48)):(isPending?'pending':'');
      if(!sig||dismissedKey.get(activeSid)===sig){
        const wasVisible=!b.el.hidden;
        b.el.hidden=true;
        if(wasVisible)feed()?.fit?.();
        return;
      }
      const wasHidden=b.el.hidden;
      b.summary.replaceChildren();
      if(entry?.text){
        b.el.dataset.state='ready';
        const hasNative=Array.isArray(entry.raw?.native_agent_suggestions)&&entry.raw.native_agent_suggestions.length>0;
        b.badge.textContent=hasNative?'✦ 综合建议':'✦ 智能建议';
        const titleTag=entry.suggestedTitle||entry.raw?.goal||'';
        if(titleTag)b.summary.append(node('strong',titleTag));
        const oneLine=entry.text.replace(/\s+/g,' ').trim();
        b.summary.append(doc.createTextNode(oneLine));
        b.summary.title=entry.text;
        b.fillBtn.hidden=false;
        b.detailBtn.textContent='查看详情';
        b.regenBtn.hidden=false;
      }else if(isPending){
        b.el.dataset.state='loading';
        b.badge.textContent='✦ 自动分析中';
        b.summary.append(doc.createTextNode('正在后台阅读本窗口历史并运行 3 智能体综合建议…'));
        b.summary.title='';
        b.fillBtn.hidden=true;
        b.detailBtn.textContent='查看进度';
        b.regenBtn.hidden=true;
      }
      b.el.hidden=false;
      if(wasHidden)feed()?.fit?.();
    }

    function fillPromptIntoComposer(targetSid,cleanText,autoSend){
      const clean=sanitizeText(cleanText,16000);
      if(!clean)return false;
      feed()?.openLiveWindow?.(targetSid);
      const composerApi=root.SuperMonoTerminalComposer;
      let filled=false;
      try{
        if(typeof composerApi?.fillPromptAndExpand==='function'){
          filled=Boolean(composerApi.fillPromptAndExpand(clean));
        }else{
          const inputBox=doc.getElementById('terminal-composer-text');
          const expandBtn=doc.getElementById('terminal-composer-expand');
          if(inputBox){
            inputBox.value=clean;
            inputBox.dispatchEvent?.(new Event('input',{bubbles:true}));
            if(expandBtn&&typeof expandBtn.click==='function')expandBtn.click();
            filled=true;
          }
        }
      }catch{}
      if(autoSend&&filled&&typeof composerApi?.submit==='function'){
        setTimeout(()=>{try{composerApi.submit();}catch{}},80);
      }
      return filled;
    }

    // ---- Background Relay Latest Fetch + Auto-Trigger ----
    async function fetchLatestFromRelay(sid){
      const item=getTargetItem(sid);
      if(!item)return {advice:null,pending:false};
      const relayCfg=resolveRelayAdviceEndpoint(item);
      if(!relayCfg||typeof root.fetch!=='function')return {advice:null,pending:false};
      const wid=item.windowId||item.sessionId||sid;
      try{
        const url=relayCfg.latestUrl+'?room='+encodeURIComponent(relayCfg.room)+'&window_id='+encodeURIComponent(wid);
        const resp=await root.fetch(url,{
          method:'GET',
          headers:{'Authorization':'Bearer '+relayCfg.token,'Accept':'application/json'},
        });
        if(!resp.ok)return {advice:null,pending:false};
        const data=await resp.json().catch(()=>({}));
        const pending=Boolean(data?.pending);
        if(pending)pendingSids.add(sid);else pendingSids.delete(sid);
        if(data?.graph&&typeof data.graph==='object')graphCache.set(sid,data.graph);
        const rec=data?.advice?normalizeRecord(sid,data.advice):null;
        if(rec){
          cache.set(sid,rec);
          if(rec.raw?.reasoning_graph)graphCache.set(sid,rec.raw.reasoning_graph);
          errors.delete(sid);
        }
        renderAutoBar(sid);
        if(modal&&!modal.backdrop.hidden&&modalSid===sid)renderModal(sid);
        return {advice:rec,pending};
      }catch{
        return {advice:null,pending:false};
      }
    }

    function stopPolling(sid){
      const t=pollTimers.get(sid);
      if(t){clearInterval(t);pollTimers.delete(sid);}
    }

    function startPollingLatest(sid){
      if(pollTimers.has(sid))return;
      let attempts=0;
      const timer=setInterval(async()=>{
        attempts++;
        if(attempts>28){stopPolling(sid);pendingSids.delete(sid);renderAutoBar(sid);return;}
        const {advice,pending}=await fetchLatestFromRelay(sid);
        if(!pending||advice){
          if(!pending)stopPolling(sid);
          renderAutoBar(sid);
          if(modal&&!modal.backdrop.hidden&&modalSid===sid)renderModal(sid);
        }
      },3500);
      pollTimers.set(sid,timer);
    }

    async function triggerAutoAdvice(sid,{force=false}={}){
      if(!sid||busySids.has(sid)||pendingSids.has(sid))return;
      const item=getTargetItem(sid);
      if(!item)return;
      const relayCfg=resolveRelayAdviceEndpoint(item);
      if(!relayCfg||typeof root.fetch!=='function')return;
      const norm=normalizeScreen(item.screenText);
      const turns=typeof feed()?.collectLiveDialogue==='function'?await feed().collectLiveDialogue(sid,10):[];
      if(!turns.length&&norm.length<20)return;
      const cKey=hashText(norm.slice(-1200)+'|'+turns.map(t=>t.role+':'+(t.source_key||t.content.slice(0,40))).join(';'));
      if(!force&&lastAutoKey.get(sid)===cKey&&cache.get(sid)?.text)return;
      lastAutoKey.set(sid,cKey);
      const chosenProvider=readStore(()=>root.localStorage,PROVIDER_KEY)||'auto';
      try{
        const resp=await root.fetch(relayCfg.autoUrl,{
          method:'POST',
          headers:{'Authorization':'Bearer '+relayCfg.token,'Content-Type':'application/json','Accept':'application/json'},
          body:JSON.stringify({
            room:relayCfg.room,
            window_id:item.windowId||item.sessionId||sid,
            session_id:item.sessionId||'',
            window_title:item.window||'',
            agent:item.agent||'',
            provider:chosenProvider,
            mode:'multi_agent',
            max_turns:10,
            turns,
            last_output:sanitizeText(item.screenText,3600),
            force:!!force,
          }),
        });
        const data=await resp.json().catch(()=>({}));
        if(resp.status===200&&data?.ok&&data.next_prompt){
          const rec=normalizeRecord(sid,data,cKey);
          if(rec)cache.set(sid,rec);
          pendingSids.delete(sid);
          renderAutoBar(sid);
        }else if((resp.status===202||data?.status==='queued'||data?.status==='pending')&&data?.ok){
          pendingSids.add(sid);
          renderAutoBar(sid);
          startPollingLatest(sid);
        }
      }catch{}
    }

    function scheduleAutoTrigger(sid,delayMs){
      if(!sid)return;
      const prev=idleTimers.get(sid);
      if(prev)clearTimeout(prev);
      idleTimers.set(sid,setTimeout(()=>{
        idleTimers.delete(sid);
        void triggerAutoAdvice(sid,{force:false});
      },delayMs));
    }

    async function onActiveWindowChanged(sid){
      renderAutoBar(sid);
      if(!sid)return;
      const {advice,pending}=await fetchLatestFromRelay(sid);
      if(pending){
        startPollingLatest(sid);
        return;
      }
      if(!advice){
        // Default: every window auto-generates advice once content settles
        scheduleAutoTrigger(sid,1500);
      }
    }

    // ---- Full 3-Agent Independent Modal ----
    function stopProgress(){clearInterval(progressTimer);progressTimer=null;}
    function setLines(lines,state='idle'){
      if(!modal)return;
      modal.statusBox.dataset.state=state;
      modal.statusLog.replaceChildren();
      for(const item of lines){
        const text=typeof item==='string'?item:item.text;
        const cls=typeof item==='string'?'':(item.cls||'');
        const row=node('div',undefined,'cockpit-advice-status-line'+(cls?' '+cls:''));
        const dot=doc.createElement('i');dot.className='cockpit-advice-dot';dot.setAttribute('aria-hidden','true');
        row.append(dot,node('span',text));
        modal.statusLog.append(row);
      }
      modal.statusBox.scrollTop=modal.statusBox.scrollHeight;
    }
    function appendLine(text,cls='',state=null){
      if(!modal)return;
      if(state)modal.statusBox.dataset.state=state;
      const row=node('div',undefined,'cockpit-advice-status-line'+(cls?' '+cls:''));
      const dot=doc.createElement('i');dot.className='cockpit-advice-dot';dot.setAttribute('aria-hidden','true');
      row.append(dot,node('span',text));
      modal.statusLog.append(row);
      modal.statusBox.scrollTop=modal.statusBox.scrollHeight;
    }
    function startProgress(windowLabel,providerLabel){
      stopProgress();
      startedAt=Date.now();
      const stages=[
        {at:0,text:'[准备] 正在采集「'+windowLabel+'」纯文本历史、过程记录与原智能体建议…'},
        {at:2,text:'[中继] 已发往中继协调器（'+providerLabel+'），启动 3 智能体协作…'},
        {at:4,text:'[1号·对话梳理] 正在剥离代码，提炼核心目标、进展与卡点…'},
        {at:7,text:'[2号·Idea与论文] 正在提取检索词并实时查询 arXiv 论文…'},
        {at:12,text:'[2号·Idea与论文] 正在筛选高相关论文并构思可落地新 Idea…'},
        {at:18,text:'[3号·讨论决策] 正在综合原编程智能体建议与三方讨论，收敛最优方案…'},
        {at:25,text:'[3号·讨论决策] 正在生成最优窗口名与可执行下一步指令…'},
        {at:34,text:'[协作中] 正在完成最终结构化校验（异常时自动切换备用模型）…'},
      ];
      let idx=1;
      setLines([{text:stages[0].text,cls:'is-active'}],'loading');
      progressTimer=setInterval(()=>{
        if(!modal||modal.backdrop.hidden){stopProgress();return;}
        const sec=Math.max(1,Math.floor((Date.now()-startedAt)/1000));
        while(idx<stages.length&&sec>=stages[idx].at){
          const prev=modal.statusLog.lastElementChild;
          if(prev)prev.classList.remove('is-active');
          appendLine(stages[idx].text,'is-active','loading');
          idx++;
        }
        const last=modal.statusLog.lastElementChild?.querySelector('span');
        if(last){
          const base=stages[Math.max(0,idx-1)].text;
          last.textContent=base+'（已耗时 '+sec+'s'+'.'.repeat((sec%3)+1)+'）';
          modal.statusBox.scrollTop=modal.statusBox.scrollHeight;
        }
      },1000);
    }

    function closeModal(){
      stopProgress();
      if(modal)modal.backdrop.hidden=true;
      modalSid='';
    }

    function reportFeedback(sid,action,finalPrompt=''){
      const item=getTargetItem(sid);
      const relayCfg=item?resolveRelayAdviceEndpoint(item):null;
      if(!relayCfg||typeof root.fetch!=='function')return;
      const cached=cache.get(sid);
      const raw=cached?.raw||{};
      void root.fetch(relayCfg.feedbackUrl,{
        method:'POST',
        headers:{'Authorization':'Bearer '+relayCfg.token,'Content-Type':'application/json','Accept':'application/json'},
        body:JSON.stringify({
          room:relayCfg.room,
          window_id:item.windowId||item.sessionId||sid,
          advice_id:raw.advice_id||'',
          task_type:raw.rsi_meta?.task_type||raw.reasoning_graph?.task_type||'general',
          provider:raw.provider||'',
          model:raw.model||'',
          action,
          suggested_prompt:cached?.text||raw.next_prompt||'',
          final_prompt:finalPrompt||'',
          outcome_note:'desktop_modal',
        }),
      }).catch(()=>{});
    }

    function applyAdvice(autoSend){
      if(!modal||!modalSid)return;
      const clean=sanitizeText(modal.promptArea.value,16000);
      if(!clean){appendLine('下一步指令为空，请先编辑或重新生成。','is-err','err');return;}
      const targetSid=modalSid;
      const orig=sanitizeText(cache.get(targetSid)?.text||'',16000);
      const edited=Boolean(orig&&clean!==orig);
      const fbAction=autoSend?(edited?'edited_send':'accepted_send'):(edited?'edited_send':'filled');
      reportFeedback(targetSid,fbAction,clean);
      closeModal();
      fillPromptIntoComposer(targetSid,clean,autoSend);
    }

    function ensureModal(){
      if(modal)return modal;
      if(!doc.body?.append)return null;
      const backdrop=node('div',undefined,'cockpit-advice-backdrop');
      backdrop.id='cockpit-advice-modal';
      backdrop.hidden=true;
      const dialog=node('div',undefined,'cockpit-advice-dialog');
      dialog.setAttribute('role','dialog');
      dialog.setAttribute('aria-modal','true');
      dialog.setAttribute('aria-label','三智能体讨论与目标优化建议');

      const head=node('div',undefined,'cockpit-advice-head');
      const headTitle=node('div',undefined,'cockpit-advice-head-title');
      const h3=node('h3','三智能体讨论与目标优化建议');
      const targetSub=node('p','');
      headTitle.append(h3,targetSub);

      const headTools=node('div',undefined,'cockpit-advice-head-tools');
      const provSelect=doc.createElement('select');
      provSelect.setAttribute('aria-label','选择协调模型');
      for(const [val,lbl] of [['auto','自动（Kimi k3.1-pro 优先）'],['kimi','Kimi 编程模型（k3.1-pro 最强）'],['deepseek','DeepSeek'],['qwen','千问'],['gpt','GPT'],['glm','GLM']]){
        const opt=doc.createElement('option');opt.value=val;opt.textContent=lbl;provSelect.append(opt);
      }
      try{
        const saved=root.localStorage?.getItem(PROVIDER_KEY);
        if(saved&&[...provSelect.options].some(o=>o.value===saved))provSelect.value=saved;
      }catch{}
      const refreshBtn=button('重新生成',()=>{
        if(modalSid){
          if(cache.get(modalSid)?.text)reportFeedback(modalSid,'regenerated');
          void requestAdvice(modalSid,{provider:provSelect.value,force:true});
        }
      });
      const closeBtn=button('×',()=>closeModal(),'cockpit-advice-close');
      closeBtn.setAttribute('aria-label','关闭弹窗');
      headTools.append(provSelect,refreshBtn,closeBtn);
      head.append(headTitle,headTools);

      const statusWrap=node('div',undefined,'cockpit-advice-status-wrap');
      const statusBox=node('div',undefined,'cockpit-advice-status-box');
      statusBox.setAttribute('role','status');
      statusBox.setAttribute('aria-live','polite');
      statusBox.dataset.state='idle';
      const statusLog=node('div',undefined,'cockpit-advice-status-log');
      statusBox.append(statusLog);
      statusWrap.append(statusBox);

      const body=node('div',undefined,'cockpit-advice-body');

      // ---- #1 TOP PRIORITY CARD: Unified Core Goal & Acceptance Criteria for Advice Agents ----
      const charterCard=node('div',undefined,'cockpit-advice-card cockpit-advice-charter');
      const charterHead=node('div',undefined,'cockpit-advice-charter-head');
      const charterLbl=node('label','★ 核心目标与验收标准（最高优先级 · 建议智能体专用）');
      const charterBadge=node('span','默认：让成果更优质更好','cockpit-advice-charter-badge');
      charterBadge.dataset.set='false';
      charterHead.append(charterLbl,charterBadge);
      const charterInput=doc.createElement('textarea');
      charterInput.className='cockpit-advice-charter-input';
      charterInput.rows=4;
      charterInput.maxLength=1800;
      charterInput.setAttribute('aria-label','核心目标与验收标准（最高优先级）');
      charterInput.placeholder='未填时默认核心目标：让本窗口工作任务的成果变得更优质、更好。\n也可手动写明：\n核心目标：…\n验收标准：\n1. …（保存后除非人为修改，否则永久不变）';
      async function saveCharter(andRegenerate){
        if(!modalSid)return;
        const val=String(charterInput.value||'').trim();
        const item=getTargetItem(modalSid);
        const relayCfg=item?resolveRelayAdviceEndpoint(item):null;
        if(!relayCfg||typeof root.fetch!=='function'){
          appendLine('未检测到中继凭据，无法保存核心目标与验收标准。','is-err','err');return;
        }
        charterSaveBtn.disabled=true;
        charterSaveRegenBtn.disabled=true;
        try{
          const resp=await root.fetch(relayCfg.anchorUrl,{
            method:'POST',
            headers:{'Authorization':'Bearer '+relayCfg.token,'Content-Type':'application/json','Accept':'application/json'},
            body:JSON.stringify({room:relayCfg.room,window_id:item.windowId||item.sessionId||modalSid,charter:val,locked:true}),
          });
          const data=await resp.json().catch(()=>({}));
          if(!resp.ok||!data?.ok)throw Error(data?.error||('HTTP '+resp.status));
          if(data.graph){
            graphCache.set(modalSid,data.graph);
            const cached=cache.get(modalSid);
            if(cached?.raw)cached.raw.reasoning_graph=data.graph;
          }
          appendLine(val?'✓ 已保存本窗口【核心目标与验收标准】（最高优先级，除非人为修改否则保持不变）。':'✓ 已清空手动设定，恢复默认目标（让本窗口工作任务的成果变得更优质、更好）。','is-ok','ok');
          renderCharter(modalSid,true);
          if(andRegenerate){
            void requestAdvice(modalSid,{provider:provSelect.value,force:true});
          }
        }catch(err){
          appendLine('保存核心目标与验收标准失败：'+String(err?.message||err),'is-err','err');
        }finally{
          charterSaveBtn.disabled=false;
          charterSaveRegenBtn.disabled=false;
        }
      }
      const charterActions=node('div',undefined,'cockpit-advice-charter-actions');
      const charterHint=node('p','所有建议均服务于此设定；保存后除非人为修改否则不变，未填默认“让任务成果更优质、更好”。','cockpit-advice-charter-hint');
      const charterBtns=node('div',undefined,'cockpit-advice-charter-btns');
      const charterSaveBtn=button('保存最高优先级',()=>void saveCharter(false));
      const charterSaveRegenBtn=button('保存并按此生成',()=>void saveCharter(true),'is-primary');
      charterBtns.append(charterSaveBtn,charterSaveRegenBtn);
      charterActions.append(charterHint,charterBtns);
      charterCard.append(charterHead,charterInput,charterActions);

      const titleCard=node('div',undefined,'cockpit-advice-card');
      const titleLbl=node('label','建议窗口名称');
      const titleRow=node('div',undefined,'cockpit-advice-title-row');
      const titleInput=doc.createElement('input');
      titleInput.type='text';titleInput.maxLength=40;titleInput.placeholder='由 3 智能体根据对话自动生成窗口名';
      const applyTitleBtn=button('应用改名',()=>{
        const newTitle=String(titleInput.value||'').trim();
        if(!newTitle||Array.from(newTitle).length>40||/[\x00-\x1f\x7f]/.test(newTitle)){
          appendLine('请输入 1–40 个字符的有效窗口名称。','is-err','err');return;
        }
        const ok=Boolean(feed()?.renameLiveWindow?.(modalSid,newTitle));
        if(ok){
          appendLine('✓ 已提交窗口改名：'+newTitle,'is-ok','ok');
          const cached=cache.get(modalSid);
          if(cached)cached.suggestedTitle=newTitle;
        }else{
          appendLine('修改窗口名称失败，请检查窗口连接。','is-err','err');
        }
      });
      titleRow.append(titleInput,applyTitleBtn);
      titleCard.append(titleLbl,titleRow);

      const grid=node('div',undefined,'cockpit-advice-grid');
      grid.hidden=true;
      const mkKv=(label,cls='')=>{
        const box=node('div',undefined,'cockpit-advice-kv'+(cls?' '+cls:''));
        const st=node('strong',label);
        const p=node('p','');
        box.append(st,p);
        return {box,p};
      };
      const kvGoal=mkKv('当前目标');
      const kvProgress=mkKv('当前进展');
      const kvDirection=mkKv('优化方向','is-wide');
      const kvAlign=mkKv('防漂移对齐校验','is-wide is-native');
      const kvNative=mkKv('原编程智能体建议综合评估','is-wide is-native');
      const kvDiscussion=mkKv('三智能体讨论收敛','is-wide is-discussion');
      grid.append(kvGoal.box,kvProgress.box,kvDirection.box,kvAlign.box,kvNative.box,kvDiscussion.box);

      const graphBox=doc.createElement('details');
      graphBox.className='cockpit-advice-card cockpit-advice-graph';
      graphBox.hidden=true;
      const graphSummary=node('summary','逻辑推理路径思维图 & 防漂移状态');
      const graphMeta=node('p','','cockpit-advice-graph-meta');
      const graphList=doc.createElement('ul');graphList.className='cockpit-advice-graph-list';
      graphBox.append(graphSummary,graphMeta,graphList);

      const researchBox=doc.createElement('details');
      researchBox.className='cockpit-advice-card cockpit-advice-research';
      researchBox.hidden=true;
      const researchSummary=node('summary','新 Idea 与论文参考');
      const ideasList=doc.createElement('ul');ideasList.className='cockpit-advice-list';
      const papersList=doc.createElement('ul');papersList.className='cockpit-advice-list';
      researchBox.append(researchSummary,ideasList,papersList);

      const promptBox=node('div',undefined,'cockpit-advice-prompt-box');
      const promptLbl=node('label','下一步可执行指令（可自由编辑确认后填入或直接发送）');
      const promptArea=doc.createElement('textarea');
      promptArea.rows=6;promptArea.placeholder='三智能体协作完成后将在此填入最优可执行指令…';
      promptBox.append(promptLbl,promptArea);

      body.append(charterCard,titleCard,grid,graphBox,researchBox,promptBox);

      const foot=node('div',undefined,'cockpit-advice-foot');
      const copyBtn=button('复制指令',async()=>{
        const clean=sanitizeText(promptArea.value,16000);
        if(!clean){appendLine('建议指令为空，无法复制。','is-err','err');return;}
        let ok=false;
        try{
          if(typeof feed()?.copy==='function')ok=Boolean(await feed().copy(clean));
          else if(typeof root.navigator?.clipboard?.writeText==='function'){await root.navigator.clipboard.writeText(clean);ok=true;}
        }catch{}
        appendLine(ok?'✓ 已复制编辑后的指令到剪贴板。':'复制失败，请手动全选复制。',ok?'is-ok':'is-err',ok?'ok':'err');
      });
      const fillBtn=button('填入对应窗口输入框',()=>applyAdvice(false));
      const sendBtn=button('填入并直接发送',()=>applyAdvice(true),'cockpit-advice-send');
      foot.append(copyBtn,fillBtn,sendBtn);

      dialog.append(head,statusWrap,body,foot);
      backdrop.append(dialog);
      doc.body.append(backdrop);

      backdrop.addEventListener('click',ev=>{if(ev.target===backdrop)closeModal();});
      doc.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&!backdrop.hidden)closeModal();});
      provSelect.addEventListener('change',()=>{
        try{root.localStorage?.setItem(PROVIDER_KEY,provSelect.value);}catch{}
        if(modalSid&&!backdrop.hidden)void requestAdvice(modalSid,{provider:provSelect.value,force:true});
      });

      modal={backdrop,dialog,targetSub,provSelect,refreshBtn,closeBtn,statusBox,statusLog,
        charterCard,charterBadge,charterInput,charterSaveBtn,charterSaveRegenBtn,
        titleInput,applyTitleBtn,grid,kvGoal,kvProgress,kvDirection,kvAlign,kvNative,kvDiscussion,
        graphBox,graphSummary,graphMeta,graphList,
        researchBox,researchSummary,ideasList,papersList,promptArea,copyBtn,fillBtn,sendBtn};
      return modal;
    }

    function renderCharter(sid,forceValue=false){
      if(!modal)return;
      const entry=cache.get(sid);
      const rg=graphCache.get(sid)||entry?.raw?.reasoning_graph||null;
      const charter=String(rg?.charter||'').trim();
      const hasCharter=Boolean(charter);
      modal.charterBadge.textContent=hasCharter?'🔒 最高优先级（人工锁定）':'默认：让成果更优质更好';
      modal.charterBadge.dataset.set=hasCharter?'true':'false';
      if(forceValue||doc.activeElement!==modal.charterInput){
        modal.charterInput.value=charter;
      }
    }

    function renderModal(sid){
      const m=ensureModal();if(!m)return;
      const item=getTargetItem(sid);
      const speaker=item?(item.machine&&item.window?item.machine+' · '+item.window:(item.window||item.machine||sid)):sid;
      m.targetSub.textContent=item?`${speaker}${item.agent?' · '+item.agent:''}${item.room?' · 房间 '+item.room:''}`:sid;
      const busy=busySids.has(sid)||pendingSids.has(sid);
      const entry=cache.get(sid);
      const err=errors.get(sid);
      m.refreshBtn.disabled=busySids.has(sid);
      m.applyTitleBtn.disabled=busy;
      m.copyBtn.disabled=busy;
      m.fillBtn.disabled=busy;
      m.sendBtn.disabled=busy;
      renderCharter(sid,false);
      if(busy&&!entry){
        const pLbl=m.provSelect.options[m.provSelect.selectedIndex]?.textContent||'自动';
        if(!progressTimer)startProgress(item?.window||speaker,pLbl);
        return;
      }
      if(busySids.has(sid)){
        const pLbl=m.provSelect.options[m.provSelect.selectedIndex]?.textContent||'自动';
        if(!progressTimer)startProgress(item?.window||speaker,pLbl);
        return;
      }
      stopProgress();
      if(err){setLines([{text:'生成失败：'+err,cls:'is-err'}],'err');return;}
      if(!entry){
        setLines([{text:'点击“重新生成”启动 3 智能体协作讨论并生成建议。'}],'idle');
        m.grid.hidden=true;m.researchBox.hidden=true;
        return;
      }
      const raw=entry.raw||{};
      const elapsedSec=startedAt?((Date.now()-startedAt)/1000).toFixed(1):'';
      const turnsInfo=typeof raw.turns_used==='number'&&raw.turns_used>0?('基于最近 '+raw.turns_used+' 条纯文本历史'):'基于最新纯文本输出';
      const autoTag=raw.auto_generated?'自动生成':'即时生成';
      const doneLines=[];
      if(Array.isArray(raw.agents)&&raw.agents.length>=3){
        const [a1,a2,a3]=raw.agents;
        doneLines.push({text:'✓ [1号·对话梳理] '+(a1.model||a1.provider||'完成')+' 已剥离代码并梳理目标与进展',cls:'is-ok'});
        doneLines.push({text:'✓ [2号·Idea与论文] 实时检索 '+Number(a2.papers_fetched||0)+' 篇 arXiv，提出 '+Number(a2.ideas_count||0)+' 条 Idea',cls:'is-ok'});
        doneLines.push({text:'✓ [3号·讨论决策] '+(a3.model||entry.provider)+' 已收敛最优方案（'+autoTag+' · '+turnsInfo+(elapsedSec?' · '+elapsedSec+'s':'')+'）',cls:'is-ok'});
      }else{
        doneLines.push({text:'✓ '+(entry.provider||'中继协调器')+' 已完成 · '+autoTag+' · '+turnsInfo,cls:'is-ok'});
      }
      setLines(doneLines,'ok');

      m.titleInput.value=entry.suggestedTitle||raw.suggested_title||'';
      m.kvGoal.p.textContent=raw.goal||'';m.kvGoal.box.hidden=!raw.goal;
      m.kvProgress.p.textContent=raw.progress||'';m.kvProgress.box.hidden=!raw.progress;
      m.kvDirection.p.textContent=raw.direction||'';m.kvDirection.box.hidden=!raw.direction;

      const alignText=raw.alignment_check||'';
      m.kvAlign.p.textContent=alignText?(alignText+(raw.drift_risk?'（漂移风险：'+raw.drift_risk+'）':'')):'';
      m.kvAlign.box.hidden=!alignText;

      const nativeSugs=Array.isArray(raw.native_agent_suggestions)?raw.native_agent_suggestions:[];
      const reviewText=raw.agent_suggestion_review||'';
      const nativeParts=[];
      if(nativeSugs.length)nativeParts.push('提取到的原智能体建议：\n'+nativeSugs.map((s,i)=>`${i+1}. ${s}`).join('\n'));
      if(reviewText)nativeParts.push('综合判断：'+reviewText);
      m.kvNative.p.textContent=nativeParts.join('\n\n');
      m.kvNative.box.hidden=!nativeParts.length;

      m.kvDiscussion.p.textContent=raw.discussion||'';m.kvDiscussion.box.hidden=!raw.discussion;
      m.grid.hidden=!(raw.goal||raw.progress||raw.direction||alignText||nativeParts.length||raw.discussion);

      const rg=raw.reasoning_graph&&typeof raw.reasoning_graph==='object'?raw.reasoning_graph:graphCache.get(sid)||null;
      const rsiMeta=raw.rsi_meta&&typeof raw.rsi_meta==='object'?raw.rsi_meta:null;
      m.graphList.replaceChildren();
      if(rg&&(rg.north_star||(rg.nodes_count||0)>0)){
        const lockLabel=rg.charter?'🔒 最高优先级目标已锁定':(rg.north_star_locked?'🔒 已锁定主目标':'未锁定');
        const rsiDesc=`图谱 v${Number(rg.version||0)} · 节点 ${Number(rg.nodes_count||0)} · RSI 经验 ${Number(rsiMeta?.lessons_count??rg.lessons?.length??0)} 条 · 策略 v${Number(rsiMeta?.playbook_version||0)}`;
        m.graphSummary.textContent=`逻辑推理路径思维图（${lockLabel} · ${rsiDesc}）`;
        m.graphMeta.textContent=`主目标：${rg.north_star||'未设定'} | 任务类型：${rg.task_type||'general'}${rsiMeta?.research_skipped?' · 已智能跳过无关论文检索':''}`;
        const pushRow=(text,cls)=>{const li=node('li',text,cls);m.graphList.append(li);};
        for(const c of (rg.conclusions||[]))pushRow('✓ 已验证结论：'+c,'is-ok');
        for(const b of (rg.active_blockers||[]))pushRow('▶ 当前卡点：'+b,'is-blk');
        for(const r of (rg.rejected_paths||[]))pushRow('✗ 已否决路径（防重复）：'+r,'is-rej');
        for(const k of (rg.constraints||[]))pushRow('! 硬约束：'+k,'');
        for(const l of (rg.lessons||[]))pushRow('★ RSI 经验：'+l,'is-rsi');
        m.graphBox.hidden=false;
      }else{
        m.graphBox.hidden=true;
      }

      const ideas=Array.isArray(raw.ideas)?raw.ideas:[];
      const papers=Array.isArray(raw.papers)?raw.papers:[];
      m.ideasList.replaceChildren();m.papersList.replaceChildren();
      for(const idea of ideas){
        const li=doc.createElement('li');
        li.append(node('strong',(idea.title||'新思路')+'：'),doc.createTextNode(idea.detail||''));
        if(idea.reference)li.append(doc.createTextNode('（参考：'+idea.reference+'）'));
        m.ideasList.append(li);
      }
      for(const paper of papers){
        const li=doc.createElement('li');
        const prefix=paper.year?('['+paper.year+'] '):'';
        if(paper.url&&/^https?:\/\/arxiv\.org\//i.test(paper.url)){
          const a=doc.createElement('a');a.href=paper.url;a.target='_blank';a.rel='noopener noreferrer';
          a.textContent=prefix+(paper.title||paper.url);
          li.append(a);
        }else li.append(node('strong',prefix+(paper.title||'论文参考')));
        if(paper.relevance)li.append(doc.createTextNode(' — '+paper.relevance));
        m.papersList.append(li);
      }
      m.researchSummary.textContent='新 Idea（'+ideas.length+'）与论文参考（'+papers.length+'）';
      m.researchBox.hidden=ideas.length+papers.length===0;
      m.researchBox.open=ideas.length+papers.length>0;
      m.promptArea.value=entry.text||'';
    }

    async function requestAdvice(sid,{provider='',force=false}={}){
      if(!sid||busySids.has(sid))return;
      const item=getTargetItem(sid);
      if(!item){errors.set(sid,'未找到当前终端窗口。');renderModal(sid);return;}
      const norm=normalizeScreen(item.screenText);
      const cKey=norm?sid+':'+hashText(norm):sid+':empty';
      busySids.add(sid);
      pendingSids.delete(sid);
      stopPolling(sid);
      errors.delete(sid);
      renderModal(sid);
      renderAutoBar(sid);
      const chosenProvider=provider||modal?.provSelect?.value||'auto';
      try{
        const relayCfg=resolveRelayAdviceEndpoint(item);
        if(!relayCfg||typeof root.fetch!=='function'){
          throw Error('未检测到已连接的中继凭据，请先在「连接设置」配置中继 Token。');
        }
        const turns=typeof feed()?.collectLiveDialogue==='function'?await feed().collectLiveDialogue(sid,10):[];
        const resp=await root.fetch(relayCfg.url,{
          method:'POST',
          headers:{'Authorization':'Bearer '+relayCfg.token,'Content-Type':'application/json','Accept':'application/json'},
          body:JSON.stringify({
            room:relayCfg.room,
            window_id:item.windowId||item.sessionId||sid,
            session_id:item.sessionId||'',
            window_title:item.window||'',
            agent:item.agent||'',
            provider:chosenProvider,
            mode:'multi_agent',
            max_turns:10,
            turns,
            last_output:sanitizeText(item.screenText,3600),
            force:!!force,
          }),
        });
        const data=await resp.json().catch(()=>({}));
        const rec=resp.ok&&data?.ok?normalizeRecord(sid,data,cKey):null;
        if(!rec){
          throw Error(data?.error||('中继协调器返回异常（HTTP '+resp.status+'）'));
        }
        cache.set(sid,rec);
        if(rec.raw?.reasoning_graph)graphCache.set(sid,rec.raw.reasoning_graph);
        dismissedKey.delete(sid);
      }catch(err){
        errors.set(sid,String(err?.message||'生成建议失败，请稍后重试。'));
      }finally{
        busySids.delete(sid);
        renderAutoBar(sid);
        if(modal&&!modal.backdrop.hidden&&modalSid===sid)renderModal(sid);
      }
    }

    async function openModal(sid,{force=false}={}){
      const target=sid||ws()?.activeSession||'';
      if(!target)return;
      const m=ensureModal();
      if(!m)return;
      modalSid=target;
      m.backdrop.hidden=false;
      renderCharter(target,true);
      if(!force){
        // Always show existing local or relay-cached advice immediately without regenerating
        if(cache.get(target)?.text){
          startedAt=0;
          renderModal(target);
          return;
        }
        const {advice,pending}=await fetchLatestFromRelay(target);
        if(advice){
          startedAt=0;
          renderModal(target);
          return;
        }
        if(pending){
          renderModal(target);
          startPollingLatest(target);
          return;
        }
      }
      m.titleInput.value=cache.get(target)?.suggestedTitle||'';
      m.promptArea.value='';
      m.grid.hidden=true;m.researchBox.hidden=true;
      await requestAdvice(target,{provider:m.provSelect.value,force:true});
    }

    const railBtn=doc.getElementById('rail-advice-modal');
    if(railBtn){
      railBtn.addEventListener('click',()=>void openModal(ws()?.activeSession||'',{force:false}));
    }
    root.addEventListener('sma:active-window-changed',ev=>{
      void onActiveWindowChanged(ev?.detail?.sid||ws()?.activeSession||'');
    });
    root.addEventListener('sma:window-output',ev=>{
      const sid=ev?.detail?.sid;
      if(sid)scheduleAutoTrigger(sid,IDLE_TRIGGER_MS);
    });
    root.addEventListener('sma:window-stage-done',ev=>{
      const sid=ev?.detail?.sid;
      if(sid)scheduleAutoTrigger(sid,STAGE_DONE_MS);
    });
    return {open:openModal,close:closeModal,triggerAuto:triggerAutoAdvice,refreshLatest:fetchLatestFromRelay};
  }

  root.SmaAdviceModal=install();
})(globalThis);
