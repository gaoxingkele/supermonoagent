const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const C=require('../src/supermonoagent/static/terminal-client.js');
const {Terminal}=require('../src/supermonoagent/static/xterm.js');
const directory=path.join(__dirname,'../src/supermonoagent/static/agent-modes');
const raw=id=>id==='hermes'?C.hermesAgentProfile:JSON.parse(fs.readFileSync(path.join(directory,id+'.json'),'utf8'));
const profile=id=>C.validateAgentProfile(raw(id),id);
const write=(t,text)=>new Promise(done=>t.write(text,done));

test('seven independent modes share one readable semantic palette and keep independent agent rules',()=>{
  assert.deepEqual(C.agentProfiles.map(p=>p.id),['codex','claude-code','grok','kimi','pi-dev','cursor-cli','hermes']);
  const profiles=C.agentProfiles.map(p=>profile(p.id));
  assert.equal(new Set(profiles.map(p=>p.theme.background)).size,1);
  assert.equal(new Set(profiles.map(p=>JSON.stringify(p.theme))).size,1);
  assert.deepEqual(profiles[0].theme,C.commonAgentProfile.theme);
  assert.equal(new Set(profiles.map(p=>JSON.stringify(p.tokens))).size,7);
  assert.equal(new Set(profiles.map(p=>p.tokens[2].pattern)).size,7);
  for(const p of profiles){assert.ok(Object.isFrozen(p)&&Object.isFrozen(p.tokens)&&Object.isFrozen(p.theme));assert.ok(p.tokens.length>=4);}
  assert.equal(C.commonAgentProfile.label,'自动');
});

test('seven modes and auto assign identical semantic colors without making ordinary text gray',async()=>{
  const term=new Terminal({cols:120,rows:8,allowProposedApi:true});
  try{
    await write(term,'# Result\r\napp.py "literal" `code()` 42\r\nError: failed\r\nPASSED 成功\r\nordinary user input\r\n');
    for(const p of [C.commonAgentProfile,...C.agentProfiles.map(item=>profile(item.id))]){
      const heading=C.highlightSpans(term.buffer.active.getLine(0),120,p);assert.ok(heading.length,p.id);
      assert.ok(heading.every(s=>s.foregroundColor==='#82cfff'),p.id);
      const code=C.highlightSpans(term.buffer.active.getLine(1),120,p);assert.ok(code.length>=4,p.id);
      assert.ok(code.every(s=>s.foregroundColor==='#e5c07b'),p.id);
      assert.ok(C.highlightSpans(term.buffer.active.getLine(2),120,p).some(s=>s.foregroundColor==='#e06c75'),p.id);
      assert.ok(C.highlightSpans(term.buffer.active.getLine(3),120,p).some(s=>s.foregroundColor==='#98c379'),p.id);
      assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(4),120,p),[],p.id);
      assert.equal(p.theme.brightBlack,'#8b929c');assert.equal(p.theme.foreground,'#d6d9df');
    }
  }finally{term.dispose();}
});

