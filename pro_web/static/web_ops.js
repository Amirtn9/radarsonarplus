'use strict';
// Deliberately narrow operations; uses the existing authenticated API only.
(() => {
 const id=k=>document.getElementById(k);
 const pickServer=id('web-show-server'),pickConfig=id('web-show-config');
 if(!pickServer||!pickConfig)return;
 const authMethod=id('new-server-auth-method');
 function toggleAuthFields(){
   const useKey=authMethod?.value==='private_key';
   id('new-server-password-field').hidden=useKey;
   id('new-server-private-key-fields').hidden=!useKey;
   id('new-server-password').required=!useKey;
   id('new-server-private-key').required=useKey;
 }
 authMethod?.addEventListener('change',toggleAuthFields);toggleAuthFields();
 function show(which){
   id('web-server-form').hidden=which!=='server';id('web-config-form').hidden=which!=='config';
   id('web-ops-result').textContent='';tabClick('web-create');
 }
 pickServer.onclick=()=>show('server');pickConfig.onclick=()=>show('config');
 document.querySelectorAll('.quicklinks').forEach(x=>{
   if(x.querySelector('[data-go="servers"]')){
     const b=document.createElement('button');b.textContent='✚ افزودن سرور';b.type='button';b.onclick=()=>show('server');x.append(b);
   }
 });
 let scan=null;
 function resetScan(){scan=null;id('server-fingerprint-preview').value='';id('server-probe-status').textContent='آدرس یا پورت تغییر کرده؛ بررسی را دوباره اجرا کنید.';}
 ['new-server-ip','new-server-port'].forEach(k=>id(k).addEventListener('input',resetScan));
 id('server-probe').addEventListener('click',async e=>{
   const btn=e.currentTarget;btn.disabled=true;
   id('server-probe-status').textContent='در حال بررسی کلید SSH، ابتدا مستقیم، سپس Agent سالم…';
   try{
     const ip=id('new-server-ip').value.trim(),port=Number(id('new-server-port').value);
     const result=await jsonPost('/api/operations/server/probe',{ip,port});
     scan={ip,port,fingerprint:result.fingerprint};
     id('server-fingerprint-preview').value=result.fingerprint;
     id('server-probe-status').textContent=`کلید ${result.key_type} · مسیر ${result.route==='direct'?'مرکزی':'Agent #'+result.agent_id}. اثر انگشت را از کنسول مستقل تأیید کنید.`;
   }catch(err){resetScan();id('server-probe-status').textContent='خطا: '+err.message;}
   finally{btn.disabled=false;}
 });
 async function showInstallHistory(serverId){
   const host=id('web-server-install-history');if(!host)return;
   try{
     const jobs=await request(`/api/operations/server/${serverId}/install-jobs`);
     const map={pending:'در صف',running:'در حال نصب',success:'موفق و آزموده‌شده',failed:'ناموفق'};
     host.textContent=jobs.length?jobs.map(j=>`نصب #${j.id}: ${map[j.state]||j.state} · ${j.stage} ${j.error_code||''}`).join(' | '):'درخواست نصبی ثبت نشده است.';
   }catch(err){host.textContent=err.message;}
 }
 let installationTimer=null,installationServer=0;
 function watchInstall(serverId){installationServer=serverId;showInstallHistory(serverId);if(installationTimer)clearInterval(installationTimer);
   installationTimer=setInterval(()=>{if(!document.hidden&&installationServer===serverId)showInstallHistory(serverId);},10000);
 }
 id('web-server-form').addEventListener('submit',async e=>{
   e.preventDefault();const btn=e.submitter;
   const ip=id('new-server-ip').value.trim(),port=Number(id('new-server-port').value);
   const expected=id('new-server-fingerprint').value.trim();
   if(!scan||scan.ip!==ip||scan.port!==port){id('web-ops-result').textContent='ابتدا اتصال SSH را بررسی کنید.';return;}
   if(scan.fingerprint!==expected){id('web-ops-result').textContent='اثر انگشت با مقدار تأییدشده مطابقت ندارد. سرور ثبت نشد.';return;}
   if(btn)btn.disabled=true;id('web-ops-result').textContent='در حال احراز هویت SSH و ثبت ایمن…';
   const method=authMethod?.value||'password';
   const data={name:id('new-server-name').value,ip,location_type:id('new-server-location').value,
     port,username:id('new-server-user').value,auth_method:method,
     password:method==='password'?id('new-server-password').value:null,
     private_key:method==='private_key'?id('new-server-private-key').value:null,
     key_passphrase:method==='private_key'?id('new-server-key-passphrase').value:null,
     ws_port:Number(id('new-server-ws').value),group_id:Number(id('new-server-group').value),expected_fingerprint:expected,
     install_agent:!!id('new-server-install-agent').checked};
   try{
     const v=await jsonPost('/api/operations/server',data);
     id('web-ops-result').textContent=`سرور #${v.id} با SSH معتبر ثبت شد؛ مسیر: ${v.route==='direct'?'مرکزی':'Agent'}. `+(v.install_job_id?'نصب Agent به صف اضافه شد.':v.install_error?'سرور ثبت شد اما صف نصب در دسترس نبود؛ از جزئیات سرور دوباره اقدام کنید.':'نصب Agent درخواست نشده است.');
     if(v.install_job_id)watchInstall(v.id);
     resetScan(); id('new-server-fingerprint').value='';
   }catch(err){id('web-ops-result').textContent='ثبت ناموفق: '+err.message;}
   finally{if(btn)btn.disabled=false;data.password='';data.private_key='';data.key_passphrase='';
     id('new-server-password').value='';id('new-server-private-key').value='';id('new-server-key-passphrase').value='';}
 });
 async function loadGroups(){
   const host=id('web-group-list');if(!host)return;
   try{const groups=await request('/api/operations/groups');host.replaceChildren();
     const select=id('new-server-group'),selected=select.value;
     select.replaceChildren();const no=document.createElement('option');no.value='0';no.textContent='بدون پوشه';select.append(no);
     groups.forEach(g=>{const o=document.createElement('option');o.value=String(g.id);o.textContent=g.name;select.append(o);});
     if([...select.options].some(o=>o.value===selected))select.value=selected;
     if(!groups.length)host.textContent='پوشه‌ای ایجاد نشده است.';
     groups.forEach(group=>{
       const row=document.createElement('div');row.className='item';
       const name=document.createElement('span');name.textContent=group.name;row.append(name);
       const del=document.createElement('button');del.type='button';del.textContent='حذف پوشه';
       del.onclick=async()=>{if(!await window.SonarUI.confirm('پوشه حذف و سرورهای آن بدون پوشه شوند؟'))return;
         try{await request(`/api/operations/groups/${group.id}`,{method:'DELETE'});await loadGroups();}catch(err){toast(err.message);}};
       row.append(del);host.append(row);
     });
   }catch(err){host.textContent=err.message;}
 }
 id('web-group-form')?.addEventListener('submit',async e=>{
   e.preventDefault();const btn=e.submitter;if(btn)btn.disabled=true;
   try{await jsonPost('/api/operations/groups',{name:id('web-group-name').value.trim()});id('web-group-name').value='';await loadGroups();}
   catch(err){toast(err.message);}finally{if(btn)btn.disabled=false;}
 });
 id('web-show-server').addEventListener('click',loadGroups);
 id('web-show-config').addEventListener('click',loadGroups);
 function currentServer(){return Number(window.SonarConsole?.currentServerId?.()||0);}
 const externalReport=id('web-external-report');
 let externalSequence=0;
 window.SonarResetExternalReport=()=>{externalSequence++;if(externalReport)externalReport.textContent='';};
 // Build the intelligence report using textContent only, even for third-party data.
 function renderIPIntel(host, report) {
   const a=report.analysis;
   if(!a||!a.coverage){host.textContent=report.text||'نتیجه نامشخص است.';return;}
   const make=(tag,cls,value)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(value!==undefined)e.textContent=String(value);return e;};
   const add=(parent,tag,cls,value)=>{const e=make(tag,cls,value);parent.append(e);return e;};
   const validLevel=v=>['low','medium','high','very_high','unknown'].includes(v)?v:'unknown';
   const status={ok:'داده دریافت شد',partial:'داده ناقص',quota:'سهمیه پایان یافته',denied:'دسترسی رد شد',unavailable:'دسترسی ممکن نیست',busy:'مشغول',invalid_response:'پاسخ نامعتبر',not_configured:'کلید تنظیم نشده',key_unavailable:'مخزن کلیدها در دسترس نیست'};
   const flags={detected:'گزارش شده',not_detected:'گزارش نشده',conflict:'اختلاف منابع',unknown:'نامشخص'};
   const root=make('section','intel-report');
   const hero=add(root,'div','intel-hero intel-'+validLevel(a.level));
   const top=add(hero,'div','intel-hero-top');
   add(top,'span','intel-kicker','SONAR RADAR · IP INTELLIGENCE');
   add(top,'span','intel-pill','رده امتیاز: '+a.label);
   const ip=add(hero,'h2','intel-ip',report.ip); ip.dir='ltr';
   add(hero,'p','intel-muted',a.coverage.received+' / '+a.coverage.total+' منبع پاسخ داده‌اند · '+a.coverage.scored+' امتیاز مستقل');
   if(a.peak)add(hero,'p','intel-muted','بالاترین رده بر اساس '+a.peak.provider+' است؛ امتیاز ترکیبی نیست.');
   const grid=add(root,'div','intel-scores');
   for(const item of a.scores||[]){
     if(typeof item.value!=='number'||item.value<0||item.value>100)continue;
     const card=add(grid,'div','intel-card intel-'+validLevel(item.level));
     add(card,'span','intel-kicker',item.provider);
     const value=add(card,'div','intel-score');value.dir='ltr';
     add(value,'strong','',item.value);add(value,'span','intel-muted','/ 100');
     const meter=add(card,'meter','intel-meter');meter.min=0;meter.max=100;meter.value=item.value;meter.setAttribute('aria-label',item.label);
     add(card,'p','intel-muted',item.label+' · '+item.band);
   }
   if(!grid.childElementCount)add(grid,'p','intel-muted','امتیاز معتبر از منابع دریافت نشد.');
   const card=(title)=>{const c=add(root,'section','intel-card');add(c,'h3','',title);return c;};
   if(a.network?.source){
     const net=card('هویت شبکه · '+a.network.source);
     const list=add(net,'dl','intel-data');
     for(const [k,label] of [['type','نوع IP'],['provider','ارائه‌دهنده'],['asn','ASN'],['range','بازه شبکه'],['country_name','کشور'],['country_code','کد کشور'],['city_name','شهر']]){
       if(a.network[k]){add(list,'dt','intel-muted',label);const val=add(list,'dd','',a.network[k]);val.dir='auto';}
     }
     const ripe=(report.providers||[]).find(r=>r.provider==='RIPEstat'&&r.network?.range);
     if(ripe&&a.network.source!=='RIPEstat'){add(list,'dt','intel-muted','مسیر BGP · RIPEstat');add(list,'dd','', (ripe.network.asn||'نامشخص')+' · '+ripe.network.range).dir='ltr';}
   }
   const prefix=report.prefix_info;
   if(prefix){
     const routes=card('اعتبار اعلان مسیر · RIPEstat');
     add(routes,'p','',prefix.prefix+' · '+prefix.asn).dir='ltr';
     add(routes,'p','','RPKI: '+(prefix.rpki_label||'نامشخص'));
     if(Number.isFinite(prefix.percent))add(routes,'p','','دیدپذیری در RIS: '+prefix.seen+' از '+prefix.total+' همتا ('+prefix.percent+'%)');
     if(prefix.at)add(routes,'p','intel-muted','زمان مشاهده: '+prefix.at);
   }
   const bgp=report.parsabr;
   if(bgp){
     const panel=card('مسیرهای شبکه · پارس‌ابر');
     if(bgp.status==='ok'){
       add(panel,'p','',[bgp.asn,bgp.name,bgp.country].filter(Boolean).join(' · ')).dir='auto';
       add(panel,'p','intel-muted','زمان داده BGP: '+bgp.timestamp);
       if(bgp.incoming.length)add(panel,'p','','نمونه همسایه‌های ورودی AS: '+bgp.incoming.join(', '));
       add(panel,'p','intel-muted','این گراف مربوط به کل شبکه است و وضعیت لحظه‌ای سرور را نشان نمی‌دهد.');
     }else add(panel,'p','intel-muted',bgp.status==='quota'?'محدودیت درخواست پارس‌ابر':'داده معتبر دریافت نشد.');
   }
   const detect=card('تشخیص اتصال و سابقه');
   const sg=add(detect,'div','intel-signals');
   for(const signal of a.signals||[]){
     if(signal.state==='unknown'&&!['vpn','proxy','tor','tor_exit','hosting','anonymous','compromised','recent_abuse'].includes(signal.key))continue;
     const row=add(sg,'div','intel-signal');
     add(row,'span','',signal.label);
     add(row,'span','intel-tag intel-'+(Object.hasOwn(flags,signal.state)?signal.state:'unknown'),flags[signal.state]||flags.unknown);
     const evidence=(signal.positive?.length?'مثبت: '+signal.positive.join('، '):'')+(signal.negative?.length?' | منفی: '+signal.negative.join('، '):'');
     if(evidence)add(row,'small','intel-muted',evidence);
   }
   if(a.operators?.length){const op=card('نام اپراتورهای شناسایی‌شده');for(const r of a.operators)add(op,'p','',r.name+' · '+r.provider);}
   const analysis=card('جمع‌بندی تحلیلی');
   const bullets=add(analysis,'ul','intel-insights');
   for(const line of a.insights||[])add(bullets,'li','',line);
   const sources=card('منابع و شواهد');
   for(const row of report.providers||[]){
     const detail=add(sources,'details','intel-provider');
     const head=add(detail,'summary','');
     add(head,'strong','',row.provider);add(head,'span','intel-muted',status[row.status]||'نامشخص');
     if(row.checked_at)add(detail,'p','intel-muted','زمان استعلام: '+row.checked_at.replace('T',' ').replace('+00:00',' UTC'));
     if(Number.isFinite(row.confidence))add(detail,'p','','اطمینان تشخیص: '+row.confidence+' / 100');
     const ev=row.evidence||{};
     for(const [k,label] of [['total_reports','گزارش‌ها در ۹۰ روز'],['distinct_reporters','گزارش‌دهندگان مستقل'],['last_reported_at','آخرین گزارش'],['last_seen','آخرین مشاهده'],['attack_count','رخدادهای ثبت‌شده'],['proxy_type','نوع اتصال گزارش‌شده'],['threat','تهدید گزارش‌شده'],['last_seen_days','آخرین مشاهده (روز قبل)']]){
       if(ev[k]!=null)add(detail,'p','',label+': '+ev[k]);
     }
     for(const [k,label] of [['type','نوع شبکه'],['provider','ارائه‌دهنده'],['asn','ASN'],['range','بازه شبکه'],['country_code','کشور'],['city_name','شهر']]){
       if(row.network?.[k])add(detail,'p','',label+': '+row.network[k]);
     }
   }
   const complete=add(root,'details','intel-card');add(complete,'summary','','نسخه کامل متنی گزارش');
   add(complete,'pre','intel-plain',report.text||'');
   add(root,'p','intel-disclaimer',a.disclaimer);
   host.replaceChildren(root);
 }
 window.SonarRenderIPIntel=renderIPIntel;
 for(const [button, endpoint, provider] of [
   ['web-ip-reputation','ip-reputation','ProxyCheck.io، RIPEstat و منابع کلیددار تنظیم‌شده (IPQS، AbuseIPDB، IPinfo و IPLocation.net)؛ پارس‌ابر فقط شماره AS را دریافت می‌کند و فهرست Tor به‌صورت محلی مقایسه می‌شود'],
   ['web-network-check','network-check','Check-Host']]){
   id(button)?.addEventListener('click',async e=>{
     const sid=currentServer(),btn=e.currentTarget;
     if(!sid||!await window.SonarUI.confirm('IP عمومی این سرور برای استعلام به '+provider+' ارسال شود؟')||currentServer()!==sid)return;
     const seq=++externalSequence;
     btn.disabled=true; externalReport.textContent='در حال استعلام…';
     try{
       const r=await jsonPost(`/api/console/servers/${sid}/${endpoint}`,{});
       if(currentServer()===sid&&externalSequence===seq){
         if(endpoint==='ip-reputation')renderIPIntel(externalReport,r);
         else externalReport.textContent=r.text||'نتیجه نامشخص است.';
       }
     }catch(err){
       if(currentServer()===sid&&externalSequence===seq)externalReport.textContent='استعلام ناموفق: '+err.message;
     }finally{btn.disabled=false;}
   });
 }
 const serverStatus=id('web-server-actions-status');
 const existingKeyForm=id('web-existing-ssh-confirm-form');
 const existingKeyInfo=id('web-existing-ssh-key-info');
 const existingKeyInput=id('web-existing-ssh-fingerprint');
 let existingKeyCandidate=null;
 function resetExistingKey(){existingKeyCandidate=null;existingKeyInput.value='';existingKeyForm.hidden=true;}
 id('web-existing-ssh-cancel')?.addEventListener('click',resetExistingKey);
 id('web-existing-ssh-probe')?.addEventListener('click',async e=>{
   const sid=currentServer();if(!sid)return;
   resetExistingKey();e.currentTarget.disabled=true;
   serverStatus.textContent='در حال خواندن کلید SSH سرور موجود، ابتدا مرکزی سپس Agent مجاز…';
   try{
     const r=await jsonPost(`/api/operations/server/${sid}/ssh-host/probe`,{});
     existingKeyCandidate={sid,fingerprint:r.fingerprint};
     existingKeyInfo.textContent=`سرور #${sid} · نوع کلید: ${r.key_type} · مسیر: ${r.route==='direct'?'مرکزی':'Agent #'+r.agent_id} · اثر انگشت پیشنهادی: ${r.fingerprint}`;
     existingKeyForm.hidden=false;
     serverStatus.textContent='پیش از تأیید، اثر انگشت را مستقل از طریق کنسول سرور بررسی کنید.';
   }catch(err){serverStatus.textContent='بررسی کلید ناموفق: '+err.message;}
   finally{e.currentTarget.disabled=false;}
 });
 existingKeyForm?.addEventListener('submit',async e=>{
   e.preventDefault();const sid=currentServer(),fingerprint=existingKeyInput.value.trim();
   if(!existingKeyCandidate||existingKeyCandidate.sid!==sid){resetExistingKey();serverStatus.textContent='سرور عوض شده است؛ کلید را دوباره بررسی کنید.';return;}
   if(fingerprint!==existingKeyCandidate.fingerprint){serverStatus.textContent='اثر انگشت واردشده با کلید فعلی مطابقت ندارد؛ هیچ کلیدی ثبت نشد.';return;}
   const btn=e.submitter;if(btn)btn.disabled=true;
   serverStatus.textContent='در حال بررسی مجدد کلید، احراز هویت SSH و ثبت کلید معتبر…';
   try{
     const r=await jsonPost(`/api/operations/server/${sid}/ssh-host/confirm`,{expected_fingerprint:fingerprint});
     resetExistingKey();serverStatus.textContent=`SSH سرور #${sid} تأیید شد. مسیر: ${r.route==='direct'?'مرکزی':'Agent'}. سرور موجود حفظ شد.`;
     window.SonarConsole?.loadServer?.();
   }catch(err){serverStatus.textContent='تأیید ناموفق: '+err.message;}
   finally{if(btn)btn.disabled=false;}
 });
 id('web-ssh-check')?.addEventListener('click',async e=>{
   const sid=currentServer();if(!sid)return;resetExistingKey();serverStatus.textContent='در حال بررسی SSH از سرور مرکزی یا Agent…';
   const btn=e.currentTarget;btn.disabled=true;window.SonarUI.state(btn,'busy');
   try{const r=await jsonPost(`/api/operations/server/${sid}/check-ssh`,{});
     if(currentServer()!==sid)return;
     window.SonarUI.state(btn,r.status==='Online'?'success':'error');
     serverStatus.textContent=r.status==='Online'?'اتصال مدیریتی SSH برقرار است.':`SSH: ${r.error||'ناموفق'}`;
     if(r.status!=='Online'&&String(r.error||'').startsWith('HOST_KEY_UNKNOWN')){
       serverStatus.textContent+=' برای تأیید کلید این سرور، دکمه «بررسی کلید SSH این سرور» را بزنید.';
     }
   }catch(err){window.SonarUI.state(btn,'error');if(currentServer()===sid)serverStatus.textContent=err.message;}finally{if(btn.dataset.actionState==='busy')window.SonarUI.state(btn,'idle');btn.disabled=false;if(currentServer()===sid)window.SonarConsole?.loadServer?.();}
 });
 id('web-agent-install')?.addEventListener('click',async e=>{
   const sid=currentServer();if(!sid||!await window.SonarUI.confirm('تعمیر Agent و ثبت مجدد گواهی TLS اجرا شود؟ سرویس بررسی می‌شود و پس از تأیید WSS، گواهی دوباره در دیتابیس ثبت خواهد شد.'))return;
   e.currentTarget.disabled=true;
   try{const r=await jsonPost(`/api/operations/server/${sid}/agent/re-enroll`,{confirmed:true});
     serverStatus.textContent=`درخواست تعمیر و ثبت مجدد TLS با شناسه #${r.job_id} ثبت شد؛ نتیجه پس از تست واقعی WSS نمایش داده می‌شود.`;watchInstall(sid);
   }catch(err){serverStatus.textContent=err.message;}finally{e.currentTarget.disabled=false;}
 });
 id('web-agent-port-update')?.addEventListener('click',async()=>{
   const sid=currentServer();if(!sid)return;
   const text=await window.SonarUI.ask('پورت جدید Agent (۱۰۲۴ تا ۶۵۵۳۵):');if(text===null)return;
   const port=Number(text);if(!Number.isInteger(port)||port<1024||port>65535){toast('پورت نامعتبر');return;}
   if(!await window.SonarUI.confirm(`تعمیر Agent با پورت ${port} اجرا شود؟ پورت فعلی تا تأیید اتصال امن حفظ می‌شود.`))return;
   try{const r=await jsonPost(`/api/operations/server/${sid}/agent/re-enroll`,{confirmed:true,port});serverStatus.textContent=`درخواست تغییر پورت و تعمیر ثبت شد (#${r.job_id})؛ تا تأیید WSS پورت قبلی حفظ می‌شود.`;watchInstall(sid);}
   catch(err){serverStatus.textContent=err.message;}
 });
 id('web-server-rename')?.addEventListener('click',async()=>{
   const sid=currentServer();if(!sid)return;
   try{
     const existing=await request(`/api/console/servers/${sid}`);
     const name=await window.SonarUI.ask('نام جدید سرور:',existing.name);if(name===null)return;
     await jsonPost(`/api/operations/server/${sid}/rename`,{name:name.trim()});
     serverStatus.textContent='نام سرور تغییر کرد.';window.SonarConsole?.loadServer?.();
   }catch(err){serverStatus.textContent=err.message;}
 });
 id('web-server-group')?.addEventListener('click',async()=>{
   const sid=currentServer();if(!sid)return;
   try{
     const groups=await request('/api/operations/groups');
     const options=groups.map(g=>`${g.id}: ${g.name}`).join(' | ');
     const raw=await window.SonarUI.ask('شناسه پوشه (۰ = بدون پوشه): '+options,'0');if(raw===null)return;
     if(!/^\d+$/.test(raw.trim())){toast('شناسه پوشه نامعتبر است');return;}
     await jsonPost(`/api/operations/server/${sid}/group`,{group_id:Number(raw.trim())});
     serverStatus.textContent='پوشه سرور تغییر کرد.';window.SonarConsole?.loadServer?.();
   }catch(err){serverStatus.textContent=err.message;}
 });
 id('web-config-delete')?.addEventListener('click',async()=>{
   // Config detail API contains no raw subscription link or secrets.
   const cid=Number(window.SonarConsole?.currentConfigId?.()||0);if(!cid)return;
   const host=id('web-config-actions-status');
   try{
     const info=await request(`/api/console/configs/${cid}`);
     const typed=await window.SonarUI.ask(`برای حذف کانفیگ #${cid}، نام آن را وارد کنید: ${info.name}`);
     if(typed!==info.name){host.textContent='نام مطابقت ندارد.';return;}
     await jsonPost(`/api/operations/config/${cid}/delete`,{confirm_id:cid,confirm_name:typed});
     host.textContent='کانفیگ حذف شد.';tabClick('configs');
   }catch(err){host.textContent=err.message;}
 });
 id('web-server-delete')?.addEventListener('click',async()=>{
   const sid=currentServer();if(!sid)return;
   try{
     const info=await request(`/api/console/servers/${sid}`);
     const typed=await window.SonarUI.ask(`برای حذف سرور #${sid} نام آن را دقیقاً وارد کنید: ${info.name}`);
     if(typed!==info.name){toast('نام سرور مطابقت ندارد');return;}
     await jsonPost(`/api/operations/server/${sid}/delete`,{confirm_id:sid,confirm_name:typed});
     serverStatus.textContent='سرور حذف شد.';tabClick('servers');
   }catch(err){serverStatus.textContent=err.message;}
 });
 document.querySelector('#side-navigation [data-tab="web-create"]')?.addEventListener('click',loadGroups);
 window.SonarWebAgent={watchInstall,showInstallHistory};
 id('web-config-form').addEventListener('submit',async e=>{
   e.preventDefault();const btn=e.submitter;if(btn)btn.disabled=true;
   const data={name:id('new-config-name').value,link:id('new-config-link').value,kind:id('new-config-kind').value};
   try{const v=await jsonPost('/api/operations/config',data);id('new-config-link').value='';
     id('web-ops-result').textContent=`✅ کانفیگ #${v.id} ذخیره شد؛ هنوز آزمایش نشده است.`;
   }catch(err){id('web-ops-result').textContent='❌ '+err.message;}
   finally{if(btn)btn.disabled=false;data.link='';}
 });
 id('reachability-run')?.addEventListener('click',async()=>{
    const sid=Number(window.SonarConsole?.currentServerId?.());const host=id('reachability-results');
    if(!sid)return;host.textContent='در حال بررسی دسترسی TCP از مسیرهای مجاز…';
    try{const result=await request(`/api/fleet/reachability/${sid}`);
       const labels={reachable_from_iran:'⚠️ مسیر اصلی پاسخ نداد؛ Agent ایران به سرور دسترسی دارد',
         reachable_from_main:'✅ سرور از میزبان اصلی در دسترس است',
         reachable_from_agent:'✅ مسیر اصلی ناموفق بود؛ سرور از Agent پشتیبان در دسترس است',
         unreachable_from_available_vantage_points:'🔴 از مسیرهای بررسی‌شده در دسترس نبود؛ قطع کامل هنوز اثبات نشده',
         insufficient_evidence:'⚪️ شواهد کافی برای نتیجه‌گیری وجود ندارد',
         unsupported_port:'⚪️ پورت این سرور برای این آزمون پشتیبانی نمی‌شود'};
       host.textContent=(labels[result.classification]||result.classification)+` | مسیر اصلی: ${result.main===null?'ناموجود':result.main?'متصل':'قطع'} | Agentها: ${result.agents===null||result.agents===undefined?'ناموجود':result.agents?'متصل':'قطع'}`;
    }catch(err){host.textContent='❌ '+err.message;}
 });
 const logout=id('web-logout');
 if(logout && !(window.Telegram?.WebApp?.initData)){
   logout.hidden=false;logout.onclick=async()=>{
     if(!await window.SonarUI.confirm('از نسخه وب خارج شوید؟'))return;
     try{await jsonPost('/api/web/logout',{});location.reload();}catch(err){toast(err.message);}
   };
 }
})();
