"use strict";
const $=id=>document.getElementById(id);
const el=(tag,text="",cls="")=>{const n=document.createElement(tag);n.textContent=text;n.className=cls;return n;};
const text=(id,v)=>{$(id).textContent=v;};
const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
const num=n=>n.toLocaleString("en-US");
const norm=s=>s.normalize("NFD").toLowerCase().replace(/[^a-z0-9+]/g,"");
const tabs={
  overview:["Live guide","Overview","M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z"],
  games:["Playback simulator","Test a game","M3 4h18v14H3z M9 21h6 M10 8l5 3-5 3z"],
  devices:["Live guide","Diagnostics","M2 13h5l3-9 4 16 3-10 2 3h3"],
  lineup:["Guide settings","Sports & teams","M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z"],
  access:["Guide settings","TV services","M3 6h18v14H3z M8 2l4 4 4-4 M7 11h7 M7 15h4"],
  sources:["Guide settings","Schedules","M3 5h18v16H3z M3 10h18 M8 3v4 M16 3v4 M7 14h3 M14 14h3 M7 17h3"],
  display:["Guide settings","Phone settings","M6 2h12v20H6z M11 18h2"],
  history:["Administration","History & access","M3 12a9 9 0 1 0 3-7 M3 3v5h5 M12 7v5l4 2"]
};
let data,p,diag,dirty=false,tab="overview",signed=false,busy=false,toast,epoch=0,edit=0;
let games=[],selected=null,preview=false,testing=0,eventsRequest=0;
const format=(t,opts)=>new Intl.DateTimeFormat("en-US",{timeZone:data.zone,...opts}).format(new Date(t));
const stamp=s=>format(s*1000,{month:"short",day:"numeric",hour:"numeric",minute:"2-digit"});
const dayLabel=d=>format(d+"T12:00:00Z",{month:"short",day:"numeric"});
const start=g=>g.start?format(g.start,{hour:"numeric",minute:"2-digit"}):"Time TBD";
const describe={apple:"Apple TV game page",provider:"Event link",app:"Open app only",blocked:"Playback disabled",pending:"Waiting for a link"};
const ready=g=>["provider","apple"].includes(g.kind);
const changes={sports:"Visible sports",teams:"Favorite teams",providers:"Service priority",select:"DIRECTV Auto-Select",delay:"Countdown",channels:"Channel access",accent:"Button color",home:"Start screen",favoritesFirst:"Favorites first",largeText:"Larger text",label:"Custom sport",links:"Game link changes",feed:"Online schedule",csv:"Imported schedule",exclude:"Disabled sources"};

