"""Run the 2nd vehicle's operator controls in a local JS VM. No browser or sockets."""
from pathlib import Path
import shutil
import subprocess
import unittest


class NextMissionUI(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'requires Node to run the field panel script')
    def test_park_confirm_and_plan_again_without_replay(self):
        page = (Path(__file__).resolve().parents[1] / 'control.html').read_text(encoding='utf8')
        script = page[page.index('const pollDrive='):page.index('function startTransfer()')]
        self.assertIn('id="drive-next-checked" type="checkbox" autocomplete="off" disabled', page)
        self.assertIn('id="drive-next" disabled', page)
        harness = r"""
const assert=require('node:assert/strict'), vm=require('node:vm')
const controls=new Map()
function $(id){
  if(!controls.has(id))controls.set(id,{
    checked:false,value:'',textContent:'',children:[],parentElement:{},
    setAttribute(name,v){this[name]=v},replaceChildren(){this.children=[]}
  })
  return controls.get(id)
}
function write(parent,tag,text){
  const child=$(Symbol(tag))
  child.textContent=text
  parent.children.push(child)
  return child
}
const d=id=>$('drive-'+id), posts=[]
const dashboard={field_phase:'WAIT',live:{source:'live',dispatch_enabled:false},robots:[]}
const key='test-web-session', first='a'.repeat(16), second='b'.repeat(16)
const idle=session=>({
  ok:true,session,phase:'WAIT',sent:false,allow_plan:true,allow_prepare:false,allow_move:false,
  broker:true,editor:true,viewer_ready:true,can_next:false,route:[],bridge:{state:'standby'},
  robot:{id:'AGV_02',link:'OFFLINE'},origins:[{node:'N08',entry:'E5',from_node:'N05'},
    {node:'N06',entry:'E6',from_node:'N08'}]
})
let state=idle(first),refresh,onVisibility,rollover
const sim={
  $,write,token:'',location:{origin:'http://127.0.0.1:8790'},fieldSessionKey:key,
  metric(){},clearTimeout(){},setTimeout(){},setInterval(f){refresh=f},
  document:{hidden:false,addEventListener(_,f){onVisibility=f}},
  performance:{now:()=>1},AbortSignal:{timeout(){}},
  fetch:async(url,opts)=>{
    const action=url.split('/').pop()
    if(opts.method==='POST'){
      const data=JSON.parse(opts.body)
      posts.push({action,data,headers:opts.headers})
      if(action==='plan')state={...state,...data,route:[data.origin,data.destination],allow_prepare:true}
      if(action==='prepare')state={...state,phase:'READY',allow_plan:false,allow_prepare:false,
        allow_move:true,fresh:true,remaining_s:60,last_confirmed:{node:state.origin,entry:state.entry},
        bridge:{state:'ready'},robot:{id:'AGV_02',node:state.origin,link:'ONLINE',status:'IDLE',age:0}}
      if(data.command==='이동 N06')state={...state,phase:'TO_N06',allow_move:false,sent:true}
      if(action==='next')state=rollover()
    }
    const data=state
    return {ok:true,json:async()=>data}
  }
}
const source=require('node:fs').readFileSync(0,'utf8')
const panel=vm.runInNewContext(source+'\npollDrive',sim)
const flush=()=>new Promise(resolve=>setImmediate(resolve))
const check=id=>{d(id).checked=true;d(id).onchange()}
const pick=(origin,entry,target)=>{
  d('origin').value=origin
  d('origin').onchange()
  d('entry').value=entry
  d('entry').onchange()
  d('command').value=target
  d('command').oninput()
}
;(async()=>{
  $('auth').hidden=true
  panel(dashboard)
  await flush()
  pick('N08','E5','N06')
  await d('plan').onclick()
  check('checked')
  await d('prepare').onclick()
  check('approved')
  d('send').onclick()
  await flush()
  assert.deepEqual(posts.map(p=>p.action),['plan','prepare','command'])
  assert(d('next').disabled)
  state={...state,phase:'PARKED',bridge:{state:'stopped'},can_next:true,next_reason:'정지 확인'}
  await refresh()
  assert(!d('next-panel').hidden)
  assert.equal(d('next-reason').textContent,'정지 확인')
  await d('next').onclick()
  assert.equal(posts.length,3)
  check('next-checked')
  assert(!d('next').disabled)
  sim.document.hidden=true
  onVisibility()
  sim.document.hidden=false
  onVisibility()
  assert(d('next').disabled)
  assert(!d('next-checked').checked)
  check('next-checked')
  rollover=()=>idle(second)
  const advance=d('next').onclick()
  await d('next').onclick()
  await advance
  await flush()
  assert.equal(posts.length,4)
  assert.equal(posts[3].action,'next')
  assert.deepEqual(posts[3].data,{session:first,confirmed:true})
  for(const p of posts){
    assert.equal(p.headers['X-Field-Session'],key)
    assert.equal(p.headers['X-Field-Mission'],first)
  }
  for(const name of ['origin','entry','command'])assert.equal(d(name).value,'')
  for(const name of ['approved','checked','next-checked'])assert(!d(name).checked)
  for(const name of ['send','prepare','plan','next'])assert(d(name).disabled)
  assert(!d('origin').disabled)
  assert(d('targets').children.every(b=>b['aria-pressed']==='false'))
  pick('N06','E6','N03')
  await d('plan').onclick()
  assert.equal(posts[4].headers['X-Field-Mission'],second)
  assert.equal(posts[4].action,'plan')
  assert(d('prepare').disabled)
  await d('stop').onclick()
  assert.equal(posts[5].data.command,'정지')
  assert(!('X-Field-Mission' in posts[5].headers))
  assert.equal(posts[5].headers['X-Field-Session'],key)
  state={...state,phase:'RECOVERY',can_next:true}
  await refresh()
  check('next-checked')
  rollover=()=>idle(second) // a stale response cannot re-enable the same mission
  await d('next').onclick()
  await flush()
  assert(d('plan').disabled&&d('prepare').disabled&&d('send').disabled&&d('origin').disabled)
  state=idle('c'.repeat(16))
  await refresh()
  assert(d('origin').disabled&&d('next').disabled)
  assert.match(d('reason').textContent,/새로고침/)
  assert.equal(posts.filter(p=>p.data.command?.startsWith('이동')).length,1)
})().catch(e=>{console.error(e);process.exitCode=1})
"""
        result = subprocess.run(['node', '-e', harness], input=script, capture_output=True,
                                encoding='utf8', timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
