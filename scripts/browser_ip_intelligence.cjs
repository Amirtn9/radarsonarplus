'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'..');
const source=fs.readFileSync(path.join(root,'pro_web/static/web_ops.js'),'utf8');
const start=source.indexOf(' function renderIPIntel(');
const end=source.indexOf(' for(const [button, endpoint, provider]',start);
assert.ok(start>=0&&end>start);
assert.ok(source.includes("if(endpoint==='ip-reputation')renderIPIntel(externalReport,r)"));
const render=source.slice(start,end);
const css=fs.readFileSync(path.join(root,'pro_web/static/premium.css'),'utf8');
const malicious='<img src=x onerror=alert(1)>';
const fixture={ip:'192.0.2.10',text:'Fixture text '+malicious,
 analysis:{level:'very_high',label:'بسیار بالا',coverage:{received:5,total:7,scored:4},peak:{provider:'IPQualityScore'},
 scores:[{provider:'ProxyCheck.io',label:'ریسک منبع',level:'medium',band:'متوسط',value:33},
 {provider:'IPQualityScore',label:'امتیاز تقلب IPQS',level:'very_high',band:'بسیار بالا',value:99},
 {provider:'AbuseIPDB',label:'اطمینان سوءاستفاده',level:'low',band:'پایین',value:0},
 {provider:'IPLocation.net',label:'امتیاز تقلب IP2Location',level:'very_high',band:'بسیار بالا (رده محلی رادار)',value:91}],
 network:{source:'ProxyCheck.io',provider:'Fixture Hosting BV',asn:'AS123456',country_name:'The Netherlands',type:'Hosting',city_name:'Amsterdam'},
 signals:[{key:'vpn',label:'VPN',state:'conflict',positive:['IPQualityScore','IPLocation.net'],negative:['ProxyCheck.io']},
 {key:'hosting',label:'دیتاسنتر',state:'detected',positive:['ProxyCheck.io'],negative:[]},
 {key:'tor',label:'Tor',state:'not_detected',positive:[],negative:['ProxyCheck.io']},
 {key:'compromised',label:'آلوده گزارش‌شده',state:'unknown',positive:[],negative:[]}],
 operators:[{name:malicious,provider:'IPLocation.net'}],insights:['این نتایج آزمایشی هستند. داده منابع از هم جداست.'],disclaimer:'عدم تشخیص، ضمانت پاکی IP نیست.'},
 providers:[{provider:'ProxyCheck.io',status:'ok',confidence:100,checked_at:'2026-12-31T12:00:00+00:00',network:{type:'Hosting'}},
 {provider:'IPQualityScore',status:'ok'},{provider:'AbuseIPDB',status:'ok',evidence:{total_reports:0,distinct_reporters:0}},
 {provider:'IPinfo',status:'not_configured'},{provider:'IPLocation.net',status:'ok',evidence:{proxy_type:'VPN',last_seen_days:0}},{provider:'RIPEstat',status:'ok',network:{range:'192.0.2.0/24',asn:'AS123456'}},{provider:'Tor Project',status:'unavailable'}]};
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.SONAR_CHROMIUM_PATH||undefined,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
 try{
  const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
  for(const width of [320,390,900]){
   await page.setViewportSize({width,height:900});
   await page.setContent('<html lang="fa" dir="rtl"><body><main style="padding:12px"><div id="web-external-report" role="status"></div></main></body></html>');
   await page.addStyleTag({content:css});await page.addScriptTag({content:render});
   await page.evaluate(r=>window.SonarRenderIPIntel(document.getElementById('web-external-report'),r),fixture);
   assert.equal(await page.locator('.intel-meter').count(),4);
   assert.equal(await page.locator('.intel-conflict').count(),1);
   assert.equal(await page.locator('.intel-report img').count(),0);
   assert.ok((await page.locator('.intel-report').textContent()).includes(malicious));
   await page.locator('.intel-provider summary').first().click();
   assert.ok(await page.getByText('اطمینان تشخیص: 100 / 100').isVisible());
   await page.locator('.intel-provider').filter({hasText:'IPLocation.net'}).locator('summary').click();
   assert.ok(await page.getByText('نوع اتصال گزارش‌شده: VPN').isVisible());
   assert.ok(await page.getByText('آخرین مشاهده (روز قبل): 0').isVisible());
   const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>document.documentElement.clientWidth+1);
   assert.ok(!overflow,'Horizontal overflow at '+width);
   if(process.env.SONAR_IP_INTEL_SCREENSHOTS&&width!==320)await page.screenshot({path:path.join(process.env.SONAR_IP_INTEL_SCREENSHOTS,'intel-'+width+'.png'),fullPage:true});
   await page.evaluate(()=>window.SonarRenderIPIntel(document.getElementById('web-external-report'),{text:'فقط IP عمومی معتبر'}));
   assert.equal(await page.locator('.intel-report').count(),0);
   assert.equal(await page.locator('#web-external-report').textContent(),'فقط IP عمومی معتبر');
  }
  assert.deepEqual(errors,[]);
  console.log('IP intelligence layout, mobile overflow, source details and text-only rendering passed');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
