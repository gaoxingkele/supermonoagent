'use strict';
(function(root){
  const doc=root.document;
  const pending=new Map();
  const statuses={
    proposed:'已提交',awaiting_approval:'待批准',queued:'排队中',starting:'启动中',
    running:'运行中',waiting_user:'等待用户',completed:'已完成',failed:'失败',
    cancelled:'已取消',unverifiable:'无法核实进程',
  };
  const providers={codex:'Codex',claude:'Claude Code'};
  const errors={
    approval_required:'启动 Worker 需要明确批准。',
    repository_dirty:'项目仓库有未提交的变更。Worker 从已提交的 HEAD 开始。',
    repository_unavailable:'请输入当前电脑上有效的 Git 仓库根目录。',
    worker_limit:'当前 Worker 数量已达上限。',
    worker_exists:'此任务已有关联的 Worker，请刷新查看。',
    worker_unavailable:'当前 Worker 无法执行此操作。',
    worker_policy_unsupported:'当前 Provider 无法使用 Worker 的工作树隔离。',
    not_found:'当前电脑没有找到此记录。',
    permission_denied:'当前连接没有相应权限。',
    invalid_request:'请检查填写的内容。',
    invalid_transition:'当前状态已经变化，请刷新后再试。',
    nonce_conflict:'请求内容与原回执不匹配，请刷新记录。',
    invalid_bot_context:'无法安全读取宿主机的 Bot 上下文文件。',
    worker_prompt_too_large:'任务与 Bot 上下文合计超过 Worker 的输入上限。',
    context_review_required:'请重新核对这项任务的 Bot 上下文后批准。',
  };
  const mutationLabels={
    create_bot:'创建 Bot',propose:'提交任务',start:'启动 Worker',
    take_control:'接管 Worker',relinquish:'交还 Bot',
  };
  const liveWorker=worker=>['starting','running','waiting_user'].includes(worker.status);
  const hasId=value=>typeof value==='string'&&value.length>0;
  let activeDialog;

  const styles=[
    '.sma-bots-dialog{width:620px;max-width:calc(100vw - 20px);max-height:calc(100dvh - 24px);padding:16px;overflow:auto;overflow-wrap:anywhere}',
    '.sma-bots-dialog h2,.sma-bots-dialog h3,.sma-bots-dialog p{margin:0}',
    '.sma-bots-dialog h3{font-size:1em}',
    '.sma-bots-dialog section{display:grid;gap:8px;border-top:1px solid var(--line,var(--border,#444));padding:12px 0}',
    '.sma-bots-dialog .sma-bots-row{display:flex;gap:6px;align-items:center;flex-wrap:wrap}',
    '.sma-bots-dialog .sma-bots-title{margin-right:auto}',
    '.sma-bots-dialog .sma-bots-status{min-height:1.4em;margin:8px 0}',
    '.sma-bots-dialog fieldset{min-width:0;border:0;padding:0;margin:0}',
    '.sma-bots-dialog form{display:grid;gap:8px;margin:8px 0}',
    '.sma-bots-dialog label{display:grid;gap:4px;margin:0}',
    '.sma-bots-dialog label :is(input,select,textarea){width:100%}',
    '.sma-bots-dialog textarea{font:inherit;color:inherit;background:var(--bg,var(--background,#181818));border:1px solid var(--line,var(--border,#444));border-radius:5px;padding:6px;resize:vertical}',
    '.sma-bots-dialog :is(button,summary){min-height:40px;cursor:pointer}',
    '.sma-bots-dialog button{border:1px solid var(--line,var(--border,#444));border-radius:6px}',
    '.sma-bots-dialog summary{line-height:40px}',
    '.sma-bots-dialog article{display:grid;gap:4px;padding:8px;border:1px solid var(--line,var(--border,#444));border-radius:6px}',
    '.sma-bots-dialog pre{white-space:pre-wrap;max-height:40dvh;overflow:auto;margin:0;padding:6px;background:var(--bg,var(--background,#181818))}',
    '.sma-bots-dialog [hidden]{display:none}',
  ].join('\n');

  function node(tag,text,className){
    const element=doc.createElement(tag);
    if(text!==undefined)element.textContent=text;
    if(className)element.className=className;
    return element;
  }

  function row(...items){
    const container=node('div',undefined,'sma-bots-row');
    container.append(...items);
    return container;
  }

  function button(label,click,type='button'){
    const element=node('button',label);
    element.type=type;
    if(click)element.addEventListener('click',click);
    return element;
  }

  function field(label,control,maxLength){
    const element=node('label',label);
    control.required=true;
    if(maxLength)control.maxLength=maxLength;
    element.append(control);
    return element;
  }

  function details(label,...items){
    const element=node('details');
    element.append(node('summary',label),...items);
    return element;
  }

  function nonce(){
    if(root.crypto.randomUUID)return root.crypto.randomUUID();
    const random=root.crypto.getRandomValues(new Uint8Array(16));
    return Array.from(random,byte=>byte.toString(16).padStart(2,'0')).join('');
  }

  function labelText(labels,value,fallback){
    return Object.hasOwn(labels,value)?labels[value]:fallback;
  }

  function contextNodes(context){
    if(context===undefined)return [];
    if(!context||!/^[a-f0-9]{64}$/.test(context.revision)||typeof context.soul!=='string'||typeof context.memory!=='string'){
      throw Error('Invalid Bot context');
    }
    const notes=[];
    for(const [file,text] of [['SOUL.md',context.soul],['MEMORY.md',context.memory]]){
      if(text)notes.push(node('strong',file),node('pre',text));
    }
    return notes.length?[node('p','一并发送给 Worker 的 Bot 上下文'),...notes]:[];
  }

  function accepted(action,params,result){
    switch(action){
      case 'create_bot': return hasId(result?.bot?.bot_id);
      case 'propose': return hasId(result?.work_item?.work_item_id)&&result.work_item.bot_id===params.bot_id;
      case 'start': return hasId(result?.worker?.worker_id)&&result.worker.work_item_id===params.work_item_id;
      case 'take_control':
      case 'relinquish': return result?.worker?.worker_id===params.worker_id;
      default: return false;
    }
  }

  function open({request,openSession,current,retryScope}){
    if(!current())return;
    const scope=retryScope??request;
    if(activeDialog?.scope===scope&&activeDialog.current())return activeDialog.dialog;
    activeDialog?.close();
    const dialog=node('dialog',undefined,'sma-bots-dialog');
    dialog.setAttribute('aria-label','本地 Bot 与 Worker');
    const style=node('style',styles);
    const heading=node('h2','本地 Bot 与 Worker','sma-bots-title');
    const refreshButton=button('刷新',refresh);
    const closeButton=button('关闭',close);
    const state=node('p',undefined,'sma-bots-status');
    state.setAttribute('role','status');
    const retry=button('重试原请求',()=>apply(pending.get(scope)));
    const controls=node('fieldset');

    const botName=node('input');
    const repository=node('input');
    repository.placeholder='D:\\projects\\example';
    repository.spellcheck=false;
    const botForm=node('form');
    botForm.append(field('Bot 名称',botName,120),field('电脑上的 Git 仓库根目录',repository,1024),
      node('p','Worker 使用 Codex，从仓库已提交的 HEAD 开始。'),
      row(button('创建 Bot',null,'submit')));
    const createBot=details('创建 Bot',botForm);
    const botsList=node('div');

    const taskBot=node('select');
    const taskTitle=node('input');
    const taskText=node('textarea');
    taskText.rows=4;
    const taskForm=node('form');
    taskForm.append(field('Bot',taskBot),field('任务标题',taskTitle),field('任务内容',taskText,65536),
      row(button('提交任务',null,'submit')));
    const createTask=details('提交任务',taskForm);
    const tasksList=node('div');
    const approvalPanel=node('article');
    const approvalTitle=node('strong','确认启动 Worker');
    approvalTitle.tabIndex=-1;
    const approvalTarget=node('p');
    const approvalText=node('pre');
    const approvalContext=node('div');
    const approve=button('批准并启动 Worker',()=>{
      if(approval)mutate('start',{work_item_id:approval.work_item_id,approved:true,
        ...(approval.bot_context?{context_revision:approval.bot_context.revision}:{})});
    });
    const deny=button('取消批准',()=>{approval=null;updateControls();});
    approvalPanel.append(approvalTitle,approvalTarget,approvalText,approvalContext,row(approve,deny));

    const dialoguePanel=node('article');
    const dialogueFooter=node('div');
    dialoguePanel.hidden=true;

    const workersList=node('div');
    const inspection=node('article');
    inspection.hidden=true;

    function section(title,...content){
      const element=node('section');
      element.append(node('h3',title),...content);
      return element;
    }

    controls.append(section('Bot',createBot,botsList),
      section('任务',createTask,approvalPanel,tasksList,dialoguePanel),section('Worker',workersList,inspection));
    dialog.append(style,row(heading,refreshButton,closeButton),state,retry,controls);
    let closed=false,busy=false,approval=null,data=null;
    const origin={dialog,scope,current:()=>!closed&&current(),close};
    activeDialog=origin;

    function close(){
      if(closed)return;
      closed=true;
      if(activeDialog===origin)activeDialog=undefined;
      dialog.close();
      dialog.remove();
    }

    function isCurrent(){
      if(origin.current())return true;
      close();
      return false;
    }

    function updateControls(){
      const operation=pending.get(scope);
      controls.disabled=busy||!!operation||!data;
      refreshButton.disabled=busy;
      retry.hidden=!operation;
      retry.disabled=busy||!!operation?.inFlight;
      approvalPanel.hidden=!approval;
    }

    function showProposal(botId){
      if(!isCurrent()||controls.disabled)return;
      createTask.open=true;
      taskBot.value=botId;
      taskTitle.focus();
    }

    function render(){
      const {bots,work_items:workItems,workers}=data;
      const selection=taskBot.value;
      const botNames=new Map(bots.map(bot=>[bot.bot_id,bot.name]));
      const itemTitles=new Map(workItems.map(item=>[item.work_item_id,item.title]));
      botsList.replaceChildren();
      taskBot.replaceChildren();
      for(const bot of bots){
        const option=node('option',bot.name);
        option.value=bot.bot_id;
        taskBot.append(option);
        const card=node('article');
        card.append(node('strong',bot.name),node('p',bot.repo),
          row(node('span',labelText(providers,bot.provider,'未知 Provider')),
            button('为此 Bot 提交任务',()=>showProposal(bot.bot_id))));
        if(data.dialogue_supported===true){
          card.append(details('长期上下文文件',node('p','在宿主机状态目录编辑 bots/'+bot.bot_id+'/ 下的 SOUL.md 和 MEMORY.md。')));
        }
        botsList.append(card);
      }
      if(botNames.has(selection))taskBot.value=selection;
      createTask.hidden=!bots.length;
      if(!bots.length)botsList.append(node('p','暂无 Bot。'));

      tasksList.replaceChildren();
      for(const item of workItems){
        const card=node('article');
        card.append(node('strong',item.title),node('p',botNames.get(item.bot_id)??item.bot_id),
          node('p',labelText(statuses,item.status,'状态未知')));
        if(item.status==='awaiting_approval'&&botNames.has(item.bot_id)){
          card.append(row(button('核对并批准',()=>prepareApproval(item))));
        }
        if(data.dialogue_supported===true)card.append(row(button('查看任务对话',()=>showDialogue(item))));
        tasksList.append(card);
      }
      if(!workItems.length)tasksList.append(node('p','暂无任务。'));

      workersList.replaceChildren();
      for(const worker of workers){
        const card=node('article');
        const owner=worker.controller_owner==='user'?'用户控制':worker.controller_owner==='bot'?'Bot 控制':'控制权未知';
        card.append(node('strong',itemTitles.get(worker.work_item_id)??worker.worker_id),
          node('p',labelText(statuses,worker.status,'状态未知')+' · '+owner));
        if(worker.warning)card.append(node('p',labelText(errors,worker.warning,worker.warning)));
        if(worker.provider_request_sent)card.append(node('p','请求已发往 Provider。'));
        const actions=row(button('检查工作树',()=>inspect(worker)));
        if(liveWorker(worker)&&hasId(worker.session_id)&&hasId(worker.process_generation)){
          actions.append(button('打开 Worker 会话',()=>navigate(worker)));
          if(worker.controller_owner==='bot'){
            actions.append(button('接管 Worker',()=>mutate('take_control',{worker_id:worker.worker_id})));
          }else if(worker.controller_owner==='user'){
            actions.append(button('交还 Bot',()=>mutate('relinquish',{worker_id:worker.worker_id})));
          }
        }
        card.append(actions);
        workersList.append(card);
      }
      if(!workers.length)workersList.append(node('p','暂无 Worker。'));
    }

    async function run(message,work){
      if(!isCurrent()||busy)return;
      busy=true;
      state.textContent=message;
      updateControls();
      try{
        await work();
      }catch(error){
        if(isCurrent())state.textContent=labelText(errors,error?.code,'请求失败，请刷新后重试。');
      }finally{
        busy=false;
        if(isCurrent())updateControls();
      }
    }

    async function load(){
      const result=await request('list',{});
      if(!isCurrent())return;
      if(!['bots','work_items','workers'].every(field=>Array.isArray(result?.[field])))throw Error('Invalid Bot list');
      data=result;
      if(approval&&!data.work_items.some(item=>item.work_item_id===approval.work_item_id&&item.status==='awaiting_approval')){
        approval=null;
      }
      render();
    }

    function refresh(){
      return run('正在刷新…',async()=>{
        await load();
        if(!isCurrent())return;
        const operation=pending.get(scope);
        state.textContent=operation?'有一项请求尚待核对，可重试原请求。':'';
      });
    }

    function mutate(action,params){
      if(!isCurrent()||busy||pending.has(scope))return;
      let id;
      try{
        id=nonce();
      }catch{
        state.textContent='当前无法生成安全的请求编号。';
        return;
      }
      return apply({action,params:{...params,nonce:id}});
    }

    function apply(operation){
      if(!operation||operation.inFlight)return;
      return run('正在'+mutationLabels[operation.action]+'…',async()=>{
        operation.inFlight=true;
        pending.set(scope,operation);
        approval=null;
        try{
          const result=await request(operation.action,{...operation.params});
          if(!accepted(operation.action,operation.params,result))throw Error('Invalid Bot receipt');
          pending.delete(scope);
        }catch(error){
          if(error?.definitive===true||Object.hasOwn(errors,error?.code))pending.delete(scope);
          if(!isCurrent())return;
          state.textContent=pending.has(scope)?'尚未收到确认，请重试原请求核对状态。':
            labelText(errors,error?.code,'当前操作已被目标电脑拒绝。');
          return;
        }finally{
          operation.inFlight=false;
        }
        if(!isCurrent())return;
        if(operation.action==='create_bot'){
          botForm.reset();
          createBot.open=false;
        }
        if(operation.action==='propose'){
          taskForm.reset();
          createTask.open=false;
        }
        try{
          await load();
          if(isCurrent())state.textContent=mutationLabels[operation.action]+'请求已确认。';
        }catch{
          if(isCurrent())state.textContent='请求已确认，列表暂时无法刷新。';
        }
      });
    }

    function prepareApproval(item){
      return run('正在读取任务内容…',async()=>{
        approval=null;
        const result=await request('inspect',{work_item_id:item.work_item_id});
        if(!isCurrent())return;
        const exact=result?.work_item;
        const bot=data.bots.find(entry=>entry.bot_id===item.bot_id);
        if(exact?.work_item_id!==item.work_item_id||exact.bot_id!==item.bot_id||
          exact.status!=='awaiting_approval'||typeof exact.task!=='string'||!bot){
          state.textContent='无法核对待批准的任务，请刷新后重试。';
          return;
        }
        approvalContext.replaceChildren(...contextNodes(exact.bot_context));
        approval=exact;
        approvalTarget.textContent=[exact.title,bot.name,bot.repo].join(' · ');
        approvalText.textContent=exact.task;
        state.textContent='';
        updateControls();
        approvalPanel.scrollIntoView({block:'nearest'});
        approvalTitle.focus({preventScroll:true});
      });
    }

    function showDialogue(item,cursor=null){
      return run('正在读取任务对话…',async()=>{
        const result=await request('dialogue',{work_item_id:item.work_item_id,...(cursor?{cursor}:{})});
        if(!isCurrent())return;
        const exact=result?.work_item,messages=result?.messages;
        if(exact?.work_item_id!==item.work_item_id||exact.bot_id!==item.bot_id||typeof exact.task!=='string'||
          !Array.isArray(messages)||messages.some(message=>!['user_input','assistant_final'].includes(message.kind)||
            typeof message.preview!=='string'))throw Error('Invalid Bot dialogue');
        if(!cursor){
          dialoguePanel.replaceChildren(node('strong',item.title),node('strong','原任务'),node('pre',exact.task),
            ...contextNodes(exact.bot_context),dialogueFooter);
          if(result.worker_status)dialogueFooter.before(node('p',labelText(statuses,result.worker_status,'状态未知')));
        }
        const lines=[];
        for(const message of messages){
          const role=message.kind==='assistant_final'?'Worker · 已确认答复':'用户 · 已受理输入';
          lines.push(node('strong',role+(message.truncated?'（预览）':'')),node('pre',message.preview));
        }
        if(result.journal_unavailable)lines.push(node('p','Worker 对话暂不可读取。'));
        else if(!cursor&&messages.length===0)lines.push(node('p','任务暂无后续对话。'));
        dialogueFooter.before(...lines);
        dialogueFooter.replaceChildren(...(hasId(result.next_cursor)?
          [button('读取后续对话',()=>showDialogue(item,result.next_cursor))]:[]));
        dialoguePanel.hidden=false;
        dialoguePanel.scrollIntoView({block:'nearest'});
        state.textContent='';
      });
    }

    function inspect(worker){
      return run('正在读取工作树…',async()=>{
        const result=await request('inspect',{worker_id:worker.worker_id});
        if(!isCurrent())return;
        const exact=result?.worker;
        if(exact?.worker_id!==worker.worker_id||exact.session_id!==worker.session_id||
          exact.process_generation!==worker.process_generation||!result.git){
          state.textContent='工作树记录已变化，请刷新后重试。';
          return;
        }
        inspection.replaceChildren(node('strong',itemTitle(worker)),node('p',exact.worktree_path),
          node('p',[exact.branch,exact.base_commit].filter(Boolean).join(' · ')),
          node('strong','Git 状态'),node('pre',result.git.status||'工作树干净。'),
          node('strong','Git diff'),node('pre',result.git.diff||'暂无差异。'));
        inspection.hidden=false;
        inspection.scrollIntoView({block:'nearest'});
        state.textContent='';
      });
    }

    function itemTitle(worker){
      return data.work_items.find(item=>item.work_item_id===worker.work_item_id)?.title??worker.worker_id;
    }

    function navigate(worker){
      return run('正在查找 Worker 会话…',async()=>{
        const opened=await openSession(worker);
        if(!isCurrent())return;
        if(opened===true)close();
        else state.textContent='当前目录没有匹配的 Worker 会话，请刷新后重试。';
      });
    }

    botForm.addEventListener('submit',event=>{
      event.preventDefault();
      const name=botName.value.trim(),repo=repository.value.trim();
      if(!name||!repo){state.textContent='请输入 Bot 名称与 Git 仓库根目录。';return;}
      mutate('create_bot',{name,repo,provider:'codex'});
    });
    taskForm.addEventListener('submit',event=>{
      event.preventDefault();
      const bot_id=taskBot.value,title=taskTitle.value.trim(),task=taskText.value;
      if(!bot_id||!title||!task.trim()){state.textContent='请选择 Bot，并填写标题与任务内容。';return;}
      if(Array.from(title).length>200||new TextEncoder().encode(task).length>65536){
        state.textContent='任务标题须在 200 字符内，任务内容须在 64 KiB 内。';
        return;
      }
      mutate('propose',{bot_id,title,task});
    });
    dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
    dialog.addEventListener('close',close);
    doc.body.append(dialog);
    dialog.showModal();
    refresh();
    return dialog;
  }

  root.SmaBots={open};
})(window);