test('Grok Claude Code and Cursor CLI distinguish tools commands links and warnings without painting prose',async()=>{
  const term=new Terminal({cols:160,rows:10,allowProposedApi:true});
  function expectSpan(profile,row,token,color){
    const line=term.buffer.active.getLine(row),x=line.translateToString(true).indexOf(token);
    assert.ok(x>=0,profile.id+' missing fixture '+token);
    const spans=C.highlightSpans(line,term.cols,profile);
    assert.ok(spans.some(span=>span.x===x&&span.width===token.length&&span.foregroundColor===color),
      profile.id+' '+token+' '+JSON.stringify(spans));
  }
  try{
    for(const id of ['grok','claude-code','cursor-cli']){
      const status=id==='grok'?'Reasoning':id==='claude-code'?'Thinking':'Working',tool=id==='grok'?'run_command(':'TodoWrite(',p=profile(id);
      await write(term,`${status} Read(src/review.md:12) ${tool})\r\nRan git status; pytest https://example.test/review\r\nWarning: check evidence\r\nError: failed\r\n普通中文正文，不包含代码标记。\r\n\x1b[38;2;240;180;210mRead(src/review.md:12) Warning\x1b[0m\r\n\x1b[2mRead(src/review.md:12)\x1b[0m\r\n`);
      const first=id==='grok'?0:id==='claude-code'?7:14;
      expectSpan(p,first,status,'#82cfff');expectSpan(p,first,'Read(','#c678dd');expectSpan(p,first,tool,'#c678dd');
      expectSpan(p,first,'src/review.md:12','#e5c07b');
      for(const token of ['Ran','git','pytest','https://example.test/review'])expectSpan(p,first+1,token,'#56b6c2');
      expectSpan(p,first+2,'Warning','#e5c07b');expectSpan(p,first+3,'Error','#e06c75');
      assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(first+4),term.cols,p),[],id+' must not paint ordinary prose');
      for(const row of [first+5,first+6])assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(row),term.cols,p),[],id+' changed native styling');
      assert.equal(term.buffer.active.getLine(first+4).translateToString(true),'普通中文正文，不包含代码标记。');
    }
  }finally{term.dispose();}
});

test('Claude Code colors anchored Read file summaries while keeping counts yellow and prose plain',async()=>{
  const p=profile('claude-code'),term=new Terminal({cols:160,rows:16,allowProposedApi:true});
  const summaries=['  Read 1 file','  Read 6 files','● Read 3 files','  ⏺ Read 12 files'];
  const prose=['Read 1984 novel','We Read 3 files yesterday','Read 1 filename','→ Read 2 files',
    'ordinary shell references stay plain'];
  try{
    for(const summary of summaries)await write(term,summary+' remaining details stay plain\r\n');
    for(const line of prose)await write(term,line+'\r\n');
    await write(term,'\x1b[38;2;240;180;210m  Read 2 files\x1b[0m\r\n');
    for(const [row,summary] of summaries.entries()){
      const spans=C.highlightSpans(term.buffer.active.getLine(row),term.cols,p),number=/\d+/.exec(summary);
      for(const label of ['Read',summary.endsWith('files')?'files':'file']){
        const start=summary.indexOf(label);
        for(let x=start;x<start+label.length;x++)assert.ok(spans.some(s=>s.x<=x&&s.x+s.width>x&&s.foregroundColor==='#c678dd'),summary+' missing purple '+label);
      }
      for(let x=number.index;x<number.index+number[0].length;x++)assert.ok(spans.some(s=>s.x<=x&&s.x+s.width>x&&s.foregroundColor==='#e5c07b'),summary+' changed numeric color');
      assert.ok(spans.every(s=>s.x+s.width<=summary.length),summary+' colored trailing prose');
    }
    for(let row=summaries.length;row<summaries.length+prose.length;row++)assert.ok(C.highlightSpans(term.buffer.active.getLine(row),term.cols,p).every(s=>s.foregroundColor!=='#c678dd'),'colored ordinary/unsupported Read row '+row);
    assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(summaries.length+prose.length),term.cols,p),[],'changed native RGB summary');
  }finally{term.dispose();}
});

test('Claude Code colors only the star-prefixed Churned status and preserves native styles',async()=>{
  const p=profile('claude-code'),term=new Terminal({cols:160,rows:8,allowProposedApi:true});
  const statuses=['✻ Churned','  ✻ Churned'];
  try{
    for(const status of statuses)await write(term,status+' remaining details stay plain\r\n');
    await write(term,'The worker churned through ordinary prose\r\nChurned is a word in this sentence\r\n'+
      '\x1b[2m✻ Churned native faint status\x1b[0m\r\n'+
      '\x1b[38;2;240;180;210m✻ Churned native RGB status\x1b[0m\r\n');
    for(const [row,status] of statuses.entries()){
      const spans=C.highlightSpans(term.buffer.active.getLine(row),term.cols,p),start=status.indexOf('Churned');
      for(let x=start;x<start+'Churned'.length;x++)assert.ok(spans.some(s=>s.x<=x&&s.x+s.width>x&&s.foregroundColor==='#82cfff'),status+' missing blue status');
      assert.ok(spans.every(s=>s.x+s.width<=status.length),status+' colored trailing prose');
    }
    for(let row=statuses.length;row<statuses.length+4;row++)assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(row),term.cols,p),[],'changed prose/native status row '+row);
  }finally{term.dispose();}
});

