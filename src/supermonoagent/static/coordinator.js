'use strict';
(function(root){
  const doc=root.document;
  const progress=new Set(['queued','running']);
  const statuses={
    queued:'排队中',running:'分析中',ready:'分析已完成',failed:'分析失败',
    cancelled:'已取消',stale:'证据已变化，分析已过期',unverifiable:'分析状态无法核实',
  };
  const sources={observed:'引用运行时证据',inferred:'模型推断',unknown:'尚未核实'};
  const runtimeStates={
    ready:'就绪',idle:'空闲',starting:'启动中',running:'运行中',busy:'处理中',waiting_user:'等待用户',
    waiting_permission:'等待权限',permission:'等待权限',ended:'会话结束',closing:'正在关闭',
    error:'出现错误',ambiguous:'状态待核实',cancelled:'已取消',cancelling:'正在取消',unknown:'未知',
  };
  const providers={codex_cli:'Codex CLI',agy_cli:'Antigravity CLI',deepseek_api:'DeepSeek API',kimi_api:'Kimi API',kimi_coding_api:'Kimi 编程模型',doubao_api:'豆包 API',
    glm_api:'智谱 GLM API',qwen_api:'千问 Qwen API',minimax_api:'MiniMax API',gemini_api:'Gemini API'};
  const errors={
    busy:'后台任务繁忙，请稍后刷新。',timeout:'请求超时，请刷新确认状态。',
    disconnected:'连接已切换，请重新打开查看。',context_changed:'证据已变化，请重新预览。',
    preview_stale:'证据已变化，请重新预览。',invalid_input:'请检查问题和窗口选择。',
    stale:'证据已变化，请重新预览。',stale_scope:'证据已变化，请重新预览。',
    permission_denied:'当前连接没有查看此项目的权限。',not_found:'没有找到这条记录。',
    rate_limited:'模型请求已达限额。',unauthorized:'模型凭据不可用。',
    provider_unavailable:'模型暂时不可用。',provider_rejected:'模型拒绝了请求。',
    invalid_response:'模型结果未通过校验。',invalid_result:'模型结果未通过校验。',
    queue_full:'分析队列已满，请稍后刷新。',empty_scope:'当前项目没有可分析的窗口。',
  };
  const styles=[
    '.sma-coordinator{box-sizing:border-box;width:min(650px,calc(100vw - 20px));max-width:calc(100vw - 20px);max-height:calc(100dvh - 24px);padding:16px;overflow:auto;overflow-wrap:anywhere}',
    '.sma-coordinator [hidden]{display:none!important}',
    '.sma-coordinator>*+*{margin-top:10px}',
    '.sma-coordinator :is(h2,h3,h4,p,ul,pre){margin:0}',
    '.sma-coordinator h2{margin-right:auto}',
    '.sma-coordinator section{display:grid;gap:8px;padding:12px 0;border-top:1px solid var(--line,var(--border,#444))}',
    '.sma-coordinator .coordinator-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}',
    '.sma-coordinator label{display:grid;gap:4px}',
    '.sma-coordinator :is(select,textarea){width:100%;max-width:100%;min-width:0}',
    '.sma-coordinator textarea{font:inherit;color:inherit;background:var(--bg,var(--background,#181818));border:1px solid var(--line,var(--border,#444));border-radius:6px;padding:6px;resize:vertical}',
    '.sma-coordinator button{min-height:44px;border:1px solid var(--line,var(--border,#444));border-radius:6px;white-space:normal}',
    '.sma-coordinator article{display:grid;gap:6px;padding:8px;border:1px solid var(--line,var(--border,#444));border-radius:6px}',
    '.sma-coordinator pre{white-space:pre-wrap;max-height:32dvh;overflow:auto;padding:8px;background:var(--bg,var(--background,#181818))}',
    '.sma-coordinator ul{padding-inline-start:20px}',
    '.sma-coordinator time{display:block;color:var(--muted,#aaa)}',
  ].join('\n');
  const confirmations=new Map();
  let active;

  function available(capabilities,installation){
    return capabilities?.coordinator===1&&typeof installation==='string'&&installation.length>0;
  }

  function node(tag,content,className){
    const el=doc.createElement(tag);
    if(content!==undefined)el.textContent=content;
    if(className)el.className=className;
    return el;
  }

  function row(...items){
    const el=node('div',undefined,'coordinator-row');
    el.append(...items);
    return el;
  }

  function button(text,action,type='button'){
    const el=node('button',text);
    el.type=type;
    if(action)el.addEventListener('click',action);
    return el;
  }

  function option(value,label){
    const el=node('option',label);
    el.value=value;
    return el;
  }

  function label(text,control){
    const el=node('label',text);
    el.append(control);
    return el;
  }

  function nonce(){
    if(root.crypto.randomUUID)return root.crypto.randomUUID();
    const bytes=root.crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes,byte=>byte.toString(16).padStart(2,'0')).join('');
  }

  function textFor(map,key,fallback){
    return Object.hasOwn(map,key)?map[key]:fallback;
  }

  function providerLabel(provider){
    if(!provider?.provider||provider.provider==='unconfigured')return '未配置模型';
    return [textFor(providers,provider.provider,provider.provider),provider.model].filter(Boolean).join(' · ');
  }

  function sync(){
    if(active&&!active.current())active.close();
  }

  function sourceChanged(source,event){
    if(active&&active.source===source&&active.current())active.sourceChanged(event);
  }

  function open({request,current,openSession,openBots,sessionLabel,activeSession,scopeKey=request,
    readOnly=false,source,targets=()=>[]}){
    if(!current())return;
    active?.close();
    let timer, refreshTimer, pollUntil=0, busy=false, closed=false, preview, latest, lastReady, scope;
    let changes=0, checkedChanges=0, refreshQueued=false;
    const seenEvents=new Map();
    let profiles=new Map();
    const catalogKey=()=>JSON.stringify(targets().map(target=>JSON.stringify(target)).sort());
    let lastCatalog=catalogKey();
    const dialog=node('dialog',undefined,'sma-coordinator');
    dialog.setAttribute('aria-label','中心分析');
    const title=node('h2','中心分析');
    const status=node('p');
    status.setAttribute('role','status');
    const provider=node('p');
    const metadata=node('p','当前仅使用已授权会话的运行状态和证据编号。终端正文未读取。');
    const refreshButton=button('刷新',()=>void refresh());
    const cancelButton=button('取消分析',()=>void cancel());
    const runtime=node('section');
    const output=node('section');
    const form=node('form');
    const kind=node('select');
    kind.append(option('project','汇总当前项目'),option('window','查看单个窗口'),
      option('question','询问当前项目'),option('test','用合成问题测试连接'));
    const selection=node('select');
    selection.id='coordinator-provider';
    const selectionField=label('模型服务',selection);
    selectionField.hidden=true;
    const session=node('select');
    const question=node('textarea');
    question.rows=3;
    question.maxLength=1200;
    const sessionField=label('窗口',session);
    const questionField=label('问题',question);
    const prepareButton=button('预览发送内容',null,'submit');
    const controls=node('section');
    const review=node('section');
    review.hidden=true;
    const reviewProvider=node('p');
    const previewBody=node('pre');
    const submitButton=button('确认并发送',()=>void submit());
    review.append(node('h3','将发送给模型的内容'),reviewProvider,previewBody,row(submitButton));
    review.setAttribute('aria-label','发送确认');
    form.append(label('分析方式',kind),selectionField,sessionField,questionField,row(prepareButton));
    controls.append(form,review);
    controls.hidden=readOnly;

    function live(){
      if(!closed&&!current())close();
      return !closed;
    }

    function close(){
      if(closed)return;
      closed=true;
      clearTimeout(timer);
      clearTimeout(refreshTimer);
      if(active?.dialog===dialog)active=null;
      dialog.remove();
    }

    function clearReview(){
      preview=null;
      review.hidden=true;
      reviewProvider.textContent='';
      previewBody.textContent='';
    }

    function setControls(){
      const waiting=progress.has(latest?.status);
      refreshButton.disabled=busy;
      cancelButton.hidden=readOnly||!waiting;
      cancelButton.disabled=busy;
      kind.disabled=busy||waiting;
      selection.disabled=busy;
      session.disabled=busy||waiting;
      question.disabled=busy||waiting;
      sessionField.hidden=kind.value!=='window';
      questionField.hidden=kind.value!=='question';
      question.required=kind.value==='question';
      session.required=kind.value==='window';
      prepareButton.disabled=busy||waiting||changes!==checkedChanges||!scope||
        (kind.value!=='test'&&!scope.evidence?.length);
      submitButton.disabled=busy||waiting||!preview;
    }

    function report(message){status.textContent=message;}

    function errorText(error,fallback){
      return textFor(errors,error?.code,fallback);
    }

    async function rpc(action,params={}){
      if(!live())throw new Error('disconnected');
      const value=await request(action,params);
      if(!live())throw new Error('disconnected');
      return value;
    }

    async function perform(operation,onError){
      if(busy||!live())return;
      clearTimeout(timer);
      clearTimeout(refreshTimer);
      refreshTimer=null;
      busy=true;
      setControls();
      try{await operation();}
      catch(error){if(live())report(errorText(error,onError));}
      finally{
        busy=false;
        if(live()){setControls();schedule();}
      }
    }

    function schedule(){
      clearTimeout(timer);
      if(refreshQueued){
        if(refreshTimer===null||refreshTimer===undefined){
          refreshTimer=setTimeout(()=>{refreshTimer=null;void refresh();},120);
        }
      }else if(progress.has(latest?.status)&&Date.now()<pollUntil){
        const id=latest.request_id;
        timer=setTimeout(()=>void perform(async()=>{
          const value=await rpc('status',{request_id:id});
          applyStatus(value);
          if(!progress.has(latest?.status))await readScope();
        },'分析状态暂时不可用，可手动刷新。'),1500);
      }
    }

    function observe(event){
      if(event!==undefined){
        if(!event||typeof event!=='object')return;
        const item=scope?.evidence?.find(item=>item.session_id===event.session_id&&item.window_id===event.window_id);
        if(scope&&!item)return;
        const target=targets().find(([id,win,generation,journal])=>id===event.session_id&&
          win===event.window_id&&generation===event.process_generation&&journal===event.journal_id);
        if(!target||typeof event.host_installation_id!=='string'||
          event.host_installation_id!==source?.cockpitInstallationId)return;
        if(typeof event.runtime_epoch!=='string'||!event.runtime_epoch||
          !Number.isSafeInteger(event.revision)||event.revision<0)return;
        const previous=seenEvents.get(event.session_id);
        if(previous?.runtime_epoch===event.runtime_epoch&&previous.revision>=event.revision||
          !previous&&item&&item.revision>=event.revision)return;
        seenEvents.set(event.session_id,{runtime_epoch:event.runtime_epoch,revision:event.revision});
      }else{
        const next=catalogKey();
        if(lastCatalog===next)return;
        lastCatalog=next;
        seenEvents.clear();
      }
      changes++;
      refreshQueued=true;
      clearReview();
      report('证据已更新，正在核对分析。');
      renderResult();
      setControls();
      if(!busy)schedule();
    }

    async function locate(reference){
      if(!live())return;
      try{
        const currentScope=await rpc('scope');
        const evidence=currentScope?.evidence?.find(item=>item.evidence_id===reference.evidence_id&&
          item.session_id===reference.session_id&&item.window_id===reference.window_id);
        if(evidence&&openSession(evidence)){close();return;}
        report('证据对应的窗口已变化或不在当前授权范围。');
      }catch(error){if(live())report(errorText(error,'暂时无法核对证据。'));}
    }

    function referenceButton(evidence){
      const name=sessionLabel(evidence)||evidence.window_id;
      return button('打开 '+name,()=>void locate(evidence));
    }

    function renderScope(){
      const priorProvider=selection.value;
      profiles=new Map((Array.isArray(scope?.providers)?scope.providers:[])
        .filter(profile=>typeof profile?.provider==='string'&&typeof profile.model==='string')
        .map(profile=>[profile.provider,profile]));
      selection.replaceChildren(...Array.from(profiles,([id,profile])=>option(id,providerLabel(profile))));
      if(profiles.has(priorProvider))selection.value=priorProvider;
      else if(profiles.has(scope?.provider?.provider))selection.value=scope.provider.provider;
      selectionField.hidden=readOnly||profiles.size===0;
      provider.textContent=[scope?.project,profiles.size?null:providerLabel(scope?.provider)].filter(Boolean).join(' · ');
      runtime.replaceChildren(node('h3','运行时观察'));
      const evidence=scope?.evidence||[];
      if(!evidence.length)runtime.append(node('p','当前项目没有可用的会话证据。'));
      for(const entry of evidence){
        const state=textFor(runtimeStates,entry.status,'未知');
        runtime.append(row(node('span',state),referenceButton(entry)));
      }
      const prior=session.value||activeSession;
      const windows=new Map(evidence.map(item=>[item.session_id,sessionLabel(item)||item.window_id]));
      session.replaceChildren(...Array.from(windows,([id,name])=>option(id,name)));
      if(windows.has(prior))session.value=prior;
      renderResult();
    }

    function limitations(items){
      const list=node('ul');
      for(const content of items||[])list.append(node('li',content));
      return list;
    }

    function renderResult(){
      output.replaceChildren(node('h3','模型分析'));
      if(changes!==checkedChanges){
        output.append(node('p','正在核对分析证据。'));
        return;
      }
      if(!lastReady?.result){
        output.append(node('p','当前暂无可用分析。'));
        return;
      }
      const {result,finished_at:finished,provider:resultProvider}=lastReady;
      if(lastReady!==latest)output.append(node('p','上次成功分析'));
      output.append(node('p',providerLabel(resultProvider||scope?.provider)));
      if(Number.isFinite(finished)){
        const time=new Date(finished*1000);
        if(Number.isFinite(time.getTime())){
          const el=node('time',time.toLocaleString());
          el.dateTime=time.toISOString();
          output.append(el);
        }
      }
      output.append(node('p',result.summary));
      if(result.limitations?.length)output.append(limitations(result.limitations));
      const evidenceById=new Map((scope?.evidence||[]).map(item=>[item.evidence_id,item]));
      for(const item of result.items||[]){
        const card=node('article');
        card.append(node('h4',textFor(sources,item.evidence_status,'尚未核实')),node('p',item.conclusion));
        if(item.limitations?.length)card.append(limitations(item.limitations));
        if(item.suggestion)card.append(node('p','建议 · '+item.suggestion));
        for(const id of item.evidence_refs||[]){
          const evidence=evidenceById.get(id);
          if(evidence?.session_id===item.session_id)card.append(referenceButton(evidence));
        }
        output.append(card);
      }
      if(openBots&&latest?.status==='ready'&&lastReady===latest&&result.items?.some(item=>item.suggestion)){
        output.append(button('打开 Bot 与 Worker',()=>{if(live()){close();openBots();}}));
      }
    }

    function applyStatus(value){
      if(progress.has(value?.status)&&latest?.request_id!==value.request_id)pollUntil=Date.now()+90000;
      latest=value;
      if(value?.status==='ready')lastReady=value;
      if(value?.status==='stale'&&lastReady?.request_id===value.request_id)lastReady=null;
      if(value){
        const summary=textFor(statuses,value.status,'分析状态未知');
        const error=textFor(errors,value.error,'');
        report([summary,value.provider&&providerLabel(value.provider),error].filter(Boolean).join(' · '));
      }else report('');
      renderResult();
    }

    async function readScope(){
      const next=await rpc('scope');
      if(scope&&scope.revision!==next?.revision)lastReady=null;
      scope=next;
      renderScope();
    }

    async function readLatest(){
      const pending=confirmations.get(scopeKey);
      if(pending){
        const exact=await rpc('status',{nonce:pending.nonce});
        if(exact){
          confirmations.delete(scopeKey);
          applyStatus(exact);
          return;
        }
      }
      applyStatus(await rpc('status'));
      if(pending)report('暂未查到此次发送回执。重新核对相同内容后可沿用原请求标识。');
    }

    async function refresh(){
      return perform(async()=>{
        const change=changes;
        refreshQueued=false;
        clearReview();
        pollUntil=Date.now()+90000;
        await readScope();
        await readLatest();
        if(latest?.status!=='ready'){
          const fallback=await rpc('status',{last_ready:true});
          lastReady=fallback?.status==='ready'?fallback:null;
        }
        checkedChanges=change;
        renderResult();
      },'暂时无法查看中心分析。');
    }

    async function prepare(event){
      event.preventDefault();
      if(readOnly||changes!==checkedChanges||progress.has(latest?.status))return;
      return perform(async()=>{
        const change=changes;
        clearReview();
        const params={kind:kind.value};
        const profile=profiles.get(selection.value);
        if(profile)params.provider=profile.provider;
        if(params.kind==='window')params.session_id=session.value;
        if(params.kind==='question')params.question=question.value.trim();
        const value=await rpc('preview',params);
        if(change!==changes||profile&&selection.value!==profile.provider)return;
        if(!Number.isSafeInteger(value?.revision)||value.input?.scope_revision!==value.revision||
           value.input.kind!==params.kind||(params.kind==='question'&&value.input.question!==params.question)||
           profile&&(value.provider?.provider!==profile.provider||value.provider?.model!==profile.model)){
          throw new Error('invalid_preview');
        }
        preview={...params,revision:value.revision};
        reviewProvider.textContent='模型服务 · '+providerLabel(value.provider||scope?.provider);
        previewBody.textContent=JSON.stringify(value.input,null,2);
        review.hidden=false;
        report('请核对发送内容。');
      },'无法预览分析内容，请刷新后再试。');
    }

    async function submit(){
      if(readOnly||!preview||progress.has(latest?.status))return;
      return perform(async()=>{
        const prior=confirmations.get(scopeKey);
        const same=prior?.revision===preview.revision&&prior.provider===preview.provider;
        const approved={...preview,nonce:same?prior.nonce:nonce()};
        if(!prior&&confirmations.size>=16)confirmations.delete(confirmations.keys().next().value);
        confirmations.set(scopeKey,{nonce:approved.nonce,revision:approved.revision,provider:approved.provider});
        clearReview();
        try{
          const accepted=await rpc('submit',approved);
          if(!accepted?.request_id)throw Object.assign(new Error('receipt_missing'),{code:'timeout'});
          confirmations.delete(scopeKey);
          applyStatus(accepted);
        }
        catch(error){
          if(!live())return;
          if(error?.code!=='disconnected'&&error?.code!=='timeout')throw error;
          await readLatest();
        }
      },'发送结果未确认，请刷新查看。');
    }

    async function cancel(){
      if(readOnly||!progress.has(latest?.status))return;
      return perform(async()=>{
        applyStatus(await rpc('cancel',{request_id:latest.request_id}));
      },'取消结果未确认，请刷新查看。');
    }

    for(const input of [kind,selection,session,question]){
      input.addEventListener('input',()=>{clearReview();setControls();});
    }
    form.addEventListener('submit',event=>void prepare(event));
    dialog.addEventListener('close',close);
    dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
    dialog.append(node('style',styles),row(title,refreshButton,button('关闭',close)),provider,metadata,
      runtime,controls,status,row(cancelButton),output);
    active={dialog,current,close,source,sourceChanged:observe};
    doc.body.append(dialog);
    dialog.showModal();
    void refresh();
    return dialog;
  }

  const api={available,open,sync,sourceChanged};
  if(typeof module==='object'&&module.exports)module.exports=api;
  else root.SmaCoordinator=api;
})(globalThis);

