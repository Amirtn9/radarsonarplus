'use strict';
// Global multi-region relay controls. Every mutation remains behind the admin API.
(() => {
  const byId = id => document.getElementById(id);
  const node = (tag, text, cls) => {
    const item = document.createElement(tag);
    if (text !== undefined && text !== null) item.textContent = String(text);
    if (cls) item.className = cls;
    return item;
  };
  const locationName = value => value === 'ir' ? 'ایران' : value === 'ext' ? 'خارج' : 'نامشخص';
  let current = [],loadSequence=0,activeRoutes=new Set(),jobs=new Map(),selected=new Set(),busy=false,loading=false;
  const fa=value=>Number(value).toLocaleString('fa-IR');
  const isActive=item=>!!(item.enabled&&item.approved);
  const authorized=item=>!!(item.owned_by_admin||item.owner_opted_in);
  const enrolled=item=>!!(item.tls_enrolled&&item.token_configured);
  const pending=item=>['queued','running'].includes(jobs.get(Number(item.id))?.state);
  const canActivate=item=>authorized(item)&&enrolled(item)&&!isActive(item)&&!pending(item);
  const canInstall=item=>!!item.owned_by_admin&&!enrolled(item)&&!pending(item)&&!isActive(item);
  const canDisable=item=>isActive(item);
  const selectable=item=>canActivate(item)||canInstall(item)||canDisable(item);
  const matchesState=(item,filter)=>filter==='all'||(filter==='active'&&isActive(item))||
    (filter==='ready'&&canActivate(item))||(filter==='install'&&item.owned_by_admin&&!enrolled(item))||
    (filter==='restricted'&&!selectable(item)&&!pending(item));
  const chosen=predicate=>current.filter(item=>selected.has(Number(item.id))&&predicate(item)).map(item=>Number(item.id));
  const visible=()=>{
    const search=(byId('relay-search')?.value||'').trim().toLowerCase(),region=byId('relay-region-filter')?.value||'all',filter=byId('relay-state-filter')?.value||'all';
    return current.filter(item=>(region==='all'||item.location_type===region)&&matchesState(item,filter)&&
      (!search||[item.name,item.ip,String(item.id)].some(value=>String(value||'').toLowerCase().includes(search))));
  };
  function updateSelection(){
    const visibleSelectable=visible().filter(selectable),all=byId('relay-select-all');
    if(all){all.checked=visibleSelectable.length>0&&visibleSelectable.every(item=>selected.has(Number(item.id)));
      all.indeterminate=!all.checked&&visibleSelectable.some(item=>selected.has(Number(item.id)));all.disabled=busy||loading||!visibleSelectable.length;}
    const count=byId('relay-selection-count');if(count)count.textContent=fa(selected.size)+' انتخاب';
    for(const [id,predicate,label] of [['relay-approve-selected',canActivate,'فعال‌سازی'],['relay-install-selected',canInstall,'نصب و فعال‌سازی'],['relay-disable-selected',canDisable,'غیرفعال‌سازی']]){
      const button=byId(id),n=chosen(predicate).length;if(button){button.disabled=busy||loading||!n;button.textContent=label+(n?' ('+fa(n)+')':'');}
    }
    const clear=byId('relay-clear-selection');if(clear)clear.disabled=busy||loading||!selected.size;
    for(const checkbox of document.querySelectorAll('#relay-candidates .relay-check')){
      const item=current.find(row=>Number(row.id)===Number(checkbox.value));
      checkbox.checked=selected.has(Number(checkbox.value));checkbox.disabled=busy||loading||!item||!selectable(item);
      checkbox.closest('.relay-candidate').dataset.selected=String(checkbox.checked);
    }
    for(const button of document.querySelectorAll('#relay-candidates .relay-mutation'))button.disabled=busy||loading;
  }
  function cardState(item){
    if(pending(item))return ['install',jobs.get(Number(item.id)).state==='queued'?'نصب در صف':'نصب در حال اجرا'];
    if(activeRoutes.has(Number(item.id))&&navigator.onLine!==false&&window.SonarAgentCards.fresh(item.last_probe_at))return ['route','مسیر جایگزین آماده'];
    if(isActive(item))return ['active','تأیید شده · هنوز در مسیر نیست'];
    if(canActivate(item))return ['ready','قابل فعال‌سازی'];
    if(!authorized(item))return ['restricted','مجوز اشتراک ثبت نشده'];
    if(!enrolled(item))return ['install','نیازمند نصب / تعمیر Agent'];
    return ['restricted','فعلاً غیرقابل فعال‌سازی'];
  }
  function renderCards(){
    const candidates=byId('relay-candidates'),summary=byId('relay-summary');if(!candidates)return;
    const rows=visible(),availableIds=new Set(rows.filter(selectable).map(item=>Number(item.id)));
    selected=new Set([...selected].filter(id=>availableIds.has(id)));
    if(summary){summary.replaceChildren();for(const [label,count] of [['کل سرورها',current.length],['فعال در استخر',current.filter(isActive).length],
      ['مسیر آماده در آخرین دریافت',activeRoutes.size],['قابل فعال‌سازی',current.filter(canActivate).length]]){
      const stat=node('div');stat.append(node('strong',fa(count)),node('small',label));summary.append(stat);
    }}
    candidates.replaceChildren();
    if(!rows.length)candidates.append(node('p',current.length?'سروری با این فیلتر پیدا نشد.':'سرور فعالی برای مدیریت Agent پیدا نشد.','muted'));
    for(const item of rows){
      const card=node('article',null,'relay-candidate'),header=node('div',null,'relay-candidate-head');
      const checkbox=document.createElement('input');checkbox.type='checkbox';checkbox.className='relay-check';checkbox.value=String(item.id);
      checkbox.setAttribute('aria-label',`انتخاب Agent ${item.name||item.id}`);
      checkbox.addEventListener('change',()=>{if(checkbox.checked)selected.add(Number(item.id));else selected.delete(Number(item.id));updateSelection();});
      header.append(checkbox,node('strong',item.name||`سرور #${item.id}`),node('span',locationName(item.location_type),'relay-region'));card.append(header);
      const [kind,label]=cardState(item),status=node('div',null,'relay-card-status'),badge=node('span',label,'relay-state');badge.dataset.status=kind;
      status.append(badge);if(isActive(item))status.append(node('span',`اولویت ${fa(item.route_priority??100)}`,'relay-state'));card.append(status);
      const meta=node('div',null,'relay-meta');meta.append(node('bdi',`#${item.id}`),node('bdi',`${item.ip||'—'} / SSH ${item.port||'—'}`),node('bdi',`WSS ${item.ws_port||'—'}`));card.append(meta);
      const consent=item.owned_by_admin?'متعلق به مدیر اصلی':item.owner_opted_in?'اشتراک مجاز · تأیید یک‌باره مالک':'اشتراک مجاز نشده؛ نیازمند اجازه مالک';
      card.append(node('p',consent,'relay-owner'));
      const actions=window.SonarAgentCards.attach(card,item,{showIdentity:false,showOwnerHint:false});
      const addAction=(label,cls,fn)=>{const button=node('button',label,'relay-mutation '+(cls||''));button.type='button';button.onclick=fn;actions.append(button);};
      if(canActivate(item))addAction('فعال‌سازی','primary',()=>applyAction('approve',[Number(item.id)]));
      if(canInstall(item))addAction('نصب و فعال‌سازی','primary',()=>applyAction('install',[Number(item.id)]));
      if(isActive(item)){addAction('تنظیم اولویت','',()=>priorityDialog(item));addAction('غیرفعال‌سازی','destructive',()=>applyAction('disable',[Number(item.id)]));}
      if(authorized(item)&&!item.owned_by_admin&&!enrolled(item)&&!isActive(item))card.append(node('p','مالک باید Agent را نصب یا تعمیر کند؛ سپس از همین صفحه فعال می‌شود.','relay-owner'));
      const job=jobs.get(Number(item.id));
      if(job&&['failed','needs_review'].includes(job.state)&&!enrolled(item))card.append(node('p','آخرین نصب نیازمند بررسی است؛ جزئیات سرور یا بخش نصب Agent را باز کنید.','relay-owner'));
      candidates.append(card);
    }
    updateSelection();
  }
  async function applyAction(action,ids){
    if(busy||loading||!ids.length)return;
    const options={
      approve:{limit:30,prompt:`فعال‌سازی ${fa(ids.length)} Agent مجاز؟ نود پس از heartbeat موفق وارد مسیرهای جایگزین می‌شود.`,success:'تأیید ثبت شد؛ ورود به مسیر پس از آزمون موفق.'},
      install:{limit:12,prompt:`نصب/تعمیر Agent روی ${fa(ids.length)} سرور متعلق به مدیر اصلی و فعال‌سازی پس از اعتبارسنجی WSS؟ این عملیات روی سرور واقعی اجرا می‌شود.`,success:'نصب در صف قرار گرفت؛ پس از آزمون موفق فعال می‌شود.'},
      disable:{limit:30,prompt:`غیرفعال‌سازی ${fa(ids.length)} Agent انتخاب‌شده؟ نصب Agent و پایش شخصی حذف نمی‌شود.`,success:'Agentهای انتخاب‌شده از استخر خارج شدند.'}
    };
    const option=options[action];if(ids.length>option.limit){toast(`حداکثر ${fa(option.limit)} سرور را در یک مرحله انتخاب کنید.`);return;}
    busy=true;updateSelection();
    try{
      if(!await window.SonarUI.confirm(option.prompt))return;
      if(action==='install')await jsonPost('/api/fleet/install',{server_ids:ids,port_mode:'stored',confirmed:true});
      else await jsonPost('/api/fleet/approve',{server_ids:ids,enabled:action==='approve'});
      ids.forEach(id=>selected.delete(id));toast(option.success);await load();
    }catch(error){toast('عملیات انجام نشد: '+error.message);await load();}
    finally{busy=false;updateSelection();}
  }

  async function load() {
    const sequence=++loadSequence;
    const order = byId('relay-fallback-order');
    const candidates = byId('relay-candidates');
    const status = byId('relay-status');
    if (!order || !candidates) return;
    loading=true;updateSelection();
    order.replaceChildren(node('p', 'در حال دریافت مسیرهای سالم...', 'muted'));
    candidates.replaceChildren(node('p', 'در حال دریافت وضعیت Agentها...', 'muted'));
    try {
      const [result,installJobs] = await Promise.all([request('/api/fleet/relays'),request('/api/fleet/install/jobs').catch(()=>[])]);
      if(sequence!==loadSequence)return;
      current = (result.nodes || []).filter(item=>item&&Number.isSafeInteger(Number(item.id))&&Number(item.id)>0);
      jobs=new Map();for(const job of Array.isArray(installJobs)?installJobs:[]){const id=Number(job.server_id);if(!jobs.has(id))jobs.set(id,job);}
      byId('relay-strategy').value = result.policy || 'balanced';
      order.replaceChildren();
      const pool = result.fallback_order || [];activeRoutes=new Set(pool.map(item=>Number(item.id)));
      if (!pool.length) {
        order.append(node('p', 'فعلاً Agent پشتیبان واجد شرایط وجود ندارد. Agent باید TLS-enrolled باشد و heartbeat موفق پنج دقیقه اخیر داشته باشد.', 'muted'));
      }
      pool.forEach((item, index) => {
        const card = node('article', null, 'relay-order-card');
        card.append(node('span', String(index + 2).padStart(2, '0'), 'relay-order-number'));
        const body = node('div', null, 'relay-order-body');
        body.append(node('strong', item.name || `Agent #${item.id}`));
        body.append(node('small', `${locationName(item.location_type)} · اولویت ${item.priority} · تأخیر ${item.latency_ms == null ? '—' : `${Math.round(item.latency_ms)} ms`} · CPU ${item.cpu == null ? '—' : `${Math.round(item.cpu)}٪`}`));
        card.dataset.probeAt=item.last_probe_at||'';
        card.append(body, node('span', 'فعال', 'relay-good'));
        order.append(card);
      });

      renderCards();
      if (status) status.textContent = `${fa(current.length)} سرور ثبت‌شده · ${fa(pool.length)} مسیر جایگزین آماده`;
    } catch (error) {
      if(sequence!==loadSequence)return;
      current=[];activeRoutes.clear();jobs.clear();selected.clear();updateSelection();
      byId('relay-summary')?.replaceChildren();
      order.replaceChildren(node('p', error.message, 'bad'));
      candidates.replaceChildren(node('p', error.message, 'bad'));
      if (status) status.textContent = 'دریافت اطلاعات بالانسر ناموفق بود.';
    }finally{if(sequence===loadSequence){loading=false;updateSelection();}}
  }

  function dialog(title,description){
    const previous=document.activeElement,root=node('dialog',null,'sonar-dialog relay-dialog');
    const heading=node('h2',title);heading.id='relay-dialog-title';root.setAttribute('aria-labelledby',heading.id);
    const form=node('form'),message=node('p','', 'relay-save-status');message.setAttribute('role','status');
    root.append(heading,node('p',description,'muted'),form,message);
    const actions=node('div',null,'dialog-actions'),cancel=node('button','انصراف'),save=node('button','ذخیره','primary');
    cancel.type='button';save.type='submit';actions.append(cancel,save);
    let busy=false;
    function close(){if(busy)return;window.removeEventListener('sonar:view-change',close);root.close();root.remove();if(previous?.isConnected)previous.focus();}
    cancel.onclick=close;root.addEventListener('cancel',event=>{event.preventDefault();close();});
    window.addEventListener('sonar:view-change',close);document.body.append(root);
    return {root,form,actions,message,save,cancel,open(){form.append(actions);root.showModal();cancel.focus();},
      submit(action){form.onsubmit=async event=>{event.preventDefault();if(busy)return;busy=true;save.disabled=cancel.disabled=true;form.inert=true;form.setAttribute('aria-busy','true');message.textContent='در حال ذخیره…';
       try{await action();busy=false;close();toast('تغییرات مسیر ذخیره شد.');await load();if(state.tab==='balancer')byId('relay-pool-refresh')?.focus();}
       catch(error){message.textContent='ذخیره نشد: '+error.message;}
       finally{busy=false;save.disabled=cancel.disabled=false;form.inert=false;form.removeAttribute('aria-busy');}
      };}};
  }
  function priorityDialog(item){
    const ui=dialog('اولویت مسیر '+(item.name||item.id),'عدد کمتر، اولویت بالاتر دارد. مسیر مرکزی همیشه اول است؛ تغییر اولویت، سلامت یا تأیید Agent را تغییر نمی‌دهد.');
    const range=node('input'),number=node('input');range.type='range';number.type='number';
    range.id='relay-priority-range';number.id='relay-priority-number';
    for(const input of [range,number]){input.min='0';input.max='1000';input.step='1';input.value=String(item.route_priority??100);}
    number.required=true;const sliderLabel=node('label','تنظیم با اسلایدر'),numberLabel=node('label','اولویت عددی');
    sliderLabel.htmlFor=range.id;numberLabel.htmlFor=number.id;sliderLabel.append(range);numberLabel.append(number);
    range.oninput=()=>{number.value=range.value;};number.oninput=()=>{if(number.validity.valid&&number.value!=='')range.value=number.value;};
    ui.form.append(sliderLabel,numberLabel);ui.submit(()=>jsonPost(`/api/fleet/relays/${item.id}/priority`,{priority:Number(number.value)}));ui.open();number.focus();
  }
  function orderDialog(){
    const items=current.filter(item=>item.enabled&&item.approved);
    if(items.length<2){toast('حداقل دو مسیر فعال برای مرتب‌سازی لازم است.');return;}
    if(items.length>1001){toast('مرتب‌سازی هم‌زمان حداکثر ۱۰۰۱ مسیر پشتیبانی می‌شود.');return;}
    const ui=dialog('مرتب‌سازی مسیرهای Agent','تغییرات تا انتخاب ذخیره اعمال نمی‌شوند. مسیر مرکزی ثابت است. با ذخیره، اولویت‌ها از صفر به ترتیب شماره‌گذاری می‌شوند. جابه‌جایی با کشیدن یا دکمه‌های بالا و پایین انجام می‌شود؛ مسیر ناسالم با این تغییر واجد شرایط نمی‌شود.');
    ui.form.append(node('p','۱. سرور مرکزی — ثابت','relay-pinned'));
    const list=node('ol',null,'relay-sort-list');let draft=items.map(item=>Number(item.id)),dragged=null;
    const lookup=new Map(items.map(item=>[Number(item.id),item]));
    function move(id,index){const old=draft.indexOf(id);if(old<0||index<0||index>=draft.length)return;draft.splice(old,1);draft.splice(index,0,id);render();ui.message.textContent='ترتیب پیشنهادی؛ هنوز ذخیره نشده است.';}
    function render(){
     list.replaceChildren();draft.forEach((id,index)=>{
      const row=node('li',null,'relay-sort-row'),name=lookup.get(id).name||`Agent #${id}`;row.dataset.serverId=String(id);row.draggable=true;
      row.append(node('strong',`${index+2}. ${name}`));
      const tools=node('div',null,'relay-sort-tools');
      for(const [label,delta]of [['بالا',-1],['پایین',1]]){const button=node('button',label);button.type='button';button.setAttribute('aria-label',`${label}: ${name}`);button.disabled=index+delta<0||index+delta>=draft.length;button.onclick=()=>{move(id,index+delta);list.querySelector(`[data-server-id="${id}"] button:not(:disabled)`)?.focus();};tools.append(button);}
      row.append(tools);row.addEventListener('dragstart',event=>{dragged=id;event.dataTransfer.setData('text/plain',String(id));event.dataTransfer.effectAllowed='move';});
      row.addEventListener('dragover',event=>event.preventDefault());row.addEventListener('drop',event=>{event.preventDefault();if(dragged!==null){move(dragged,index);dragged=null;}});row.addEventListener('dragend',()=>{dragged=null;});list.append(row);
     });
    }
    render();ui.form.append(list);ui.submit(()=>jsonPost('/api/fleet/relays/order',{server_ids:draft,expected_priorities:draft.map(id=>lookup.get(id).route_priority??100)}));ui.open();
  }
  byId('relay-reorder')?.addEventListener('click',orderDialog);
  setInterval(()=>{for(const card of document.querySelectorAll('#relay-fallback-order .relay-order-card')){
    const badge=card.querySelector('.relay-good');
    const fresh=navigator.onLine!==false&&window.SonarAgentCards.fresh(card.dataset.probeAt);
    if(badge)badge.textContent=fresh?'فعال':'نیازمند تازه‌سازی';
    if(!fresh&&byId('relay-status'))byId('relay-status').textContent='وضعیت برخی مسیرها قدیمی یا مرورگر آفلاین است؛ وضعیت را تازه‌سازی کنید.';
  }
    for(const card of document.querySelectorAll('#relay-candidates .relay-candidate')){const item=current.find(row=>Number(row.id)===Number(card.dataset.agentId));if(!item)continue;const badge=card.querySelector('.relay-card-status .relay-state');if(badge){const [kind,label]=cardState(item);badge.dataset.status=kind;badge.textContent=label;}}
  },15000);

  byId('relay-pool-refresh')?.addEventListener('click', load);
  byId('relay-version-check')?.addEventListener('click', async event => {
    const button=event.currentTarget, output=byId('relay-versions');
    const ids=current.map(item=>Number(item.id));
    if(!ids.length){toast('ابتدا فهرست سرورها را دریافت کنید.');return;}
    button.disabled=true;output.replaceChildren(node('p','در حال بررسی ارتباط و نسخه‌ها…','muted'));
    const labels={current:'✅ مطابق نسخه مرکزی',different:'🟡 نسخه یا بیلد متفاوت',incompatible:'🔴 پروتکل ناسازگار',unknown:'⚪ نامشخص'};
    try {
      output.replaceChildren();
      for(let offset=0;offset<ids.length;offset+=12){
        const report=await jsonPost('/api/fleet/versions',{server_ids:ids.slice(offset,offset+12)});
        window.SonarAgentCards.record(report);
        for(const item of report.nodes){
          const card=node('article',null,'relay-candidate');
          card.append(node('strong',`${item.name} · ${labels[item.state]||labels.unknown}`));
          card.append(node('p',`Agent: ${item.agent_version||'—'} · پروتکل: ${item.agent_protocol??'—'} · بیلد: ${item.agent_build?.slice(0,12)||'—'}`));
          card.append(node('p',`Xray: ${item.xray_version||'—'} (${labels[item.xray_version_state]}) · سازگاری: ${item.xray_compat_version||'—'} (${labels[item.xray_compat_version_state]})`));
          card.append(node('small',`بررسی: ${new Date(item.checked_at).toLocaleString('fa-IR')} · نسخه هدف Agent: ${report.expected_version}`));
          output.append(card);
        }
      }
    }catch(error){output.append(node('p',error.message,'bad'));}
    finally{button.disabled=false;}
  });
  byId('relay-policy-save')?.addEventListener('click', async event => {
    try {await window.SonarUI.run(event.currentTarget,async()=>{
      const result=await jsonPost('/api/fleet/policy',{strategy:byId('relay-strategy').value});
      toast('سیاست بالانسر ذخیره شد.');await load();return result;
    });}catch(error){toast(error.message);}
  });
  for(const id of ['relay-search','relay-region-filter','relay-state-filter'])
    byId(id)?.addEventListener(id==='relay-search'?'input':'change',renderCards);
  byId('relay-select-all')?.addEventListener('change',event=>{
    for(const item of visible().filter(selectable))if(event.currentTarget.checked)selected.add(Number(item.id));else selected.delete(Number(item.id));
    updateSelection();
  });
  byId('relay-clear-selection')?.addEventListener('click',()=>{selected.clear();updateSelection();});
  byId('relay-approve-selected')?.addEventListener('click',()=>applyAction('approve',chosen(canActivate)));
  byId('relay-install-selected')?.addEventListener('click',()=>applyAction('install',chosen(canInstall)));
  byId('relay-disable-selected')?.addEventListener('click',()=>applyAction('disable',chosen(canDisable)));
  window.SonarBalancer = {load};
})();