test('Cursor CLI content inference and status tokens require distinctive TUI evidence',async()=>{
  const p=profile('cursor-cli'),term=new Terminal({cols:120,rows:4,allowProposedApi:true});
  const expect=(row,token,color)=>{
    const line=term.buffer.active.getLine(row),x=line.translateToString(true).indexOf(token);
    assert.ok(x>=0,token);assert.ok(C.highlightSpans(line,term.cols,p).some(span=>span.x===x&&span.width===token.length&&span.foregroundColor===color),token);
  };
  try{
    await write(term,'Finished Check files\r\n→ Add a follow-up\r\nAuto · 79.3% · 11 files edited\r\nRun Everything\r\n');
    expect(0,'Finished','#98c379');expect(1,'Add a follow-up','#56b6c2');
    expect(2,'Auto','#56b6c2');expect(2,'edited','#82cfff');expect(3,'Run Everything','#c678dd');
    assert.equal(C.inferAgentContent('Finished Check files\n→ Add a follow-up'),'cursor-cli');
    assert.equal(C.inferAgentContent('Auto · 79.3% · 11 files edited\nFinished Check files'),'cursor-cli');
    const status='Never Ask  K3.1 Pro thinking: high  [1 task running] F:\\repo main [+708 -13]  ctrl+o expand\ncontext: 23% (238k/1M)';
    assert.equal(C.inferAgentContent(status),'cursor-cli');
    assert.equal(C.inferAgentContent('thinking: high only'),'');
    assert.equal(C.inferAgentContent('context: 23% (238k/1M) only'),'');
    assert.equal(C.inferAgentContent('Finished work alone'),'');
    assert.equal(C.inferAgentContent('→ Add a follow-up'),'');
    assert.equal(C.inferAgentContent('x'.repeat(32769)),'');
  }finally{term.dispose();}
});

test('Cursor CLI highlights prefixed TUI status labels without painting prose or native styles',async()=>{
  const p=profile('cursor-cli'),term=new Terminal({cols:160,rows:16,allowProposedApi:true});
  const labels=[['● ','Thinking'],['│ ','Working'],['→ ','Review'],['> ','Plan'],
    ['╭─ ','Composer'],['  └ ','Updated'],['* ','Planning'],['› ','Diff']];
  try{
    for(const [prefix,label] of labels)await write(term,prefix+label+' remaining prose stays unchanged\r\n');
    await write(term,'The Working group discussed the Plan\r\n'+
      '\x1b[38;2;240;180;210m● Thinking\x1b[0m\r\n'+
      '\x1b[2m│ Working\x1b[0m\r\n');
    for(const [row,[prefix,label]] of labels.entries()){
      const line=term.buffer.active.getLine(row),spans=C.highlightSpans(line,term.cols,p),start=prefix.length,end=start+label.length;
      for(let x=start;x<end;x++)assert.ok(spans.some(s=>s.x<=x&&s.x+s.width>x&&s.foregroundColor==='#82cfff'),prefix+label+' missing blue at '+x);
      assert.ok(spans.every(s=>s.x+s.width<=end),prefix+label+' painted trailing prose');
    }
    for(let row=labels.length;row<labels.length+3;row++)assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(row),term.cols,p),[],'changed prose/native row '+row);
  }finally{term.dispose();}
});

