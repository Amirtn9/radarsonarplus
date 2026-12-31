"""Actual Chromium layout/action smoke test with synthetic API responses only."""
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import os
import shutil
import threading
import unittest

ROOT=Path(__file__).resolve().parents[1]


def _fixture():
    source=(ROOT/'pro_web/index.html').read_text()
    section=source[source.index('<section id="balancer"'):source.index('<section id="support"')]
    styles=''.join(f'<link rel="stylesheet" href="/static/{name}">' for name in (
        'style.css','console.css','next.css','premium.css','workspace.css','product.css','control.css','liquid.css'))
    return '''<!DOCTYPE html><html lang="fa" dir="rtl" data-theme="dark"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'''+styles+'''</head>
<body><main id="main">'''+section.replace('class="view"','class="view active"',1)+'''</main>
<script>
window.state={tab:'balancer'};
window.calls=[];window.messages=[];window.allowConfirm=true;
window.toast=message=>messages.push(message);
window.SonarUI={confirm:async()=>allowConfirm};
window.SonarConsole={openDetails:()=>{}};
let jobs=[];
const make=(id,name,region,extra={})=>({id,name,location_type:region,ip:'192.0.2.'+id,port:22,ws_port:8443,owned_by_admin:true,owner_opted_in:false,
 tls_enrolled:true,token_configured:true,enabled:false,approved:false,relay_ready:false,route_priority:100,last_probe_ok:null,last_probe_at:null,latency_ms:null,cpu_pct:null,...extra});
let rows=[
 make(1,'Arvan نمونه', 'ir',{enabled:true,approved:true,relay_ready:true,last_probe_ok:true,last_probe_at:new Date().toISOString(),latency_ms:24,cpu_pct:0}),
 make(2,'Respina ParsPack','ir'),make(3,'Netherlands Server','ext',{owned_by_admin:false,owner_opted_in:true}),
 make(4,'Iran Local Server','ir',{tls_enrolled:false,token_configured:false}),
 make(5,'Turkey Unshared','ext',{owned_by_admin:false}),
 make(6,'Egypt Long server name with several words','ext',{tls_enrolled:false,token_configured:false}),
 make(7,'Shared not enrolled','ir',{owned_by_admin:false,owner_opted_in:true,tls_enrolled:false,token_configured:false}),
 make(8,'Stale Agent','ext',{enabled:true,approved:true,last_probe_ok:true,last_probe_at:new Date(Date.now()-600000).toISOString(),cpu_pct:30}),
 make(9,'Server Nine / یک نام طولانی فارسی برای آزمون چینش','ir')
];
window.request=async path=>{
 if(path==='/api/fleet/install/jobs')return jobs;
 if(path==='/api/fleet/relays')return {policy:'balanced',nodes:rows,fallback_order:rows.filter(x=>x.enabled&&x.approved&&x.relay_ready).map(x=>({...x,priority:x.route_priority,cpu:x.cpu_pct}))};
 throw Error(path);
};
window.jsonPost=async(path,payload)=>{
 calls.push({path,payload});
 if(path==='/api/fleet/approve'){rows=rows.map(x=>payload.server_ids.includes(x.id)?{...x,enabled:payload.enabled,approved:payload.enabled}:x);return {ok:true,count:payload.server_ids.length};}
 if(path==='/api/fleet/install'){jobs=[...payload.server_ids.map(id=>({server_id:id,state:'queued'})),...jobs];return {queued:payload.server_ids};}
 throw Error(path);
};
</script><script src="/static/agent-cards.js"></script><script src="/static/balancer.js"></script><script>SonarBalancer.load()</script></body></html>'''


