// Run with node --test tests/test_tv.cjs. No Apple TV or packages required.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../static/tv.js"), "utf8");

function watchWith(settings, roots={}) {
  // Collect only the menu elements and navigation targets. Never run a shortcut.
  const node = tag => ({
    tag, children:[], classList:{toggle(){}},
    append(...children){this.children.push(...children);},
    addEventListener(type,fn){this[type]=fn;},
    replaceChildren(){this.children=[];}, showModal(){this.open=true;},
    setAttribute(name,value){this[name]=value;},
  });
  const context = {
    document:{createElement:node, getElementById:id=>roots[id]??=node(id)},
    localStorage:{getItem:()=>JSON.stringify(settings)},
  };
  return vm.runInNewContext(source+"\nTV.init(); TV.watch;", context);
}
const game = {title:"Packers at Bears", broadcasts:["Netflix"], listedServices:["Netflix"]};
const netflix = {id:"netflix", name:"Netflix", shortcut:"Our TV & Netflix #1", tested:true};
const sling = {id:"sling", name:"Sling", shortcut:"Dad TV - Sling", tested:true};
const directv = {id:"directv",name:"DIRECTV",shortcut:"Dad TV - DIRECTV",tested:true};
const rams = {title:"Rams at Seahawks",broadcasts:["Fox"],listedServices:[]};

test("two enabled shortcuts still give each NFL game only its own service", () => {
  const watch=watchWith([netflix,directv]);
  const link=watch(rams,["DIRECTV"]);
  assert.equal(link.textContent,"Open DIRECTV");
  assert.equal(link.href,"shortcuts://run-shortcut?name=Dad%20TV%20-%20DIRECTV");
  assert.equal(watch(game,[]).textContent,"Open Netflix");
  assert.equal(watchWith([netflix])(rams,["DIRECTV"]).textContent,"Set up DIRECTV");
});
test("filter both launch and setup buttons, including when no provider is known", () => {
  const roots={},watch=watchWith([netflix,directv],roots);
  function options(event,channels){
    const button=watch(event,channels);
    assert.equal(button.textContent,"TV options");
    button.click();
    return roots["tv-body"].children.filter(e=>e.className?.includes("tv-link")).map(e=>e.textContent);
  }
  assert.equal(watch(rams,["DIRECTV","Sling","Direct TV"]).textContent,"Open DIRECTV");
  assert.deepEqual(options(rams,[]),[]);
  assert.deepEqual(options({...rams,listedServices:["Peacock"]},["DIRECTV"]),["Open DIRECTV","Set up Peacock"]);
  assert.deepEqual(options({...rams,broadcasts:[]},[]),[]);
});

test("Netflix works without a channel mapping and uses only the saved local name", () => {
  const watch = watchWith([netflix]);
  for (const listing of [game, {...game, listedServices:[]}, {...game, broadcasts:[]}]) {
    const link = watch({...listing, shortcut:"Ignored"}, []);
    assert.equal(link.textContent, "Open Netflix");
    assert.equal(link.href, "shortcuts://run-shortcut?name=Our%20TV%20%26%20Netflix%20%231");
  }
});
test("an unverified Netflix shortcut offers setup without launching", () => {
  for (const settings of [[], [{...netflix, tested:false}]]) {
    const setup = watchWith(settings)(game, []);
    assert.equal(setup.textContent, "Set up Netflix");
    assert.equal(setup.href, undefined);
  }
});
test("never launch Sling for a game, even with old shortcuts or channel mappings", () => {
  const watch = watchWith([netflix,sling]);
  assert.equal(watch(game, ["Sling"]).textContent, "Open Netflix");
  assert.equal(watch(game, ["Sling","Netflix"]).textContent, "Open Netflix");
  assert.equal(watch({...game,listedServices:["Netflix","Sling"]}, []).textContent, "Open Netflix");
  for(const name of ["Sling","Sling TV","SLING Blue","sling orange + blue"]){
    const only=watch({...rams,broadcasts:[name],listedServices:[name]},[name]);
    assert.equal(only.textContent,"TV options");
    assert.equal(only.href,undefined);
  }
  assert.equal(watchWith([{...directv,shortcut:"Dad TV - Sling"}])(rams,["DIRECTV"]).href,undefined);
  assert.equal(watch({...game,broadcasts:["FOX"],listedServices:[]}, []).textContent, "TV options");
});

test("B1G+ uses its own app, independent of BTN and Sling", () => {
  const plus={id:"b1gplus",name:"B1G+",shortcut:"Dad TV - B1G+",tested:true};
  const open=watchWith([plus,directv,sling]);
  const uw={title:"Wisconsin hockey",broadcasts:["B1G+"],listedServices:[]};
  assert.equal(open(uw,["B1G+"]).href,"shortcuts://run-shortcut?name=Dad%20TV%20-%20B1G%2B");
  assert.equal(open({...uw,broadcasts:["BTN"]},["DIRECTV"]).textContent,"Open DIRECTV");
});
