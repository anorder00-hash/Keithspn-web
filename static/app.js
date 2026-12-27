"use strict";
const $ = id => document.getElementById(id);
const categories = [["all","All sports"],["nfl","NFL"],["collegeFootball","College football"],["hockey","NHL"],
  ["collegeBasketball","College basketball"],["collegeHockey","College hockey"],["cycling","Road cycling"],
  ["golf","Golf"],["tennis","Tennis"]];
const sportName = Object.fromEntries(categories);
const secure=location.protocol==="https:";
const standalone=window.navigator.standalone===true||window.matchMedia("(display-mode: standalone)").matches;
let key="";
try{if(!secure)key=sessionStorage.getItem("keithspn-access")||"";else sessionStorage.removeItem("keithspn-access");}catch{}
let sessionEpoch=0,signingIn=false;
const webHeaders={"X-KeithSPN":"web"};
let state=null, listing=null, view="guide", filters, guide, saved, request=null, syncID=0;
const working=new Set(), extraChannels=new Set(), expanded=new Map();
let channelDraft={};
const norm = value => String(value).normalize("NFKD").toLowerCase().replace(/[^a-z0-9+]/g,"");
const networkKey = value => ({bigtennetwork:"btn",bigtenplus:"b1g+"}[norm(value)] || norm(value));
const networkParts = value => String(value).split(/[/,;|]/).map(v=>v.trim()).filter(Boolean);
const label = (text, cls, tag="div") => { const n=document.createElement(tag); n.textContent=text; if(cls)n.className=cls;return n; };
const btn = (text, cls, action) => { const n=label(text, cls, "button");n.type="button";n.addEventListener("click",action);return n; };
const setHidden = (el, hidden) => el.classList.toggle("hidden",hidden);
function formatDay(d=new Date(), zone=state?.timezone || "America/Phoenix"){
  const parts=new Intl.DateTimeFormat("en-US",{timeZone:zone,year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(d);
  const p=Object.fromEntries(parts.map(x=>[x.type,x.value]));return p.year+"-"+p.month+"-"+p.day;
}
function localTime(event){
  if(!event.startUTC)return "Time TBD";
  return new Intl.DateTimeFormat("en-US",{timeZone:state?.timezone || "America/Phoenix",hour:"numeric",minute:"2-digit"}).format(new Date(event.startUTC));
}
function dayText(d){return new Intl.DateTimeFormat("en-US",{timeZone:"UTC",weekday:"short",month:"short",day:"numeric",year:"numeric"}).format(new Date(d+"T12:00:00Z"));}
function plusDay(d,delta){const x=new Date(d+"T12:00:00Z");x.setUTCDate(x.getUTCDate()+delta);return x.toISOString().slice(0,10);}
function timeSort(a,b){return a.day.localeCompare(b.day)||(a.startUTC||"z").localeCompare(b.startUTC||"z")||a.title.localeCompare(b.title);}
function playbackChannels(){
  return {...state?.channelDefaults,...state?.channelAccess};
}
function confirmedApps(e){
  if(e.playback)return e.playback.kind==="blocked"?[]:e.playback.available;
  const networks=new Set(e.broadcasts.flatMap(networkParts).map(networkKey));
  return [...new Set(Object.entries(playbackChannels()).filter(([n])=>networks.has(networkKey(n))).flatMap(([,v])=>v))];
}
function isSaved(id){return state?.savedIds?.includes(id) ?? (state?.saved||[]).some(e=>e.id===id);}
function setNotice(message="",ok=false){$("notice").textContent=message;setHidden($("notice"),!message);$("notice").classList.toggle("ok",ok);}
async function api(path,method="GET",body,signal){
  const epoch=sessionEpoch,headers={...webHeaders};
  if(key)headers.Authorization="Bearer "+key;
  if(body!==undefined)headers["Content-Type"]="application/json";
  const response=await fetch(path,{method,headers,signal,body:body===undefined?undefined:JSON.stringify(body),cache:"no-store"});
  if(sessionEpoch!==epoch)throw Error("Sign-in changed.");
  if(response.status===401){
    if(state)resetLogin("Please sign in again.");
    throw Error("Enter your household access key.");
  }
  const data=await response.json();
  if(!response.ok)throw Error(data.error||"Could not reach the schedule service.");
  return data;
}

const daysBetween=(a,b)=>Math.round((Date.parse(b)-Date.parse(a))/86400000);
const ownSport=e=>categories.slice(1).find(([id])=>e.categories.includes(id))?.[0]||"other";
function newFilters(period="day"){
  const start=formatDay();
  return {cat:"all",start,end:start,period,query:"",favorite:false,confirmed:false,division:"all",sort:"sport"};
}
function cancel(){
  if(request){request.abort();request=null;}
  $("refresh").disabled=false;
  setHidden($("progress"),true);
}
function resetLogin(message=""){
  sessionEpoch++;cancel();syncID++;key="";
  try{sessionStorage.removeItem("keithspn-access");}catch{}
  state=null;listing=null;$("access").value="";extraChannels.clear();
  channelDraft={};guide=null;saved=null;filters=null;
  for(const id of ["event-list","sources","saved-list","mini-schedule","channel-table"])$(id).replaceChildren();
  for(const d of document.querySelectorAll("dialog[open]"))d.close();
  setHidden($("app"),true);setHidden($("login"),false);
  $("login-error").textContent=message;
  setHidden($("link-panel"),true);$("scan-sports").replaceChildren();
  $("apple-input").value="";$("apple-result").textContent="";
  $("remember").checked=secure&&standalone;
}
async function signOut(){
  $("logout").disabled=true;
  try{
    if(secure){
      const response=await fetch("/api/session",{headers:webHeaders,method:"DELETE",cache:"no-store"});
      if(!response.ok)throw Error("Could not sign out.");
    }
    resetLogin();
  }catch{
    setNotice("Still signed in. Reconnect and try signing out again.");
  }finally{$("logout").disabled=false;}
}
async function login(access="",restore=false){
  if(signingIn)return;
  signingIn=true;$("enter").disabled=true;
  $("login-error").textContent="";
  try{
    if(!restore&&!access)throw Error("Enter your household access key.");
    if(secure&&!restore){
      const response=await fetch("/api/session",{method:"POST",cache:"no-store",headers:{
        ...webHeaders,Authorization:"Bearer "+access,"X-KeithSPN-Remember":$("remember").checked?"yes":"no"}});
      if(!response.ok)throw Error(response.status===401?"Check your household access key.":"Sign-in failed. Check that the website update has finished.");
    }
    key=secure?"":access;
    const incoming=await api("/api/state").catch(error=>{
      if(!restore&&secure&&error.message==="Enter your household access key.")
        throw Error("Allow cookies for this website, then sign in again.");
      throw error;
    });
    if(!secure){try{sessionStorage.setItem("keithspn-access",key);}catch{}}
    state=incoming;configure();$("access").value="";
    setHidden($("login"),true);setHidden($("app"),false);setHidden($("offline"),true);
    $("location-label").textContent="ZIP "+state.postalCode+" · "+state.timezone.replaceAll("_"," ");
    $("time-zone").textContent=state.timezone==="America/Phoenix"?"Arizona time":state.timezone;
    setHidden($("demo"),!state.demo);
    setHidden($("apple-panel"),!state.appleLookupVersion);
    guide=newFilters();saved={...newFilters("all"),sort:"date"};
    const target=location.hash.slice(1);
    navigate(["guide","saved","channels","remote"].includes(target)?target:
      (state.clientSettings?.home==="saved"||(!state.clientSettings&&standalone&&state.saved.some(e=>e.day>=formatDay()))?"saved":"guide"));
  }catch(err){
    resetLogin(restore&&err.message==="Enter your household access key."?"":!navigator.onLine?"":err.message);
    if(!navigator.onLine)setHidden($("offline"),false);
  }finally{signingIn=false;$("enter").disabled=false;}
}
function configure(){
  const settings=state.clientSettings;
  if(!settings)return;
  document.documentElement.dataset.accent=settings.accent;
  document.documentElement.classList.toggle("large-guide",settings.largeText);
  categories.splice(0,categories.length,...state.sportOptions.map(s=>[s.id,s.name]));
  Object.assign(sportName,Object.fromEntries(categories));
  $("categories").replaceChildren();
  const picker=$("manual-category");
  for(const option of [...picker.options]){
    option.disabled=!categories.some(([id])=>id===option.value.split("-")[0]);
  }
  for(const [id,name] of categories){
    if(id==="all"||["collegeHockey","collegeBasketball"].includes(id))continue;
    const existing=[...picker.options].find(o=>o.value===id);
    if(existing)existing.text=name;else picker.add(new Option(name,id));
  }
  for(const f of [guide,saved])if(f&&!categories.some(([id])=>id===f.cat))f.cat="all";
  setHidden($("apple-panel"),true);
}
async function syncState(){
  if(!state||working.size)return;
  const seq=++syncID;
  try{const data=await api("/api/state");if(seq===syncID&&state){
    const changed=data.clientSettings?.revision!==state.clientSettings?.revision;
    state=data;
    if(changed){
      configure();
      if(view==="guide"){fetchGuide();return;}
      listing=null;
      if(view==="channels"){channelDraft=structuredClone(playbackChannels());renderChannels();}
    }
    render();
  }}
  catch(err){if(state)setNotice(err.message);}
}
function covers(f){
  return listing&&listing.start===f.start&&listing.end===f.end&&(listing.scope==="all"||listing.scope===f.cat);
}
async function fetchGuide(force=false){
  cancel();setNotice();
  const active=request=new AbortController();
  const {start,end,cat:scope}=guide;
  const total=daysBetween(start,end)+1;
  const data=listing={scope,start,end,total,checked:0,events:new Map(),reports:new Map(),failed:[],stopped:false};
  // Offer Save immediately. The daily feed uses these IDs to refresh the cards.
  if(scope==="all"||scope==="nfl"){
    for(const e of state.publishedNFL||[])if(start<=e.day&&e.day<=end)data.events.set(e.id,e);
  }
  $("refresh").disabled=true;setHidden($("progress"),false);
  $("meter").max=total;
  render();
  try{
    if(scope==="tennis"||scope==="golf"){
      try{
        const preview=await api("/api/calendar?from="+start+"&to="+end+"&sport="+scope,"GET",undefined,active.signal);
        if(request!==active)return;
        for(const e of preview.events)data.events.set(e.id,e);
        render();
      }catch(err){if(request!==active)return;} // The regular daily feed also carries calendar dates.
    }
    for(let offset=0;offset<total;offset++){
      const current=plusDay(start,offset);
      const url="/api/schedule?day="+current+"&sport="+scope+(force?"&refresh=1":"");
      try{
        const part=await api(url,"GET",undefined,active.signal);
        if(request!==active)return;
        for(const e of part.events)data.events.set(e.id,e);
        for(const src of part.sources){
          const row=data.reports.get(src.name)||{name:src.name,count:0,issues:0,days:0};
          row.count+=src.count;row.days++;if(src.state!=="ok")row.issues++;
          data.reports.set(src.name,row);
        }
        data.updated=part.fetchedAt;
      }catch(err){if(request!==active)return;data.failed.push(dayText(current)+" — "+err.message);}
      data.checked++;
      render();
    }
  }finally{
    if(request===active){cancel();render();if(state.saved.length)syncState();}
  }
}
function navigate(next){
  if(next!=="guide"&&request){listing.stopped=true;cancel();}
  const changed=view!==next;
  view=next;setNotice();expanded.clear();
  if(changed)window.scrollTo(0,0);
  if(location.hash!=="#"+next)history.replaceState(null,"","#"+next);
  $("finder").classList.remove("filter-open");$("filter-toggle").setAttribute("aria-expanded","false");
  document.querySelectorAll("[data-view]").forEach(b=>{
    const active=b.dataset.view===next;
    b.classList.toggle("active",active);
    if(active)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");
  });
  ["guide","saved","channels","remote"].forEach(name=>setHidden($(name),next!==name));
  for(const id of ["finder","refresh","manual"])setHidden($(id),next==="channels"||next==="remote");
  $("page-title").textContent={guide:"Sports guide",saved:"My schedule",channels:"Channels",remote:"TV remote"}[next];
  if(next==="remote")return;
  if(next==="channels"){channelDraft=structuredClone(playbackChannels());renderChannels();refreshLinks();return;}
  filters=next==="saved"?saved:guide;
  controls();
  if(next==="guide"&&(!covers(guide)||listing.stopped)){fetchGuide();return;}
  render();
  if(next==="saved")syncState();
}
function controls(){
  const f=filters,range=f.period==="range";
  const searchLabel=view==="saved"?"Search saved events":"Search teams, races or TV";
  $("search").placeholder=searchLabel;$("search").setAttribute("aria-label",searchLabel);
  $("date-error").textContent="";setHidden($("date-error"),true);
  $("search").value=f.query;$("confirmed").checked=f.confirmed;$("favorites-only").checked=f.favorite;
  setHidden($("sort").closest("label"),view==="saved");
  $("sort").value=f.sort;$("division").value=f.division;
  setHidden($("division"),!["collegeBasketball","collegeHockey"].includes(f.cat));
  setHidden($("all-days"),view!=="saved");setHidden($("dates"),f.period==="all");
  for(const b of document.querySelectorAll("[data-period]"))b.setAttribute("aria-pressed",String(b.dataset.period===f.period));
  for(const id of ["from-label","through-label","apply-dates","range-note"])setHidden($(id),!range);
  for(const id of ["prev","next","today"])setHidden($(id),range);
  $("through").required=range;
  $("day").value=f.start;$("through").value=f.end;
  for(const id of ["day","through"]){
    $(id).min=view==="guide"?plusDay(formatDay(),-370):"0001-01-01";
    $(id).max=view==="guide"?plusDay(formatDay(),370):"9999-12-31";
  }
  const jump=$("tour-jump");
  setHidden(jump,view!=="guide"||!["golf","tennis"].includes(f.cat));
  jump.replaceChildren(new Option(f.cat==="tennis"?"2027 Grand Slams":"2027 golf majors",""));
  for(const t of state.tournaments){
    if((t.tour==="tennis")!==(f.cat==="tennis"))continue;
    const text=(t.tour==="tennis"?"":t.tour.toUpperCase()+" · ")+t.name+"  /  "+dayText(t.start).split(", ")[1];
    const opt=new Option(text,t.start);opt.selected=f.start===t.start&&f.end===t.end;
    jump.append(opt);
  }
}
function update(){
  expanded.clear();setNotice();controls();
  if(view==="guide"&&!covers(filters))fetchGuide();
  else render();
}
function dates(start,mode,end){
  let error="";
  if(mode==="week")end=start?plusDay(start,6):"";
  else if(mode!=="range")end=start;
  if(!start||!end||end<start)error="Choose a start date and an end date on or after it.";
  else if(daysBetween(start,end)>=31)error="Choose up to 31 days, including the end date.";
  else if(view==="guide"&&(start<plusDay(formatDay(),-370)||end>plusDay(formatDay(),370)))
    error="Guide searches can go up to 370 days ahead or back. Use Add event to save a later date.";
  if(error){$("date-error").textContent=error;setHidden($("date-error"),false);return;}
  Object.assign(filters,{start,end,period:mode});update();
}
function clearFilters(cat="all"){
  Object.assign(filters,{cat,query:"",confirmed:false,favorite:false,division:"all"});
}
function activateCategory(id){
  const tab=document.querySelector('[data-sport="'+id+'"]');
  if(tab&&window.innerWidth<=700)tab.scrollIntoView({inline:"nearest",block:"nearest"});
  filters.cat=id;filters.division="all";update();
}
function renderCategories(){
  const host=$("categories");
  if(!host.children.length)for(const [id,name] of categories){
    const b=btn(name,"category",()=>activateCategory(id));b.dataset.sport=id;host.append(b);
  }
  for(const b of host.children){
    const on=b.dataset.sport===filters.cat;
    b.classList.toggle("active",on);b.setAttribute("aria-pressed",String(on));
  }
}
function renderCoverage(){
  const d=listing,host=$("sources"),rows=[...d.reports.values()].sort((a,b)=>a.name.localeCompare(b.name));
  host.replaceChildren();
  $("meter").value=d.checked;
  $("progress-text").textContent=d.total===1?"Checking listings…":d.checked+" of "+d.total+" days checked";
  const issues=rows.filter(r=>r.issues).length,notes=[];
  if(d.stopped)notes.push("Stopped after "+d.checked+" of "+d.total+" days. Refresh to try again.");
  if(d.failed.length)notes.push("Couldn’t check "+d.failed.length+" date"+(d.failed.length===1?"":"s")+".");
  if(issues)notes.push("Partial coverage · "+issues+" of "+rows.length+" sources had loading issues.");
  $("coverage").textContent=notes.join(" ");setHidden($("coverage"),!notes.length);
  for(const row of rows){
    const item=label("","source-line");
    item.append(label(row.name),label(row.count+" found"+(row.issues?" · incomplete on "+row.issues+" of "+row.days+" days":"")));
    host.append(item);
  }
  for(const error of d.failed)host.append(label(error,"error-text"));
  const stamp=d.updated?new Intl.DateTimeFormat("en-US",{timeZone:state.timezone,hour:"numeric",minute:"2-digit"}).format(new Date(d.updated)):"";
  host.append(label((stamp?"Last collection at "+stamp+". ":"")+"Counts are before duplicate removal and filtering. Public listings may omit events or channels. Check your subscription and local blackouts.","muted"));
}
function matches(e,words){
  const f=filters,sport=ownSport(e);
  if(f.cat!=="all"&&sport!==f.cat)return false;
  if(f.favorite&&!e.featured)return false;
  if(f.division!=="all"&&!norm(e.league).startsWith(f.division))return false;
  if(f.confirmed&&!confirmedApps(e).length)return false;
  if(!words.length)return true;
  const aliases=[e.categories.includes("wisconsin")?"Wisconsin Badgers":"",
    sport==="nfl"?"NFL pro football":"",
    sport==="nfl"&&/\b(Packers|Green Bay|GB)\b/i.test(e.title)?"Green Bay Packers GB":"",
    sport==="hockey"?"hockey":"",sport==="hockey"&&norm(e.title).includes("canadiens")?"Montréal Canadiens Habs":"",
    sport==="tennis"&&norm(e.title).includes("frenchopen")?"Roland Garros":"",
    sport==="cycling"?"international road race cycling":""];
  const fields=[e.title,e.league,sportName[sport],e.day,dayText(e.day),...aliases,...e.broadcasts,...e.listedServices,...confirmedApps(e)].filter(Boolean).map(norm);
  return words.every(word=>fields.some(x=>x.includes(word)));
}
function empty(parent,title,detail){
  const message=label(title,"empty");if(detail)message.append(label(detail,"","small"));parent.append(message);
}
function inDates(e){return filters.period==="all"||(filters.start<=e.day&&e.day<=filters.end);}
function render(){
  if(!state)return;
  $("saved-total").textContent=state.saved.length||"";
  if(view==="channels"||view==="remote")return;
  const enabled=filters.favorite||filters.confirmed||filters.division!=="all";
  $("filter-toggle").textContent=enabled?"Filters •":"Filters";
  $("filter-toggle").classList.toggle("filtered",enabled);
  const f=filters,live=view==="guide";
  const host=$(live?"event-list":"saved-list");host.replaceChildren();
  renderCategories();
  setHidden($("clear"),!f.query&&!f.favorite&&!f.confirmed&&f.division==="all"&&f.cat==="all");
  if(live){renderMini();if(!listing)return;renderCoverage();}
  const words=f.query.trim().split(/\s+/).map(norm).filter(Boolean);
  const all=live?[...listing.events.values()]:state.saved.filter(inDates);
  const items=all.filter(e=>matches(e,words)).sort((a,b)=>
    (live&&state.clientSettings?.favoritesFirst?Number(b.featured)-Number(a.featured):0)||timeSort(a,b));
  const range=f.period==="all"?"Live & upcoming":f.start===f.end?dayText(f.start):dayText(f.start)+" – "+dayText(f.end);
  $(live?"events-title":"plan-title").textContent=range;
  $(live?"event-count":"saved-count").textContent=items.length+(live?" listed":" saved");
  if(!items.length){
    if(!live&&words.length){
      const next={...newFilters(),query:f.query};
      if(f.period!=="all"&&f.start>=plusDay(next.start,-370)&&f.end<=plusDay(next.start,370)){
        Object.assign(next,{start:f.start,end:f.end,period:f.period});
      }
      empty(host,"No matching saved events","Search the guide to find a game and save it.");
      const when=next.period==="day"?dayText(next.start):"these dates";
      host.append(btn("Search Guide for "+when,"primary more",()=>{guide=next;navigate("guide");}));
      return;
    }
    if(live&&request)empty(host,"Checking listings…","Results appear as each day loads.");
    else if(live&&(listing.failed.length||listing.stopped||[...listing.reports.values()].some(r=>r.issues)))
      empty(host,"No matches in the available listings","Coverage is incomplete. Try Refresh, change the filters or add an event.");
    else if(f.cat==="tennis"&&live)empty(host,"No matching Grand Slam listings","Choose a tournament above or change the dates. Tennis covers only the Australian Open, French Open, Wimbledon and US Open.");
    else if(!live&&!state.saved.length)empty(host,"No live or upcoming events saved","Save a listing in Sports guide or add a future event.");
    else empty(host,"No matching events","Try different filters or dates. If you already know the date, use Add event.");
    if(live&&words.length&&(enabled||f.cat!=="all")){
      host.append(btn("Search all sports without filters","secondary more",()=>{
        const query=f.query;clearFilters();f.query=query;update();
      }));
    }
    return;
  }
  const bySport=live&&f.sort==="sport";
  const groups=new Map(),sportOrder=[...Object.keys(sportName),"other"];
  for(const e of items){
    const group=bySport?ownSport(e):e.day;
    if(!groups.has(group))groups.set(group,[]);
    groups.get(group).push(e);
  }
  const keys=[...groups.keys()];
  if(bySport)keys.sort((a,b)=>sportOrder.indexOf(a)-sportOrder.indexOf(b));
  for(const group of keys){
    const list=groups.get(group);
    const name=bySport?sportName[group]||"Other saved events":dayText(group);
    if(bySport||keys.length>1||f.start!==f.end||f.period==="all"){
      const heading=label(name,"group-title","h3");heading.append(label(String(list.length),"","span"));host.append(heading);
    }
    const startCount=keys.length===1?30:8,limit=expanded.get(group)||startCount;
    for(const e of list.slice(0,limit))host.append(eventCard(e));
    if(list.length>limit)host.append(btn("Show "+Math.min(list.length-limit,30)+" more · "+name,"secondary more",()=>{
      expanded.set(group,limit+30);render();
    }));
  }
}
// Opening a preview in a browser is distinct from controlling the living-room TV.
function applePreview(e) {
  const host=label("","apple-preview");
  host.eventRow=e;
  if(e.playback?.kind==="blocked"){host.textContent="Playback unavailable";return host;}
  const direct=providerLink(e);
  if(direct){
    const a=label(e.providerName+" · Open event page","apple-ready","a");
    a.href=direct;a.target="_blank";a.rel="noopener noreferrer";
    host.append(a);return host;
  }
  if(e.categories.includes("collegeHockey")&&e.broadcasts.some(n=>networkKey(n)==="b1g+")){
    if(state.clientSettings&&!state.clientSettings.providers.includes("B1G+")){host.textContent="B1G+ is off";return host;}
    const display=url=>{
      if(typeof url!=="string"||!/^(?:https:\/\/www\.bigtenplus\.com\/en-int\/livestream\/[a-z0-9-]{1,200}\/[0-9]{1,15})$/.test(url))return false;
      const link=label("B1G+ · Open event page","apple-ready","a");
      link.href=url;link.target="_blank";link.rel="noopener noreferrer";
      host.replaceChildren(link);
      return true;
    };
    if(display(e.bigTenURL))return host;
    const find=btn("Check B1G+ stream","clear-link",async()=>{
      find.disabled=true;
      try{
        const entry=await api("/api/big-ten/resolve","POST",e);
        if(entry.eventID===e.id&&entry.title===e.title&&entry.day===e.day&&
           entry.startUTC===e.startUTC&&entry.league===e.league&&display(entry.bigTenURL)){
          e.bigTenURL=entry.bigTenURL;
          return;
        }
        find.textContent="Stream link pending · Retry";
      }catch{find.textContent="Couldn’t check B1G+ · Retry";}
      finally{find.disabled=false;}
    });
    host.append(find);
    const schedule=label("B1G+ schedule","apple-ready","a");
    schedule.target="_blank";schedule.rel="noopener noreferrer";
    schedule.href="https://www.bigtenplus.com/en-int/schedule";
    host.append(document.createTextNode(" · "),schedule);
    return host;
  }
  function show(url) {
    if(typeof url!=="string"||!/^https:\/\/tv\.apple\.com\/us\/sporting-event\/[a-zA-Z0-9._~-]{1,240}\/umc\.cse\.[a-z0-9]{10,64}$/.test(url))return false;
    const a=label("Apple TV · Preview event","apple-ready","a");
    a.target="_blank";a.rel="noopener noreferrer";a.href=url;
    a.setAttribute("aria-label","Preview "+e.title+" on Apple TV in a new tab");
    host.replaceChildren(a);
    return true;
  }
  const cached=state.clientSettings?null:state.saved.find(x=>x.id===e.id&&x.day===e.day&&x.title===e.title&&x.startUTC===e.startUTC);
  if(show(cached?.appleTVURL||e.appleTVURL))return host;
  const check=btn("Check Apple TV link","clear-link",async()=>{
    check.disabled=true; check.textContent="Checking Apple TV…";
    try {
      const result=await api("/api/apple/resolve","POST",e);
      if(result.eventID===e.id&&result.title===e.title&&result.day===e.day&&result.status==="ready"&&show(result.appleTVURL)){
        e.appleTVURL=result.appleTVURL;
        return;
      }
      check.textContent=result.status==="details"?"Awaiting event details":"No verified Apple link · Retry";
    }catch{check.textContent="Couldn’t check Apple · Retry";}
    finally{check.disabled=false;}
  });
  if(["missing","unavailable","details"].includes(e.appleStatus)&&state.linkScan?.active&&
     e.day>=state.linkScan.start&&e.day<=state.linkScan.end)check.textContent="Link pending · Check now";
  check.setAttribute("aria-label","Check Apple TV link for "+e.title);
  host.append(check);
  return host;
}

$("apple-form").addEventListener("submit",async ev=>{
  ev.preventDefault();
  const box=$("apple-input"),result=$("apple-result"),add=$("apple-add");
  const url=box.value.trim().split(/[?#]/)[0];
  add.disabled=true;result.textContent="Checking Apple’s event…";
  try {
    const event=await api("/api/apple/import","POST",{url});
    result.textContent=event.title+" · "+event.day+" added. KeithSPN will look for related listings automatically.";
    box.value="";
    await syncState();
  }catch(error){if(state)result.textContent=error.message;}
  finally{add.disabled=false;}
});

function eventCard(e){
  const card=label("","event"+(e.featured?" featured":""));
  const time=label("","time-col");time.append(label(localTime(e),"event-time"),label(dayText(e.day),"event-day"));
  if(e.timeKind==="broadcast")time.append(label("Broadcast start","event-day"));
  else if(e.timeKind==="raceDate")time.append(label("Race date","event-day"));
  const info=label("","event-info");info.append(label(e.title,"event-name"));
  const league=label("","event-league");league.append(label(e.league,"league","span"));
  if(e.featured)league.append(label(e.categories.includes("wisconsin")?"★ Wisconsin Badgers":ownSport(e)==="hockey"&&norm(e.title).includes("canadiens")?"★ Montréal Canadiens":"★ Favorite","favorite-label","span"));
  if(e.status&&e.status!=="Scheduled")league.append(label("· "+e.status,"league","span"));
  info.append(league);
  const broadcasts=label("","broadcast");
  broadcasts.append(label(e.broadcasts.length?"TV / stream:":"TV / stream: not listed","","span"));
  e.broadcasts.forEach(n=>broadcasts.append(label(n,"channel-pill","span")));
  info.append(broadcasts);
  if(e.timeKind==="tournamentDate")info.append(label("Venue calendar date. Exact start times and TV coverage may follow.","unverified"));
  const available=confirmedApps(e);
  if(available.length)info.append(label("Your services: "+available.join(" · "),"available"));
  else if(e.listedServices.length)info.append(label("Listed app: "+e.listedServices.join(" · ")+" — check subscription","unverified"));
  else if(e.timeKind!=="tournamentDate")info.append(label("Access not yet confirmed","unverified"));
  if(!e.startUTC&&e.timeKind==="raceDate")info.append(label(e.listedServices.length?"U.S. service listed. Broadcast time pending.":"Race calendar date. U.S. coverage and time pending.","unverified"));
  const source=label("","event-source");source.append(label(e.sourceName+" · ","","span"));
  if(e.sourceURL&&e.sourceURL.startsWith("https://")){
    const a=label("Source","","a");a.href=e.sourceURL;a.target="_blank";a.rel="noopener noreferrer";source.append(a);
  }else source.textContent=e.sourceName;
  info.append(source);
  if(state.appleLookupVersion)info.append(applePreview(e));
  const saved=isSaved(e.id);
  const button=btn(saved?"✓ Saved":"+ Save","event-action secondary"+(saved?" saved":""),()=>toggleSave(e));
  button.setAttribute("aria-label",(saved?"Remove ":"Save ")+e.title);
  button.disabled=working.has(e.id);
  const actions=label("","event-actions");
  actions.append(button,TV.watch(e,available));
  card.append(time,info,actions);return card;
}
async function toggleSave(e){
  if(working.has(e.id))return;
  syncID++;working.add(e.id);render();
  try{
    const removing=isSaved(e.id);
    state=removing?await api("/api/saved?id="+encodeURIComponent(e.id),"DELETE"):await api("/api/saved","POST",e);
    const visible=state.saved.some(game=>game.id===e.id);
    setNotice(removing?"Removed from the shared schedule.":visible?"Saved to My schedule.":
      "Saved. My schedule only shows live and upcoming events.",true);
  }catch(err){setNotice(err.message);}
  finally{working.delete(e.id);render();}
}

function renderMini(){
  const host=$("mini-schedule");host.replaceChildren();
  const items=state.saved.filter(inDates).sort(timeSort);
  $("day-count").textContent=items.length;
  $("mini-label").textContent=filters.start===filters.end?"Saved for this day":"Saved for these dates";
  if(!items.length){host.append(label("Save any event to build your schedule.","muted"));return;}
  for(const e of items.slice(0,6)){
    const row=label("","mini-event");
    const title=label(e.title,"mini-title");title.append(label((filters.start===filters.end?"":dayText(e.day)+" · ")+(e.broadcasts.join(" · ")||"Channel TBD"),"","small"));
    const remove=btn("×","mini-remove",()=>toggleSave(e));remove.setAttribute("aria-label","Remove "+e.title);
    row.append(label(localTime(e),"mini-time"),title,remove);host.append(row);
  }
  if(items.length>6)host.append(label("+"+(items.length-6)+" more in My schedule","muted"));
}
function providerLink(e){
  const patterns={
    ESPN:/^https:\/\/www\.espn\.com\/watch\/player\/_\/id\/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/,
    Peacock:/^https:\/\/www\.peacocktv\.com\/watch\/playback\/event\/[a-zA-Z0-9_-]{6,96}(?:\/[a-zA-Z0-9_-]{6,96})?$/,
    FloBikes:/^https:\/\/www\.flobikes\.com\/live\/[0-9]{3,15}$/,
    NBC:/^https:\/\/www\.nbc\.com\/watch\/(?:golf|cycling|tennis|college-hockey|college-basketball)\/[a-z0-9-]{1,180}\/[0-9]{4,16}$/,
    "B1G+":/^https:\/\/www\.bigtenplus\.com\/en-int\/livestream\/[a-z0-9-]{1,200}\/[0-9]{1,15}$/
  };
  return Object.hasOwn(patterns,e.providerName)&&typeof e.providerURL==="string"&&
    patterns[e.providerName].test(e.providerURL)?e.providerURL:null;
}
function renderScan(s){
  setHidden($("link-panel"),!s?.sports);
  if(!s?.sports)return;
  const fmt=n=>n.toLocaleString("en-US");
  $("scan-state").textContent=s.active?"Running":"Paused";
  $("scan-range").textContent=dayText(s.start)+" – "+dayText(s.end)+" · "+s.scanned+" of "+s.days+" dates scanned";
  const rows=$("scan-sports");rows.replaceChildren();
  let total=0,ready=0,checked=0;
  for(const [key,v] of Object.entries(s.sports)){
    const row=label("","","tr");
    row.append(label(key==="tennis"?"Grand Slam tennis":sportName[key]||key,"","td"),
      label(fmt(v.checked)+" / "+fmt(v.total),"","td"),label(fmt(v.ready),"","td"));
    rows.append(row);total+=v.total;ready+=v.ready;checked+=v.checked;
  }
  $("link-ready").textContent=fmt(ready);
  $("link-retry").textContent=fmt(checked-ready);
  $("link-wait").textContent=fmt(total-checked);
  const when=s.lastFeed?new Intl.DateTimeFormat("en-US",{timeZone:state.timezone,month:"short",day:"numeric",hour:"numeric",minute:"2-digit"}).format(new Date(s.lastFeed*1000)):"";
  $("scan-progress").textContent=(when?"Last schedule check "+when:"Reading schedules…")+
    (s.partial?" · Some sources need another check on "+s.partial+(s.partial===1?" date.":" dates."):"");
}
let refreshingLinks=false;
async function refreshLinks(){
  if(!state?.linkScan||refreshingLinks||!["channels","guide"].includes(view)||!navigator.onLine)return;
  const shown=view==="guide"?listing:null;
  if(shown&&request)return;
  refreshingLinks=true;
  try{
    const data=await api("/api/link-scan"+(shown?"?from="+shown.start+"&to="+shown.end:""));
    if(!state)return;
    if((data.revision||0)!==(state.clientSettings?.revision||0)){await syncState();return;}
    state.linkScan=data;
    if(view==="channels")renderScan(data);
    if(!shown||listing!==shown||view!=="guide"||!data.links)return;
    const changed=new Set();
    for(const row of data.links){
      const e=shown.events.get(row.id);
      if(!e||e.title!==row.title||e.league!==row.league||e.startUTC!==row.startUTC||
         e.timeKind!==row.timeKind||e.day!==row.day||ownSport(e)!==row.sport)continue;
      if(row.provider){
        if(e.providerURL===row.url||!providerLink({providerName:row.provider,providerURL:row.url}))continue;
        e.providerName=row.provider;e.providerURL=row.url;
      }else{
        if(e.appleTVURL===row.url)continue;
        delete e.providerName;delete e.providerURL;
        e.appleTVURL=row.url;e.appleStatus="ready";
      }
      changed.add(e);
    }
    if(changed.size)for(const el of document.querySelectorAll("#event-list .apple-preview")){
      if(changed.has(el.eventRow)&&!el.querySelector("button:disabled"))el.replaceWith(applePreview(el.eventRow));
    }
  }catch{
    if(state&&view==="channels")$("scan-state").textContent="Reconnecting…";
  }finally{refreshingLinks=false;}
}
function playbackSetting(){
  const enabled=state.allowDirectvSelect===true;
  $("allow-select").textContent=enabled?"Pause DIRECTV Auto-Select":"Allow DIRECTV Auto-Select";
  $("select-status").textContent=enabled?
    "Allowed for this household. Each iPhone still needs Auto-Select enabled in KeithSPN Test.":
    "Paused for this household. You can open game pages and select a provider yourself.";
}
$("allow-select").addEventListener("click",async()=>{
  const allowed=state.allowDirectvSelect!==true;
  if(allowed&&!window.confirm("Have you removed or offloaded Sling and checked that DIRECTV is highlighted on each Apple TV? Auto-Select presses the highlighted button and cannot see which app it opens."))return;
  const button=$("allow-select");button.disabled=true;
  try{
    const result=await api("/api/auto-select","PUT",{allowed});
    state.allowDirectvSelect=result.allowed;
    playbackSetting();
  }catch(err){$("select-status").textContent=err.message;}
  finally{button.disabled=false;}
});
function renderChannels(){
  renderScan(state.linkScan);
  playbackSetting();
  const host=$("channel-table");host.replaceChildren();
  const managed=!!state.clientSettings;
  $("managed").textContent=managed?" · Version "+state.clientSettings.revision+" · Manage channel access and playback in Admin.":"";
  for(const element of [$("save-channels"),$("allow-select"),$("add-channel").closest(".actions")])setHidden(element,managed);
  const all=[...new Set([...state.channelSuggestions,...Object.keys(channelDraft),...extraChannels])];
  const services=[...new Set([...state.services,...Object.values(channelDraft).flat()])];
  all.forEach(name=>{
    const row=label("","channel-row");row.append(label(name,"channel-name"));
    const wrap=label("","options");
    services.forEach(service=>{
      const input=document.createElement("input");input.type="checkbox";input.disabled=managed;input.checked=(channelDraft[name]||[]).includes(service);
      const text=label(service,"","label");text.prepend(input);
      input.addEventListener("change",()=>{
        const set=new Set(channelDraft[name]||[]);input.checked?set.add(service):set.delete(service);
        channelDraft[name]=[...set];
      });wrap.append(text);
    });
    const other=btn("+ Other app","secondary",()=>{
      const nameOfApp=window.prompt("Name of the other streaming app on your Apple TV");
      if(nameOfApp&&TV.blocked(nameOfApp)){setNotice("Sling is excluded from game buttons.");return;}
      if(nameOfApp?.trim()){channelDraft[name]=[...new Set([...(channelDraft[name]||[]),nameOfApp.trim().slice(0,80)])];renderChannels();}
    });
    wrap.append(other);row.append(wrap);host.append(row);
  });
}
$("login-form").addEventListener("submit",e=>{e.preventDefault();$("login-error").textContent="";login($("access").value.trim());});
$("logout").addEventListener("click",signOut);
document.querySelectorAll("[data-view]").forEach(b=>b.addEventListener("click",()=>navigate(b.dataset.view)));
$("open-plan").addEventListener("click",()=>navigate("saved"));
$("refresh").addEventListener("click",()=>view==="guide"?fetchGuide(true):syncState());

$("day").addEventListener("change",()=>{if(filters.period!=="range"&&$("day").value)dates($("day").value,filters.period);});
$("dates").addEventListener("submit",e=>{e.preventDefault();dates($("day").value,filters.period,$("through").value);});
for(const [id,step] of [["prev",-1],["next",1]])$(id).addEventListener("click",()=>{
  dates(plusDay(filters.start,step*(filters.period==="week"?7:1)),filters.period);
});
$("today").addEventListener("click",()=>dates(formatDay(),filters.period));
for(const b of document.querySelectorAll("[data-period]"))b.addEventListener("click",()=>{
  const mode=b.dataset.period;
  if(mode==="range"){filters.period="range";controls();$("day").focus();}
  else dates(filters.start,mode);
});
$("tour-jump").addEventListener("change",e=>{
  const t=state.tournaments.find(t=>t.start===e.target.value&&((t.tour==="tennis")===(filters.cat==="tennis")));
  if(t){clearFilters(filters.cat);dates(t.start,"range",t.end);}
});
function filterChanged(){
  Object.assign(filters,{query:$("search").value,sort:$("sort").value,division:$("division").value,
    favorite:$("favorites-only").checked,confirmed:$("confirmed").checked});
  expanded.clear();render();
}
$("search").addEventListener("input",filterChanged);
for(const id of ["confirmed","favorites-only","sort","division"])$(id).addEventListener("change",filterChanged);
$("clear").addEventListener("click",()=>{clearFilters();update();});
$("stop").addEventListener("click",()=>{listing.stopped=true;cancel();render();});
$("add-channel").addEventListener("click",()=>{
  const name=$("new-channel").value.trim().slice(0,100);if(!name)return;extraChannels.add(name);$("new-channel").value="";renderChannels();
});
$("save-channels").addEventListener("click",async()=>{
  try{state=await api("/api/channels","PUT",channelDraft);setNotice("Channel access saved to the shared profile.",true);render();}
  catch(err){setNotice(err.message);}
});

function manualKind(){
  const tennis=$("manual-category").value==="tennis";
  setHidden($("slam-select"),!tennis);
  $("manual-title").required=!tennis;
  $("manual-title").maxLength=tennis?215:240;
  $("manual-title").placeholder=tennis?"e.g. Women’s final":"e.g. Wisconsin vs. Michigan";
  $("manual-name").textContent=tennis?"Match or round (optional)":"Event name";
}
$("manual-category").addEventListener("change",manualKind);
$("manual").addEventListener("click",()=>{
  $("event-form").reset();setHidden($("manual-error"),true);
  if($("manual-category").selectedOptions[0]?.disabled)$("manual-category").value=[...$("manual-category").options].find(o=>!o.disabled)?.value||"";
  const f=filters,when=f.period==="all"?formatDay():f.start;
  $("manual-day").value=when;
  if(f.cat!=="all")$("manual-category").value=f.cat+(["collegeBasketball","collegeHockey"].includes(f.cat)?(f.division==="women"?"-women":"-men"):"");
  const tournament=state.tournaments.find(t=>t.tour==="tennis"&&t.start<=when&&t.end>=when);
  if(tournament)$("manual-slam").value=tournament.name;
  manualKind();$("event-dialog").showModal();
});
$("close-dialog").addEventListener("click",()=>$("event-dialog").close());
function zonedTimestamp(dateString,timeString,zone){
  if(!timeString)return null;
  const local=dateString+"T"+timeString+":00";const target=Date.parse(local+"Z");
  let guess=target;
  const fmt=new Intl.DateTimeFormat("en-US",{timeZone:zone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
  for(let i=0;i<3;i++){
    const p=Object.fromEntries(fmt.formatToParts(new Date(guess)).map(x=>[x.type,x.value]));
    const projected=Date.parse(p.year+"-"+p.month+"-"+p.day+"T"+p.hour+":"+p.minute+":"+p.second+"Z");
    guess+=target-projected;
  }
  return new Date(guess).toISOString();
}

$("event-form").addEventListener("submit",async e=>{
  e.preventDefault();
  const [sport]=$("manual-category").value.split("-"),when=$("manual-day").value,network=$("manual-network").value.trim();
  $("manual-submit").disabled=true;
  try{
    const start=zonedTimestamp(when,$("manual-time").value,state.timezone);
    const detail=$("manual-title").value.trim();
    const title=sport==="tennis"?[$("manual-slam").value,detail].filter(Boolean).join(" · "):detail;
    if(!title)throw Error("Enter a name for this event.");
    const event={id:"manual:"+crypto.randomUUID(),title,league:$("manual-category").selectedOptions[0].text,
      categories:[sport],day:when,startUTC:start,timeKind:start?"start":"unknown",broadcasts:network?[network]:[],listedServices:[],
      sourceName:"Personal entry",sourceURL:"",status:"Saved",featured:$("manual-star").checked};
    syncID++;state=await api("/api/saved","POST",event);$("event-dialog").close();
    saved={...newFilters("all"),sort:"date"};navigate("saved");
    setNotice("Saved to My schedule for "+dayText(when)+".",true);
  }catch(err){$("manual-error").textContent=err.message;setHidden($("manual-error"),false);}
  finally{$("manual-submit").disabled=false;}
});
window.setInterval(()=>{
  if(state&&document.visibilityState==="visible"&&!document.querySelector("dialog[open]"))refreshLinks();
  if(state&&view==="saved"&&document.visibilityState==="visible"&&navigator.onLine&&!document.querySelector("dialog[open]"))syncState();
},60000);
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible"&&state){if(view!=="channels")syncState();refreshLinks();}});
$("filter-toggle").addEventListener("click",()=>{
  const on=$("finder").classList.toggle("filter-open");
  $("filter-toggle").setAttribute("aria-expanded",String(on));
});
for(const b of document.querySelectorAll("[data-close]"))b.addEventListener("click",()=>b.closest("dialog").close());
for(const b of document.querySelectorAll(".install")){
  setHidden(b,standalone);
  b.addEventListener("click",()=>$("install-dialog").showModal());
}
document.addEventListener("tv-settings",render);
TV.init();
setHidden($("remember-row"),!secure);
if("serviceWorker" in navigator&&window.isSecureContext){
  navigator.serviceWorker.register("/sw.js",{scope:"/",updateViaCache:"none"}).catch(()=>{
    $("offline-text").textContent="Offline startup is unavailable. Your guide still works while online.";
    setHidden($("offline"),false);
  });
}
function connectionChange(){
  if(!navigator.onLine)$("offline-text").textContent="You’re offline. Reconnect for listings and changes to your schedule.";
  setHidden($("offline"),navigator.onLine);
  if(!navigator.onLine)return;
  if(state){
    if(view==="guide"&&(!listing||listing.stopped||listing.failed.length))fetchGuide();
    else if(view!=="channels")syncState();
  }else if(secure||key)login(key,true);
}
$("retry").addEventListener("click",()=>location.reload());
window.addEventListener("online",connectionChange);
window.addEventListener("offline",connectionChange);
window.addEventListener("hashchange",()=>{
  const page=location.hash.slice(1);
  if(state&&["guide","remote","saved","channels"].includes(page))navigate(page);
});
connectionChange();