test('Hermes highlights its transcript grammar, code and context without painting prose or native styles',async()=>{
  const p=C.hermesAgentProfile,term=new Terminal({cols:180,rows:20,allowProposedApi:true});
  const rows=[
    '☤ Hermes','∴ Thought for 3s · Planning the change','📖 Read calc.py  0.2s','🔧 Patch calc.py',
    '│ @@ -1,2 +1,6 @@','│ +def multiply(a, b):','│ +    return a * b','✗ $ pytest -q  0.4s [exit 1]',
    '✓ PASSED 2 tests','⚠ YOLO · ctx [████░░] 82%','❯ /model nous','普通正文没有代码标记。',
    '\x1b[38;2;240;180;210m📖 Read calc.py\x1b[0m','\x1b[2m∴ Thought for 3s\x1b[0m'
  ];
  function expectToken(row,token,color){
    const line=term.buffer.active.getLine(row),text=line.translateToString(true),offset=text.indexOf(token);assert.ok(offset>=0,'missing '+token);
    let at=0,x=-1;for(let column=0;column<term.cols;column++){const cell=line.getCell(column);if(!cell?.getWidth())continue;if(at===offset){x=column;break;}at+=cell.getChars().length;}
    assert.ok(x>=0,'missing column '+token);const spans=C.highlightSpans(line,term.cols,p);
    assert.ok(spans.some(span=>span.x<=x&&span.x+span.width>x&&span.foregroundColor===color),token+' '+JSON.stringify(spans));
  }
  try{
    for(const row of rows)await write(term,row+'\r\n');
    expectToken(0,'Hermes','#82cfff');expectToken(1,'Thought for','#82cfff');
    expectToken(2,'Read','#c678dd');expectToken(2,'calc.py','#e5c07b');expectToken(3,'Patch','#c678dd');
    expectToken(4,'@@ -1,2 +1,6 @@','#e5c07b');expectToken(5,'+def multiply(a, b):','#98c379');expectToken(6,'+    return a * b','#98c379');
    expectToken(7,'pytest','#56b6c2');expectToken(7,'[exit 1]','#e06c75');expectToken(8,'PASSED','#98c379');
    expectToken(9,'YOLO','#e5c07b');expectToken(9,'82%','#e5c07b');expectToken(10,'/model','#56b6c2');
    assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(11),term.cols,p),[],'ordinary prose must stay plain');
    assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(12),term.cols,p),[],'native RGB must stay intact');
    assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(13),term.cols,p),[],'native faint reasoning must stay intact');
    assert.equal(p.id,'hermes');assert.equal(p.label,'Hermes');assert.ok(p.tokens.length<=24);
  }finally{term.dispose();}
});

test('Hermes is inferred from CLI metadata and distinctive transcript evidence only',()=>{
  for(const [session,title] of [[{shell:'hermes'},''],[{command:'python -m hermes_cli.main'},''],[{},'Hermes Agent'],[{learnedAgent:'hermes',shell:'powershell'},'renamed']])
    assert.equal(C.agentModeFromSession(session,title),'hermes');
  assert.equal(C.agentModeFromSession({shell:'powershell'},'ordinary terminal'),'auto');
  assert.equal(C.inferAgentContent('☤ Hermes\nAdded multiply; 2 passed.\n❯ type to redirect this turn'),'hermes');
  assert.equal(C.inferAgentContent('Hermes is a name in ordinary prose'),'');
  assert.equal(C.inferAgentContent('Thought for 3s without the Hermes brand'),'');
});

