"use strict";
const byId = id => document.getElementById(id);
const alarmPage = location.pathname === "/alarmes";
const archive = location.pathname === "/archive";
const palette = ["#1469bd","#008476","#8052c4","#b25f00","#20517a","#997018"];
const states = { bas: "Seuil bas", haut: "Seuil haut", normal: "Normal",
  ancien: "Donnée ancienne", absent: "Sans mesure", mesure: "Sans alarme" };
const delivery = { sent:"Envoyée", off:"Désactivée", pending:"En attente", failed:"Échec", cancelled:"Annulée" };
const number = (v, digits) => v == null ? "—" : v.toLocaleString("fr-FR",
  {minimumFractionDigits:digits, maximumFractionDigits:digits});
const format = (t, options) => new Date(t*1000).toLocaleString("fr-FR", {timeZone:"Europe/Paris",...options});
const dayTime = t => format(t, {day:"2-digit",month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit"});
const clock = t => format(t, {hour:"2-digit",minute:"2-digit",second:"2-digit"});
const inputDate = t => new Date(t*1000).toLocaleString("sv-SE",
  {timeZone:"Europe/Paris",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"}).replace(" ","T");
let page=0, sortKey="ts", ascending=false;
let eventsList = [], sensors = [], last = null, loading = false, offset = 0, zoom = null;
const now = () => Math.floor(Date.now()/1000 + offset);
function paris(text) {
  if (!text) throw Error("Période incomplète.");
  const base = Date.parse(text+"Z")/1000;
  // Heure d'été et heure d'hiver de Paris. Vérifier l'aller-retour aux changements d'heure.
  for (const shift of [7200,3600]) if (inputDate(base-shift)===text) return base-shift;
  throw Error("Date ou heure locale invalide.");
}
function node(tag, cls, text) {
  const x = document.createElement(tag); x.className=cls;
  if (text!==undefined) x.textContent=text;
  return x;
}
function showError(message) {
  byId("error").textContent=message;
  byId("error").hidden=!message;
}
async function get(path) {
  const r=await fetch(path,{cache:"no-store",signal:AbortSignal.timeout(15000)});
  if (!r.ok) throw Error("Lecture impossible (HTTP "+r.status+").");
  return r.json();
}
function renderStatus(data) {
  sensors=data.sensors.map((s,i)=>({...s,color:palette[i%palette.length]}));
  offset=data.now-Date.now()/1000;
  byId("clock").textContent=clock(now())+" · Paris";
  byId("demo").hidden=!data.demo;
  byId("notify").textContent=data.notify?"Notifications ntfy actives":"Notifications désactivées";
  if (archive) return;
  const cards=byId("cards"); cards.replaceChildren();
  for (const s of sensors) {
    if (alarmPage && !s.alarm) continue;
    const card=node("article",s.state==="ancien" && s.confirmed ? s.confirmed : s.state), top=node("div","line");
    const tag=node("div","tag",s.tag);
    tag.prepend(node("i",""));
    tag.style.setProperty("--sensor",s.color);
    let label=states[s.state];
    if (["bas","haut"].includes(s.state) && s.confirmed!==s.state)
      label+=" · "+s.streak+"/"+data.confirmation;
    if (s.state==="ancien" && s.confirmed) label="Alarme · donnée ancienne";
    top.append(tag,node("span","badge",label));
    const value=node("div","value");
    value.append(node("strong","",number(s.value,s.digits)),node("small",""," "+s.unit));
    let limits="Surveillance désactivée";
    if (s.low!=null || s.high!=null) limits="Plage · "+(s.low==null?"≤ "+number(s.high,s.digits):
        s.high==null?"≥ "+number(s.low,s.digits):number(s.low,s.digits)+" – "+number(s.high,s.digits))+" "+s.unit;
    const time=node("div","time","En attente du premier envoi");
    if (s.ts) time.textContent="Reçu le "+dayTime(s.ts).slice(0,10)+" à "+clock(s.ts);
    time.title=[s.quality!=null?"Qualité OPC "+s.quality:"",s.opc?"Date OPC "+s.opc:"",s.read?"Lecture "+s.read:""].filter(Boolean).join(" · ");
    card.append(top,node("div","name",s.label),value,node("div","hint",limits),time);
    cards.append(card);
  }
  eventsList=data.events;
  if (alarmPage) {
    const watched = sensors.filter(s=>s.alarm);
    const filter=byId("event-filter");
    const names=new Set(watched.map(s=>s.tag));
    eventsList.forEach(e=>{if(e.level_name!=="retour") names.add(e.sensor)});
    if (filter.value && !["alarm","retour"].includes(filter.value)) names.add(filter.value);
    if (filter.dataset.names!==Array.from(names).join(",")) {
      const current=filter.value;
      filter.length=3;
      names.forEach(tag=>filter.add(new Option(tag,tag)));
      filter.dataset.names=Array.from(names).join(",");
      filter.value=names.has(current) || ["alarm","retour"].includes(current) ? current : "";
    }
    const alerts = watched.filter(s=>s.state==="bas" || s.state==="haut" || (s.state==="ancien" && s.confirmed));
    const missing = watched.filter(s=>s.state==="ancien" || s.state==="absent");
    const box=byId("summary");
    box.hidden=false;
    box.className="box "+(alerts.length?"red":missing.length || !watched.length?"amber":"green");
    let title="Tous les capteurs surveillés sont au vert";
    if (!watched.length) title="Aucun seuil configuré";
    if (missing.length) title="Mesures manquantes ou anciennes";
    if (alerts.length) title="Hors seuil ou en alarme · "+alerts.map(s=>s.tag).join(", ");
    byId("summary-title").textContent=title;
    let message=data.confirmation===1?"Confirmation dès la première mesure hors seuil.":
      "Confirmation après "+data.confirmation+" mesures consécutives hors seuil.";
    if (!watched.length) message="La surveillance est désactivée pour tous les capteurs.";
    if (data.episode) message="Alarme confirmée. Le retour commun exige une mesure récente et normale pour chaque capteur surveillé.";
    if (data.normal_since!=null) message="Retour au vert en cours de confirmation depuis "+clock(data.normal_since)+" · Délai de "+data.recovery_minutes+" min.";
    if (missing.length) message+=" En attente de "+missing.map(s=>s.tag).join(", ")+".";
    byId("summary-text").textContent=message;
  }
  renderEvents();
}
function renderEvents() {
  const events=byId("events"); events.replaceChildren();
  const count=eventsList.length, pages=Math.ceil(count/25);
  page=Math.max(0,Math.min(page,pages-1));
  byId("paging").hidden=!alarmPage || pages<2;
  byId("prev").disabled=page===0;
  byId("next").disabled=page>=pages-1;
  byId("page-number").textContent="Page "+(page+1)+" sur "+pages;
  const rows=eventsList.slice().sort((a,b)=>{
    const x=a[sortKey], y=b[sortKey];
    if (x==null || y==null) return (x==null)-(y==null);
    const cmp=typeof x==="string"?x.localeCompare(y,"fr"):x-y;
    return ascending?cmp:-cmp;
  });
  if (alarmPage) {
    const total=count===500?"500 derniers événements":count+(count===1?" événement":" événements");
    byId("log-info").textContent=total+" · Mise à jour à "+clock(now())+" · Actualisation toutes les 15 s";
  }
  if (!count) {
    events.append(node("p","hint",alarmPage?"Aucun événement pour cette période et ce filtre.":"Aucune alarme enregistrée.")); return;
  }
  const table=node("table",""), header=table.createTHead().insertRow();
  for(const [key,label] of [["ts","Heure de Paris"],["sensor","Capteur"],["level_name","Événement"],
                            ["reading","Mesure"],["delivery","Notification"]]) {
    const th=node("th","");
    if (alarmPage) {
      const current=key===sortKey;
      const button=node("button","sort",label+(current?(ascending?" ↑":" ↓"):""));
      button.type="button";
      if(current) th.setAttribute("aria-sort",ascending?"ascending":"descending");
      button.onclick=()=>{
        ascending=current?!ascending:key!=="ts";
        sortKey=key; page=0; renderEvents();
      };
      th.append(button);
    } else th.textContent=label;
    header.append(th);
  }
  const body=table.createTBody();
  for(const e of rows.slice(page*25,page*25+25)) {
    const s=sensors.find(t=>t.tag===e.sensor);
    const normal=e.level_name==="retour";
    const row=body.insertRow();
    row.className=normal?"recovery":"alert";
    row.insertCell().textContent=dayTime(e.ts).slice(0,10)+" "+clock(e.ts);
    const name=row.insertCell();
    name.textContent=normal?"Ensemble":e.sensor;
    if (alarmPage && s) name.append(node("div","hint description",s.label));
    row.insertCell().append(node("span","badge "+(normal?"normal":e.level_name),
      (normal?"Retour à la normale":states[e.level_name])+(e.demo?" · essai":"")));
    row.insertCell().textContent=normal?"—":s?number(e.reading,s.digits)+" "+s.unit:number(e.reading,3);
    row.insertCell().textContent=delivery[e.delivery];
  }
  events.append(table);
}
function tickLabels(start,end) {
  const n=window.innerWidth<650?3:6;
  const tickvals=Array.from({length:n+1},(_,i)=>start+(end-start)*i/n);
  const ticktext=tickvals.map(t=>format(t,{day:"2-digit",month:"2-digit"})+"<br>"+clock(t).slice(0,5));
  return {tickmode:"array",tickvals,ticktext};
}
async function draw(d) {
  const graph=byId("graph"), visible=sensors.filter(s=>d.series[s.tag] && (archive || s.plot));
  graph.hidden=byId("reset").hidden=!visible.length;
  if (!visible.length) {
    last=zoom=null;
    byId("subtitle").textContent="";
    byId("info").textContent="Aucune courbe sélectionnée dans parametres.json.";
    return;
  }
  const traces=[], annotations=[], shapes=[];
  const height=visible.length===1?365:visible.length*155+66;
  const range=zoom||[d.start,d.end];
  const layout={height,margin:{l:65,r:35,b:55,t:28},showlegend:false,hovermode:"closest",
    font:{family:"system-ui, sans-serif",color:"#486275",size:12},annotations,shapes,
    xaxis:{range,anchor:"free",position:0,showgrid:true,gridcolor:"#edf2f5",zeroline:false,
      ...tickLabels(...range)},dragmode:"zoom",separators:", "};
  let hasPoints=false;
  visible.forEach((s,i)=>{
    const y=d.series[s.tag], color=s.color, ref="y"+(i===0?"":i+1);
    const top=1-i/visible.length, bottom=i===visible.length-1 ? 0 : top-.68/visible.length;
    const x=y.map((_,k)=>d.start+k*d.step);
    const present=y.filter(v=>v!=null);
    if(present.length)hasPoints=true;
    const min=Math.min(...present),max=Math.max(...present);
    const pad=Math.max((max-min)*.12,10**(-s.digits)*2);
    layout["yaxis"+ref.slice(1)]={domain:[bottom,top],anchor:"x",nticks:4,
      gridcolor:"#e5edf1",zeroline:false,fixedrange:true,tickformat:"."+s.digits+"f",
      range:present.length?[min-pad,max+pad]:[0,1],showticklabels:!!present.length};
    annotations.push({text:"<b>"+s.tag+" · "+s.unit+"</b>"+(present.length?"":"   —   Aucune mesure"),
      font:{size:13,color},showarrow:false,x:0,y:top,xref:"paper",yref:"paper",xanchor:"left",yanchor:"bottom"});
    for (const limit of [s.low,s.high]) if(limit!=null && limit>=min-pad && limit<=max+pad) {
      shapes.push({type:"line",x0:0,x1:1,xref:"paper",yref:ref,y0:limit,y1:limit,
        line:{color:"#c43148",width:1,dash:"dot"}});
    }
    traces.push({x,y,yaxis:ref,name:s.tag,mode:"lines+markers",connectgaps:false,
      line:{color,width:1.9},marker:{size:present.length<80?5:2.5},
      customdata:x.map(dayTime),hovertemplate:"%{customdata} · "+s.tag+" · %{y:."+s.digits+"f} "+s.unit+"<extra></extra>"});
  });
  await Plotly.react(graph,traces,layout,{responsive:true,displayModeBar:false,doubleClick:false});
  if (!graph.bound) {
    graph.bound=true;
    graph.on("plotly_relayout",ev=>{
      if (ev["xaxis.range[0]"]===undefined) return;
      zoom=[ev["xaxis.range[0]"],ev["xaxis.range[1]"]];
      const labels=tickLabels(...zoom);
      Plotly.relayout(graph,{"xaxis.tickvals":labels.tickvals,"xaxis.ticktext":labels.ticktext});
    });
  }
  byId("subtitle").textContent=dayTime(d.start)+"  —  "+dayTime(d.end);
  byId("info").textContent=hasPoints?"Moyennes sur "+number(d.step/60,0)+" min · Glissez pour zoomer":"Aucune mesure sur cette période.";
  last=d;
}
function preset(days) {
  byId("start").value=inputDate(now()-days*86400);
  byId("end").value=inputDate(now());
}
async function refresh() {
  if(loading) return;
  loading=true;byId("submit").disabled=true;
  const controls=[byId("event-filter"),byId("period"),byId("refresh-log")];
  controls.forEach(el=>el.disabled=true);
  try {
    if(!archive || !sensors.length) {
      const first=!sensors.length;
      const params=new URLSearchParams({limit:500,jours:byId("period").value,filtre:byId("event-filter").value});
      renderStatus(await get(alarmPage?"/api/status?"+params:"/api/status"));
      if(alarmPage){showError("");return;}
      if(archive && first) {
        sensors.forEach(s=>byId("sensor").add(new Option(s.tag+" · "+s.unit,s.tag)));
        preset(7);
      }
    }
    const end=archive?Math.min(now(),paris(byId("end").value)+59):now();
    const start=archive?paris(byId("start").value):end-86400+1;
    if(!(start<end) || start<0) throw Error("Choisissez une date de début antérieure à la fin et à l’heure actuelle.");
    const q=new URLSearchParams({start,end,sensor:byId("sensor").value,traces:String(!archive)});
    if(archive)zoom=null;
    await draw(await get("/api/history?"+q));
    showError("");
  }catch(err){
    const msg=err.message.startsWith("Choisissez") || err.message.startsWith("Date ou") ||
      err.message.startsWith("Période") ? err.message : "Actualisation impossible. Vérifiez la connexion au serveur.";
    showError(msg+" Les données déjà affichées n’ont pas été actualisées.");
    byId("summary").hidden=true;
    if (!archive) byId("cards").replaceChildren();
  }finally{loading=false;byId("submit").disabled=false;controls.forEach(el=>el.disabled=false);}
}
document.querySelector('nav a[href="'+location.pathname+'"]').setAttribute("aria-current","page");
byId("reset").onclick=()=>{zoom=null;if(last)draw(last)};
if (alarmPage) {
  document.title="Alarmes · Liquéfacteur";
  byId("title").textContent="Alarmes";
  byId("chart").hidden=byId("open-log").hidden=true;
  byId("event-choice").hidden=byId("log-info").hidden=false;
  byId("log-title").textContent="Historique des alarmes";
  byId("cards").before(byId("log"));
  byId("cards").before(node("h2","monitored","Capteurs surveillés"));
  byId("event-filter").onchange=byId("period").onchange=()=>{page=0;return refresh()};
  byId("refresh-log").onclick=()=>{page=0;sortKey="ts";ascending=false;return refresh()};
  byId("prev").onclick=()=>{page--;renderEvents()};
  byId("next").onclick=()=>{page++;renderEvents()};
  setInterval(refresh,15000);
} else if (archive) {
  document.title="Archives · Liquéfacteur";
  byId("title").textContent="Archives";
  byId("chart-title").textContent="Historique des mesures";
  byId("cards").hidden=byId("log").hidden=true;
  byId("filters").hidden=false;
  byId("filters").onsubmit=e=>{e.preventDefault();refresh()};
  document.querySelectorAll("[data-days]").forEach(b=>b.onclick=()=>{preset(Number(b.dataset.days)); refresh()});
} else setInterval(refresh,30000);
setInterval(()=>byId("clock").textContent=clock(now())+" · Paris",1000);
refresh();
