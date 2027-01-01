'use strict';
// Extra web UX for 6.5.4; API handles all access control and never sends secrets.
(() => {
 const el=id=>document.getElementById(id);
 const safeNode=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined&&text!==null)e.textContent=String(text);if(cls)e.className=cls;return e;};
 const authOverlay=el('web-auth');
 el('login-form')?.addEventListener('submit',async event=>{
   event.preventDefault();const code=el('login-code').value.trim();const btn=event.submitter;
   if(btn)btn.disabled=true;el('login-error').textContent='';
   try{
     const response=await fetch('/api/web/login',{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json'},body:JSON.stringify({code})});
     const result=await response.json();if(!response.ok)throw new Error(result.detail||'ورود ناموفق بود');
     csrfToken=result.csrf;authOverlay.hidden=true;el('login-code').value='';await boot();
   }catch(err){el('login-error').textContent=err.message;}finally{if(btn)btn.disabled=false;}
 });
 async function initSession(){
    if(auth||isMiniApp()||panelBooting)return;
    try {const r=await request('/api/web/csrf');csrfToken=r.csrf||'';}
    catch(e){/* anonymous sessions see the login form after boot */}
 }
 initSession();
 const drawer=el('quick-menu');
 const drawerLinks=el('drawer-links');
 const scrim=el('nav-scrim');
 const drawerTriggers=[el('menu-trigger'),document.querySelector('[data-mobile-tab="more"]')];
 const drawerBackground=[el('app-shell'),el('bottom-nav'),document.querySelector('.skip-link')];
 let menuReturnFocus=null;
 function closeMenu(restoreFocus=true){
  if(drawer.hidden)return;
  document.body.classList.remove('menu-open');
  drawer.inert=true;
  drawer.hidden=true;
  scrim.hidden=true;
  drawerTriggers.forEach(control=>control.setAttribute('aria-expanded','false'));
  drawerBackground.forEach(node=>{node.inert=false;});
  if(restoreFocus){
   const target=menuReturnFocus?.getClientRects().length?menuReturnFocus:el('menu-trigger');
   target.focus({preventScroll:true});
  }
  menuReturnFocus=null;
 }
 function renderDrawer(){
  drawerLinks.replaceChildren();

  const visible=source=>!source.hidden&&source.dataset.uxDenied!=='true';
  function item(source,label,action){
   const control=safeNode(source?.tagName==='A'?'a':'button',null,'drawer-item');
   if(control.tagName==='A')control.href=source.getAttribute('href');
   else control.type='button';
   const icon=source?.querySelector('.nav-icon');
   if(icon)control.append(icon.cloneNode(true));
   control.append(safeNode('span',label));
   if(action)control.addEventListener('click',action);
   return control;
  }
  const searchSource=el('global-search-trigger');
  drawerLinks.append(item(searchSource,'جست‌وجوی سراسری',()=>searchSource.click()));

  for(const group of document.querySelectorAll('#navigation .nav-section')){
   const sources=[...group.querySelector('.nav-section-body').children].filter(visible);
   if(!sources.length)continue;
   const section=safeNode('section',null,'drawer-group');
   section.append(safeNode('h3',group.querySelector('summary').textContent));
   const grid=safeNode('div',null,'drawer-grid');
   for(const source of sources){
    const tab=source.dataset.tab;
    const label=source.textContent.trim();
    const control=item(source,label,tab?()=>{
     if(!visible(source))return;
     closeMenu(false);
     source.click();
     el('main').focus({preventScroll:true});
    }:null);
    if(tab)control.dataset.quickTab=tab;
    if(source.hasAttribute('aria-current'))control.setAttribute('aria-current','page');
    grid.append(control);
   }
   section.append(grid);
   drawerLinks.append(section);
  }
  const logout=el('web-logout');
  if(!isMiniApp()&&visible(logout)){
   const button=item(logout,'خروج از وب‌سایت',()=>{
    closeMenu();
    logout.click();
   });
   drawerLinks.insertBefore(button,drawerLinks.lastElementChild);
  }
 }
 function openMenu(trigger=document.activeElement){
  if(!drawer.hidden||!panelAuthenticated||!authOverlay.hidden)return;
  menuReturnFocus=trigger;
  renderDrawer();
  drawerBackground.forEach(node=>{node.inert=true;});
  document.body.classList.add('menu-open');
  scrim.hidden=false;
  drawer.hidden=false;
  drawer.inert=false;
  drawerTriggers.forEach(control=>control.setAttribute('aria-expanded','true'));
  drawerLinks.scrollTop=0;
  el('drawer-close').focus({preventScroll:true});
 }
 window.SonarNavigation={closeMenu,openMenu};
 el('menu-trigger').addEventListener('click',event=>openMenu(event.currentTarget));
 el('drawer-close').addEventListener('click',()=>closeMenu());
 scrim.addEventListener('click',()=>closeMenu());
 window.addEventListener('popstate',()=>closeMenu());
 window.addEventListener('sonar:view-change',()=>closeMenu());
 window.addEventListener('sonar:capabilities',()=>{
  if(drawer.hidden)return;
  const focusedTab=document.activeElement?.dataset.quickTab;
  const scrollTop=drawerLinks.scrollTop;
  renderDrawer();
  drawerLinks.scrollTop=scrollTop;
  (drawerLinks.querySelector(`[data-quick-tab="${focusedTab}"]`)||el('drawer-close')).focus({preventScroll:true});
 });
 document.addEventListener('keydown',event=>{
  if(drawer.hidden)return;
  if(event.key==='Escape'){
   event.preventDefault();
   closeMenu();
  }
  if(event.key==='Tab'){
   const targets=drawer.querySelectorAll('button:not(:disabled),a[href]');
   const first=targets[0],last=targets[targets.length-1];
   if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
   else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
  }
 });
 document.querySelectorAll('[data-mobile-tab]').forEach(button=>button.addEventListener('click',()=>{
   const tab=button.dataset.mobileTab;
   if(tab==='more'){openMenu(button);return;}
   tabClick(tab);closeMenu();
 }));
 const existingTabClick=tabClick;
 // Track active view for the five-icon mobile dock, even for nested pages.
 tabClick=function(name){existingTabClick(name);const map={'server-detail':'servers','config-detail':'configs',rankings:'configs',incidents:'services'};
    document.querySelectorAll('[data-mobile-tab]').forEach(b=>{const active=b.dataset.mobileTab===(map[state.tab]||state.tab)||b.dataset.mobileTab==='more'&&!['overview','servers','configs','services'].includes(map[state.tab]||state.tab);b.classList.toggle('active',active);if(active)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current');});};
 const preferred=()=>{try{return localStorage.getItem('sonar:theme')}catch{return null}};
 function setTheme(mode,persist=false){
   const next=mode==='light'?'light':'dark';document.documentElement.dataset.theme=next;
   const control=el('theme-switch');if(control){control.textContent=next==='light'?'☾':'☼';control.setAttribute('aria-label',next==='light'?'فعال‌کردن حالت تاریک':'فعال‌کردن حالت روشن');control.title=control.getAttribute('aria-label');}
   const meta=document.querySelector('meta[name="theme-color"]');if(meta)meta.content=next==='light'?'#f3f6fb':'#080d17';
   if(persist){try{localStorage.setItem('sonar:theme',next)}catch{ /* private mode */ }}
 }
 const systemTheme=()=>{try{return window.matchMedia('(prefers-color-scheme: light)').matches?'light':'dark'}catch{return 'dark'}};
 setTheme(preferred()||document.documentElement.dataset.theme||window.Telegram?.WebApp?.colorScheme||systemTheme());
 window.SonarTheme={set:setTheme,hasPreference:()=>!!preferred(),applyTelegram:mode=>{if(!preferred())setTheme(mode);}};
 el('theme-switch')?.addEventListener('click',()=>{
   const mode=document.documentElement.dataset.theme==='light'?'dark':'light';setTheme(mode,true);
 });
 function pct(v){if(v===null||v===undefined||v==='')return null;const x=Number(v);return Number.isFinite(x)&&x>=0&&x<=100?x:null;}
 function dial(metric,value){const host=document.querySelector(`[data-dial="${metric}"]`);if(!host)return;
  const val=pct(value),needle=host.querySelector('.needle');host.querySelector('.dial-number').textContent=val===null?'—':`${val.toLocaleString('fa-IR',{maximumFractionDigits:1})}٪`;
  host.setAttribute('role','meter');host.setAttribute('aria-label',metric.toUpperCase());host.setAttribute('aria-valuemin','0');host.setAttribute('aria-valuemax','100');
  if(val===null){host.removeAttribute('aria-valuenow');host.setAttribute('aria-valuetext','اندازه‌گیری نشده');}else{host.setAttribute('aria-valuenow',String(val));host.setAttribute('aria-valuetext',val.toLocaleString('fa-IR')+' درصد');}
  if(needle)needle.style.transform=`translateX(-50%) rotate(${val===null?-90:(-90+180*val/100)}deg)`;
  host.classList.toggle('unavailable',val===null);
 }
 let loading=false;
 async function loadSensors(){
   if(document.hidden||state.tab!=='server-detail'||!window.SonarConsole)return;
   const id=Number(window.SonarConsole.currentServerId?.()||0);
   if(!id||loading)return;
   loading=true;
   try{
     const x=await request(`/api/console/servers/${id}`);
     if(state.tab!=='server-detail'||Number(window.SonarConsole.currentServerId?.())!==id)return;
     dial('cpu',x.last_cpu);dial('ram',x.last_ram);dial('disk',x.last_disk);dial('swap',null);
     const stamp=x.last_checked_at?new Date(window.SonarTelemetry.time(x.last_checked_at)):null;
     const age=stamp&&Number.isFinite(stamp.getTime())?Math.max(0,Math.round((Date.now()-stamp.getTime())/1000)):null;
     window.SonarTelemetry.live(el('sensor-freshness'),x);
     for(const key of ['cpu','ram','disk','swap'])document.querySelector(`[data-dial="${key}"]`)?.classList.toggle('stale',age===null||age>180||x.last_status!=='Online');
   }catch(err){window.SonarTelemetry.live(el('sensor-freshness'),null);}
   finally{loading=false;}
 }
 function resetSensors(){for(const key of ['cpu','ram','disk','swap'])dial(key,null);window.SonarTelemetry.live(el('sensor-freshness'),null);}
 const originalOpen=window.SonarConsole?.openDetails;
 if(originalOpen){window.SonarConsole.openDetails=(kind,id)=>{
   originalOpen(kind,id);if(kind==='server'){loadSensors();window.SonarWebAgent?.watchInstall?.(id);}
 };}
 setInterval(loadSensors,15000);
 const fleetList=el('fleet-list');let fleetData=[];let fleetAdmin=false;
 async function loadFleet(){
   if(!fleetList)return;
   fleetList.replaceChildren(safeNode('p','در حال دریافت اطلاعات...','muted'));
   try{
    const [result,me,serverList]=await Promise.all([
      request('/api/fleet/nodes'),request('/api/me'),request('/api/resources/server?page=1')]);
    fleetData=result.nodes||[];fleetAdmin=!!me.admin;
    el('fleet-strategy').value=result.strategy||'balanced';el('fleet-strategy').disabled=!fleetAdmin;
    el('fleet-save').hidden=!fleetAdmin;el('fleet-approve').hidden=!fleetAdmin;
    let versions=el('fleet-version-link');if(!versions){versions=safeNode('button','نسخه Agentها و مدیریت مسیرها');versions.id='fleet-version-link';versions.type='button';versions.onclick=()=>tabClick('balancer');el('fleet-refresh').after(versions);}versions.hidden=!fleetAdmin;
    fleetList.replaceChildren();
    if(!fleetData.length)fleetList.append(safeNode('p','هنوز سروری برای همکاری به استخر Agent پیشنهاد نشده است.','muted'));
    fleetData.forEach(node=>{
      const card=safeNode('article',null,'fleet-node');
      const title=safeNode('div',null,'fleet-node-title');
      const input=document.createElement('input');input.type='checkbox';input.className='fleet-check';input.value=String(node.id);input.checked=!!node.enabled&&!!node.activation_allowed;input.disabled=!node.activation_allowed;input.hidden=!fleetAdmin;input.setAttribute('aria-label',`انتخاب Agent ${node.name||node.id}`);title.append(input);
      const region=node.location_type==='ir'?'ایران':node.location_type==='ext'?'خارج':'نامشخص';
      title.append(safeNode('strong',`${region} · ${node.name}`));
      card.append(title);
      if(fleetAdmin&&!node.activation_allowed){
        card.append(safeNode('small',!node.owned_by_admin&&!node.owner_opted_in?'سرور خصوصی؛ اشتراک مجاز نشده است.':'Agent نیازمند ثبت TLS و توکن معتبر است.','muted'));
      }
      window.SonarAgentCards.attach(card,node);
      if(fleetAdmin&&node.enabled){const disable=safeNode('button','⛔ غیرفعال‌سازی','fleet-disable');disable.onclick=async()=>{if(!await window.SonarUI.confirm('این Agent از استخر خارج شود؟'))return;try{await jsonPost('/api/fleet/approve',{server_ids:[node.id],enabled:false});await loadFleet();}catch(e){toast(e.message);}};card.append(disable);}
      fleetList.append(card);
      if(state.targetAgent===Number(node.id)){card.classList.add('search-target');card.tabIndex=-1;card.focus({preventScroll:true});card.scrollIntoView({block:'center'});}
    });
    const target=el('fleet-target'),selected=target.value;target.replaceChildren();
    const known=new Map();for(const s of Array.isArray(serverList)?serverList:[])known.set(s.id,{id:s.id,name:s.name});
    for(const s of fleetData)known.set(s.id,{id:s.id,name:s.name});
    for(const s of known.values()){const option=safeNode('option',s.name||String(s.id));option.value=String(s.id);target.append(option);}
    if(selected&&known.has(Number(selected)))target.value=selected;
    const choice=await request('/api/fleet/choice');el('fleet-choice').textContent=choice.selected_id?`Agent پیشنهادی فعلی: شماره ${choice.selected_id}`:'فعلاً Agent سالم با آزمون اخیر موجود نیست؛ نصب یا سلامت WSS را بررسی کنید.';
    const shared=el('fleet-sharing'),shareList=el('fleet-share-candidates');
    if(shared&&shareList){
      shared.hidden=fleetAdmin;
      shareList.replaceChildren();
      if(!fleetAdmin){
        try{
          const own=await request('/api/fleet/share-candidates');
          if(!own.length)shareList.append(safeNode('p','سرور فعال متعلق به این حساب پیدا نشد.','muted'));
          for(const server of own){
            const card=safeNode('article'),region=server.location_type==='ir'?'ایران':'خارج';
            card.append(safeNode('strong',server.name),safeNode('small',region+' · '+(server.offered?(server.approved?'اشتراک تأییدشده':'در انتظار تأیید مدیر'):'اشتراک غیرفعال'),'muted'));
            const button=safeNode('button',server.offered?'لغو اجازه اشتراک':'اجازه اشتراک Agent',server.offered?'destructive':'fleet-offer');
            button.type='button';button.onclick=async()=>{
              button.disabled=true;
              try{
                const text=server.offered?'اجازه استفاده از این سرور برای مسیرها و پایش مشترک لغو شود؟':'اجازه می‌دهید این Agent پس از تأیید مدیر در پایش و مسیرهای مشترک رادار استفاده شود؟ در هر زمان می‌توانید لغو کنید.';
                if(!await window.SonarUI.confirm(text))return;
                await jsonPost('/api/fleet/offer',{server_id:server.id,enabled:!server.offered});
                toast(server.offered?'اجازه اشتراک لغو شد.':'اجازه اشتراک ثبت شد.');await loadFleet();
              }catch(e){toast(e.message);}finally{button.disabled=false;}
            };
            card.append(button);shareList.append(card);
          }
        }catch(e){shareList.append(safeNode('p',e.message,'bad'));}
      }
    }
   }catch(e){fleetList.replaceChildren(safeNode('p',e.message,'bad'));}
 }
 el('fleet-refresh')?.addEventListener('click',loadFleet);
 el('fleet-save')?.addEventListener('click',async()=>{try{await jsonPost('/api/fleet/policy',{strategy:el('fleet-strategy').value});toast('سیاست انتخاب ذخیره شد');await loadFleet();}catch(e){toast(e.message);}});
 el('fleet-approve')?.addEventListener('click',async()=>{
   const ids=Array.from(fleetList.querySelectorAll('.fleet-check:checked:not(:disabled)')).map(x=>Number(x.value));
   if(!ids.length){toast('ابتدا یک یا چند Agent را تیک بزنید.');return;}
   if(!await window.SonarUI.confirm(`تأیید و فعال‌سازی ${ids.length} Agent انتخاب‌شده؟`))return;
   try{await jsonPost('/api/fleet/approve',{server_ids:ids,enabled:true});toast('انتخاب ثبت شد');await loadFleet();}catch(e){toast(e.message);}
 });
 el('fleet-diagnose')?.addEventListener('click',async()=>{
   const id=Number(el('fleet-target').value),host=el('fleet-results');host.replaceChildren(safeNode('p','در حال بررسی TCP و WSS…','muted'));
   if(!id)return;
   try{const r=await jsonPost('/api/fleet/diagnose',{server_id:id});host.replaceChildren();for(const item of r.ports){host.append(safeNode('article',`پورت ${item.port} · TCP: ${item.tcp} · WSS: ${item.wss||'تأیید نشده'} · RTT: ${item.rtt_ms??'—'}ms`,'fleet-result'));}}
   catch(e){host.replaceChildren(safeNode('p',e.message,'bad'));}
 });
 window.SonarNext={loadFleet,loadSensors};
 window.SonarNext.resetSensors=resetSensors;
})();

// The following view binds to the same existing authenticated web API.
// Installer jobs are explicitly confirmed and executed by the original SSH installer.
(() => {
 const byId=id=>document.getElementById(id);
 let admin=false;
 const element=(tag,value,cls)=>{const d=document.createElement(tag);if(value!=null)d.textContent=String(value);if(cls)d.className=cls;return d;};
 async function loadInstall(){
  const host=byId('fleet-installer');if(!host)return;
  try{const me=await request('/api/me');admin=!!me.admin;host.hidden=!admin;if(!admin)return;
   const candidates=await request('/api/fleet/candidates');const list=byId('fleet-candidates');list.replaceChildren();
   if(!candidates.length)list.append(element('p','سرور فعالی برای نصب Agent ثبت نشده است.','muted'));
   for(const s of candidates){const label=element('label',null,'fleet-candidate');const checkbox=document.createElement('input');checkbox.type='checkbox';checkbox.value=String(s.id);
      const region=s.location_type==='ir'?'ایران':'خارج';label.append(checkbox,element('span',`${s.name} · ${region} · ${s.ip} · پورت ${s.ws_port}`));list.append(label);}
   await refreshJobs();
  }catch(err){byId('fleet-jobs').replaceChildren(element('p',err.message,'bad'));}
 }
 byId('reload-jobs')?.addEventListener('click',refreshJobs);
 async function refreshJobs(){
  if(!admin||document.hidden)return;
  try{
   const labels={queued:'در صف',running:'در حال نصب',failed:'ناموفق',needs_review:'نیاز به بررسی',completed:'تأیید شده'};
   const jobs=await request('/api/fleet/install/jobs');const out=byId('fleet-jobs');out.replaceChildren();
   if(!jobs.length)out.append(element('p','هنوز درخواست نصب جدیدی ثبت نشده است.','muted'));
   for(const j of jobs)out.append(element('article',`#${j.id} · سرور ${j.server_id} · پورت ${j.requested_port} · ${labels[j.state]||j.state} / ${j.stage} ${j.error_code||''}`,'fleet-result'));
  }catch(err){byId('fleet-jobs').replaceChildren(element('p',err.message,'bad'));}
 }
 let maintaining=false;
 async function maintain(action){
  if(!admin||maintaining)return;
  const out=byId('fleet-audit-results');
  const chosen=new Set(Array.from(document.querySelectorAll('#fleet-candidates input:checked'),x=>Number(x.value)));
  maintaining=true;
  let queued=0;
  try{
   out.replaceChildren(element('p','در حال دریافت فهرست مجاز…'));
   const candidates=await request('/api/fleet/candidates');
   const rows=candidates.filter(x=>x.installed&&(action!=='repair'||chosen.has(x.id)));
   if(!rows.length){out.replaceChildren(element('p','Agent نصب‌شده‌ای برای این عملیات انتخاب نشده است.'));return;}
   const ids=[], labels={current:'مطابق',different:'متفاوت یا ناقص',incompatible:'ناسازگار',unknown:'نامشخص'};
   let build=null;
   out.replaceChildren();
   if(candidates.length>=500)out.append(element('p','فهرست محدود به ۵۰۰ سرور اول است.'));
   for(let i=0;i<rows.length;i+=12){
    const batch=rows.slice(i,i+12);
    const report=await jsonPost('/api/fleet/versions',{server_ids:batch.map(x=>x.id)});
    if(!report.expected_build||(build&&build!==report.expected_build))throw Error('بسته مرجع تغییر کرده یا ناقص است.');
    build=report.expected_build;
    if(!i)out.append(element('p','نسخه مرجع '+report.expected_version+' · '+build.slice(0,12)));
    for(const row of batch){
     const item=report.nodes.find(n=>n.id===row.id);
     if(!item)throw Error('فهرست سرورها تغییر کرده است. دوباره بررسی کنید.');
     out.append(element('p','#'+row.id+' '+row.name+' | اجرا: '+(labels[item.state]||'نامشخص')+' | فایل‌ها: '+(labels[item.files]||'نامشخص')));
     if(action==='repair'||item.state!=='current'||item.files!=='current')ids.push(row.id);
    }
   }
   if(action==='audit')return;
   if(!ids.length){out.append(element('p','همه نسخه‌ها و فایل‌ها مطابق هستند.'));return;}
   if(!await window.SonarUI.confirm('بازنصب بسته مرجع با پورت فعلی روی '+ids.length+' سرور، شامل موارد نامشخص یا سفارشی؟ فایل‌های Agent جایگزین می‌شوند و سرویس Agent مجدداً راه می‌افتد. شناسه‌ها: '+ids.join(', ')))return;
   for(let i=0;i<ids.length;i+=12){
    const result=await jsonPost('/api/fleet/install',{server_ids:ids.slice(i,i+12),maintenance_build:build,port_mode:'stored',confirmed:true});
    queued+=result.count;
   }
   out.append(element('p',queued+' مورد در صف است. موفقیت نهایی با بررسی فایل و اتصال امن مشخص می‌شود.'));
  }catch(err){out.append(element('p','توقف عملیات پس از تأیید صف برای '+queued+' مورد. '+err.message,'bad'));}
  finally{maintaining=false;}
 }
 for(const [id,action] of [['fleet-audit-files','audit'],['fleet-update-all','update'],['fleet-repair','repair']]){
  byId(id)?.addEventListener('click',()=>maintain(action));
 }
 byId('fleet-install-run')?.addEventListener('click',async()=>{
   const ids=Array.from(document.querySelectorAll('#fleet-candidates input:checked')).map(x=>Number(x.value));
   if(!ids.length){toast('یک یا چند سرور را انتخاب کنید');return;}
   const mode=byId('fleet-port-mode').value;
   if(!await window.SonarUI.confirm(`برای ${ids.length} سرور نصب خودکار انجام شود؟ تغییرات روی سرور واقعی اجرا خواهد شد.`))return;
   try{await jsonPost('/api/fleet/install',{server_ids:ids,port_mode:mode,confirmed:true});toast('درخواست نصب در صف ثبت شد');await loadInstall();}catch(err){toast(err.message);}
 });
 const parent=window.SonarNext?.loadFleet;
 if(parent){window.SonarNext.loadFleet=async()=>{await Promise.all([parent(),loadInstall()]);};}
 setInterval(()=>{if(!document.hidden&&state.tab==='fleet'&&admin&&!maintaining)refreshJobs();},30000);
})();

// Administrator-only measured WSS/SSH-relay traffic. No raw credentials exposed.
(() => {
 const byId=id=>document.getElementById(id);
 const node=(tag,text,cls)=>{const el=document.createElement(tag);el.textContent=String(text??'');if(cls)el.className=cls;return el;};
 const gb=value=>(Number(value||0)/1073741824).toFixed(3)+' GB';
 async function loadTraffic(){
   const panel=byId('fleet-traffic-panel');if(!panel)return;
   try {
     const me=await request('/api/me');panel.hidden=!me.admin;if(!me.admin)return;
     const list=byId('fleet-traffic-rows');list.replaceChildren(node('p','در حال دریافت نمونه‌ها…','muted'));
     const data=await request('/api/fleet/traffic');list.replaceChildren();
     if(!(data.rows||[]).length)list.append(node('p','هنوز نمونه مصرف ثبت نشده است.','muted'));
     for(const row of data.rows||[]){
       const card=node('article','', 'fleet-result');
       card.append(node('strong',`${row.name} · مالک ${row.owner_id} · Agent #${row.agent_id}`),
         node('p',`کل از آخرین بازنشانی: ${gb(row.total)} | امروز: ${gb(row.today)} | ۷ روز: ${gb(row.week)} | ۳۰ روز: ${gb(row.month)}`),
         node('small',`آخرین نمونه: ${row.sampled_at||'داده‌ای موجود نیست'}`));
       if(row.sampled_at){const b=node('button','بازنشانی شمارنده');
         b.onclick=async()=>{if(!await window.SonarUI.confirm(`شمارنده Agent #${row.agent_id} ریست شود؟ تاریخچه قبلی حفظ می‌شود.`))return;
           try{await jsonPost(`/api/fleet/traffic/${row.agent_id}/reset`,{confirmed:true});toast('شمارنده بازنشانی شد');await loadTraffic();}
           catch(err){toast(err.message);}};card.append(b);}
       list.append(card);
     }
   }catch(err){byId('fleet-traffic-rows')?.replaceChildren(node('p',err.message,'bad'));}
 }
 byId('fleet-traffic-refresh')?.addEventListener('click',loadTraffic);
 const orig=window.SonarNext?.loadFleet;
 if(orig)window.SonarNext.loadFleet=async()=>{await Promise.all([orig(),loadTraffic()]);};
})();
