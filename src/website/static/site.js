'use strict';
const $ = s => document.querySelector(s);
const csrf = $('meta[name="csrf-token"]').content;
const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
let noticeTimer;
function notice(message) { const n = $('#notice'); n.textContent = message; n.hidden = false; clearTimeout(noticeTimer); noticeTimer = setTimeout(() => { n.hidden = true; }, 7000); }
async function api(url, value) {
  const options = value === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json','X-CSRF-Token':csrf}, body:JSON.stringify(value)};
  const response = await fetch(url, options); const data = await response.json();
  if (!response.ok) { if(response.status===401 && url!=='/login') location.href='/login'; throw new Error(data.error || '请求失败'); }
  return data;
}
function guard(fn) { return async event => { try { await fn(event); } catch(error) { notice(error.message); } }; }
document.querySelectorAll('[data-close]').forEach(n => n.addEventListener('click', () => n.closest('dialog').close()));
$('#logout')?.addEventListener('click', guard(async () => { await api('/api/logout',{}); location.href='/login'; }));
document.querySelectorAll('[data-password-toggle]').forEach(button=>button.addEventListener('click',()=>{const input=document.getElementById(button.dataset.passwordToggle);const visible=input.type==='password';input.type=visible?'text':'password';const label=visible?'隐藏密码':'显示密码';button.setAttribute('aria-label',label);button.title=label;button.setAttribute('aria-pressed',String(visible));}));
$('#password-open')?.addEventListener('click',()=>{$('#password-form').reset();$('#password-dialog').showModal();});
const tocToggle=$('.toc-toggle');
tocToggle?.addEventListener('click',()=>tocToggle.setAttribute('aria-expanded',String(tocToggle.getAttribute('aria-expanded')!=='true')));
$('.toc-links')?.addEventListener('click',event=>{if(event.target.closest('a[href^="#"]')&&matchMedia('(max-width:800px)').matches)tocToggle.setAttribute('aria-expanded','false');});
$('#password-form')?.addEventListener('submit',guard(async e=>{e.preventDefault();const f=e.target.elements;if(f.new_password.value!==f.confirmation.value)throw new Error('两次输入的新密码不一致');const submit=e.target.querySelector('[type="submit"]');submit.disabled=true;try{await api('/api/password',{current_password:f.current_password.value,new_password:f.new_password.value,confirmation:f.confirmation.value});f.current_password.value=f.new_password.value=f.confirmation.value='';location.href='/login?password=changed';}finally{submit.disabled=false;}}));
if ($('#login-form')) {
  if(new URLSearchParams(location.search).get('password')==='changed')$('#login-note').textContent='密码已修改，请重新登录。';
  $('#login-form').addEventListener('submit',guard(async e => {e.preventDefault();const f=e.target.elements,submit=e.target.querySelector('[type="submit"]');submit.disabled=true;try{await api('/login',{username:f.username.value,password:f.password.value});f.password.value='';location.href='/';}finally{submit.disabled=false;}}));
}
if ($('#content')) {
  let page='stocks', data=[], watchVersion='', taskData, stocksEnabled=true, editingTask=null, currentJob=null, activeCompany=null, parentId=null;
  let requestId=null, submittedPayload=null, loadGeneration=0, viewState='loading';
  let runDrafts={}, runProtocol=null, runCompany=null;
  let runningTask=null;
  const names={activities:'公司活动',stocks:'股票列表',news:'自选股新闻',reports:'研究报告',plan:'财报日历',jobs:'执行记录',tasks:'调度任务',transcript:'电话会跨季度脉络'};
  const notes={activities:'活动日期按举办地，资料新增日按北京时间。选择缺篇或旧版制作本地网页。',stocks:'新登记公司自动纳入自选股新闻和公开活动资料收集。启停不影响财报下载。',news:'按信息截止日期分组，无法识别时按批次日期归档。列表时间为北京时间。',reports:'阅读业绩摘要、公司定性分析和估值报告。',plan:'按公司和实际财务期间汇总，日期采用官方公布的当地日期。可展开查看业绩公告或发布活动的依据。',jobs:'关闭网页不会取消任务。“运行结束”只表示执行进程已结束，交付结果和缺口请查看详情。',tasks:'由原调度 Agent 处理请求。维护是否生效、手动请求是否受理，请查看“执行记录”。',transcript:'按观察区间查看管理层的说法、行动与结果。如有季度总结，可从报告正文链接打开。'};
  const states={queued:'等待执行',running:'执行中',finished:'运行结束',failed:'失败',interrupted:'已中断，需核对',interrupted_checked:'中断已核对',dispatching:'正在投递',submitted:'已投递，待回执',unknown:'结果未核清',applied:'已生效',needs_input:'待补充'};
  const jobState=job=>job.payload.action==='schedule'&&job.payload.operation==='run'&&job.status==='applied'?'手动请求已受理':(states[job.status]??job.status);
  function button(text, fn, cls='link-button') {const b=el('button',text,cls); b.type='button';b.addEventListener('click',guard(fn));return b;}
  function link(text,url) {const a=el('a',text);a.href=url;return a;}
  function table(headers, rows) {
    const wrap=el('div',undefined,'table-wrap '+page+'-table'), t=el('table');
    const head=t.createTHead().insertRow(), body=t.createTBody();
    for (const label of headers) head.append(el('th',label));
    for (const cells of rows) {
      const row=body.insertRow();
      cells.forEach((value,i)=>{
        const cell=row.insertCell();
        cell.dataset.label=headers[i];
        cell.append(value instanceof Node?value:document.createTextNode(String(value??'未知')));
      });
    }
    wrap.append(t);
    return wrap;
  }
  function documentCard(doc, heading='h2') {
    const card=el('article',undefined,'card'), title=el(heading);title.append(link(doc.display.title,doc.url));card.append(title);
    if(doc.display.subtitle)card.append(el('p',doc.display.subtitle,'document-subtitle'));
    const details=el('details',undefined,'document-details'), fields=el('dl',undefined,'document-fields');details.append(el('summary','详细信息'));
    for(const field of doc.display.details)fields.append(el('dt',field.label),el('dd',field.value));details.append(fields);card.append(details);return card;
  }
  function searchMatch(row) {const q=$('#search').value.trim().toLowerCase();return !q||JSON.stringify(row).toLowerCase().includes(q);}
  function configureFilters(values) {const selected=$('#filter').value;$('#filter').replaceChildren(new Option('全部状态',''),...values.map(v=>new Option(v,v)));if(values.includes(selected))$('#filter').value=selected;}
  function disclosureGroups(items) {
    const groups=new Map();
    for(const item of items){
      if(!['待确认日期','待披露','到期待核查'].includes(item.status))continue;
      const supportingEvent=/电话会|电话会议|電話會|電話會議|业绩说明会|業績說明會|\bcall\b|presentation|演示|filing|申报|申報/i.test(item.target.name);
      const releaseEvent=item.target.category==='event'&&!supportingEvent&&/(?:业绩|業績)(?:公布|公告|发布|發布)|(?:财报|财务|財報|財務)(?:公布|发布|發布)|(?:earnings|results)\s+(?:announcement|release)/i.test(item.target.name);
      if(item.target.category!=='R'&&!releaseEvent)continue;
      const key=JSON.stringify([item.company.directory,item.period.fiscal_year,item.period.fiscal_period]);
      if(!groups.has(key))groups.set(key,{key,company:item.company,period:item.period,items:[]});
      groups.get(key).items.push(item);
    }
    for(const group of groups.values()){
      const reports=group.items.filter(item=>item.target.category==='R'&&item.planned_release.date!==null);
      const events=group.items.filter(item=>item.target.category==='event'&&item.planned_release.date!==null);
      // An event on another date can describe an independent market arrangement.
      // Keep that disagreement visible rather than assigning one market's R date to it.
      const dates=[...new Set([...reports,...events].map(item=>item.planned_release.date))];
      group.date=dates.length===1?dates[0]:null;
      group.dateLabel=dates.length>1?'日期待核实':'日期待定';
      group.sources=[...reports,...events].flatMap(item=>item.links);
      group.securities=[...new Map(group.items.flatMap(item=>item.company.securities).map(security=>[JSON.stringify([security.market,security.ticker]),security])).values()];
    }
    return [...groups.values()].sort((a,b)=>Number(a.date===null)-Number(b.date===null)||(a.date??'').localeCompare(b.date??'')||a.company.name.localeCompare(b.company.name,'zh-CN')||a.key.localeCompare(b.key));
  }
  function disclosureRow(group) {
    const company=el('div',group.company.name);
    company.append(el('span',group.securities.map(s=>s.ticker).join(' / '),'muted'),el('span',group.period.fiscal_year+' '+group.period.fiscal_period,'muted'));
    const when=el('div',undefined,'plan-date');
    if(group.date){
      const [year,month,day]=group.date.split('-'),text=year+'年'+Number(month)+'月'+Number(day)+'日';
      const source=group.sources.find(ref=>/^https?:\/\//.test(ref.url??''));
      if(source){const date=link(text,source.url);date.title='查看财报发布日期的官方来源';when.append(date);}else when.textContent=text;
    } else {when.textContent=group.dateLabel;when.classList.add('muted');}
    const details=el('details',undefined,'plan-details');details.append(el('summary','披露依据（'+group.items.length+'项）'));
    for(const item of group.items){
      const section=el('section',undefined,'plan-item'), fields=el('dl',undefined,'document-fields');
      section.append(el('h3',item.target.name));
      const values=[['计划标识',item.id],['资料或事件类别',item.target.category],['公司',item.company.name],
        ['证券与市场（身份）',item.company.securities.map(s=>s.market+':'+s.ticker).join(' · ')],
        ['实际财务期间',item.period.fiscal_year+' '+item.period.fiscal_period],['期间结束日',item.period.period_end??'未知'],
        ['原计划日期',item.planned_release.date??'日期未确认'],['原时间',item.planned_release.time_text??'时间未确认'],
        ['原时区',item.planned_release.timezone??'时区未确认'],['状态',item.status],['最近核查',item.last_checked_at]];
      if(item.period.label)values.push(['期间原表述',item.period.label]);
      if(item.notes)values.push(['说明',item.notes]);
      for(const [name,value] of values)fields.append(el('dt',name),el('dd',value));
      const sources=el('dd');for(const ref of item.links){const p=el('p');p.append(ref.url?link(ref.label,ref.url):el('span',ref.label));sources.append(p);}
      fields.append(el('dt','来源'),sources);section.append(fields);details.append(section);
    }
    when.append(details);
    return [company,when];
  }
  function setViewState(value){viewState=value;for(const name of ['#search','#filter','#add'])$(name).disabled=value!=='ready';}
  const emptyMessages = {
    stocks:'暂无启用的公司。',
    plan:'暂无待跟进的财报发布日期。',
    news:'暂无自选股新闻。',
    reports:'暂无研究报告。',
    transcript:'暂无电话会跨季度脉络。'
  };
  const chosen = new Set();
  let warnings=[], runActivities=null;
  const activityLabel = row => [row.company, row.event_date || '日期待核', row.title].join(' · ');
  function activityLink(label,url) {
    const a=link(label,url);
    a.target='_blank';a.rel='noopener';
    return a;
  }
  function showActivities(content, status) {
    const kind=$('#activity-kind').value, order=$('#activity-date').value;
    const query=$('#search').value.trim().toLowerCase();
    const rows=data.filter(r=>(!kind || r.category===kind) && (!status || r.status===status)
      && [activityLabel(r),r.display_name,r.ticker,r.latest_added_date].join(' ').toLowerCase().includes(query))
      .sort((a,b)=>(b[order]||'').localeCompare(a[order]||''));
    for(const warning of warnings)content.append(el('p',warning,'error'));
    if (!data.length) {
      if(!warnings.length) content.append(el('p','暂无已收录的公司活动。','empty'));
      return;
    }
    const bar=el('div',undefined,'activity-bar row-actions');
    const selected=()=>data.filter(r=>chosen.has(r));
    const start=button('制作所选',()=>openRun('activity',null,null,selected()),'primary');
    const clear=button('清空选择',()=>{chosen.clear();show();});
    function update(){
      start.textContent='制作所选（'+chosen.size+'）';
      start.disabled=!chosen.size;
      clear.hidden=!chosen.size;
    }
    const missing=rows.filter(r=>r.status==='缺篇');
    bar.append(el('span',rows.length+' 场 · 缺篇 '+missing.length+' 场','muted'));
    if($('#run-form option[value="activity"]')){
      if(missing.length)bar.append(button('选择当前缺篇',()=>{chosen.clear();for(const r of missing)chosen.add(r);show();}));
      bar.append(clear,start);
      update();
    }else bar.append(el('span','尚未登记活动双语协议，仅供阅读。','muted'));
    if(data.some(r=>r.page))bar.append(activityLink('活动报告库 ↗','/public-events/index.html'));
    content.append(bar);
    if(!rows.length){content.append(el('p','没有匹配的活动。','empty'));return;}
    content.append(table(['公司 / 活动日期','场次 / 资料','活动网页'],rows.map(r=>{
      const company=el('div'), label=el('label',undefined,'activity-company');
      const canMake=r.selection && $('#run-form option[value="activity"]');
      if(canMake){
        const box=el('input');box.type='checkbox';box.checked=chosen.has(r);
        box.setAttribute('aria-label','选择 '+activityLabel(r));
        box.addEventListener('change',()=>{if(box.checked)chosen.add(r);else chosen.delete(r);update();});
        label.append(box);
      }
      label.append(el('strong',r.company));
      company.append(label,el('span',[r.ticker,r.event_date||'日期待核'].filter(Boolean).join(' · '),'muted'));
      const event=el('div');
      event.append(el('span',r.category,'activity-tag'),el('span',r.title));
      const detail=el('details'), types={reading:'原稿',bilingual:'对照稿',audio:'录音',attachment:'附件'};
      const kinds=[...new Set(r.materials.map(m=>types[m.kind]))];
      detail.append(el('summary',(kinds.join(' · ')||'资料')+'　新增 '+(r.latest_added_date||'日期待核')));
      for(const m of r.materials){
        const line=el('p');line.append(m.url?activityLink(m.label,m.url):el('span',m.label+'（未开放）'));detail.append(line);
      }
      if(r.limitations)detail.append(el('p',r.limitations,'muted'));
      event.append(detail);
      const actions=el('div',undefined,'activity-actions');
      actions.append(el('span',r.status,'status'));
      if(r.page)actions.append(activityLink(r.status==='旧版'?'阅读旧版':'阅读 ↗','/public-events/'+encodeURIComponent(r.page)));
      if(canMake)actions.append(button(r.status==='缺篇'?'制作活动网页':'更新活动网页',()=>openRun('activity',null,null,[r])));
      if(r.reason)actions.append(el('span',r.reason,'muted'));
      return [company,event,actions];
    })));
  }
  for(const id of ['#activity-kind','#activity-date'])$(id).addEventListener('change',show);
  function show() {
    if(viewState!=='ready')return;
    const content=$('#content');content.replaceChildren();
    const filter=$('#filter').value;
    if(page==='activities')return showActivities(content, filter);
    let rows=data.filter(searchMatch);
    if (!data.length && emptyMessages[page]) {
      const message = page==='stocks' && !stocksEnabled ? '暂无停用的公司。' : emptyMessages[page];
      content.append(el('p',message,'empty'));
      return;
    }
    if(page==='stocks') {
      const available = new Set(Array.from($('#run-form').elements.protocol.options, option => option.value));
      const shortcuts = [
        ['download', '下载财报'],
        ['transcript', '译稿与季度总结'],
        ['transcript_timeline', '梳理跨季度脉络'],
      ].filter(([protocol]) => available.has(protocol));
      content.append(table(['公司 / 证券提示',watchVersion ? '新闻与公开活动' : '自定义名单','电话会梳理','操作'],rows.map(c => {
        const company = el('div', c.display_name);
        if (c.securities.length) company.append(el('span', c.securities.map(s => s.market + ':' + s.ticker).join(' · '), 'muted'));
        const actions = el('div', undefined, 'row-actions');
        if (watchVersion) actions.append(button(c.enabled ? '停用' : '重新启用', () => toggleCompany(c, watchVersion)));
        for (const [protocol, label] of shortcuts) {
          actions.append(button(label, () => openRun(protocol, c)));
        }
        return [company, el('span', c.enabled ? '启用' : '停用', 'status'), button('查看电话会梳理', () => load('transcript', c.company_id)), actions];
      })));
    } else if(['news','reports','transcript'].includes(page)) {
      if(page==='news') {
        const groups=new Map();for(const doc of rows){const key=doc.display.group_date??'unknown';if(!groups.has(key))groups.set(key,[]);groups.get(key).push(doc);}
        for(const documents of groups.values()){const section=el('section',undefined,'document-group');section.append(el('h2',documents[0].display.group_label));for(const doc of documents)section.append(documentCard(doc,'h3'));content.append(section);}
      } else if(page==='reports') {
        const groups=new Map();for(const doc of rows){const key=doc.display.version_group??('file:'+doc.path);if(!groups.has(key))groups.set(key,[]);groups.get(key).push(doc);}
        for(const documents of groups.values()){const card=documentCard(documents[0]);if(documents.length>1){const history=el('details',undefined,'report-history');history.append(el('summary','历史版本（'+(documents.length-1)+'）'));for(const doc of documents.slice(1))history.append(documentCard(doc,'h3'));card.append(history);}content.append(card);}
      } else for(const doc of rows)content.append(documentCard(doc));
    } else if(page==='plan') {
      content.append(table(['公司','财报发布日期'],rows.map(disclosureRow)));
    } else if(page==='jobs') {
      if(filter)rows=rows.filter(x=>jobState(x)===filter);
      content.append(table(['任务','提交时间','状态','详情'],rows.map(x=>[x.payload.action==='schedule'?(x.payload.operation==='run'?'立即执行 · ':'')+x.payload.task:$('#run-form').elements.protocol.querySelector('option[value="'+x.payload.protocol+'"]')?.textContent??x.payload.protocol,new Date(x.created).toLocaleString(),jobState(x),button('查看',()=>showJob(x))])));
    } else if(page==='tasks') {
      const status=taskData.recorded;content.append(el('p','调度记录：'+(status.status??'未知')+' · 下次唤醒（记录）：'+(status.next_wake??'未知'),'meta'));
      content.append(el('p',taskData.connection.message,'meta'));
      const cron=el('details'), summary=el('summary','当前触发配置');cron.append(summary,el('pre',taskData.crontab));content.append(cron);
      content.append(table(['任务','操作'],rows.map(x=>{const actions=el('div',undefined,'row-actions');const run=button('立即执行',()=>openTaskRun(x));run.disabled=!taskData.available;actions.append(button('查看 / 修改',()=>editTask(x)),run);return [x.name,actions];})));
    }
    if(!rows.length)content.append(el('p',data.length?'没有符合筛选条件的记录。':'当前没有可展示的记录。','empty'));
  }
  async function load(next=page, company=next===page?activeCompany:null) {
    const generation=++loadGeneration, target=next;if(target!==page||company!==activeCompany)$('main').scrollTop=0;setViewState('loading');data=[];
    page=target;activeCompany=company;$('#page-title').textContent=names[target];$('#page-note').textContent=notes[target];$('#run-open').hidden=target==='tasks'||target==='activities';
    chosen.clear();warnings=[];
    $('#activity-kind').hidden=$('#activity-date').hidden=target!=='activities';
    if(target!=='activities')$('#activity-kind').value='';
    $('#search').placeholder=target==='activities'?'搜索公司、活动或日期':'搜索公司、证券或事项';
    $('#filter').hidden=target==='plan';$('#add').hidden=target!=='tasks';$('#search').value='';
    document.querySelectorAll('[data-page]').forEach(n=>n.setAttribute('aria-current',n.dataset.page===target?'page':'false'));
    $('#content').replaceChildren(el('p','正在读取…','empty'));
    try {
      const routes={activities:'/api/activities',stocks:stocksEnabled?'/api/companies':'/api/companies?enabled=false',plan:'/api/plan',jobs:'/api/jobs',tasks:'/api/tasks'};
      const value=await api(routes[target]??('/api/documents/'+target+(company?'?company='+encodeURIComponent(company):'')));
      if(generation!==loadGeneration)return;
      if(target==='stocks'){
        data=value.value.companies;
        watchVersion=value.editable ? value.version : null;
        $('#filter').replaceChildren(new Option('已启用','enabled'), new Option('已停用','disabled'));
        $('#filter').value=stocksEnabled?'enabled':'disabled';
        $('#page-note').textContent = (stocksEnabled?'已启用':'已停用')+' '+data.length+' 家。'+
          (watchVersion ? notes.stocks : '自定义名单只读。这里的状态仅供查看，任务使用共用的停用设置。')+
          (value.unmatched_count ? ' 另有 '+value.unmatched_count+' 个停用名称未匹配登记。' : '');
      }
      else if(target==='activities'){
        data=value.items;warnings=value.warnings;
        configureFilters(['缺篇','同版','旧版','待核']);
      }
      else if(target==='plan'){data=disclosureGroups(value.items);$('#page-note').textContent=notes[target]+(value.updated_at?' 更新于 '+value.updated_at:'');configureFilters([]);}
      else if(target==='jobs'){data=value;configureFilters([...new Set(data.map(jobState))]);}
      else if(target==='tasks'){taskData=value;data=value.items;configureFilters([]);}
      else {data=value;configureFilters([]);}
      setViewState('ready');show();
    } catch(error){if(generation!==loadGeneration)return;setViewState('error');data=[];$('#content').replaceChildren(el('p',error.message,'error'));}
  }
  async function toggleCompany(company, version) {
    const action = company.enabled ? '停用' : '重新启用';
    if(!confirm('确认'+action+'“'+company.display_name+'”的自选股新闻和公开活动资料收集？从下一轮生效，已开始的任务和财报下载不受影响。'))return;
    await api('/api/companies',{name:company.company_id,enabled:!company.enabled,version});
    notice('已'+action+'“'+company.display_name+'”');
    if(page==='stocks')await load('stocks');
  }
  $('#add').addEventListener('click',()=>editTask());
  function beginRequest(){
    // getRandomValues also works on a plain HTTP LAN origin.
    const bytes=crypto.getRandomValues(new Uint8Array(16));
    bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;
    const hex=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
    requestId=[hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
    submittedPayload=null;
  }
  async function submitJob(payload){const serialized=JSON.stringify(payload);if(submittedPayload && submittedPayload!==serialized){beginRequest();payload.id=requestId;}submittedPayload=JSON.stringify(payload);await api('/api/jobs',payload);}
  function initialRunPrompt(company){
    if (!company) return '';
    const securities = company.securities.map(s => s.market + ':' + s.ticker).join('、');
    return '公司：' + company.display_name + (securities ? '（' + securities + '）' : '');
  }
  function showRunInputHelp(form) {
    const continuing = parentId !== null;
    $('#run-title').textContent = continuing ? '补充 / 继续原任务' : '发起研究任务';
    form.prompt.placeholder = continuing ? '如有补充，填写要调整的要求' : '输入公司名称或证券代码';
    $('#run-input-note').textContent = continuing
      ? '沿用原任务已核定的范围、信息截止和时区，接着上次的进度执行。如需调整，请写明变更。'
      : '一般只需填写公司名称或证券代码。你明确填写的要求优先，其余按所选协议的默认输入执行。预填的多地证券仅用于识别公司。';
    const guide = $('#run-protocol-note');
    guide.textContent = continuing ? '' : (form.protocol.selectedOptions[0]?.dataset.guide ?? '');
    guide.hidden = !guide.textContent;
  }
  function openRun(protocol=null, company=null, parent=null, activities=null) {
    beginRequest();
    parentId = parent?.id ?? null;
    const form = $('#run-form');
    form.reset();
    const fields = form.elements;
    if (protocol) fields.protocol.value = protocol;
    runActivities=activities;
    fields.protocol.disabled = !!parent || !!activities;
    const list=$('#run-activities');
    list.replaceChildren();list.hidden=!activities;
    const submit=form.querySelector('button.primary');
    submit.disabled=!!activities && submit.dataset.ready!=='yes';
    fields.prompt.required=!activities;
    runDrafts = Object.create(null);
    runProtocol = fields.protocol.value;
    runCompany = company;
    fields.prompt.value = parent ? '继续原任务。补充说明：\n' : initialRunPrompt(company);
    showRunInputHelp(fields);
    if(activities){
      $('#run-title').textContent='制作活动网页 · '+activities.length+' 场';
      for(const row of activities)list.append(el('li',activityLabel(row)));
      fields.prompt.placeholder='可补充资料要求或范围限制（选填）';
      $('#run-input-note').textContent='仅处理以上场次，制作本地网页，中文原文直接保留，英文逐段翻译。对外发布需另行授权。';
    }
    $('#run-dialog').showModal();
  }
  $('#run-form').elements.protocol.addEventListener('change', () => {
    const fields = $('#run-form').elements;
    runDrafts[runProtocol] = fields.prompt.value;
    runProtocol = fields.protocol.value;
    fields.prompt.value = runDrafts[runProtocol] ?? initialRunPrompt(runCompany);
    showRunInputHelp(fields);
  });
  $('#run-open').addEventListener('click',()=>openRun());
  $('#run-form').addEventListener('submit',guard(async e=>{e.preventDefault();const f=e.target.elements;const payload={id:requestId,action:'execute',protocol:f.protocol.value,prompt:f.prompt.value};if(parentId)payload.parent_id=parentId;
    if(runActivities){
      payload.activities=runActivities.map(row=>row.selection);
      if(!payload.prompt.trim())payload.prompt='为所选场次制作本地网页，中文原文直接保留，英文逐段翻译。';
    }
    const submit=e.target.querySelector('button.primary');
    submit.disabled=true;
    try{await submitJob(payload);}catch(error){$('#run-input-note').textContent=error.message;return;}finally{submit.disabled=false;}
    $('#run-dialog').close();notice('请求已保存');await load('jobs');}));
  function editTask(task=null){editingTask=task;beginRequest();const f=$('#task-form');f.reset();f.elements.task.value=task?.name??'';f.elements.task.readOnly=!!task;f.elements.definition.value=task?.definition??'';f.elements.schedule.value=task?taskData.crontab:'';$('#task-delete').hidden=!task;$('#task-title').textContent=task?'修改调度任务':'新增调度任务';f.querySelector('button.primary').disabled=!taskData.available;$('#task-delete').disabled=!taskData.available;$('#task-dialog').showModal();}
  async function saveTask(operation){const f=$('#task-form').elements;await submitJob({id:requestId,action:'schedule',operation,task:f.task.value,definition:f.definition.value,schedule:f.schedule.value,version:editingTask?.version??taskData.version});$('#task-dialog').close();notice('维护请求已保存，等待原调度 Agent 处理');await load('jobs');}
  $('#task-form').addEventListener('submit',guard(async e=>{e.preventDefault();await saveTask(editingTask?'update':'create');}));
  $('#task-delete').addEventListener('click',guard(async()=>{if(confirm('确认请求删除该任务？生效后将停止后续触发，取消尚未派发的手动请求。已派发的任务继续执行，历史记录保留。'))await saveTask('delete');}));
  const manualForm=$('#task-run-form');
  const manualError=$('#task-run-error');
  function showManualError(message) {
    manualError.textContent=message;
    manualError.hidden=false;
  }
  function updateScope() {
    manualError.hidden=true;
    const {mode,scope}=manualForm.elements;
    const limited=mode.value==='limited';
    $('#scope-label').hidden=!limited;
    scope.disabled=!limited;
    scope.required=limited;
    scope.setCustomValidity('');
  }
  function openTaskRun(task) {
    runningTask=task;
    beginRequest();
    manualForm.reset();
    updateScope();
    $('#task-run-name').textContent=task.name;
    $('#task-run-dialog').showModal();
  }
  manualForm.elements.mode.addEventListener('change',updateScope);
  manualForm.elements.scope.addEventListener('input',()=>manualForm.elements.scope.setCustomValidity(''));
  manualForm.addEventListener('submit',guard(async e=>{
    e.preventDefault();
    const submit=manualForm.querySelector('[type="submit"]');
    const {mode,scope}=manualForm.elements;
    if(submit.disabled||!mode.value)return;
    manualError.hidden=true;
    const text=scope.value.trim();
    if(mode.value==='limited'&&(!text||text==='whole')){
      scope.setCustomValidity('请写明具体限制。执行整项请在上方明确选择。');
      scope.reportValidity();
      return;
    }
    const payload={id:requestId,action:'schedule',operation:'run',task:runningTask.name,
      version:runningTask.version,scope:mode.value==='whole'?'whole':text};
    if(submittedPayload && submittedPayload!==JSON.stringify(payload)){
      return showManualError('上次提交结果待核对。请先查执行记录，确认后重新发起不同范围的请求。');
    }
    submit.disabled=true;
    try {
      try { await submitJob(payload); }
      catch(error) { showManualError(error.message); return; }
      $('#task-run-dialog').close();
      notice('手动请求已保存，等待原调度 Agent 受理');
      await load('jobs');
    } finally { submit.disabled=false; }
  }));
  function manualInput(payload) {
    const scope=payload.scope==='whole'?'按任务定义执行整项':payload.scope||'旧请求未记录范围，请核对原授权';
    return '立即执行：'+payload.task+'\n本次执行范围：'+scope;
  }
  function showJob(job){currentJob=job;const n=$('#job-content');n.replaceChildren(el('p',jobState(job)));if(job.payload.operation==='run')n.append(el('p','“手动请求已受理”表示原调度已登记请求。实际执行进度和结果请查原调度记录。','meta'));if(job.receipt_error)n.append(el('p',job.receipt_error,'error'));const result=job.result;if(result){const final=result.runner?.final_answer??result.summary??result.error??result.message;if(final)n.append(el('pre',final));if(result.exit_code!==undefined)n.append(el('p','实际退出码：'+result.exit_code+' · 耗时：'+Math.round(result.elapsed_seconds??0)+'秒','meta'));}if(job.payload.activities)n.append(el('pre',job.payload.activities.map(activityLabel).join('\n')));const prompt=el('details');prompt.append(el('summary','本次输入'),el('pre',job.payload.prompt??job.payload.definition??manualInput(job.payload)));n.append(prompt);if(job.status==='interrupted')n.append(button('确认原执行已结束',async()=>{if(!confirm('请先核对原执行进程已经结束，且已记录其实际副作用。确认后才恢复后续队列；不会重派原请求。'))return;await api('/api/jobs/'+job.id+'/reconcile',{confirmed:true});$('#job-dialog').close();await load('jobs');}));if(job.payload.action==='execute'&&['finished','failed','interrupted_checked'].includes(job.status))n.append(button('补充 / 继续',()=>{$('#job-dialog').close();openRun(job.payload.protocol,null,job);}));const logs=el('div',undefined,'log-actions');logs.id='job-log-actions';for(const channel of ['stdout','stderr','events.jsonl','runtime.stderr'])logs.append(button('查看 '+channel,()=>loadLog(job.id,channel),'log-button'));n.append(logs);$('#job-dialog').showModal();}
  async function loadLog(id,channel){let offset=0;const pre=el('pre','');$('#job-content').append(pre);for(;;){const value=await api('/api/jobs/'+id+'/log?channel='+channel+'&offset='+offset);pre.textContent+=value.text;offset=value.next_offset;if(value.eof)break;}}
  document.querySelectorAll('[data-page]').forEach(n=>n.addEventListener('click',()=>load(n.dataset.page)));
  $('#refresh').addEventListener('click',()=>load());$('#search').addEventListener('input',show);$('#filter').addEventListener('change',()=>{
    if(page!=='stocks')return show();
    stocksEnabled=$('#filter').value==='enabled';
    load('stocks');
  });
  load();
}
