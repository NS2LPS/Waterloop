// Test sans réseau, sans navigateur et sans dépendance externe. Node.js 18 ou ultérieur.
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const code=fs.readFileSync(__dirname+"/../web/dashboard.js","utf8");
const html=fs.readFileSync(__dirname+"/../web/index.html","utf8");
class Element {
  constructor(text="",value="") {
    this.children=[]; this.style={setProperty(){}};this.dataset={};
    this.value=value;this.textContent=text;
  }
  append(...items) {this.children.push(...items)}
  prepend(...items) {this.children.unshift(...items)}
  before() {}
  on() {}
  setAttribute(name,value) {this[name]=value}
  replaceChildren() {this.children=[]}
  add(option) {this.append(option)}
  item() {const el=new Element();this.append(el);return el}
  createTHead() {return this.item()}
  createTBody() {return this.item()}
  insertRow() {return this.item()}
  insertCell() {return this.item()}
}
const time=Math.floor(Date.now()/1000);
const samples=[
  {tag:"T01",label:"Température",plot:true,alarm:true,unit:"°C",low:5,digits:1,value:4,state:"bas"},
  {tag:"L02",label:"Niveau",plot:false,alarm:true,unit:"%",high:75,digits:2,value:60,state:"normal"},
  {tag:"D03",label:"Débit",plot:false,alarm:false,unit:"m³/h",digits:2,value:10,state:"mesure"}
];
const events=Array.from({length:27},(_,i)=>({ts:time-i*60,sensor:i%2?"T01":"GLOBAL",
  level_name:i%2?"bas":"retour",reading:i%2?4:null,delivery:"sent"}));
async function start(path,sensors=samples) {
  const elements=Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(m=>[m[1],new Element()]));
  elements.period.value="1";
  const state={elements,urls:[]};
  const get=id=>{assert.ok(elements[id],id);return elements[id]};
  const ctx=vm.createContext({
    document:{getElementById:get,createElement:()=>new Element(),
      querySelector:()=>new Element(),querySelectorAll:()=>[]},
    location:{pathname:path},Option:Element,URLSearchParams,AbortSignal,
    window:{innerWidth:1000},setInterval(){},
    async fetch(path) {
      state.urls.push(path);
      const filter=new URL(path,"http://test.local").searchParams.get("filtre");
      const series=Object.fromEntries(sensors.map(s=>[s.tag,[s.value]]));
      return {ok:true,json:async()=>path.includes("status")?
        {now:time,sensors,events:filter?events.filter(e=>e.sensor===filter):events,confirmation:2}:
        {start:time-86400,end:time,step:60,series}};
    },
    Plotly:{async react(graph,traces){state.traces=traces.map(t=>t.name)}}
  });
  await vm.runInContext(code,ctx);
  assert.equal(get("error").textContent,"");
  return state;
}
(async()=>{
  const alarm=await start("/alarmes");
  const e=alarm.elements;
  const rows=()=>e.events.children[0].children[1].children;
  assert.equal(e.cards.children.length,2);
  assert.equal(rows().length,25);
  assert.equal(rows()[0].className,"recovery");
  assert.equal(rows()[1].className,"alert");
  assert.equal(e["page-number"].textContent,"Page 1 sur 2");
  e.next.onclick();
  assert.equal(rows().length,2);
  e.prev.onclick();
  e.events.children[0].children[0].children[0].children[0].children[0].onclick();
  assert.equal(rows()[0].children[0].textContent, new Date((time-26*60)*1000).toLocaleString("fr-FR",
    {day:"2-digit",month:"2-digit",year:"numeric",timeZone:"Europe/Paris"})+" "+
    new Date((time-26*60)*1000).toLocaleTimeString("fr-FR",{timeZone:"Europe/Paris"}));
  e.period.value="7";e["event-filter"].value="T01";
  await e.period.onchange();
  assert.match(alarm.urls.at(-1),/jours=7&filtre=T01/);
  assert.equal(rows().length,13);
  assert.equal(e.paging.hidden,true);
  const home=await start("/");
  assert.equal(home.elements.cards.children.length,3);
  assert.equal(home.traces.join(","),"T01");
  assert.match(home.urls.at(-1),/traces=true/);
  assert.equal((await start("/",samples.slice(1))).elements.graph.hidden,true);
  const archive=await start("/archive");
  assert.equal(archive.traces.join(","),"T01,L02,D03");
  assert.match(archive.urls.at(-1),/traces=false/);
  console.log("OK — alarmes, filtres, pagination, tri, supervision et archives");
})().catch(err=>{console.error(err);process.exitCode=1});