function notify(message,fail=false){
  clearTimeout(toast);text("notice",message);$("notice").classList.toggle("problem",fail);$("notice").hidden=false;
  toast=setTimeout(()=>$("notice").hidden=true,fail?9000:4600);
}
function act(fn){
  return async event=>{if(event)event.preventDefault();try{await fn(event);}catch(e){notify(e.message,true);}};
}
function button(title,fn,cls=""){
  const b=el("button",title,cls);b.type="button";b.onclick=act(fn);return b;
}
function check(title,value,fn){
  const l=el("label","","toggle"),i=el("input");
  i.type="checkbox";i.checked=value;i.onchange=()=>fn(i.checked);
  l.append(i,el("span",title));return l;
}
function options(node,pairs){
  const old=node.value;node.replaceChildren();
  for(const [id,name] of pairs)node.add(new Option(name,id));
  if([...node.options].some(o=>o.value===old))node.value=old;
}
function line(...nodes){const n=el("div","","line");n.append(...nodes);return n;}
async function api(path,body={}){
  const token=epoch;
  const r=await fetch("/api/admin/"+path,{method:body?"POST":"GET",cache:"no-store",credentials:"same-origin",
    headers:{"X-KeithSPN":"admin","Content-Type":"application/json"},body:body?JSON.stringify(body):undefined});
  if(token!==epoch)throw Error("Session changed.");
  if(r.status===401&&signed){location.reload();throw Error("Please sign in again.");}
  const row=await r.json().catch(()=>({error:"Could not reach the website. Try again."}));
  if(!r.ok||row.error)throw Error(row.error||"Could not complete that action.");
  return row;
}
function changed(){return Object.keys(changes).filter(k=>!same(p[k],data.live[k]));}
function status(){
  dirty=!same(p,data.draft);
  const diffs=changed().length;
  text("draftStatus",busy?"Saving…":dirty?"Unsaved changes":diffs?"Draft saved · "+diffs+" changes":"Up to date · Version "+data.revision);
  $("save").disabled=busy||!dirty;$("discard").disabled=busy||(!dirty&&!diffs);$("publish").disabled=busy||!diffs;
}
function mark(){edit++;status();}
async function save(){
  if(!dirty)return;
  if(busy)throw Error("Wait for the previous save.");
  busy=true;status();const step=edit;
  try{
    data=await api("draft",{sequence:data.sequence,settings:p});
    if(step!==edit)throw Error("More edits are waiting. Save the draft again.");
    p=structuredClone(data.draft);
    if(tab==="games")resetLab();
  }finally{busy=false;status();}
}
function resetLab(){
  selected=null;games=[];preview=false;eventsRequest++;testing++;
  $("selection").replaceChildren(el("p","Choose a game to simulate playback."));
  $("results").hidden=true;$("fixtures").replaceChildren();text("gamesCount","");
}
async function show(id){
  tab=id;
  document.querySelectorAll("[data-tab]").forEach(b=>{
    if(b.dataset.tab===id){b.setAttribute("aria-current","page");b.scrollIntoView({block:"nearest",inline:"nearest"});}
    else b.removeAttribute("aria-current");
  });
  for(const k of Object.keys(tabs))$(k).hidden=k!==id;
  text("title",tabs[id][1]);text("subtitle",tabs[id][0]);
  $("refresh").hidden=!["devices","overview","games"].includes(id);
  window.scrollTo(0,0);
  if(id==="games")await listGames(false);
  if(["overview","devices"].includes(id))await diagnostics();
}
for(const b of document.querySelectorAll("[data-tab]")){
  const id=b.dataset.tab;
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  const path=document.createElementNS(svg.namespaceURI,"path");path.setAttribute("d",tabs[id][2]);
  svg.setAttribute("aria-hidden","true");svg.setAttribute("viewBox","0 0 24 24");svg.append(path);b.prepend(svg);
  b.onclick=act(()=>show(id));
}
function display(){
  text("sampleTab",p.home==="saved"?"My schedule":"Today");
  $("exampleGame").className=p.accent+(p.largeText?" large":"");
}
function teams(){
  const host=$("teamPills");host.replaceChildren();
  for(const name of p.teams){
    const b=button(name+"  ×",()=>{p.teams=p.teams.filter(t=>t!==name);mark();teams();});
    b.setAttribute("aria-label","Remove "+name);host.append(b);
  }
}
$("addTeam").onsubmit=act(()=>{
  const v=$("teamName").value.trim();
  if(norm(v).length<2||p.teams.some(n=>norm(n)===norm(v)))throw Error("Choose a new team or race name.");
  p.teams.push(v);$("teamName").value="";teams();mark();
});
const pick=(list,key,on)=>on?[...new Set([...list,key])]:list.filter(t=>t!==key);
function channels(){
  const name=$("channel").value;
  const wrap=$("channelApps");wrap.replaceChildren();
  if(!Object.hasOwn(p.channels,name))return;
  for(const n of data.providers){
    const l=check(n,p.channels[name].includes(n),v=>{p.channels[name]=pick(p.channels[name],n,v);mark();});
    if(!p.providers.includes(n)){l.firstChild.disabled=true;l.lastChild.textContent+=" · Off";}
    wrap.append(l);
  }
}
$("channel").onchange=channels;
function channelsList(){options($("channel"),Object.keys(p.channels).sort().map(n=>[n,n]));channels();}
$("newChannel").onsubmit=act(()=>{
  const n=$("network").value.trim();
  if(!norm(n)||norm(n).includes("sling")||Object.keys(p.channels).some(t=>norm(n)===norm(t)))throw Error("Choose a new channel name.");
  p.channels={...p.channels,[n]:[]};channelsList();$("channel").value=n;channels();$("network").value="";mark();
});
function services(){
  const host=$("providers");host.replaceChildren();
  for(const n of [...p.providers,...data.providers.filter(n=>!p.providers.includes(n))]){
    const i=p.providers.indexOf(n);
    const l=check(n,i>=0,v=>{
      p.providers=pick(p.providers,n,v);
      if(!v&&n==="DIRECTV"){p.select=false;$("select").checked=false;}
      mark();services();
    });
    const pair=el("div","","actions");
    if(i>=0)for(const delta of [-1,1]){
      const j=i+delta;
      const b=button(delta<0?"↑":"↓",()=>{
        [p.providers[i],p.providers[j]]=[p.providers[j],p.providers[i]];mark();services();
      });
      b.disabled=j<0||j>=p.providers.length;b.setAttribute("aria-label","Move "+n+(delta<0?" up":" down"));pair.append(b);
    }
    host.append(line(l,pair));
  }
  $("select").disabled=!p.providers.includes("DIRECTV");channels();
}
function settings(){
  text("edition","Live · v"+data.revision);
  for(const key of ["delay","home","accent","largeText","favoritesFirst","select","label","csv","feed"]){
    const n=$(key),toggle=n.type==="checkbox";
    if(toggle)n.checked=p[key];else n.value=p[key];
    n.oninput=()=>{p[key]=toggle?n.checked:key==="delay"?Number(n.value):n.value;mark();display();};
  }
  teams();channelsList();services();display();
  $("sports").replaceChildren();$("extras").replaceChildren();
  for(const [i,[id,name]] of Object.entries(data.sports).entries()){
    $(i<8?"sports":"extras").append(check(id==="custom"?"Custom sport":name,p.sports.includes(id),v=>{p.sports=pick(p.sports,id,v);mark();}));
  }
  $("feeds").replaceChildren(...data.sources.map(name=>check(name,!p.exclude.includes(name),v=>{p.exclude=pick(p.exclude,name,!v);mark();})));
  $("editions").replaceChildren();
  for(const item of data.history){
    $("editions").append(line(el("strong","Version "+item.id),el("span",stamp(item.stamp),"stamp"),
      item.id===data.revision?el("span","Published","ok"):button("Restore as draft",()=>restore(item.id))));
  }
  const links=Object.entries(p.links);
  $("overrides").replaceChildren();
  if(!links.length)$("overrides").append(el("p","No manual link changes."));
  for(const [id,v] of links){
    $("overrides").append(line(el("span",dayLabel(v.day)+" · "+v.title+(v.url?"":" · Blocked")),
      button("Use automatic",()=>stageLink(id,null,"clear"))));
  }
  status();
}
async function restore(id){
  if(!confirm("Replace your draft with version "+id+"? The published guide will stay the same."))return;
  data=await api("restore",{sequence:data.sequence,id});p=structuredClone(data.draft);resetLab();settings();
  if(tab==="games")await listGames(false);
  notify("Draft restored.");
}
$("discard").onclick=act(()=>restore(data.revision));
$("save").onclick=act(async()=>{await save();settings();notify("Draft saved. The published guide is unchanged.");});
function summary(key,value){
  if(Array.isArray(value))return value.map(t=>data.sports[t]||t).join(", ")||"None";
  if(key==="csv")return value.trim()?Math.max(0,value.trim().split("\n").length-1)+" rows":"No import";
  if(typeof value==="boolean")return value?"On":"Off";
  return String(value);
}
$("publish").onclick=act(async()=>{
  await save();
  const host=$("changes");host.replaceChildren();
  for(const key of changed()){
    const a=data.live[key],b=p[key];
    host.append(el("strong",changes[key]));
    if(["links","channels"].includes(key)){
      for(const n of new Set([...Object.keys(a),...Object.keys(b)])){
        if(same(a[n],b[n]))continue;
        const msg=key==="channels"?n+" · "+(b[n]?.join(", ")||"Off"):
          (b[n]||a[n]).title+" · "+(!b[n]?"Automatic":b[n].url?"Updated link":"Disabled");
        host.append(el("p",msg));
      }
    }else host.append(el("p",summary(key,a)+" → "+summary(key,b)));
  }
  $("safety").hidden=!p.select||data.live.select;$("ack").checked=false;
  $("commit").disabled=!$("safety").hidden||!changed().length;$("review").showModal();
});
$("ack").onchange=()=>{$("commit").disabled=!$("ack").checked;};
$("back").onclick=()=>$("review").close();
$("commit").onclick=act(async()=>{
  $("commit").disabled=true;$("review").close();
  data=await api("publish",{sequence:data.sequence,confirmSelect:$("ack").checked});
  p=structuredClone(data.draft);resetLab();settings();
  notify("Version "+data.revision+" published. Phones update at their next sync.");
  await show("overview");
});
$("upload").onchange=act(async()=>{
  const file=$("upload").files[0];if(!file)return;
  if(file.size>70000)throw Error("Choose a schedule smaller than 70 KB.");
  p.csv=await file.text();$("csv").value=p.csv;mark();$("upload").value="";
});
$("example").onclick=()=>{
  const a=el("a");a.download="KeithSPN-schedule.csv";
  a.href=URL.createObjectURL(new Blob(["date,time,sport,title,channel\n"+data.today+",18:00,NHL,Example A at Example B,ESPN+\n"],{type:"text/csv"}));
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
};
const messages={connected:"Guide synced",discovery:"TV not found. Check Wi-Fi and Local Network access.",
  connection:"TV connection failed. Wake the TV and try Reconnect.",pairing:"Couldn’t verify pairing. Reconnect on the iPhone.",
  lookup:"Game link lookup failed. Check the event in the simulator.",link:"TV did not confirm the event link. Try the app instead.",
  app:"Couldn’t open the installed app. Check its name on Apple TV.",sent:"TV command sent · playback unconfirmed",
  cancelled:"Stopped on phone",sync:"Guide sync failed",declined:"Phone test dismissed",verified:"TV reconnected"};
