"use strict";
// Device-local shortcut names require a separate, explicit verification on each phone.
// Never use a provider-supplied string as the destination of a shortcut link.
const TV=(()=>{
  const slot="keithspn-tv-v1";
  const services=[
    ["sling","Sling","Sling","orange"],["directv","DIRECTV","DIRECTV","blue"],
    ["espn","ESPN","ESPN","red"],["peacock","Peacock","Peacock","purple"],
    ["netflix","Netflix","Netflix","red"]
  ];
  const controls=[
    ["wake","Wake TV","Wake","green","Wake Apple TV"],
    ["remote","TV Remote","Remote","blue","Show Remote Control"],
    ["pause","Play / Pause","Play Pause","purple","Play/Pause Apple TV"],
    ["sleep","Sleep TV","Sleep","gray","Sleep Apple TV"]
  ];
  const key=v=>String(v||"").toLowerCase().replace(/[^a-z0-9+]/g,"");
  const defaults=[...services,...controls].map(([id,name,suffix,color,action])=>({
    id,name,color,action:action||"Open App on Apple TV",control:!!action,shortcut:"Dad TV - "+suffix,tested:false
  }));
  let entries=[],editing=false,configured=false;
  const root=id=>document.getElementById(id);
  function elem(tag,text,cls){
    const node=document.createElement(tag);
    if(text)node.textContent=text;
    if(cls)node.className=cls;
    return node;
  }
  function button(text,cls,fn){
    const node=elem("button",text,cls);node.type="button";node.addEventListener("click",fn);return node;
  }
  function validName(value){return typeof value==="string"&&!!value.trim()&&value.trim().length<=80&&!/[\x00-\x1f]/.test(value);}
  function read(){
    let data;
    try{data=JSON.parse(localStorage.getItem(slot));}catch{}
    if(!Array.isArray(data))data=[];
    const usable=data.filter(x=>x&&validName(x.shortcut)&&validName(x.name));
    entries=defaults.map(d=>{
      const old=usable.find(x=>x.id===d.id)||(!d.control&&usable.find(x=>
        /^extra-[a-f0-9-]+$/.test(x.id)&&key(x.name)===key(d.name)));
      return old?{...d,shortcut:old.shortcut,tested:old.tested===true}:{...d};
    });
    for(const item of usable){
      if(/^extra-[a-f0-9-]+$/.test(item.id)&&!entries.some(e=>e.id===item.id||key(e.name)===key(item.name)))
        entries.push({id:item.id,name:item.name,color:"gray",action:"Open App on Apple TV",control:false,
          shortcut:item.shortcut,tested:item.tested===true});
    }
  }
  function save(newEntries){
    try{
      localStorage.setItem(slot,JSON.stringify(newEntries.map(({id,name,shortcut,tested})=>({id,name,shortcut,tested}))));
    }catch{return false;}
    editing=false;read();render();return true;
  }
  function modal(title){
    const body=root("tv-body"),dialog=root("tv-dialog");
    root("tv-title").textContent=title;body.replaceChildren();
    if(!dialog.open)dialog.showModal();
    dialog.scrollTop=0;
    return body;
  }
  function shortcutURL(name){
    if(!validName(name))return "";
    return "shortcuts://run-shortcut?name="+encodeURIComponent(name.trim());
  }
  function launch(text,cls,record,report){
    const a=elem("a",text,cls);a.href=shortcutURL(record.shortcut);
    a.addEventListener("click",event=>{
      if(record.id==="sleep"&&!window.confirm("Put the Apple TV to sleep?")){event.preventDefault();return;}
      const message="If asked, tap Open. If nothing happens, try “"+record.shortcut+"” in Shortcuts, then check the name in Remote → Edit buttons.";
      if(report)report.textContent=message;
      else if(!root("tv-dialog").open&&root("remote").classList.contains("hidden")){
        const status=root("notice");
        status.textContent=message;status.classList.remove("ok","hidden");
      }
    });
    return a;
  }
  function steps(body,entry){
    const list=elem("ol","","steps");
    const instructions=[
      "Connect the iPhone and Apple TV to the same Wi-Fi. In Control Center, choose Apple TV Remote and pair with your TV.",
      "Open Shortcuts on this iPhone and tap +. Search for “"+entry.action+"”.",
      entry.control?"Select your Apple TV in that action.":"Select your Apple TV and choose "+entry.name+" from the apps installed on it.",
      "Name the shortcut exactly as shown below. Run it in Shortcuts, then come back here to test.",
    ];
    for(const line of instructions)list.append(elem("li",line));
    body.append(list);
  }
  function edit(entry,isNew=false,otherOptions=null){
    const body=modal(isNew?"Add streaming app":entry.name+" setup");
    const name=elem("input"),shortcut=elem("input");
    for(const field of [name,shortcut]){field.type="text";field.maxLength=80;field.autocomplete="off";field.spellcheck=false;}
    name.value=entry.name;name.placeholder="Streaming app name";
    shortcut.value=entry.shortcut;
    function field(title,input){
      const l=elem("label",title,"tv-input");l.append(input);body.append(l);
    }
    if(isNew)field("Streaming app",name);
    if(!isNew){
      body.append(elem("p","Already made the shortcut? Enter its exact name from Apple Shortcuts on this iPhone, then tap Test shortcut.","tv-hint"));
      const instructions=elem("details","","tv-fallback");
      instructions.append(elem("summary","How to create the shortcut"));
      steps(instructions,entry);
      body.append(instructions);
    }
    else body.append(elem("p","Create an Open App on Apple TV shortcut for this streaming service on your iPhone.","muted"));
    field("Exact shortcut name",shortcut);
    const testMessage=elem("p","","tv-message");testMessage.setAttribute("role","status");
    const test=elem("a","Test shortcut","primary tv-link");
    if(validName(entry.shortcut))test.href=shortcutURL(entry.shortcut);
    const copy=button("Copy name","secondary",async()=>{
      try{await navigator.clipboard.writeText(shortcut.value.trim());copy.textContent="Copied";}
      catch{shortcut.select();testMessage.textContent="Select Copy from the menu.";}
    });
    const buttons=elem("div","","tv-pair");buttons.append(copy,test);
    const verify=elem("input");verify.type="checkbox";verify.checked=entry.tested;
    const line=elem("label","","tv-verify");line.append(verify,elem("span","I verified this works on my Apple TV."));
    function updateLabel(){
      submit.textContent=verify.checked?"Save & enable":entry.tested?"Disable button":"Save name only";
      error.textContent="";
    }
    function changed(){
      verify.checked=false;copy.textContent="Copy name";testMessage.textContent="";updateLabel();
      const url=shortcutURL(shortcut.value);
      if(url)test.href=url;else test.removeAttribute("href");
    }
    shortcut.addEventListener("input",changed);
    name.addEventListener("input",()=>{if(!shortcut.dataset.custom)shortcut.value="Dad TV - "+name.value.trim();changed();});
    shortcut.addEventListener("input",()=>{shortcut.dataset.custom="1";});
    test.addEventListener("click",event=>{
      if(!validName(shortcut.value)){event.preventDefault();testMessage.textContent="Enter a shortcut name first.";return;}
      if(entry.id==="sleep"&&!confirm("Put the Apple TV to sleep?")){event.preventDefault();return;}
      testMessage.textContent="If the test worked, check the box below and tap Save & enable. If nothing opened, check the shortcut name and run it in Shortcuts.";
    });
    const error=elem("p","","error-text");error.setAttribute("role","alert");
    const submit=button("","primary full",()=>{
      const next={...entry,shortcut:shortcut.value.trim(),name:name.value.trim(),tested:verify.checked};
      if(!validName(next.name)||!key(next.name)||!validName(next.shortcut)){error.textContent="Enter the app and shortcut names, up to 80 characters each.";return;}
      if(entries.some(x=>x.id!==next.id&&key(x.name)===key(next.name))){error.textContent="That button already exists. Edit it in Remote.";return;}
      if(!save(isNew?[...entries,next]:entries.map(e=>e.id===next.id?next:e))){error.textContent="Allow website storage to save shortcuts on this phone.";return;}
      root("tv-dialog").close();
      const status=root("notice");
      status.textContent=next.tested?next.name+" is enabled on this device.":
        next.name+" is not enabled. Test the shortcut, check the verification box and tap Save & enable.";
      status.classList.toggle("ok",next.tested);status.classList.remove("hidden");
    });
    updateLabel();verify.addEventListener("change",updateLabel);
    body.append(buttons,testMessage,line,error,submit);
    if(otherOptions)body.append(button("Other TV options","clear-link",otherOptions));
    if(entry.id.startsWith("extra-")&&!isNew)body.append(button("Remove button","clear-link",()=>{
      if(!confirm("Remove this button from KeithSPN? Your shortcut will stay in Shortcuts."))return;
      if(save(entries.filter(x=>x.id!==entry.id)))root("tv-dialog").close();
    }));
    const detail=elem("details","","tv-fallback");
    detail.append(elem("summary","If the test doesn’t open Shortcuts"),
      elem("p","Verify the exact name in Shortcuts. You can also open the shortcut’s details and choose Add to Home Screen to launch it next to KeithSPN.","muted"));
    body.append(detail);
  }
  function tile(e){
    const editingTile=editing||!e.tested;
    const node=editingTile?button("","",()=>edit(e)):launch("","",e,root("tv-feedback"));
    node.className="tv-tile tone-"+e.color;
    const top=elem("span","","tile-top");top.append(elem("i","","tv-lamp"),elem("span",editingTile?(editing?"Edit":"Set up"):(e.control?"Run":"Open on TV")));
    node.append(top,elem("strong",e.name),elem("span",editingTile?"+":"↗","tile-arrow"));
    node.setAttribute("aria-label",e.name+" · "+top.textContent);
    return node;
  }
  function render(){
    const grid=root("tv-services"),controlsGrid=root("tv-controls");
    grid.replaceChildren();controlsGrid.replaceChildren();
    for(const item of entries)(item.control?controlsGrid:grid).append(tile(item));
    grid.append(button("+ Add app","tv-tile add-app",()=>edit({id:"extra-"+crypto.randomUUID(),name:"",shortcut:"",tested:false},true)));
    root("tv-setup").classList.toggle("hidden",entries.some(x=>x.tested&&!x.control));
    root("edit-tv").textContent=editing?"Done editing":"Edit buttons";
    root("tv-feedback").textContent="";
    if(configured)document.dispatchEvent(new Event("tv-settings"));
  }
  function options(event,confirmed){
    const body=modal("Watch on Apple TV");
    body.append(elem("strong",event.title,"tv-event"),elem("p",event.broadcasts.join(" · ")||"Channel not listed","muted"));
    const feedback=elem("p","","tv-message");feedback.setAttribute("role","status");
    const apps=entries.filter(x=>!x.control),verified=apps.filter(x=>x.tested);
    const match=x=>confirmed.some(n=>key(n)===key(x.name));
    const listed=x=>(event.listedServices||[]).some(n=>key(n)===key(x.name));
    const priority=x=>2*Number(match(x))+Number(listed(x));
    if(verified.length){
      body.append(elem("p","Launch an app, then select the game on the TV.","tv-hint"));
      for(const e of verified.sort((a,b)=>priority(b)-priority(a))){
        const a=launch("Open "+e.name,"tv-link secondary",e,feedback);
        a.append(elem("small",match(e)?"Confirmed channel":"Check access",""));
        body.append(a);
      }
    }else body.append(elem("p","Set up a streaming shortcut on this iPhone first.","tv-hint"));
    body.append(feedback);
    const pending=apps.filter(x=>!x.tested).sort((a,b)=>priority(b)-priority(a));
    if(pending.length){
      const list=elem("details","","tv-fallback");list.open=!verified.length||pending.some(priority);
      list.append(elem("summary","Set up an app"));
      for(const e of pending)list.append(button("Set up "+e.name,"tv-link secondary",()=>edit(e)));
      body.append(list);
    }
    body.append(button("Open Remote","clear-link",()=>{root("tv-dialog").close();root("go-remote").click();}));
  }
  function watch(event,confirmed){
    const matches=entries.filter(e=>!e.control&&e.tested&&confirmed.some(n=>key(n)===key(e.name)));
    // A Netflix listing already identifies the app. Keep subscription filters
    // independent, and only launch a locally verified shortcut on a user tap.
    const services=event.listedServices||[];
    const directNetflix=services.length===1?key(services[0])==="netflix":
      !services.length&&event.broadcasts?.length===1&&key(event.broadcasts[0])==="netflix";
    if(!matches.length&&directNetflix&&confirmed.every(n=>key(n)==="netflix")){
      const netflix=entries.find(e=>e.id==="netflix");
      if(!netflix.tested)return button("Set up Netflix","watch secondary",()=>edit(netflix,false,()=>options(event,confirmed)));
      matches.push(netflix);
    }
    if(matches.length===1){
      const a=launch("Open "+matches[0].name,"watch primary",matches[0]);
      a.setAttribute("aria-label","Open "+matches[0].name+" on Apple TV for "+event.title);return a;
    }
    return button("TV options","watch secondary",()=>options(event,confirmed));
  }
  function init(){
    read();render();configured=true;
    root("edit-tv").addEventListener("click",()=>{editing=!editing;render();});
    const help=()=>{
      const body=modal("Apple TV setup");
      body.append(elem("p","Choose an app to set up on your iPhone. Each button runs a shortcut you create in Apple Shortcuts.","tv-hint"));
      for(const e of entries.filter(x=>!x.control))body.append(button(e.name+" · "+e.shortcut,"secondary tv-link",()=>edit(e)));
      body.append(elem("p","Netflix listings use your verified Netflix shortcut. For regular TV channels, choose a provider in Channels. Shortcuts are saved in this copy of KeithSPN.","muted"));
    };
    root("setup-tv").addEventListener("click",help);root("help-tv").addEventListener("click",help);
  }
  return {init,watch,shortcutURL};
})();
