// Run with node --test tests/test_tv.cjs. No Apple TV or packages required.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../static/tv.js"), "utf8");

function watchWith(settings) {
  // Only the generated button or link is under test. Never execute a shortcut.
  const node = tag => ({
    tag, classList:{toggle(){}}, append(){}, addEventListener(){},
    replaceChildren(){}, setAttribute(name,value){this[name]=value;},
  });
  const context = {
    document:{createElement:node, getElementById:node},
    localStorage:{getItem:()=>JSON.stringify(settings)},
  };
  return vm.runInNewContext(source+"\nTV.init(); TV.watch;", context);
}
const game = {title:"Packers at Bears", broadcasts:["Netflix"], listedServices:["Netflix"]};
const netflix = {id:"netflix", name:"Netflix", shortcut:"Our TV & Netflix #1", tested:true};
const sling = {id:"sling", name:"Sling", shortcut:"Dad TV - Sling", tested:true};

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
test("retain explicit choices and leave ambiguous or unrelated listings alone", () => {
  const watch = watchWith([netflix,sling]);
  assert.equal(watch(game, ["Sling"]).textContent, "Open Sling");
  assert.equal(watch(game, ["Sling","Netflix"]).textContent, "TV options");
  assert.equal(watch({...game,listedServices:["Netflix","Sling"]}, []).textContent, "TV options");
  assert.equal(watch({...game,broadcasts:["FOX"],listedServices:[]}, []).textContent, "TV options");
});