test('profiles load individually with exact identity and bounded same-origin fetch',async()=>{
  const beforeFetch=globalThis.fetch,beforeLocation=globalThis.location;let calls=0;
  globalThis.location={href:'https://ui.example/workspace',origin:'https://ui.example'};
  try{
    globalThis.fetch=async(url,options)=>{calls++;assert.equal(options.credentials,'omit');assert.equal(options.redirect,'error');const id=new URL(url).pathname.split('/').pop().replace('.json','');return new Response(JSON.stringify(raw(id)));};
    for(const item of C.agentProfiles){const result=await C.loadAgentProfile('/agent-modes/'+item.id+'.json',item.id);assert.equal(result.id,item.id);}
    assert.equal(calls,6);
    await assert.rejects(C.loadAgentProfile('https://other.example/codex.json','codex'),/origin/);
    assert.equal(calls,6);
    await assert.rejects(C.loadAgentProfile('/agent-modes/kimi.json','codex'),/profile/);
    globalThis.fetch=async()=>new Response('X'.repeat(32769));
    await assert.rejects(C.loadAgentProfile('/agent-modes/codex.json','codex'),/large/);
    globalThis.fetch=async()=>new Response('{}',{headers:{'content-length':'32769'}});
    await assert.rejects(C.loadAgentProfile('/agent-modes/codex.json','codex'),/rejected/);
  }finally{globalThis.fetch=beforeFetch;if(beforeLocation===undefined)delete globalThis.location;else globalThis.location=beforeLocation;}
});

test('inference is precise for cursor CLI, pi.dev and explicit learned agents',()=>{
  for(const [session,title,id] of [
    [{shell:'codex'},'','codex'],[{shell:'claude --continue'},'','claude-code'],[{shell:'grok.exe'},'','grok'],
    [{shell:'kimi'},'','kimi'],[{shell:'pi'},'','pi-dev'],[{},'pi.dev coding','pi-dev'],
    [{shell:'C:\\bin\\cursor-agent.exe'},'','cursor-cli'],[{},'Cursor CLI','cursor-cli'],
    [{learnedAgent:'pi-dev',shell:'powershell'},'','pi-dev'],[{learnedAgent:'grok'},'renamed','grok'],
    [{agent:'kimi',title:'Codex'},'','kimi'],[{learnedAgent:'grok',agent:'codex'},'Kimi','grok'],
    [{shell:'powershell'},'cursor movement','auto'],[{shell:'cursor.exe'},'Cursor editor','auto'],
    [{shell:'python'},'Pi calculation','auto'],[{},'generic terminal','auto']
  ])assert.equal(C.agentModeFromSession(session,title),id,JSON.stringify(session)+' '+title);
});

test('invalid and oversized profiles fail closed before rendering',()=>{
  for(const mutate of [p=>p.id='other',p=>p.label='X'.repeat(65),p=>p.theme.foreground=p.theme.background,
    p=>p.theme.background='red',p=>p.theme.bad='#ffffff',p=>p.tokens=[],p=>p.tokens=Array(33).fill(p.tokens[0]),
    p=>p.tokens[0].pattern='X'.repeat(257),p=>p.tokens[0].flags='giy',p=>p.tokens[0].flags='gg',
    p=>p.tokens[0].pattern='(a+)+$',p=>p.tokens[0].pattern='(?=x)',p=>p.tokens[0].pattern='a*',
    p=>p.tokens[0].pattern='[',p=>p.tokens[0].color='url(https://other)',p=>p.extra=true]){
    const p=raw('codex');mutate(p);assert.throws(()=>C.validateAgentProfile(p,'codex'));
  }
});

test('highlight work is bounded for oversized grids and combining-cell content',()=>{
  let reads=0;
  const cell={getWidth:()=>1,getChars:()=> 'a',isFgDefault:()=>true,isBgDefault:()=>true,isInverse:()=>false,isInvisible:()=>false,isDim:()=>false};
  C.highlightSpans({getCell(){reads++;return cell;}},100000,profile('codex'));
  assert.equal(reads,500);
  assert.deepEqual(C.highlightSpans({getCell(){return {...cell,getChars:()=> 'a'.repeat(4097)};}},80),[]);
});