class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Playwright Python not installed')
        cls.playwright=sync_playwright().start()
        chromium=os.getenv('SONAR_CHROMIUM_PATH')
        if not chromium and Path(cls.playwright.chromium.executable_path).is_file():
            chromium=cls.playwright.chromium.executable_path
        if not chromium:
            chromium=shutil.which('chromium')
            # Some minimal Linux images expose only Chromium's shell wrapper.
            if chromium and Path(chromium).read_bytes()[:2]==b'#!' and not Path('/usr/lib/chromium/chromium').is_file():
                chromium=None
        if not chromium:
            cls.playwright.stop()
            raise unittest.SkipTest('Chromium not installed')
        cls.browser=cls.playwright.chromium.launch(executable_path=chromium or None,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        fixture=_fixture().encode()
        class Handler(SimpleHTTPRequestHandler):
            def do_GET(self):
                if self.path=='/fixture.html':
                    self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(fixture)));self.end_headers();self.wfile.write(fixture)
                else:super().do_GET()
            def log_message(self,*args):pass
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(ROOT/'pro_web')))
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close()
        cls.browser.close();cls.playwright.stop()

    def setUp(self):
        self.page=self.browser.new_page(viewport={'width':1440,'height':1000})
        self.errors=[]
        self.page.on('pageerror',lambda error:self.errors.append(str(error)))
        self.page.route('**/*',lambda route:route.continue_() if route.request.url.startswith('http://127.0.0.1:') else route.abort())
        self.page.goto(f'http://127.0.0.1:{self.server.server_port}/fixture.html')
        self.page.locator('#relay-candidates .relay-candidate').first.wait_for()

    def tearDown(self):
        self.page.close()
        self.assertFalse(self.errors,self.errors)

    def card(self,id):
        return self.page.locator(f'#relay-candidates [data-agent-id="{id}"]')

    def test_selection_and_confirmed_mutations(self):
        page=self.page
        self.assertEqual(page.locator('#relay-candidates .relay-candidate').count(),9)
        self.assertFalse(self.card(1).locator('.relay-check').is_checked())
        self.assertTrue(self.card(5).locator('.relay-check').is_disabled())
        self.assertTrue(self.card(7).locator('.relay-check').is_disabled())
        self.card(2).locator('.relay-check').check()
        self.card(3).locator('.relay-check').check()
        self.assertFalse(page.locator('#relay-approve-selected').is_disabled())
        page.locator('#relay-region-filter').select_option('ir')
        self.assertEqual(page.locator('#relay-candidates .relay-candidate').count(),5)
        page.locator('#relay-region-filter').select_option('all')
        self.assertTrue(self.card(2).locator('.relay-check').is_checked())
        self.assertFalse(self.card(3).locator('.relay-check').is_checked())
        page.evaluate('allowConfirm=false')
        page.locator('#relay-approve-selected').click()
        self.assertEqual(page.evaluate('calls.length'),0)
        page.evaluate('allowConfirm=true')
        self.card(3).locator('.relay-check').check()
        page.locator('#relay-approve-selected').click()
        self.card(2).get_by_role('button',name='غیرفعال‌سازی',exact=True).wait_for()
        self.assertEqual(page.evaluate('calls[0]'),{'path':'/api/fleet/approve','payload':{'server_ids':[2,3],'enabled':True}})
        self.card(4).locator('.relay-check').check()
        page.locator('#relay-install-selected').click()
        self.card(4).get_by_text('نصب در صف',exact=True).wait_for()
        self.assertEqual(page.evaluate('calls[1]'),{'path':'/api/fleet/install','payload':{'server_ids':[4],'port_mode':'stored','confirmed':True}})
        self.assertTrue(self.card(4).locator('.relay-check').is_disabled())
        self.card(1).get_by_role('button',name='غیرفعال‌سازی',exact=True).click()
        self.card(1).get_by_role('button',name='فعال‌سازی',exact=True).wait_for()
        self.assertEqual(page.evaluate('calls[2]')['payload'],{'server_ids':[1],'enabled':False})

    def test_document_and_cards_fit_on_desktop_tablet_and_mobile(self):
        page=self.page
        output=os.getenv('SONAR_RELAY_LAYOUT_ARTIFACTS')
        self.assertIn('داده قدیمی',self.card(8).inner_text())
        for theme in ('dark','light'):
            page.evaluate('(theme)=>document.documentElement.dataset.theme=theme',theme)
            for width in (320,390,820,1440,1920):
                page.set_viewport_size({'width':width,'height':1000})
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=document.documentElement.clientWidth+1'),f'{theme} {width}')
                for card in page.locator('#relay-candidates .relay-candidate').all():
                    self.assertTrue(card.evaluate('el=>el.scrollWidth<=el.clientWidth+1'),f'card overflow {theme} {width}')
                    if width>=820:self.assertGreaterEqual(card.bounding_box()['width'],300)
                if output and width in (390,1440):
                    path=Path(output);path.mkdir(parents=True,exist_ok=True)
                    page.locator('#relay-candidates').screenshot(path=str(path/f'relay-{theme}-{width}.png'))
        page.locator('#relay-search').fill('Netherlands')
        self.assertEqual(page.locator('#relay-candidates .relay-candidate').count(),1)
        self.assertEqual(self.card(3).count(),1)
        page.locator('#relay-search').fill('No match')
        self.assertIn('سروری با این فیلتر',page.locator('#relay-candidates').inner_text())
