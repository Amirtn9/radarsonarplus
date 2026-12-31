'use strict';
// Execute production balancer.js in a minimal DOM with no network or actual host.
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),test=require('node:test');
class Element{
 constructor(tag='div'){this.tagName=tag;this.children=[];this.dataset={};this.className='';this.listeners={};this.attributes={};this.value='';this.disabled=false;this.checked=false;this.textContent='';}
 append(...children){for(const child of children){child.parent=this;this.children.push(child);}}
 replaceChildren(...children){this.children=[];this.append(...children);}
 setAttribute(name,value){this.attributes[name]=value;}
 addEventListener(name,fn){this.listeners[name]=fn;}
 async fire(name){return this.listeners[name]?.({target:this,currentTarget:this,preventDefault(){}});}
 closest(selector){let n=this;while(n&&!n.className.split(' ').includes(selector.slice(1)))n=n.parent;return n;}
 descendants(cls){return this.children.flatMap(child=>[...(child.className.split(' ').includes(cls)?[child]:[]),...child.descendants(cls)]);}
}
function setup(){
 const nodes=new Map();
 for(const id of ['relay-fallback-order','relay-candidates','relay-status','relay-strategy','relay-search','relay-region-filter','relay-state-filter',
 'relay-select-all','relay-selection-count','relay-clear-selection','relay-summary','relay-approve-selected','relay-install-selected','relay-disable-selected',
 'relay-reorder','relay-pool-refresh','relay-version-check','relay-versions','relay-policy-save'])nodes.set(id,new Element());
 nodes.get('relay-region-filter').value=nodes.get('relay-state-filter').value='all';
 const doc={getElementById:id=>nodes.get(id)||null,createElement:tag=>new Element(tag),
  querySelectorAll:selector=>{const [id,cls]=selector.split(' ');return nodes.get(id.slice(1))?.descendants(cls.slice(1))||[];}};
 const calls=[],messages=[];let confirm=true,jobs=[];
 const make=(id,region,extra={})=>({id,name:'Agent '+id,ip:'192.0.2.'+id,location_type:region,owned_by_admin:true,owner_opted_in:false,
  tls_enrolled:true,token_configured:true,enabled:false,approved:false,...extra});
 let rows=[make(1,'ir',{enabled:true,approved:true}),make(2,'ir'),make(3,'ext',{owned_by_admin:false,owner_opted_in:true}),
  make(4,'ext',{owned_by_admin:false}),make(5,'ir',{tls_enrolled:false,token_configured:false})];
 const sandbox={document:doc,window:{SonarAgentCards:{attach:(card,item)=>{card.dataset.agentId=String(item.id);const a=new Element();card.append(a);return a;},fresh:()=>true},
  SonarUI:{confirm:async()=>confirm}},navigator:{onLine:true},state:{tab:'balancer'},setInterval(){},toast:value=>messages.push(value),
  request:async p=>p==='/api/fleet/install/jobs'?jobs:{nodes:rows,fallback_order:[],policy:'balanced'},
  jsonPost:async(p,payload)=>{calls.push(JSON.parse(JSON.stringify({p,payload})));
   if(p==='/api/fleet/approve')rows=rows.map(row=>payload.server_ids.includes(row.id)?{...row,enabled:payload.enabled,approved:payload.enabled}:row);
   if(p==='/api/fleet/install')jobs=payload.server_ids.map(id=>({server_id:id,state:'queued'}));
   return {ok:true};}};
 vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../pro_web/static/balancer.js'),'utf8'),sandbox);
 const get=id=>nodes.get(id),card=id=>get('relay-candidates').descendants('relay-candidate').find(el=>el.dataset.agentId===String(id));
 const check=id=>card(id).descendants('relay-check')[0];
 return {load:()=>sandbox.window.SonarBalancer.load(),get,card,check,calls,setConfirm:value=>confirm=value};
}
test('selection excludes unoffered servers and does not equate active with selected',async()=>{
 const h=setup();await h.load();
 assert.equal(h.check(1).checked,false);assert.equal(h.check(4).disabled,true);assert.equal(h.check(5).disabled,false);
 h.check(2).checked=true;await h.check(2).fire('change');h.check(3).checked=true;await h.check(3).fire('change');
 assert.equal(h.get('relay-approve-selected').disabled,false);
 h.get('relay-region-filter').value='ir';await h.get('relay-region-filter').fire('change');
 h.get('relay-region-filter').value='all';await h.get('relay-region-filter').fire('change');
 assert.equal(h.check(2).checked,true);assert.equal(h.check(3).checked,false);
 h.setConfirm(false);await h.get('relay-approve-selected').fire('click');assert.equal(h.calls.length,0);
 h.setConfirm(true);h.check(3).checked=true;await h.check(3).fire('change');await h.get('relay-approve-selected').fire('click');
 assert.deepEqual(h.calls[0],{p:'/api/fleet/approve',payload:{server_ids:[2,3],enabled:true}});
 assert.equal(h.check(2).checked,false);
});
test('installation queue is separate from activation, avoids duplicate requests and can disable active nodes',async()=>{
 const h=setup();await h.load();h.check(5).checked=true;await h.check(5).fire('change');
 assert.equal(h.get('relay-approve-selected').disabled,true);
 await h.get('relay-install-selected').fire('click');
 assert.deepEqual(h.calls[0],{p:'/api/fleet/install',payload:{server_ids:[5],port_mode:'stored',confirmed:true}});
 assert.equal(h.check(5).disabled,true);
 h.check(1).checked=true;await h.check(1).fire('change');await h.get('relay-disable-selected').fire('click');
 assert.deepEqual(h.calls[1],{p:'/api/fleet/approve',payload:{server_ids:[1],enabled:false}});
});
