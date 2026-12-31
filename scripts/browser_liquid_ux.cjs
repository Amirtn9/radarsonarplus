// Complete local UI audit. External Telegram/SSH/payment workers stay disabled.
const {chromium}=require('playwright'),crypto=require('node:crypto'),assert=require('node:assert/strict'),fs=require('node:fs');
const base=process.env.SONAR_BROWSER_TEST_URL,token=process.env.SONAR_BROWSER_TEST_TOKEN,output=process.env.SONAR_BROWSER_TEST_OUTPUT;
if(!token||!['127.0.0.1','localhost'].includes(new URL(base).hostname))throw Error('Local fixture required');
function launch(uid){const d={auth_date:String(Math.floor(Date.now()/1000)),user:JSON.stringify({id:uid})},secret=crypto.createHmac('sha256','WebAppData').update(token).digest();d.hash=crypto.createHmac('sha256',secret).update(Object.keys(d).sort().map(k=>k+'='+d[k]).join('\n')).digest('hex');return new URLSearchParams({tgWebAppData:new URLSearchParams(d).toString()});}
(async()=>{const browser=await chromium.launch({executablePath:process.env.SONAR_CHROMIUM_PATH||undefined,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});const evidence=[],errors=[];try{
 const context=await browser.newContext({ignoreHTTPSErrors:true,viewport:{width:390,height:844},timezoneId:'Asia/Tehran'});await context.route('https://telegram.org/**',r=>r.abort());const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));const heavy=[];page.on('request',r=>{if(/static\/(enterprise|balancer)\.js/.test(r.url()))heavy.push(r.url());});
 await page.clock.install();
 await page.goto(base+'/#'+launch(901));await page.waitForFunction(()=>document.getElementById('topbar-status').textContent==='متصل');await page.waitForFunction(()=>document.getElementById('service-form').dataset.uxDenied==='false');assert.equal(heavy.length,0);
 await page.locator('#menu-trigger').click();await page.locator('#quick-menu [data-quick-tab=billing]').waitFor();await page.locator('#quick-menu [data-quick-tab=users]').waitFor();assert.equal(await page.locator('#quick-menu').getAttribute('aria-modal'),'true');await page.keyboard.press('Escape');assert.equal(await page.locator('#menu-trigger').evaluate(el=>el===document.activeElement),true);
 const tabs=['overview','servers','configs','rankings','incidents','services','team','settings','channels','fleet','enterprise','reports','billing','users','web-create','support','balancer','server-detail','config-detail',...['overview','users','plans','payments','discounts','messages','staff','reports','activity','settings'].map(x=>'admin/'+x)];
 for(const tab of tabs){
  const elapsed=await page.evaluate(async name=>{if(name==='server-detail'||name==='config-detail'){const kind=name==='server-detail'?'server':'config',rows=await request('/api/resources/'+kind+'?page=1');window.SonarConsole.setActive(kind,rows[0].id);}const start=performance.now();if(name.startsWith('admin/'))window.SonarProduct.navigate(name.split('/')[1]);else tabClick(name);return performance.now()-start;},tab);assert.ok(elapsed<250,`${tab}: blocked navigation ${elapsed}ms`);
  if(tab==='enterprise'||tab==='balancer')await page.waitForFunction(name=>!!window[name],tab==='enterprise'?'SonarEnterprise':'SonarBalancer');
  await page.waitForFunction(()=>pendingReads.size===0&&!document.querySelector('.module-status.route-loading'),null,{timeout:20000});
  for(const theme of ['light','dark']){await page.evaluate(theme=>window.SonarTheme.set(theme),theme);for(const width of [320,360,390,430,768,820,1024,1440]){await page.setViewportSize({width,height:844});const result=await page.evaluate(()=>({width:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth}));assert.ok(result.scroll<=result.width+1,`${tab}/${theme}/${width}: ${JSON.stringify(result)}`);evidence.push({tab,theme,width,navigationMs:Math.round(elapsed*100)/100});}}
 }
 for(const theme of ['light','dark']){await page.evaluate(theme=>window.SonarTheme.set(theme),theme);const ratios=await page.evaluate(()=>{
   const rgb=value=>{if(value.trim().startsWith('#')){const h=value.trim().slice(1);return [0,2,4].map(i=>parseInt(h.slice(i,i+2),16));}return value.match(/[\d.]+/g).slice(0,3).map(Number);};
   const light=color=>rgb(color).map(v=>{const s=v/255;return s<=.04045?s/12.92:((s+.055)/1.055)**2.4;}).reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
   const css=getComputedStyle(document.documentElement),background=light(css.getPropertyValue('--bg'));
   return ['--text','--sub'].map(key=>{const foreground=light(css.getPropertyValue(key));return (Math.max(foreground,background)+.05)/(Math.min(foreground,background)+.05);});
  });assert.ok(ratios.every(r=>r>=4.5),`${theme} text contrast: ${ratios}`);}
 assert.equal(heavy.filter(x=>x.endsWith('/enterprise.js')).length,1);assert.equal(heavy.filter(x=>new URL(x).pathname.endsWith('/balancer.js')).length,1);
 await page.evaluate(()=>tabClick('servers'));await page.waitForFunction(()=>document.getElementById('list-content').getAttribute('aria-busy')!=='true');await page.locator('#search').fill('آزمایشی');await page.waitForFunction(()=>state.search==='آزمایشی'&&pendingReads.size===0);await page.evaluate(()=>tabClick('configs'));await page.waitForFunction(()=>pendingReads.size===0);await page.evaluate(()=>tabClick('servers'));assert.equal(await page.locator('#search').inputValue(),'آزمایشی');await page.locator('#refresh').click();assert.equal(await page.locator('#search').inputValue(),'آزمایشی');
 const canceled=await page.evaluate(async()=>{const answer=window.SonarUI.confirm('این تأیید نباید پس از جابه‌جایی باقی بماند.');await new Promise(r=>requestAnimationFrame(r));tabClick('overview');return await answer;});assert.equal(canceled,false);
 // Concurrent readers share one transport and independently consume cloned bodies.
 let reads=0;const url='/api/resources/server?page=1&q=ux-singleflight-proof';await page.route('**'+url,async route=>{reads++;await new Promise(r=>setTimeout(r,120));await route.continue();});
 const cloned=await page.evaluate(async url=>{const rows=await Promise.all(Array.from({length:8},()=>request(url)));return rows.every(x=>Array.isArray(x))&&rows[0]!==rows[1];},url);assert.ok(cloned);assert.equal(reads,1);await page.unroute('**'+url);
 // Pause polling so only a click can recover the simulated HTTP failure.
 await page.clock.pauseAt(await page.evaluate(()=>Date.now()+1000));
 await page.route('**/api/resources/server?*',route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'ارتباط آزمایشی برقرار نیست'})}));
 await page.evaluate(()=>tabClick('servers'));
 const retry=page.locator('#list-content').getByRole('button',{name:'تلاش دوباره',exact:true});
 await retry.waitFor();
 assert.equal(await page.locator('#list-content').getAttribute('aria-busy'),null);
 await page.unroute('**/api/resources/server?*');
 await retry.click();
 await page.locator('#topbar-status').filter({hasText:/^متصل$/}).waitFor();
 await page.clock.resume();
 await page.emulateMedia({reducedMotion:'reduce'});await page.evaluate(()=>tabClick('overview'));assert.equal(await page.locator('#overview').evaluate(el=>getComputedStyle(el).animationName),'none');
 for(const theme of ['light','dark'])for(const width of [390,1440]){await page.setViewportSize({width,height:900});await page.evaluate(theme=>window.SonarTheme.set(theme),theme);await page.screenshot({path:output+`/liquid-${theme}-${width}.png`,fullPage:true});}
 await context.setOffline(true);await page.locator('.network-notice').waitFor();assert.ok(!(await page.locator('#resource-live').innerText()).includes('LIVE'));await context.setOffline(false);await page.locator('.network-notice').waitFor({state:'hidden'});
 // Emulate Telegram safe-area events without claiming a real device test.
 await page.evaluate(()=>{window.Telegram={WebApp:{safeAreaInset:{top:28,bottom:24},contentSafeAreaInset:{top:36,bottom:16}}};window.SonarExperience.safeAreas();});assert.equal(await page.evaluate(()=>document.documentElement.style.getPropertyValue('--app-safe-top')),'36px');assert.equal(await page.evaluate(()=>document.documentElement.style.getPropertyValue('--app-safe-bottom')),'24px');
 // The existing consent-based shared workspace is read-only for member 903.
 const member=await browser.newContext({ignoreHTTPSErrors:true,viewport:{width:390,height:844}});await member.route('https://telegram.org/**',r=>r.abort());const viewer=await member.newPage();viewer.on('pageerror',e=>errors.push(e.message));await viewer.goto(base+'/#'+launch(903));await viewer.waitForFunction(()=>document.getElementById('topbar-status').textContent==='متصل');await viewer.locator('#workspace-selector').selectOption('902');await viewer.waitForFunction(()=>document.getElementById('service-form').dataset.uxDenied==='true');await viewer.evaluate(()=>tabClick('services'));assert.equal(await viewer.locator('#service-form').isVisible(),false);assert.equal(await viewer.locator('#web-ssh-terminal').evaluate(el=>getComputedStyle(el).display),'none');await viewer.locator('#menu-trigger').click();assert.equal(await viewer.locator('#quick-menu [data-quick-tab=users]').count(),0);assert.equal(await viewer.locator('#quick-menu [data-quick-tab=billing]').count(),1);assert.equal(await viewer.locator('#quick-menu [data-quick-tab=web-create]').count(),0);
 fs.writeFileSync(output+'/liquid-ux-matrix.json',JSON.stringify({views:tabs.length,checks:evidence,sharedReadRequests:reads,errors},null,2));assert.deepEqual(errors,[]);
 console.log(`PASS: ${evidence.length} responsive/theme checks across ${tabs.length} views; lazy modules, instant navigation, preserved filters, one transport for eight reads, recovery, focus, safe areas, reduced motion and viewer controls; no page errors.`);
 }finally{await browser.close();}})().catch(error=>{console.error(error);process.exitCode=1;});