test('plain cells receive profile colors while native ANSI and Unicode stay intact',async()=>{
  const term=new Terminal({cols:80,rows:8,allowProposedApi:true});
  const {Unicode11Addon}=require('../src/supermonoagent/static/xterm-unicode11.js');
  term.loadAddon(new Unicode11Addon());term.unicode.activeVersion='11';
  try{
    const bytes=new TextEncoder().encode('中文😀 app.py 42 "text"\r\n\x1b[31mError 7\x1b[0m\r\n\x1b[44mapp.py\x1b[0m\r\n\x1b[7mapp.py\x1b[0m');
    for(const byte of bytes)await write(term,Uint8Array.of(byte));
    const buffer=term.buffer.active;
    for(const p of C.agentProfiles.map(p=>profile(p.id))){
      const spans=C.highlightSpans(buffer.getLine(0),term.cols,p);
      assert.ok(spans.some(span=>span.x===7&&span.width===6));
      for(let y=1;y<=3;y++)assert.deepEqual(C.highlightSpans(buffer.getLine(y),term.cols,p),[]);
    }
    assert.equal(buffer.getLine(0).translateToString(true),'中文😀 app.py 42 "text"');
    assert.equal(buffer.getLine(1).getCell(0).getFgColor(),1);
    assert.equal(buffer.getLine(0).getCell(7).isFgDefault(),true);
  }finally{term.dispose();}
});

test('CLI faint ghost suggestions retain native styling with the cursor before them',async()=>{
  const term=new Terminal({cols:80,rows:4,allowProposedApi:true});
  const suggestion='src/app.py 42 "next"';
  try{
    await write(term,'> \x1b[2m'+suggestion+'\x1b[0m\x1b['+suggestion.length+'D');
    const buffer=term.buffer.active,line=buffer.getLine(0),cell=line.getCell(2);
    assert.equal(!!cell.isDim(),true);assert.equal(cell.isFgDefault(),true);assert.equal(buffer.cursorX,2);
    for(const p of [C.commonAgentProfile,...C.agentProfiles.map(p=>profile(p.id))]){
      assert.deepEqual(C.highlightSpans(line,term.cols,p),[],p.id+' must not recolor native faint text');
    }
    assert.equal(line.translateToString(true),'> '+suggestion);assert.equal(buffer.cursorX,2);
    assert.equal(!!line.getCell(2).isDim(),true);
  }finally{term.dispose();}
});

test('explicit ANSI90/RGB gray suggestions remain untouched; ordinary white still highlights',async()=>{
  const term=new Terminal({cols:80,rows:5,allowProposedApi:true}),suggestion='src/app.py 42 "next"';
  try{
    for(const sgr of ['90','38;2;96;96;96','2;38;2;160;160;160'])await write(term,'> \x1b['+sgr+'m'+suggestion+'\x1b[0m\r\n');
    await write(term,'> '+suggestion+'\x1b['+suggestion.length+'D');
    const b=term.buffer.active;
    assert.equal(b.cursorX,2);
    for(const p of [C.commonAgentProfile,...C.agentProfiles.map(p=>profile(p.id))]){
      for(let y=0;y<3;y++)assert.deepEqual(C.highlightSpans(b.getLine(y),term.cols,p),[]);
      assert.ok(C.highlightSpans(b.getLine(3),term.cols,p).length>0,'plain white is not inferred to be a suggestion');
    }
    assert.equal(b.getLine(0).getCell(2).getFgColor(),8);
    assert.equal(b.getLine(1).getCell(2).getFgColor(),0x606060);
    assert.equal(b.getLine(2).getCell(2).getFgColor(),0xa0a0a0);
    assert.equal(!!b.getLine(2).getCell(2).isDim(),true);
  }finally{term.dispose();}
});