function diagnosticsView(){
  const scan=diag.scan,counts={total:0,ready:0,checked:0};
  text("range",scan?dayLabel(scan.start)+" – "+dayLabel(scan.end)+" · "+data.zone.replaceAll("_"," "):"No scan yet");
  text("running",scan?.active?"Running":"Paused");$("running").className=scan?.active?"status":"warning";
  const host=$("sportsCoverage");host.replaceChildren();
  const optionsList=[["all","All sports"]];
  for(const [k,v] of Object.entries(scan?.sports||{})){
    const name=k==="custom"?data.live.label:data.sports[k]||k;optionsList.push([k,name]);
    for(const t of Object.keys(counts))counts[t]+=v[t];
    const row=el("div","","barrow"),summary=el("div","","between"),bar=el("progress");
    summary.append(el("strong",name),el("span",v.total?num(v.ready)+" / "+num(v.total):"No listings","soft"));
    bar.max=v.total||1;bar.value=v.ready;bar.setAttribute("aria-label",name+" coverage");
    row.append(summary,bar);host.append(row);
  }
  options($("retryScope"),optionsList);
  text("ready",num(counts.ready));text("total",num(counts.total));text("missing",num(counts.checked-counts.ready));text("pending",num(counts.total-counts.checked));
  text("coverageDates",scan?scan.scanned+" of "+scan.days+" dates checked"+(scan.lastFeed?" · "+stamp(scan.lastFeed):""):"Waiting for the scanner.");
  text("coverageWarning",scan?.partial?"Some sources need another check on "+scan.partial+" dates.":"Missing links are checked again closer to game time.");
  const favorite=$("favoriteGames");favorite.replaceChildren();
  for(const g of diag.favorites||[]){
    const b=button(g.title,async()=>{
      $("day").value=g.day;$("query").value="";$("kind").value="all";$("which").value="all";
      await show("games");
      const match=games.find(x=>x.id===g.id);
      if(match)await simulate(match);
    });
    b.append(el("span",dayLabel(g.day)+" · "+start(g)+" · "+describe[g.kind],"meta"));favorite.append(b);
  }
  if(!favorite.children.length)favorite.append(el("p","No upcoming favorites in the scanned listings."));
  $("phones").replaceChildren();
  if(!diag.devices.length)$("phones").append(el("p","No phone has reported a sync in the last 10 minutes.","hint"));
  for(const d of diag.devices){
    const pending=diag.invites.find(i=>i.device===d);
    const latest=diag.reports.find(r=>r.device===d);
    $("phones").append(line(el("strong","iPhone · "+d.slice(-6)),el("span",latest?"v"+latest.revision+" · "+stamp(latest.stamp):"Recently active","ok"),
      el("span",pending?"Test invitation expires "+stamp(pending.expires):"Sharing enabled","soft")));
  }
  $("reports").replaceChildren();
  if(!diag.reports.length)$("reports").append(el("p","No reports yet."));
  for(const item of diag.reports){
    $("reports").append(line(el("span",messages[item.result]||"Update"),el("span",item.device.slice(-6)+" · v"+item.revision+" · "+stamp(item.stamp),"stamp")));
  }
}
async function diagnostics(){diag=await api("diagnostics");diagnosticsView();}
$("erase").onclick=act(async()=>{
  if(!confirm("Clear device activity and pending phone tests?"))return;
  diag=await api("clear");diagnosticsView();
});
async function retry(payload){
  const r=await api("retry",payload);
  notify(num(r.count)+(r.count===1?" listing":" listings")+" queued for a live check.");
}
$("retryAll").onclick=act(()=>retry({sport:$("retryScope").value}));
$("editTeams").onclick=act(()=>show("lineup"));
$("seeGames").onclick=act(()=>show("games"));
$("tryFeeds").onclick=act(async()=>{await show("games");await listGames(true);});
$("refresh").onclick=act(()=>tab==="games"?listGames(preview):diagnostics());
function filter(){
  const q=norm($("query").value),kind=$("kind").value,v=$("which").value;
  const rows=games.filter(g=>(!q||norm(g.title+g.league+g.channels.join(" ")).includes(q))&&
    (kind==="all"||g.sport===kind)&&(v==="all"||v==="favorites"&&g.favorite||v==="ready"&&ready(g)||v==="missing"&&!ready(g)));
  const host=$("fixtures");host.replaceChildren();
  text("gamesCount",num(rows.length)+(rows.length===1?" game · ":" games · ")+(preview?"Draft feed test":"Scanned schedule"));
  if(!rows.length)host.append(el("p","No matching games. Try a different date or test the draft feeds."));
  for(const g of rows){
    const b=button((g.favorite?"★ ":"")+g.title,()=>simulate(g));
    b.dataset.key=g.id;
    b.prepend(el("span",start(g)+" · "+g.league,"meta"));
    b.append(el("span",g.channels.slice(0,3).join(" / ")+(g.channels.length?" · ":"")+describe[g.kind],ready(g)?"meta ok":"meta"));
    if(g===selected)b.setAttribute("aria-current","true");
    host.append(b);
  }
}
async function listGames(fresh,focus){
  if(dirty){await save();settings();notify("Edits saved to the draft for testing.");}
  resetLab();
  const request=eventsRequest;
  const day=$("day").value;
  if(!day)return;
  options($("kind"),[["all","All sports"],...p.sports.map(k=>[k,k==="custom"?p.label:data.sports[k]])]);
  text("gamesCount",fresh?"Checking schedule sources…":"Reading schedule…");
  const result=await api("games",{sequence:data.sequence,day,fresh});
  if(request!==eventsRequest)return;
  games=result.events;preview=result.preview;
  $("results").hidden=!result.sources.length;
  $("feedResults").replaceChildren(...result.sources.map(s=>line(el("span",s.name),el("span",s.count+" listings · "+s.state,s.state==="ok"?"ok":"warning"))));
  filter();
  if(focus){const row=games.find(g=>g.id===focus);if(row)await simulate(row);}
}
$("day").onchange=act(()=>listGames(false));
$("testSources").onclick=act(()=>listGames(true));
$("scanned").onclick=act(()=>listGames(false));
for(const id of ["kind","which","query"])$(id).oninput=filter;
function routeCard(title,r){
  const box=el("div","","route");
  box.append(el("div",title,"kicker"));
  if(!r){box.append(el("p","Test using scanned games to compare the live route."));return box;}
  const desc=r.kind==="provider"?"Watch on "+r.provider:r.kind==="app"?"Open "+r.preferred+" app":describe[r.kind];
  box.append(el("strong",desc));
  if(r.preferred)box.append(el("p","First choice · "+r.preferred+(r.available.length>1?" / Also available · "+r.available.slice(1).join(", "):"")));
  if(r.kind==="app")box.append(el("p","Choose the game inside the app."));
  if(r.kind==="apple")box.append(el("p","Apple decides which option is highlighted."));
  box.append(el("p",r.select?"Select after "+r.delay+"s only if live and enabled on the phone.":"No automatic Select."));
  if(r.link){
    const a=el("a",r.manual?"Open staged link":"Preview event page");
    a.href=r.link;a.target="_blank";a.rel="noopener noreferrer";box.append(a);
  }
  return box;
}
async function stageLink(id,proof,mode){
  data=await api("link",{id,sequence:data.sequence,proof,mode});
  p=structuredClone(data.draft);settings();
  notify("Draft updated. Review and publish when ready.");
  await listGames(preview,id);
}
async function simulate(g,extra={}){
  const n=++testing;selected=g;
  for(const b of $("fixtures").querySelectorAll("button")){
    if(b.dataset.key===g.id)b.setAttribute("aria-current","true");else b.removeAttribute("aria-current");
  }
  const host=$("selection");
  host.replaceChildren(el("div",start(g)+" · "+g.league,"kicker"),el("h2",g.title),el("p",g.channels.join(" · ")||"No channel listed"));
  const pending=el("p",extra.fresh?"Checking public event pages…":"Comparing settings…");host.append(pending);
  if(innerWidth<=760)host.scrollIntoView({block:"start"});
  let result;
  try{result=await api("simulate",{id:g.id,sequence:data.sequence,preview,...extra});}
  catch(e){if(n===testing){pending.textContent=e.message;pending.className="warning";host.append(button("Back to simulation",()=>simulate(g)));}return;}
  if(n!==testing)return;
  pending.remove();
  const pair=el("div");pair.id="compare";
  pair.append(routeCard("Published",result.live),routeCard(result.proof?"Proposed link":"Draft",result.draft));host.append(pair);
  if(result.note)host.append(el("p",result.note));
  if(result.proof){
    const provider=result.draft.provider;
    const stage=button(extra.mode==="block"?"Disable in draft":"Use link in draft",()=>stageLink(g.id,result.proof,"add"),"primary");
    if(provider){
      stage.disabled=true;
      host.append(check("I opened this page and verified the game and time.",false,v=>stage.disabled=!v));
    }
    host.append(stage,button("Cancel",()=>simulate(g),"flat"));
    return;
  }
  host.append(el("p","Lookup · "+result.status+(result.due?" · Next check "+stamp(result.due):""),"hint"));
  const actions=el("div","","row");host.append(actions);
  actions.append(button("Check links now",()=>simulate(g,{fresh:true}),"primary"));
  if(!preview)actions.append(button("Retry live lookup",()=>retry({id:g.id})));
  const linkPanel=el("details");linkPanel.append(el("summary","Change game link"));
  const l=el("label","Apple Sports, Apple TV or provider event URL"),url=el("input");url.type="url";url.placeholder="https://…";url.maxLength=4096;
  l.append(url);linkPanel.append(l,button("Test replacement",()=>simulate(g,{mode:"replace",url:url.value})));
  linkPanel.append(el("p","Changes apply to this matchup and start time only.","hint"),button("Disable playback for this event",()=>simulate(g,{mode:"block"}),"flat"));host.append(linkPanel);
  if(preview)return;
  const phone=el("details");phone.append(el("summary","Request a phone test"),el("p","Only the published game is offered. The phone must be open, sharing diagnostics and paired. Someone must tap Test on TV. No Select is sent."));
  const devices=el("select");devices.setAttribute("aria-label","Test phone");
  const send=button("Request test",async()=>{
    diag=await api("invite",{revision:data.revision,id:g.id,device:devices.value});
    notify("Request available for 10 minutes. Open KeithSPN on the phone and refresh.");
    diagnosticsView();
  });
  async function update(){
    await diagnostics();
    options(devices,diag.devices.map(d=>[d,"iPhone · "+d.slice(-6)]));
    send.disabled=!diag.devices.length||["blocked","pending"].includes(result.live?.kind);
    if(!diag.devices.length)devices.add(new Option("No phones sharing yet",""));
  }
  phone.append(devices,el("br"),send);phone.ontoggle=act(async()=>{if(phone.open)await update();});
  host.append(phone);
}
async function logout(){
  await api("logout");dirty=false;signed=false;epoch++;location.replace("/admin");
}
$("out").onclick=act(()=>{if(!dirty||confirm("Sign out and lose unsaved changes?"))return logout();});
$("teach").onsubmit=act(async()=>{
  const url=$("teamLink").value.trim();
  text("learned","Checking with Apple…");
  try {
    const r=await api("learn",{url});
    text("learned","Apple confirmed "+r.title+" · "+r.day+". Missing links for this sport are queued for another check.");
    $("teamLink").value="";
  }catch(e){text("learned",e.message);}
});
$("passwordForm").onsubmit=act(async()=>{
  await api("password",{password:$("old").value,newPassword:$("new").value});
  dirty=false;location.replace("/admin");
});
async function open(){
  signed=true;
  data=await api("settings");p=structuredClone(data.draft);
  $("login").hidden=true;$("shell").hidden=false;
  $("day").value=data.today;$("day").min=data.today;
  $("day").max=new Date(Date.parse(data.today+"T12:00:00Z")+14*86400000).toISOString().slice(0,10);
  settings();await show("overview");
}
$("gate").onsubmit=async e=>{
  e.preventDefault();text("loginIssue","");$("enter").disabled=true;
  try{
    if(!$("claim").hidden&&$("pass").value!==$("confirmPass").value)throw Error("Passwords must match.");
    await api("login",{password:$("pass").value,code:$("code").value,key:$("house").value.trim()});
    $("gate").reset();await open();
  }catch(e){text("loginIssue",e.message);}
  finally{$("enter").disabled=false;}
};
async function init(){
  const status=await api("session",null);
  if(status.signedIn)return open();
  $("claim").hidden=$("again").hidden=status.claimed;
  if(!status.claimed){
    text("intro","Use your private setup file and household key once. Choose a separate admin password of at least 12 characters.");
    for(const id of ["code","house","confirmPass"])$(id).required=true;
    $("pass").autocomplete="new-password";text("passTitle","New admin password");
  }
  text("welcome",status.claimed?"Welcome back":"Set up KeithSPN");
  text("enter",status.claimed?"Sign in":"Create admin account");$("enter").disabled=false;
}
window.addEventListener("beforeunload",e=>{if(dirty){e.preventDefault();e.returnValue=true;}});
window.addEventListener("pageshow",e=>{if(e.persisted)location.reload();});
setInterval(()=>{if(signed&&!document.hidden&&["overview","devices"].includes(tab))diagnostics().catch(()=>text("running","Reconnecting…"));},30000);
init().catch(e=>{text("loginIssue",e.message);notify(e.message,true);});
