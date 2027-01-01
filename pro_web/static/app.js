'use strict';
// Only use Telegram-signed initData; never store credentials in URL or browser storage.
let tg=window.Telegram?.WebApp||null;
// The signed launch payload is available even when Telegram's CDN is slow.
// It is still verified by the server; initDataUnsafe is never authentication.
function signedLaunchData(){
 try{return new URLSearchParams(window.location?.hash?.replace(/^#/,'')||'').get('tgWebAppData')||'';}catch{return '';}
}
let auth=tg?.initData||signedLaunchData();
function isMiniApp(){return !!auth||!!signedLaunchData()||!!(tg?.platform&&tg.platform!=='unknown');}
let telegramSdkPromise=null;
let lastInteraction=Date.now();for(const event of ['pointerdown','keydown','touchstart'])window.addEventListener(event,()=>{lastInteraction=Date.now();},{passive:true});
let activeWorkspace='';try{activeWorkspace=sessionStorage.getItem('sonar-workspace')||'';}catch{}
let panelBooting=false;
let panelBootComplete=false;
let panelAuthenticated=false;
let lateTelegramReady=false;

function loadTelegramWebApp(timeoutMs=1800){
 if(window.Telegram?.WebApp){tg=window.Telegram.WebApp;auth=String(tg.initData||auth||signedLaunchData());return Promise.resolve(tg);}
 if(telegramSdkPromise)return telegramSdkPromise;
 telegramSdkPromise=new Promise(resolve=>{
   let settled=false;
   const script=document.createElement('script');
   script.src='https://telegram.org/js/telegram-web-app.js';
   script.async=true;
   const finish=(value)=>{
     if(!settled){settled=true;clearTimeout(timer);resolve(value||null);}
   };
   script.onload=()=>{
     const loaded=window.Telegram?.WebApp||null;
     if(loaded){tg=loaded;auth=String(loaded.initData||auth||signedLaunchData());}
     if(!settled)finish(loaded);
     else if(loaded&&auth){
       lateTelegramReady=true;
       if(panelBootComplete&&!panelBooting&&!panelAuthenticated)void boot();
     }
   };
   script.onerror=()=>finish(null);
   const timer=setTimeout(()=>finish(null),timeoutMs);
   document.head.appendChild(script);
 });
 return telegramSdkPromise;
}
let cookieAuth=false;
let csrfToken='';
const $=id=>document.getElementById(id);
const incidentDefaults=()=>({severity:'',resource_type:'',resource_id:'',after:'',before:'',sort:'updated'});
const configDefaults=()=>({health:'',config_type:'',protocol:'',sort:'default',tag:''});
const state={configFilters:configDefaults(),targetService:null,targetAgent:null,incidentId:null,incidentFilters:incidentDefaults(),tab:'overview',index:1,search:'',admin:false,listingRequest:0,resourceRequest:0,onlyFavorites:false,incidentStatus:'unresolved',selectedConfigs:new Set()};
window.SonarWebAuth={getCsrf:()=>csrfToken,setCsrf:value=>{csrfToken=String(value||'');}};
const titles={billing:'اشتراک و کیف پول',users:'مدیریت مرکزی',overview:'داشبورد',servers:'مدیریت سرورها',configs:'کانفیگ‌ها و اشتراک‌ها',rankings:'رتبه‌بندی کیفیت',incidents:'مرکز رخدادها',enterprise:'مرکز سازمانی',team:'اعضای تیم',audit:'فعالیت‌ها',settings:'تنظیمات',reports:'گزارش‌ها',support:'مرکز عیب‌یابی',fleet:'استخر Agentهای چندمنطقه‌ای',balancer:'بالانسر مسیرها',services:'مانیتورینگ سرویس‌ها',channels:'اطلاع‌رسانی', 'server-detail':'جزئیات سرور','config-detail':'جزئیات کانفیگ','web-create':'افزودن منبع جدید'};
const elem=(tag,text,cl)=>{const el=document.createElement(tag);if(text!=null)el.textContent=String(text);if(cl)el.className=cl;return el;};
function toast(text){$('toast').textContent=text;$('toast').classList.add('visible');clearTimeout(toast.delay);toast.delay=setTimeout(()=>$('toast').classList.remove('visible'),4000);}
async function boundedFetch(path,options){
 const attempts=(options.method||'GET').toUpperCase()==='GET'?2:1;
 for(let attempt=0;attempt<attempts;attempt++){
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
  try{return await fetch(path,{...options,signal:options.signal||controller.signal});}
  catch(error){if(options.signal?.aborted||attempt+1===attempts)throw Error(error.name==='AbortError'?'زمان دریافت پاسخ تمام شد؛ دوباره تلاش کنید.':'ارتباط با سرور برقرار نشد.');}
  finally{clearTimeout(timer);}
 }
}
async function stepUp(){
 const code=await window.SonarUI.ask('برای تأیید مجدد، یک کد ورود تازه از ربات بگیرید و وارد کنید:');
 if(!code)throw Error('تأیید مجدد لغو شد');
 await jsonPost('/api/control/step-up',{code:code.trim()});
}
window.SonarStepUp=async()=>{const result=await request('/api/control/step-up');if(!result.elevated)await stepUp();};
const pendingReads=new Map();
async function sharedFetch(path,options){
 const method=String(options.method||'GET').toUpperCase();
 if(method!=='GET'){pendingReads.clear();return boundedFetch(path,options);}
 if(options.signal)return boundedFetch(path,options);
 const key=path+'|'+JSON.stringify(options.headers||{});
 let pending=pendingReads.get(key);
 if(!pending){pending=boundedFetch(path,options);pendingReads.set(key,pending);pending.finally(()=>{if(pendingReads.get(key)===pending)pendingReads.delete(key);}).catch(()=>{});}
 return (await pending).clone();
}
async function request(path,options={}){
  // Use signed Telegram initData until it is exchanged for an HttpOnly cookie session.
  const method=String(options.method||'GET').toUpperCase();
  const response=await sharedFetch(path,{...options,credentials:'same-origin',cache:'no-store',headers:{...(Date.now()-lastInteraction<60000?{'X-User-Activity':'1'}:{}),...(activeWorkspace&&!path.startsWith('/api/billing')&&(!path.startsWith('/api/product')||path.startsWith('/api/product/search'))&&!['/api/me','/api/control/workspaces','/api/control/sessions','/api/admin/ip-provider-keys'].some(p=>path.startsWith(p))?{'X-Workspace-Id':activeWorkspace}:{}),...(auth&&!cookieAuth?{Authorization:'tma '+auth}:{}),...((!auth||cookieAuth)&&method!=='GET'&&method!=='HEAD'?{'X-CSRF-Token':csrfToken}:{}),...options.headers}});
  if(response.status===401){window.SonarNavigation?.closeMenu();if(document.body?.dataset)delete document.body.dataset.authenticated;if(!isMiniApp()){$('web-auth').hidden=false;if(location.pathname!=='/login')history.replaceState({},'','/login?next='+encodeURIComponent(panelRoutes[state.tab]||'/dashboard'));}else{const banner=$('session-warning');if(banner)banner.hidden=false;}}
  if(!response.ok){let message=`خطای ارتباط (${response.status})`;try{const d=await response.json();message=d.detail||message;}catch{}if(message==='STEP_UP_REQUIRED'&&!options.stepUpRetried){await stepUp();return request(path,{...options,stepUpRetried:true});}throw Error(message);}
  if(options.raw)return response;
  return response.json();
}
async function jsonPost(path,value){return request(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(value)});}
window.SonarWebRequest=request;window.SonarWebPost=jsonPost;
async function prepareMiniAppSession(){
 if(!auth)return;
 const initData=auth;
 // Prefer a fresh signed exchange. The server keeps initData's short age limit;
 // subsequent requests use an HttpOnly cookie plus the normal CSRF token.
 try{
  const response=await fetch('/api/web/miniapp-session',{method:'POST',credentials:'same-origin',cache:'no-store',headers:{Authorization:'tma '+initData}});
  if(response.ok){const data=await response.json();csrfToken=data.csrf||'';cookieAuth=true;return;}
 }catch{}
 // A page reload can retain an older initData string while its prior cookie is
 // still valid. Reuse that cookie only when its authenticated user matches the
 // user ID carried by initData; otherwise keep the signed-initData path.
 try{
  const rawUser=new URLSearchParams(initData).get('user');
  const telegramUserId=Number(JSON.parse(rawUser||'null')?.id);
  if(Number.isSafeInteger(telegramUserId)&&telegramUserId>0){
   const meResponse=await fetch('/api/me',{credentials:'same-origin',cache:'no-store'});
   if(meResponse.ok){
    const me=await meResponse.json();
    if(Number(me.id)===telegramUserId){
     const csrfResponse=await fetch('/api/web/csrf',{credentials:'same-origin',cache:'no-store'});
     if(csrfResponse.ok){const data=await csrfResponse.json();csrfToken=data.csrf||'';cookieAuth=true;return;}
    }
   }
  }
 }catch{}
 cookieAuth=false;
}
function setStatus(text,good=true){if($('side-state').textContent!==text)$('side-state').textContent=text;const top=$('topbar-status');if(top){if(top.textContent!==text)top.textContent=text;top.classList.toggle('is-error',!good);}const dot=document.querySelector?.('.statusdot');if(dot?.style)dot.style.background=good?'#47d7a0':'#ff7887';}
function updateAlarm(count){
 const bell=$('alarm-bell'),badge=$('alarm-count');
 if(!bell||!badge)return;
 badge.textContent=Number.isSafeInteger(count)&&count>=0?String(count):'؟';
 bell.setAttribute('aria-label','هشدارهای رفع‌نشده '+badge.textContent);
}
$('alarm-bell')?.addEventListener('click',()=>{
 viewPositions.delete('incidents');
 if(state.tab==='incidents'){
  state.search='';state.index=1;state.incidentStatus='unresolved';state.incidentFilters=incidentDefaults();
  $('search').value='';loadList().catch(e=>toast(e.message));
 }else tabClick('incidents');
});
async function refreshAlarm(){
 if(!panelAuthenticated||document.hidden)return;
 const workspace=activeWorkspace;
 try{const data=await request('/api/summary');if(activeWorkspace===workspace)updateAlarm(data.incidents);}
 catch{if(activeWorkspace===workspace)updateAlarm(null);}
}
window.setInterval?.(refreshAlarm,60000);
function renderSummary(data){updateAlarm(data.incidents);$('srv').textContent=`${data.servers.active}/${data.servers.total}`;$('cfg').textContent=`${data.configs.healthy}/${data.configs.total}`;$('inc').textContent=data.incidents;$('service-up').textContent=`${data.services?.up??0}/${data.services?.total??0}`;$('last-test').textContent='آخرین تست ثبت‌شده: '+(data.last_test_at?new Date(window.SonarTelemetry?.time(data.last_test_at)||data.last_test_at).toLocaleString('fa-IR'):'هنوز داده‌ای وجود ندارد');}
async function summary(){
 const workspace=activeWorkspace,data=await request('/api/summary');
 if(workspace===activeWorkspace)renderSummary(data);
}
async function loadDashboardRoutes(){
 const panel=$('dashboard-route-panel'),host=$('dashboard-route-status');if(!panel||!host||!state.admin)return;
 panel.hidden=false;host.replaceChildren(elem('p','در حال دریافت وضعیت مسیرهای سالم...','muted'));
 try{const result=await request('/api/fleet/relays');const pool=result.fallback_order||[];host.replaceChildren();
  const primary=elem('div','مسیر اصلی: سرور مرکزی · همیشه اولین تلاش','route-dashboard-primary');host.append(primary);
  host.append(elem('p',`Agentهای جایگزین واجد شرایط: ${pool.length}`,'route-dashboard-count'));
  if(!pool.length)host.append(elem('p','هیچ Agent سالم و تأییدشده‌ای در پنج دقیقه اخیر در دسترس نیست.','relay-warn-text'));
  pool.slice(0,4).forEach((item,index)=>host.append(elem('div',`${index+2}. ${item.name||'Agent #'+item.id} · ${item.location_type==='ir'?'ایران':'خارج'} · اولویت ${item.priority} · ${item.latency_ms==null?'—':Math.round(item.latency_ms)+' ms'}`,'route-dashboard-agent')));
 }catch(error){host.replaceChildren(elem('p',error.message,'muted'));}
}
function choose(name){tabClick(name);}
const panelRoutes={overview:'/dashboard',servers:'/servers',configs:'/configs',services:'/monitoring',channels:'/notifications',team:'/team',settings:'/settings',audit:'/logs',billing:'/billing',users:'/users',reports:'/reports',rankings:'/rankings',incidents:'/incidents',enterprise:'/enterprise',fleet:'/fleet',balancer:'/balancer',support:'/support','web-create':'/resources/new'};
let restoringRoute=false;
let navigationWorkspace=activeWorkspace;
const viewPositions=new Map();
const listingViews=['servers','configs','rankings','incidents'];
function updateRoute(replace=false){
 if(!panelAuthenticated)return;
 if(state.tab==='users'&&location.pathname.startsWith('/admin/'))return;
 let path=state.tab==='users'&&location.pathname.startsWith('/admin/')?location.pathname:panelRoutes[state.tab];if(state.tab==='server-detail')path='/servers/'+window.SonarConsole?.currentServerId?.();if(state.tab==='config-detail')path='/configs/'+window.SonarConsole?.currentConfigId?.();if(!path)return;
 const url=new URL(path,location.origin);
 if(state.search)url.searchParams.set('q',state.search);
 if(state.index>1)url.searchParams.set('page',String(state.index));
 if(state.onlyFavorites)url.searchParams.set('favorites','1');
 if(state.tab==='configs')for(const [key,value]of Object.entries(state.configFilters))if(value&&!(key==='sort'&&value==='default'))url.searchParams.set(key,value);
 if(state.tab==='services'&&state.targetService)url.searchParams.set('service',state.targetService);
 if(state.tab==='fleet'&&state.targetAgent)url.searchParams.set('agent',state.targetAgent);
 if(state.tab==='incidents'&&state.incidentId)url.searchParams.set('incident',state.incidentId);
 if(state.tab==='server-detail')url.searchParams.set('section',window.SonarServerTabs?.current()||'overview');
 if(state.tab==='incidents'){url.searchParams.set('status',state.incidentStatus);for(const [key,value]of Object.entries(state.incidentFilters))if(value)url.searchParams.set(key,value);}
 const target=url.pathname+url.search;
 if(location.pathname+location.search!==target)history[replace?'replaceState':'pushState']({tab:state.tab},'',target+(cookieAuth?'':location.hash));
}
function routeFromLocation(){
 if(location.pathname.startsWith('/admin/'))return 'users';
 const detail=location.pathname.match(/^\/(servers|configs)\/([1-9][0-9]*)$/);if(detail)return detail[1]==='servers'?'server-detail':'config-detail';
 const query=new URLSearchParams(location.search),path=Object.keys(panelRoutes).find(key=>panelRoutes[key]===location.pathname);
 const fallback=query.get('view');
 const next=query.get('next');if(next){try{const url=new URL(next,location.origin);if(url.origin===location.origin){if(/^\/admin\/(overview|users|plans|payments|discounts|messages|staff|reports|activity|settings)$/.test(url.pathname)){history.replaceState({},'',url.pathname+url.search);return 'users';}const match=url.pathname.match(/^\/(servers|configs)\/([1-9][0-9]*)$/);if(match){window.SonarConsole?.setActive(match[1]==='servers'?'server':'config',Number(match[2]));return match[1]==='servers'?'server-detail':'config-detail';}const view=Object.keys(panelRoutes).find(k=>panelRoutes[k]===url.pathname);if(view)return view;}}catch{}}
 return (['/','/login','/dashboard'].includes(location.pathname)&&Object.prototype.hasOwnProperty.call(titles,fallback)?fallback:null)||path||(Object.prototype.hasOwnProperty.call(titles,fallback)?fallback:'overview');
}
function restoreRoute(){
 const params=new URLSearchParams(location.search),name=routeFromLocation();
 const target=key=>/^[1-9][0-9]{0,12}$/.test(params.get(key)||'')?Number(params.get(key)):null;
 state.targetService=target('service');state.targetAgent=target('agent');state.incidentId=target('incident');
 const detail=location.pathname.match(/^\/(servers|configs)\/([1-9][0-9]*)$/);if(detail)window.SonarConsole?.setActive(detail[1]==='servers'?'server':'config',Number(detail[2]));
 restoringRoute=true;tabClick(name);restoringRoute=false;
 state.search=params.get('q')||'';state.index=Math.max(1,Math.min(10000,Math.trunc(Number(params.get('page'))||1)));
 state.onlyFavorites=params.get('favorites')==='1';state.incidentStatus=params.get('status')||'unresolved';state.incidentFilters=incidentDefaults();for(const key of Object.keys(state.incidentFilters))state.incidentFilters[key]=params.get(key)||state.incidentFilters[key];
 state.configFilters=configDefaults();for(const key of Object.keys(state.configFilters))state.configFilters[key]=params.get(key)||state.configFilters[key];
 $('search').value=state.search;if($('only-favorites'))$('only-favorites').checked=state.onlyFavorites;
 state.incidentId=target('incident');
 if(name==='incidents'&&state.incidentId)window.SonarIncidents?.open(state.incidentId,false);
 if(listingViews.includes(name))loadList();updateRoute(true);
}
window.addEventListener('popstate',()=>{if(panelAuthenticated)restoreRoute();});
function tabClick(name){if(!Object.prototype.hasOwnProperty.call(titles,name)||(['support','balancer'].includes(name)&&!state.admin))return;
 if(navigationWorkspace!==activeWorkspace){viewPositions.clear();navigationWorkspace=activeWorkspace;}
 else if(!restoringRoute&&listingViews.includes(state.tab))viewPositions.set(state.tab,{index:state.index,search:state.search,onlyFavorites:state.onlyFavorites,incidentStatus:state.incidentStatus,incidentFilters:{...state.incidentFilters},configFilters:{...state.configFilters}});
 const saved=!restoringRoute?viewPositions.get(name):null;
 if(name!=='services')state.targetService=null;if(name!=='fleet')state.targetAgent=null;
 state.listingRequest++;state.tab=name;state.index=saved?.index||1;state.search=saved?.search||'';state.onlyFavorites=saved?.onlyFavorites||false;state.incidentStatus=saved?.incidentStatus||'unresolved';state.incidentFilters={...incidentDefaults(),...saved?.incidentFilters};state.configFilters={...configDefaults(),...saved?.configFilters};$('search').value=state.search;if($('only-favorites'))$('only-favorites').checked=state.onlyFavorites;

  $('page-title').textContent=titles[name]||name;
  document.title=(titles[name]||name)+' | SONAR RADAR PRO';
  const navTarget=({'server-detail':'servers','config-detail':'configs'})[name]||name;
  document.querySelectorAll('#navigation [data-tab]').forEach(btn=>{const active=btn.dataset.tab===navTarget;btn.classList.toggle('active',active);if(active)btn.setAttribute('aria-current','page');else btn.removeAttribute('aria-current');});
  document.querySelectorAll('.view').forEach(el=>el.classList.remove('active'));
  $(['servers','configs','rankings','incidents'].includes(name)?'listing':name).classList.add('active');
  document.querySelector?.('.workspace')?.scrollIntoView({block:'start',behavior:'instant'});
  window.dispatchEvent?.(new CustomEvent('sonar:view-change',{detail:{name}}));
  const pages=['servers','configs','rankings','incidents'];
  if(pages.includes(name)&&!restoringRoute)loadList();
  if(name==='overview'){summary().catch(e=>toast(e.message));loadResourceServers();loadNotificationDelivery();window.SonarConsole?.loadRecent();if(state.admin)loadDashboardRoutes();}
  if(!restoringRoute)updateRoute();
  if(name==='billing'||name==='users')window.SonarBilling?.load(name);
  if(name==='services')loadServices();
  if(name==='enterprise')window.SonarExperience?.module('enterprise','SonarEnterprise');
  if(name==='team')loadTeam().then(()=>window.SonarControl?.team()).catch(e=>toast(e.message));
  if(name==='audit')loadAudit();
  if(name==='settings'){loadPreferences();window.SonarControl?.sessions().catch(e=>toast(e.message));window.SonarControl?.policy().catch(e=>toast(e.message));}
  if(name==='reports')window.SonarReports?.load();
  if(name==='support')loadHealth();
  if(name==='channels'){window.SonarConsole?.loadChannels();window.SonarControl?.notifications().catch(e=>toast(e.message));}
  if(name==='fleet'){window.SonarNext?.loadFleet?.();window.SonarControl?.agents().catch(e=>toast(e.message));}
  if(name==='balancer')window.SonarExperience?.module('balancer','SonarBalancer');
  if(name==='server-detail')window.SonarConsole?.loadServer().then(()=>window.SonarControl?.serverActions()).catch(e=>toast(e.message));
  if(name==='config-detail')window.SonarConsole?.loadConfig().then(()=>window.SonarControl?.configActions()).catch(e=>toast(e.message));
}
function statusText(item){if(item.health)return ({healthy:'سالم',failed:'کانفیگ ناموفق',untested:'تست‌نشده',environment_error:'خطای محیط سنجش',pending:'تست در صف یا در حال اجرا',source:'منبع اشتراک',unknown:'نامشخص'})[item.health]||'نامشخص';const raw=String(item.last_status||'Unknown');return ({Online:'آنلاین',Offline:'آفلاین',Unknown:'نامشخص',OK:'سالم',Fail:'سنجش ناموفق',Error:'خطای سنجش',Pending:'در انتظار سنجش'})[raw]||(raw.length<70?raw:raw.slice(0,67)+'…');}
function serverCardDetails(root,item){
 root.classList.add('server-card');
 const stamp=window.SonarTelemetry.time(item.last_checked_at),age=Date.now()-stamp;
 const fresh=navigator.onLine!==false&&Number.isFinite(age)&&age>=-30000&&age<=180000;
 const status=!item.is_active?'paused':!fresh?'unknown':item.last_status==='Online'?'online':item.last_status==='Offline'?'offline':'unknown';
 const labels={online:'آنلاین',offline:'آفلاین',unknown:'نیازمند بررسی',paused:'پایش متوقف'};
 const badge=elem('span',labels[status],'server-state');badge.dataset.state=status;root.firstChild.append(badge);
 const metrics=elem('div',null,'server-card-metrics');
 for(const [key,title]of [['last_cpu','CPU'],['last_ram','RAM'],['last_disk','Disk']]){
  const raw=item[key],value=raw==null||raw===''?NaN:Number(raw),valid=Number.isFinite(value)&&value>=0&&value<=100;
  const cell=elem('div',null,'server-card-metric'),heading=elem('div');
  heading.append(elem('span',title),elem('strong',valid?value.toLocaleString('fa-IR',{maximumFractionDigits:1})+'٪':'—'));
  cell.append(heading);cell.dataset.fresh=String(fresh&&item.last_status==='Online');
  if(valid){const meter=document.createElement('meter');meter.min=0;meter.max=100;meter.value=value;meter.low=70;meter.high=90;meter.optimum=20;meter.setAttribute('aria-label',title);cell.append(meter);}
  else cell.append(elem('div',null,'server-meter-empty'));
  metrics.append(cell);
 }
 root.append(metrics);
 const connection=elem('div',null,'server-card-connection');
 connection.append(elem('span',`WSS: ${{Online:'آخرین وضعیت آنلاین',Offline:'آخرین وضعیت آفلاین'}[item.last_agent_status]||'بررسی‌نشده'}`));
 connection.append(elem('span',`SSH: ${window.SonarSSH?.label(item.ssh)||'بررسی‌نشده'} · درگاه ${item.port||'—'}`));
 connection.append(elem('span','آخرین SSH موفق: '+(item.ssh_last_success_at?new Date(window.SonarTelemetry.time(item.ssh_last_success_at)).toLocaleString('fa-IR'):'ثبت نشده')));
 const checked=Number.isFinite(stamp)?new Date(stamp).toLocaleString('fa-IR'):'ثبت نشده';
 connection.append(elem('span','آخرین بررسی: '+checked));
 connection.append(elem('span','آخرین ارتباط ثبت‌شده: '+(item.agent_last_seen||'ثبت نشده')));
 if(!fresh)connection.append(elem('span','داده زنده در دسترس نیست؛ مقادیر، آخرین نمونه ثبت‌شده‌اند.','server-card-note'));
 root.append(connection);
}
function rowItem(item){const root=elem('article',null,'item'),detail=elem('div'),name=elem('strong',item.name||item.title||item.kind||'بدون نام');if(['servers','configs'].includes(state.tab)){const link=elem('a');link.href=(state.tab==='servers'?'/servers/':'/configs/')+item.id;link.append(name);const kind=state.tab==='servers'?'server':'config';link.onclick=event=>{if(event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;event.preventDefault();window.SonarConsole?.openDetails(kind,item.id);};detail.append(link);}else detail.append(name);
 let subtitle='';
 if(state.tab==='servers')subtitle=`سرور #${item.id} | ${statusText(item)} | ${({ir:'ایران',ext:'خارج'})[item.location_type]||'موقعیت نامشخص'}`;
 if(state.tab==='configs')subtitle=`کانفیگ #${item.id} | ${statusText(item)} | ${item.last_ping??'—'} ms`;
 if(state.tab==='configs'){detail.append(elem('small',`پروتکل: ${item.protocol||'نامشخص'} · امتیاز: ${item.quality_score==null?'—':item.quality_score+'/10'} · بررسی: ${item.checked_at?new Date(window.SonarTelemetry.time(item.checked_at)).toLocaleString('fa-IR'):'زمانی ثبت نشده'}`));}
 if(state.tab==='rankings')subtitle=`پینگ: ${item.ping??'—'} ms | جیتر: ${item.jitter??'—'} ms`;
 if(state.tab==='incidents')subtitle=`${({warning:'هشدار',critical:'بحرانی',info:'اطلاع'})[item.severity]||'هشدار'} • ${({open:'باز',acknowledged:'دیده‌شده',investigating:'در حال بررسی',resolved:'رفع‌شده'})[item.status]||'نامشخص'} • ${item.occurrences||0} مرتبه`;
 detail.append(elem('small',subtitle));root.append(detail);
 if(state.tab==='servers'){serverCardDetails(root,item);const live=elem('span','','live-label');window.SonarTelemetry?.live(live,item);detail.append(live);}
 const controls=elem('div',null,'tools');
 if(state.tab==='configs'&&item.type!=='sub_source'){const select=elem('input');select.type='checkbox';select.setAttribute('aria-label','انتخاب برای آزمون گروهی');select.checked=state.selectedConfigs.has(item.id);select.onchange=()=>{if(select.checked)state.selectedConfigs.add(item.id);else state.selectedConfigs.delete(item.id);};controls.append(select);}
 if(['servers','configs'].includes(state.tab)){const b=elem('button',item.favorite?'★':'☆');b.setAttribute('aria-label','تغییر علاقه‌مندی');b.setAttribute('aria-pressed',String(!!item.favorite));b.onclick=async()=>{try{const v=await jsonPost('/api/favorites',{kind:state.tab==='servers'?'server':'config',rid:item.id});item.favorite=v.favorite;b.setAttribute('aria-pressed',String(!!v.favorite));b.textContent=v.favorite?'★':'☆';toast('علاقه‌مندی ذخیره شد');}catch(e){toast(e.message);}};controls.append(b);}
 if(['servers','configs'].includes(state.tab)){const tag=elem('button','🏷 برچسب');tag.setAttribute('aria-label','افزودن برچسب');tag.onclick=async()=>{const value=await window.SonarUI.ask('برچسب کوتاه بنویسید (حداکثر ۳۲ کاراکتر):');if(!value)return;try{await jsonPost('/api/console/tags',{kind:state.tab==='servers'?'server':'config',rid:item.id,tag:value.trim()});toast('برچسب ذخیره شد');}catch(e){toast(e.message);}};controls.append(tag);const details=elem('button','جزئیات');details.className='primary';details.onclick=()=>window.SonarConsole?.openDetails(state.tab==='servers'?'server':'config',item.id);controls.append(details);}
 if(state.tab==='rankings'){controls.append(elem('strong',item.score==null?'—':`${item.score}/100`,'score'));const b=elem('button','📈 نمودار');b.onclick=()=>drawTrend(item);controls.append(b);}
 if(state.tab==='incidents'){controls.append(Object.assign(elem('button','تاریخچه و جزئیات'),{type:'button',onclick:()=>window.SonarIncidents.open(item.id)}));detail.append(elem('small',`${({server:'سرور',config:'کانفیگ',service:'سرویس'})[item.resource_type]||'منبع'} #${item.resource_id} · شروع: ${new Date(window.SonarTelemetry.time(item.opened_at)).toLocaleString('fa-IR')}`));}
 if(state.tab==='incidents'&&item.status==='open'){const b=elem('button','تأیید مشاهده');b.dataset.requires='monitor';b.onclick=async()=>{try{await jsonPost('/api/incidents/ack',{incident_id:item.id});await loadList();}catch(e){toast(e.message);}};controls.append(b);}
 root.append(controls);return root;
}
async function loadList(){const requestId=++state.listingRequest,tab=state.tab,page=state.index,search=state.search;const host=$('list-content');if(tab==='configs')window.SonarConfigFilters?.summary(null);host.replaceChildren(elem('p','در حال دریافت اطلاعات…','route-loading'));host.setAttribute('aria-busy','true');
 const title=titles[tab];$('list-title').textContent=title;$('list-subtitle').textContent=tab==='incidents'?'رخدادهای فضای کاری؛ فیلتر بر اساس چرخه رسیدگی':'اطلاعات ثبت‌شده در فضای کاری';
 const resourceTab=['servers','configs'].includes(tab),incidentTab=tab==='incidents';
 $('search').hidden=!(resourceTab||incidentTab);
 let bulk=$('config-bulk-test');if(!bulk){bulk=elem('button','آزمون کانفیگ‌های انتخاب‌شده');bulk.type='button';bulk.id='config-bulk-test';$('list-title').after(bulk);bulk.onclick=async()=>{try{await window.SonarControl.probe([...state.selectedConfigs]);state.selectedConfigs.clear();await loadList();}catch(error){toast(error.message);}};}bulk.hidden=tab!=='configs';
 const ftools=document.querySelector?.('.filter-tools');if(ftools)ftools.hidden=!(resourceTab||incidentTab);
 const favoritesFilter=$('favorites-filter');if(favoritesFilter)favoritesFilter.hidden=!resourceTab;
 const hint=$('list-filter-hint');if(hint)hint.hidden=!resourceTab;
 const incidentFilter=$('incident-filter');if(incidentFilter)incidentFilter.hidden=!incidentTab;
 const incidentSelect=$('incident-status-filter');if(incidentSelect)incidentSelect.value=state.incidentStatus;window.SonarIncidents?.sync();window.SonarConfigFilters?.sync();
 $('prev').disabled=state.index===1;
 try{
 let url='';if(resourceTab){url=`/api/resources/${tab==='servers'?'server':'config'}?page=${page}&q=${encodeURIComponent(search)}&favorites=${state.onlyFavorites?'true':'false'}`;}
 else{url=tab==='rankings'?'/api/rankings':`/api/incidents?status=${encodeURIComponent(state.incidentStatus)}&page=${page}&q=${encodeURIComponent(search)}`;if(incidentTab)for(const [key,value]of Object.entries(state.incidentFilters))if(value)url+='&'+key+'='+encodeURIComponent(value);}
 if(tab==='configs')for(const [key,value]of Object.entries(state.configFilters))if(value)url+='&'+key+'='+encodeURIComponent(value);
 if(!restoringRoute)updateRoute();
 const response=await request(url,{raw:true});const list=await response.json();const total=Number(response.headers.get('X-Total-Count'));if(requestId!==state.listingRequest||tab!==state.tab)return;if(!Array.isArray(list))throw Error('پاسخ نامعتبر از سرور');
 if((resourceTab||incidentTab)&&!list.length&&response.headers.has('X-Total-Count')&&Number.isSafeInteger(total)&&total>=0){
  const lastPage=Math.max(1,Math.ceil(total/12));
  if(page>lastPage){state.index=lastPage;updateRoute(true);return await loadList();}
 }
 window.SonarConfigFilters?.summary(tab==='configs'?response.headers.get('X-Config-Summary'):null);
 host.replaceChildren();if(!list.length){
  const filtered=resourceTab&&(search||state.onlyFavorites||(tab==='configs'&&Object.entries(state.configFilters).some(([key,value])=>key!=='sort'&&value)));
  host.append(elem('p',filtered?'نتیجه‌ای برای این جست‌وجو و فیلتر پیدا نشد.':resourceTab?(tab==='servers'?'هنوز سروری در این فضای کاری اضافه نشده است.':'هنوز کانفیگی در این فضای کاری اضافه نشده است.'):'موردی برای نمایش وجود ندارد.','empty-state'));
  if(filtered){const clear=elem('button','پاک‌کردن فیلترها');clear.type='button';clear.onclick=()=>{state.search='';state.onlyFavorites=false;state.configFilters=configDefaults();state.index=1;$('search').value='';$('only-favorites').checked=false;loadList();};host.append(clear);}
  else if(resourceTab){const add=elem('button',tab==='servers'?'افزودن نخستین سرور':'افزودن نخستین کانفیگ','primary');add.type='button';add.dataset.requires=tab==='servers'?'server':'config';add.onclick=()=>{tabClick('web-create');$(tab==='servers'?'web-show-server':'web-show-config').click();};host.append(add);}
 }
 list.forEach(item=>host.append(rowItem(item)));
 $('next').disabled=!(resourceTab||incidentTab)||(response.headers.has('X-Total-Count')?page*12>=total:list.length<12);
 $('page-number').textContent=page.toLocaleString('fa-IR');setStatus('متصل');
 }catch(e){if(requestId!==state.listingRequest)return;host.replaceChildren(elem('p',e.message,'bad'));const retry=elem('button','تلاش دوباره');retry.type='button';retry.onclick=loadList;host.append(retry);setStatus('خطای ارتباط',false);}
 finally{if(requestId===state.listingRequest)host.removeAttribute('aria-busy');}
}
function simpleEntry(primary,secondary){const item=elem('article',null,'item'),container=elem('div');container.append(elem('strong',primary));container.append(elem('small',secondary));item.append(container);return item;}
async function loadNotificationDelivery(){
 const ids={pending:'delivery-pending',delivered:'delivery-delivered',exhausted:'delivery-exhausted',skipped:'delivery-skipped'};
 const message=$('delivery-message'),stamp=$('delivery-updated');if(!message||!stamp)return;
 try{
  const data=await request('/api/notifications/delivery');
  for(const [key,id] of Object.entries(ids))$(id).textContent=Number(data?.[key]??0).toLocaleString('fa-IR');
  const failed=Number(data?.exhausted||0),pending=Number(data?.pending||0);
  message.textContent=failed>0?`${failed.toLocaleString('fa-IR')} اعلان پس از تلاش‌های مجاز ارسال نشده است؛ صف و تنظیمات اعلان را بررسی کنید.`:pending>0?`${pending.toLocaleString('fa-IR')} اعلان در انتظار پردازش است.`:'صف اعلان‌ها در وضعیت عادی است.';
  stamp.textContent='به‌روزرسانی '+new Date().toLocaleTimeString('fa-IR',{hour:'2-digit',minute:'2-digit'});
 }catch(error){message.textContent='دریافت وضعیت تحویل اعلان‌ها ممکن نیست: '+error.message;stamp.textContent='داده در دسترس نیست';}
}
window.SonarDashboard={loadNotificationDelivery};
async function loadTeam(){const host=$('team-list');host.replaceChildren(elem('p','در حال دریافت...','muted'));
 try{const result=await request('/api/team');host.replaceChildren();if(!result.length)host.append(elem('p','عضوی در این فضای کاری ثبت نشده است.','muted'));result.forEach(row=>host.append(simpleEntry('کاربر '+row.member_id,'نقش: '+row.role)));}
 catch(e){host.replaceChildren(elem('p',e.message,'bad'));}}
let auditRevision=0;
window.addEventListener('sonar:logs-cleared',()=>{auditRevision++;$('audit-list')?.replaceChildren();$('recent-activity')?.replaceChildren();});
async function loadAudit(){const version=++auditRevision;const host=$('audit-list');host.replaceChildren(elem('p','در حال دریافت...','muted'));
 try{const result=await request('/api/audit');if(version!==auditRevision)return;host.replaceChildren();if(!result.length)host.append(elem('p','تاریخچه‌ای ثبت نشده است.','muted'));result.forEach(row=>host.append(simpleEntry((window.SonarExperience?.eventName(row.event)||row.event)+' | '+row.target,'کاربر '+row.actor_id+' • '+new Date(window.SonarTelemetry.time(row.created_at)).toLocaleString('fa-IR'))));}
 catch(e){host.replaceChildren(elem('p',e.message,'bad'));}}
async function loadPreferences(){
 window.SonarConfigAlerts?.load();
 try {
  const prefs=await request('/api/preferences');
  $('daily_digest').checked=!!prefs.daily_digest;
  $('multi_probe').checked=!!prefs.multi_probe;
  for (const key of ['notify_server_down','notify_server_recovery']) {
   $(key).checked=prefs[key]!==false;
   $(key).disabled=false;
  }
  const threshold=$('server_failure_threshold');
  threshold.value=prefs.server_failure_threshold??'';
  threshold.defaultValue=threshold.value;
  threshold.disabled=false;
  const rules=await request('/api/rules');
  const host=$('rule-list');
  host.replaceChildren();
  if(!rules.length)host.append(elem('p','قانون هشدار اختصاصی ثبت نشده است.','muted'));
  rules.forEach(r=>host.append(simpleEntry(r.event,r.action+' | '+(r.enabled?'فعال':'غیرفعال'))));
 } catch (error) {
  toast(error.message);
 }
}
const providerKeyStates={managed:'ذخیره‌شده · رمزگذاری‌شده',environment:'فعال از تنظیمات سرور',not_configured:'تنظیم نشده',cleared:'کلید غیرفعال شده',unavailable:'مخزن در دسترس نیست'};
let providerKeyBusy=false, providerKeyRevision=0;
function renderProviderKeys(items){
 const list=$('ip-provider-key-list');if(!list)return;list.replaceChildren();
 for(const item of items){
  const card=elem('section',null,'provider-key-card'),head=elem('div',null,'provider-key-head');
  head.append(elem('strong',item.name),elem('span',providerKeyStates[item.status]||'نامشخص','muted'));
  const link=elem('a','دریافت کلید');link.href=item.signup_url;link.target='_blank';link.rel='noopener noreferrer';head.append(link);card.append(head);
  const form=elem('form',null,'provider-key-form');const input=elem('input');input.type='password';input.autocomplete='off';input.maxLength=512;input.placeholder='کلید جدید API';input.setAttribute('aria-label','کلید جدید '+item.name);input.dir='ltr';input.spellcheck=false;input.required=true;
  const save=elem('button','ذخیره','primary');save.type='submit';
  const clear=elem('button','پاک کردن کلید');clear.type='button';
  const env=elem('button','استفاده از تنظیمات سرور');env.type='button';env.hidden=!['managed','cleared'].includes(item.status);
  form.append(input,save);card.append(form);const actions=elem('div',null,'provider-key-actions');actions.append(clear,env);card.append(actions);
  async function change(action,key){
   if(providerKeyBusy)return;providerKeyBusy=true;providerKeyRevision++;list.inert=true;
   $('ip-provider-key-status').textContent='در حال ثبت تغییر…';
   const body={provider:item.id,action};if(action==='save')body.key=key;
   // Remove the cleartext input immediately; a failed request requires re-entry.
   input.value='';
   try{const result=await jsonPost('/api/admin/ip-provider-keys',body);renderProviderKeys(result.providers);$('ip-provider-key-status').textContent='تغییر ذخیره شد؛ استعلام بعدی از تنظیم جدید استفاده می‌کند.';}
   catch(error){$('ip-provider-key-status').textContent=error.message; }
   finally{body.key='';list.inert=false;providerKeyBusy=false;}
  }
  form.onsubmit=event=>{event.preventDefault();if(input.value.trim())void change('save',input.value.trim());};
  clear.onclick=async()=>{if(await window.SonarUI.confirm('کلید '+item.name+' غیرفعال شود؟'))void change('clear');};
  env.onclick=async()=>{if(await window.SonarUI.confirm('کلید سفارشی '+item.name+' برداشته و تنظیم سرور اعمال شود؟'))void change('environment');};
  if(item.status==='unavailable'){save.disabled=true;clear.disabled=true;env.disabled=true;}
  list.append(card);
 }
}
async function loadProviderKeys(){
 if(!state.admin||providerKeyBusy||!$('ip-provider-key-list'))return;
 const revision=++providerKeyRevision;
 try{const items=await request('/api/admin/ip-provider-keys');if(revision===providerKeyRevision)renderProviderKeys(items);}
 catch(error){if(revision===providerKeyRevision)$('ip-provider-key-status').textContent=error.message;}
}
async function loadHealth(){if(!state.admin)return;void loadProviderKeys();window.SonarLogs?.load(true);const host=$('health-output');host.textContent='در حال بررسی سلامت...';try{const data=await request('/api/diagnostics/health');host.textContent=JSON.stringify(data,null,2);}catch(e){host.textContent=e.message;}}
async function supportZip(){const days=Number($('diagnostic-days')?.value||7),remote=$('diagnostic-remote')?.checked!==false;try{$('download-btn').disabled=true;toast(`در حال جمع‌آوری لاگ کامل ${days*24} ساعت اخیر...`);const result=await request(`/api/diagnostics/bundle?days=${days}&include_remote=${remote}`,{raw:true});const blob=await result.blob();const url=URL.createObjectURL(blob);const a=elem('a');a.href=url;a.download=`sonar-v6.9-full-logs-${days*24}h.zip`;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);toast('ZIP آماده شد؛ فایل‌های اصلی روی سرور حذف یا تغییر نکرده‌اند.');}catch(e){toast(e.message);}finally{$('download-btn').disabled=false;}}
async function drawTrend(item){
 try{
  const points=await request('/api/metrics/'+Number(item.id)+'?days=7');
  $('trend-title').textContent='تاریخچه کیفیت: '+String(item.name||item.id);
  const values=points.map(p=>({time:p.measured_at,ping:p.ok&&p.ping!=null&&Number(p.ping)>0?Number(p.ping):null}));
  const good=values.filter(p=>p.ping!==null);
  $('trend').showModal();
  window.SonarTelemetry?.render($('trend-canvas'),values,{unit:'ms',series:[{key:'ping',label:'تأخیر',color:'#16ac7b'}]});
  $('trend-info').textContent=good.length?`${good.length.toLocaleString('fa-IR')} تست موفق از ${values.length.toLocaleString('fa-IR')} · حداقل ${Math.min(...good.map(p=>p.ping))} ms · حداکثر ${Math.max(...good.map(p=>p.ping))} ms · زمان محلی شما`:'تست موفقی ثبت نشده است؛ فاصله‌های خالی به معنی نبود سنجش موفق هستند.';
 }catch(e){toast(e.message);}
}
$('refresh').onclick=()=>{tabClick(state.tab);};
document.querySelectorAll('.navbtn').forEach(b=>b.addEventListener('click',()=>tabClick(b.dataset.tab)));
document.querySelectorAll('[data-go]').forEach(b=>b.addEventListener('click',()=>tabClick(b.dataset.go)));
$('only-favorites')?.addEventListener('change', e=>{state.onlyFavorites=e.target.checked;state.index=1;if(['servers','configs'].includes(state.tab))loadList();});
$('incident-status-filter')?.addEventListener('change',e=>{state.incidentStatus=String(e.target.value||'unresolved');state.index=1;if(state.tab==='incidents')loadList();});
$('prev').onclick=()=>{if(state.index>1){state.index--;loadList();}};$('next').onclick=()=>{if(!$('next').disabled){state.index++;loadList();}};
let searchDebounce;$('search').addEventListener('input',event=>{clearTimeout(searchDebounce);searchDebounce=setTimeout(()=>{state.search=event.target.value;state.index=1;loadList();},300);});
if($('team-form'))$('team-form').onsubmit=async e=>{e.preventDefault();try{await jsonPost('/api/team',{member:Number($('member-id').value),role:$('member-role').value});toast('دسترسی بروزرسانی شد');loadTeam();}catch(err){toast(err.message);}};
$('server_failure_threshold').onchange = async ({target}) => {
  if (!target.reportValidity()) return;
  const value = target.value === '' ? null : target.valueAsNumber;
  target.disabled = true;
  try {
    await jsonPost('/api/preferences', {key: target.id, value});
    target.defaultValue = target.value;
    toast('تنظیمات ذخیره شد');
  } catch (error) {
    target.value = target.defaultValue;
    toast(error.message);
  } finally {
    target.disabled = false;
  }
};
for (const key of ['daily_digest', 'multi_probe', 'notify_server_down', 'notify_server_recovery']) {
  $(key).onchange = async ({target}) => {
    const checked = target.checked;
    target.disabled = true;
    try {
      await jsonPost('/api/preferences', {key, value: checked});
      toast('تنظیمات ذخیره شد');
    } catch (error) {
      target.checked = !checked;
      toast(error.message);
    } finally {
      target.disabled = false;
    }
  };
}
$('rule-form')?.addEventListener('submit',async e=>{e.preventDefault();const btn=e.submitter;if(btn)btn.disabled=true;try{await jsonPost('/api/console/rules',{event:$('rule-event').value,action:$('rule-action').value,enabled:$('rule-enabled').value==='true'});toast('قانون ثبت شد');await loadPreferences();}catch(err){toast(err.message);}finally{if(btn)btn.disabled=false;}});
$('health-btn').onclick=loadHealth;$('download-btn').onclick=supportZip;$('trend-close').onclick=()=>$('trend').close();
async function boot(){
 if(panelBooting)return;
 panelBooting=true;
 try{
   await loadTelegramWebApp();
   if(tg){
     if(document.documentElement?.dataset)document.documentElement.dataset.client='telegram';
     tg.ready?.();tg.expand?.();tg.disableVerticalSwipes?.();
     const syncTelegramChrome=()=>{
       const mode=tg.colorScheme==='light'?'light':'dark';
       if(document.documentElement?.dataset&&!window.SonarTheme?.hasPreference?.())document.documentElement.dataset.theme=mode;
       window.SonarTheme?.applyTelegram?.(mode);
       const color=mode==='light'?'#f3f6fb':'#080d17';
       try{tg.setHeaderColor?.(color);tg.setBackgroundColor?.(color);}catch{}
       if(Number.isFinite(Number(tg.viewportHeight)))document.documentElement.style.setProperty('--tg-viewport-height',`${Number(tg.viewportHeight)}px`);
     };
     syncTelegramChrome();
     tg.onEvent?.('themeChanged',syncTelegramChrome);
     tg.onEvent?.('viewportChanged',syncTelegramChrome);
   }else if(document.documentElement?.dataset){document.documentElement.dataset.client='web';}
   await prepareMiniAppSession();
   try{
     const me=await request('/api/me');
     if(!auth&&!cookieAuth){const session=await request('/api/web/csrf');csrfToken=session.csrf||'';cookieAuth=true;}
     state.admin=!!me.admin;
     if($('billing-admin-tab'))$('billing-admin-tab').hidden=!me.admin&&!(me.billing_permissions||[]).length;
     $('admin-tab').hidden=!me.admin;
     if($('balancer-tab'))$('balancer-tab').hidden=!me.admin;
     if($('dashboard-route-panel'))$('dashboard-route-panel').hidden=!me.admin;
     if($('dashboard-balancer-btn'))$('dashboard-balancer-btn').hidden=!me.admin;
     if($('dashboard-balancer-quick'))$('dashboard-balancer-quick').hidden=!me.admin;
     $('web-auth').hidden=true;
     if($('session-warning'))$('session-warning').hidden=true;
     panelAuthenticated=true;
     document.body.dataset.authenticated='true';
     await window.SonarControl?.workspaces();
     window.SonarLive?.connect();
     setStatus('متصل');restoreRoute();
   }catch(e){
     setStatus('اتصال ناموفق',false);
     $('web-auth').hidden=isMiniApp();
     if(isMiniApp()){if($('session-warning')){const banner=$('session-warning');banner.textContent='ورود خودکار انجام نشد: '+e.message+'؛ مینی‌اپ را از دکمه همین ربات دوباره باز کنید.';banner.hidden=false;}toast(e.message);}
     $('last-test').textContent=e.message;
   }
 }finally{
   panelBooting=false;
   panelBootComplete=true;
   if(lateTelegramReady&&auth&&!panelAuthenticated){
     lateTelegramReady=false;
     void boot();
   }
 }
}
void boot();

// Resource telemetry: historical samples only; no synthetic sensor values.
async function loadResourceServers(){
 const select=$('resource-server');if(!select)return;
 const current=select.value;select.disabled=true;
 try{
   const servers=await request('/api/server-options');
   select.replaceChildren(elem('option','انتخاب سرور'));
   for(const server of servers){const opt=elem('option',server.name||`سرور ${server.id}`);opt.value=String(server.id);select.append(opt);}
   if(current&&servers.some(s=>String(s.id)===current))select.value=current;
   else if(servers.length)select.value=String(servers[0].id);
   if(select.value)await loadResourceChart();
   else resetResource('هنوز سروری ثبت نشده است. از بخش «سرورها» شروع کنید.');
 }catch(err){resetResource(err.message);}finally{select.disabled=false;}
}
function resetResource(message){
 for(const id of ['resource-cpu','resource-ram','resource-time','resource-disk'])$(id).textContent='—';
 $('resource-temp').textContent='داده‌ای موجود نیست';$('resource-traffic').textContent='داده‌ای موجود نیست';
 $('resource-message').textContent=message;
 window.SonarTelemetry?.live($('resource-live'),null,null);
 window.SonarTelemetry?.render($('resource-chart'),[],{hours:Number($('resource-hours')?.value||24)});
}
function validPercent(v){return v===null||v===undefined?null:(Number.isFinite(Number(v))&&Number(v)>=0&&Number(v)<=100?Number(v):null);}
function renderResourceChart(samples,latest){
 window.SonarTelemetry?.render($('resource-chart'),samples,{hours:Number($('resource-hours')?.value||24),latest});
}
async function loadResourceChart(){
 const id=Number($('resource-server').value),sequence=++state.resourceRequest;
 if(!Number.isSafeInteger(id)||id<1){resetResource('یک سرور انتخاب کنید.');return;}
 $('resource-message').textContent='در حال دریافت اطلاعات واقعی سرور…';
 try{
   const result=await request('/api/server-resources/'+id+'?hours='+Number($('resource-hours')?.value||24));
   if(sequence!==state.resourceRequest||Number($('resource-server').value)!==id)return;
   const samples=Array.isArray(result.samples)?result.samples:[],last=result.latest||samples[samples.length-1];
   window.SonarTelemetry?.live($('resource-live'),result.server,last?.time);
   const cpu=validPercent(last?.cpu),ram=validPercent(last?.ram);
   $('resource-cpu').textContent=cpu===null?'—':cpu.toLocaleString('fa-IR',{maximumFractionDigits:1})+'٪';
   $('resource-ram').textContent=ram===null?'—':ram.toLocaleString('fa-IR',{maximumFractionDigits:1})+'٪';
   $('resource-time').textContent=last?.time?new Date(last.time).toLocaleString('fa-IR'):'—';
   if($('resource-disk'))$('resource-disk').textContent=validPercent(last?.disk)===null?'—':validPercent(last?.disk).toLocaleString('fa-IR',{maximumFractionDigits:1})+'٪';
   $('resource-traffic').parentElement.hidden=result.network==null;
   $('resource-temp').textContent=result.temperature==null?'پشتیبانی نشده':`${result.temperature}°C`;
   $('resource-traffic').textContent=result.network==null?'پشتیبانی نشده':String(result.network);
   renderResourceChart(samples,result.latest);
   $('resource-message').textContent=samples.length?`${samples.length.toLocaleString('fa-IR')} نمونه ثبت‌شده · بازه انتخاب‌شده · آبی CPU / بنفش RAM / سبز دیسک`:'هنوز داده‌ای از مصرف منابع ثبت نشده است. وضعیت اتصال ایجنت را بررسی کنید.';
 }catch(err){if(sequence===state.resourceRequest)resetResource(err.message);}
}
$('resource-server')?.addEventListener('change',loadResourceChart);


// v6.3: tenant-bound uptime console, strictly textContent (never unsafe HTML).
function serviceDate(v){if(!v)return 'هنوز بررسی نشده';const d=new Date(v);return Number.isNaN(d.getTime())?'—':d.toLocaleString('fa-IR');}
const statusName={up:'آنلاین',down:'آفلاین',pending:'منتظر اولین تست',paused:'متوقف'};
let editingServiceId=null,serviceTargetFocused=null;
window.addEventListener('sonar:view-change',()=>{serviceTargetFocused=null;});
async function loadServices(){
 const host=$('service-grid');if(!host)return;
 host.replaceChildren(elem('p','در حال دریافت مانیتورها...','muted'));
 try{
  const rows=await request('/api/services');host.replaceChildren();
  if(!rows.length)host.append(elem('p','هنوز مانیتوری ایجاد نشده است.','muted'));
  for(const x of rows){
   const card=elem('article',null,'service-card');
   const head=elem('div',null,'service-card-head');
   head.append(elem('strong',x.name));
   const diagnostic=new Map([
    ['DNS temporary failure','اختلال موقت در حل نام دامنه'],
    ['DNS name unavailable','نام دامنه در مسیر پایش پیدا نشد'],
    ['DNS resolution failed','حل نام دامنه ناموفق بود'],
    ['Probe error (gaierror)','حل نام دامنه ناموفق بود'],
    ['Probe timeout','مهلت بررسی پایان یافت'],
    ['Blocked by address policy','مقصد طبق سیاست دسترسی قابل بررسی نیست']
   ]).get(x.last_detail);
   const unknown=diagnostic && x.status!=='paused';
   head.append(elem('span',unknown?'نامشخص':(statusName[x.status]||'نامشخص'),'service-chip '+(unknown?'pending':x.status)));
   card.dataset.serviceId=String(x.id);
   card.append(head,elem('div',x.kind.toUpperCase()+' · '+x.target,'service-target'));
   const stat=elem('p',(x.last_latency_ms==null?'—':Math.round(x.last_latency_ms)+' ms')+' | '+(diagnostic||x.last_detail||'بدون نتیجه')+' | '+serviceDate(x.last_checked_at),'muted');
   card.append(stat);
   const buttons=elem('div',null,'service-actions');
   const history=elem('button','تاریخچه');history.onclick=()=>{state.targetService=Number(x.id);serviceTargetFocused=Number(x.id);updateRoute();loadServiceHistory(x);};buttons.append(history);
   const edit=elem('button','ویرایش');edit.dataset.requires='monitor';edit.onclick=()=>{
     editingServiceId=x.id;$('service-name').value=x.name;$('service-kind').value=x.kind;
     $('service-target').value=x.target;$('service-interval').value=x.interval_seconds;
     $('service-timeout').value=x.timeout_seconds;$('service-failures').value=x.failure_threshold;
     $('service-recoveries').value=x.recovery_threshold;$('service-expected').value=x.expected_status??'';
     $('service-save').textContent='ذخیره تغییرات';$('service-cancel').hidden=false;
     $('service-form').scrollIntoView?.({block:'center',behavior:'smooth'});
   };buttons.append(edit);
   const pause=elem('button',x.enabled?'توقف':'فعال‌سازی');pause.dataset.requires='monitor';pause.onclick=async()=>{
     try{await jsonPost('/api/services/'+x.id+'/enabled',{enabled:!x.enabled});await loadServices();toast('وضعیت ذخیره شد');}catch(err){toast(err.message);}
   };buttons.append(pause);
   const del=elem('button','حذف');del.classList.add('destructive');del.dataset.requires='monitor';del.onclick=()=>window.SonarUI.run(del,async()=>{
    if(!await window.SonarUI.confirm('مانیتور «'+x.name+'» و تاریخچه آن حذف شود؟'))return false;
    const result=await request('/api/services/'+x.id,{method:'DELETE'});await loadServices();toast('مانیتور حذف شد');return result;
   }).catch(err=>toast(err.message));buttons.append(del);card.append(buttons);host.append(card);
   if(state.targetService===Number(x.id)&&state.tab==='services'){card.classList.add('search-target');if(serviceTargetFocused!==Number(x.id)){serviceTargetFocused=Number(x.id);card.tabIndex=-1;card.focus({preventScroll:true});card.scrollIntoView({block:'center'});loadServiceHistory(x);}}
  }
 }catch(err){host.replaceChildren(elem('p',err.message,'bad'));}
}
let serviceHistoryRequest=0;
async function loadServiceHistory(item){
 const requestId=++serviceHistoryRequest;
 const host=$('service-history');$('service-history-title').textContent='آخرین تست‌های '+item.name;
 host.replaceChildren(elem('p','در حال دریافت...','muted'));
 try{
   const data=await request('/api/services/'+item.id+'/history?days=7');
   if(requestId!==serviceHistoryRequest)return;
   host.replaceChildren();
   const latest=data.slice(-120).reverse();
   if(!latest.length)host.append(elem('p','هنوز داده‌ای ثبت نشده است.','muted'));
   // Uptime visualization in the style of a compact heartbeat strip.
   const strip=elem('div',null,'uptime-strip');strip.setAttribute('aria-label','نمایش وضعیت موفق یا ناموفق آخرین ۱۲۰ تست');
   data.slice(-120).forEach(sample=>{const bar=elem('span',null,sample.ok?'ok':'fail');bar.title=serviceDate(sample.checked_at)+' | '+sample.detail;strip.append(bar);});
   if(data.length)host.append(strip);
   const up=data.filter(x=>x.ok).length;
   if(data.length)host.append(elem('p','نمونه‌های ۷ روز اخیر (تا ۱۵۰۰ نتیجه): '+up+' موفق از '+data.length+' تست · '+(100*up/data.length).toFixed(1)+'٪','muted'));
   latest.slice(0,25).forEach(sample=>host.append(simpleEntry((sample.ok?'🟢 ':'🔴 ')+sample.detail,
         serviceDate(sample.checked_at)+' · '+(sample.latency_ms==null?'—':sample.latency_ms+'ms'))));
   await window.SonarControl?.regions(item);
 }catch(err){if(requestId===serviceHistoryRequest)host.replaceChildren(elem('p',err.message,'bad'));}
}
$('services-refresh')?.addEventListener?.('click',loadServices);
function resetServiceForm(){window.SonarUI?.state($('service-save'),'idle');editingServiceId=null;$('service-form').reset();$('service-save').textContent='+ ایجاد مانیتور';$('service-cancel').hidden=true;}
$('service-cancel')?.addEventListener?.('click',resetServiceForm);
$('service-kind')?.addEventListener?.('change',()=>{$('service-target').placeholder=$('service-kind').value==='tcp'?'example.com:443':'https://example.com/health';});
$('service-form')?.addEventListener?.('submit',async ev=>{
 ev.preventDefault();if($('service-save').dataset.actionState==='busy')return;const btn=ev.submitter||$('service-save');btn.disabled=true;window.SonarUI.state(btn,'busy');$('service-form').inert=true;
 try{
   const body={name:$('service-name').value,kind:$('service-kind').value,target:$('service-target').value,
      interval:Number($('service-interval').value),timeout:Number($('service-timeout').value),
      failure_threshold:Number($('service-failures').value),recovery_threshold:Number($('service-recoveries').value)};
   const value=$('service-expected').value.trim();if(value)body.expected_status=Number(value);
   if(editingServiceId){await request('/api/services/'+editingServiceId,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});toast('مانیتور ویرایش شد');}
   else{await jsonPost('/api/services',body);toast('مانیتور ایجاد شد');}
   resetServiceForm();window.SonarUI.state(btn,'success');await loadServices();
 }catch(err){window.SonarUI.state(btn,'error');toast(err.message);}finally{$('service-form').inert=false;if(btn)btn.disabled=false;}
});

$('resource-hours')?.addEventListener('change',loadResourceChart);
$('resource-refresh')?.addEventListener('click',loadResourceChart);
window.setInterval?.(()=>{if(state.tab==='overview'&&document.visibilityState==='visible'&&$('resource-server')?.value)void loadResourceChart();},15000);

let liveSource=null;
window.SonarLive={connect(){
 if(liveSource)liveSource.close();
 updateAlarm(null);void refreshAlarm();
 if(!cookieAuth||typeof EventSource==='undefined')return;
 liveSource=new EventSource('/api/events'+(activeWorkspace?'?owner='+encodeURIComponent(activeWorkspace):''));
 liveSource.addEventListener('summary',event=>{if(event.target!==liveSource)return;try{const data=JSON.parse(event.data);if(state.tab==='overview')renderSummary(data);else updateAlarm(data.incidents);}catch{}});
 liveSource.onerror=()=>{if(!panelAuthenticated)liveSource.close();};
}};