test('cursorKey follows real terminal DECCKM without touching Chinese ghost text or input filtering',async()=>{
  const term=new Terminal({cols:80,rows:4,allowProposedApi:true}),suggestion='继续完善接口 src/app.py 42';
  const expected={up:'A',down:'B',left:'D',right:'C'};
  try{
    await write(term,'> \x1b[2m'+suggestion+'\x1b[0m');
    await write(term,'\x1b['+(term.buffer.active.cursorX-2)+'D');
    assert.equal(term.buffer.active.cursorX,2);
    for(const [control,prefix,application] of [['','[',false],['\x1b[?1h','O',true],['\x1b[?1l','[',false]]){
      if(control)await write(term,control);
      assert.equal(term.modes.applicationCursorKeysMode,application);
      for(const [direction,letter] of Object.entries(expected)){
        const key=C.cursorKey(term,direction);assert.equal(key,'\x1b'+prefix+letter);assert.equal(C.terminalInput(key),key);
      }
      assert.equal(term.buffer.active.cursorX,2);assert.equal(term.buffer.active.getLine(0).translateToString(true),'> '+suggestion);
      assert.equal(!!term.buffer.active.getLine(0).getCell(2).isDim(),true);
    }
    assert.equal(C.cursorKey(undefined,'right'),'\x1b[C');
    for(const bad of ['end','ArrowRight','constructor','toString','__proto__','',null,{},3])assert.equal(C.cursorKey(term,bad),'');
    assert.equal(C.terminalInput('普通文本 plain text'),'普通文本 plain text');
    assert.deepEqual(C.highlightSpans(term.buffer.active.getLine(0),term.cols,profile('claude-code')),[]);
  }finally{term.dispose();}
});

test('setProfile disposes and repaints without PTY writes; dispose releases listeners and timers',async()=>{
  const actual=new Terminal({cols:80,rows:4});await write(actual,'Codex app.py 42\r\n');
  const events={},jobs=new Map(),decorations=[],markers=[];let next=0,listenerDisposals=0;
  const listen=name=>fn=>{events[name]=fn;return{dispose(){listenerDisposals++;}};};
  const term={cols:80,rows:4,buffer:{active:actual.buffer.active,onBufferChange:listen('buffer')},
    onWriteParsed:listen('write'),onScroll:listen('scroll'),onResize:listen('resize'),refresh(){},
    write(){throw Error('Renderer must not write terminal bytes');},paste(){throw Error('Renderer must not send input');},
    registerMarker(offset){const b=actual.buffer.active;const marker={line:b.baseY+b.cursorY+offset,isDisposed:false,dispose(){this.isDisposed=true;}};markers.push(marker);return marker;},
    registerDecoration(options){const d={options,isDisposed:false,dispose(){this.isDisposed=true;}};decorations.push(d);return d;}};
  const flush=()=>{while(jobs.size){const [id,fn]=jobs.entries().next().value;jobs.delete(id);fn();}};
  const h=C.createHighlighter(term,{profile:profile('codex'),schedule:fn=>{jobs.set(++next,fn);return next;},cancel:id=>jobs.delete(id)});
  try{
    flush();const original=decorations.slice();assert.ok(original.length);
    h.setProfile(profile('claude-code'));assert.ok(original.every(d=>d.isDisposed));flush();
    assert.ok(decorations.some(d=>!d.isDisposed&&d.options.foregroundColor===profile('claude-code').tokens.find(token=>token.pattern.includes('(?:py|js')).color));
    h.setEnabled(false);flush();assert.ok(decorations.every(d=>d.isDisposed));
    h.setEnabled(true);flush();markers.at(-1).isDisposed=true;events.write();flush();
    events.resize();assert.equal(jobs.size,1);h.dispose();h.dispose();
    assert.equal(jobs.size,0);assert.equal(listenerDisposals,4);assert.ok(decorations.every(d=>d.isDisposed));assert.ok(markers.every(m=>m.isDisposed));
    assert.equal(actual.buffer.active.getLine(0).translateToString(true),'Codex app.py 42');
  }finally{h.dispose();actual.dispose();}
});

test('Claude Code highlights user input in blue including wrapped and dark-box prompts, diffs, tree results and remote TUI inference',async()=>{
  const p=C.presentationPolicy(profile('claude-code'),'claude-code').profile;
  const term=new Terminal({cols:60,rows:16,allowProposedApi:true});
  try{
    await write(term,[
      '❯ 请帮我检查 ewan 窗口里 app.py 42 为什么只有白色和黄色，并把用户输入改成蓝色显示',
      '⏺ Update(src/app.py)',
      '  ⎿  Added 5 lines, removed 2 lines',
      '      41 -  const oldColor = "white";',
      '      42 +  const newColor = "blue";',
      '\x1b[48;2;45;45;45m\x1b[38;5;231m  继续测试多行深灰背景框里的第二行用户输入  \x1b[0m',
      '\x1b[38;5;252m/compact ✻ Cooked for 8s\x1b[0m',
      '- 普通 Markdown 列表正文不应误判为删除行',
      '> '
    ].join('\r\n'));
    const b=term.buffer.active;
    assert.equal(b.getLine(1).isWrapped,true,'fixture must exercise soft-wrapped user input');
    const jobs=[],decorations=[];
    const listen=()=>({dispose(){}});
    const fakeTerm={cols:60,rows:16,buffer:{active:b,onBufferChange:listen},onWriteParsed:listen,onScroll:listen,onResize:listen,refresh(){},
      registerMarker(offset){return {line:b.baseY+b.cursorY+offset,isDisposed:false,dispose(){this.isDisposed=true;}};},
      registerDecoration(options){const d={options,isDisposed:false,dispose(){this.isDisposed=true;}};decorations.push(d);return d;}};
    const h=C.createHighlighter(fakeTerm,{profile:p,presentationStyle:'codex',schedule:fn=>{jobs.push(fn);return jobs.length;},cancel(){}});
    while(jobs.length)jobs.shift()();
    const rowSpans=line=>decorations.filter(d=>!d.isDisposed&&d.options.marker.line===line).map(d=>d.options);
    assert.ok(rowSpans(0).length>0&&rowSpans(0).every(s=>s.foregroundColor==='#82cfff'),'first user prompt row must be pure blue');
    assert.ok(rowSpans(1).length>0&&rowSpans(1).every(s=>s.foregroundColor==='#82cfff'),'soft-wrapped user prompt continuation must stay blue');
    assert.ok(rowSpans(2).some(s=>s.foregroundColor==='#c678dd'),'⏺ Update( must be purple');
    assert.ok(rowSpans(3).some(s=>s.foregroundColor==='#56b6c2')&&rowSpans(3).some(s=>s.foregroundColor==='#98c379')&&rowSpans(3).some(s=>s.foregroundColor==='#e06c75'),'⎿ Added/removed summary must combine cyan, green and red');
    assert.ok(rowSpans(4).every(s=>s.foregroundColor==='#e06c75'),'numbered removed diff line must be red');
    assert.ok(rowSpans(5).every(s=>s.foregroundColor==='#98c379'),'numbered added diff line must be green');
    assert.ok(rowSpans(6).length>0&&rowSpans(6).every(s=>s.foregroundColor==='#82cfff'),'dark-box 256-color user prompt line must be blue');
    assert.ok(rowSpans(7).some(s=>s.foregroundColor==='#56b6c2')&&rowSpans(7).some(s=>s.foregroundColor==='#82cfff'),'256-color neutral line highlights /compact and ✻ Cooked');
    assert.deepEqual(rowSpans(8),[],'markdown bullet prose must remain plain');
    h.dispose();
  }finally{term.dispose();}
  assert.equal(C.inferAgentContent('╭─── Claude Code v2.1.310 ───╮\n❯ hello'),'claude-code');
  assert.equal(C.inferAgentContent('⏺ Update(src/app.py)\n  ⎿  Updated src/app.py with 2 additions'),'claude-code');
  assert.equal(C.inferAgentContent('────────────────────\n❯ \n────────────────────\n  ? for shortcuts'),'claude-code');
  assert.equal(C.inferAgentContent('✻ Churned for 12s\n  ⎿  Done'),'claude-code');
  assert.equal(C.inferAgentContent('Claude is mentioned in ordinary prose without TUI chrome'),'');
});
