import test from "node:test"
import assert from "node:assert/strict"
import vm from "node:vm"
import {readFileSync} from "node:fs"

// In-memory DOM fixture for the packaged adapter. No browser, credentials or network access.
const source = readFileSync(new URL("../mac/Resources/editor.js", import.meta.url), "utf8")
const element = tag => ({
  nodeName: tag.toUpperCase(), nodeType: 1, style: {}, childNodes: [], attrs: {},
  get children() { return this.childNodes.filter(c => c.nodeType === 1) },
  getClientRects() { return [{}] },
  append(node) { this.childNodes.push(node) },
  replaceChildren(...nodes) { this.childNodes = nodes },
  getAttribute(key) { return this.attrs[key] ?? null },
  dispatchEvent() {}, contains() { return false }, querySelector() { return null }, querySelectorAll(query) { return this.children.flatMap(c => [c, ...c.querySelectorAll("*")]).filter(c => query === "*" || c.nodeName === query.toUpperCase()) }
})

function fixture(origin = "https://mail.google.com") {
  const subject = element("input")
  const body = element("div")
  const send = element("button")
  const account = element("a")
  const chip = element("span")
  const dialog = element("form")
  account.attrs["aria-label"] = "Google Account (writer@example.invalid)"
  chip.attrs.email = "reader@example.invalid"
  subject.value = "Initial"
  subject.closest = () => dialog
  let attempts = 0
  send.click = () => { attempts++ }
  dialog.querySelector = query => query === 'input[name="draft"]' ? { value: "d1" } : null
  dialog.querySelectorAll = query => ({
    '[role="textbox"][contenteditable="true"]':[body],
    '[data-hovercard-id],[email]':chip.attrs.email ? [chip] : [],
    '[role="button"][data-tooltip^="Send ("]':[send]
  }[query] ?? [])
  const context = vm.createContext({
    atob, TextDecoder, Node: {TEXT_NODE:3}, Event, InputEvent: Event,
    location:{origin,pathname:"/mail/u/0/"},
    getComputedStyle: node => node.style,
    document:{
      hasFocus: () => true, visibilityState:"visible",
      querySelectorAll: query => query === 'input[name="subjectbox"]' ? [subject] : [account],
      createElement:element, createTextNode:data => ({nodeName:"#text",nodeType:3,data})
    }
  })
  function run(action) {
    const script = source.replace("__DOPPIO_PAYLOAD__", Buffer.from(JSON.stringify(action)).toString("base64"))
    return vm.runInContext(script, context, {timeout:500})
  }
  return {run, subject, body, chip, attempts:() => attempts}
}

test("Assisted mail commands cannot read or write a drawing page", () => {
  const f = fixture("https://excalidraw.com")
  for (const op of ["preview", "compose", "send", "diagram"]) {
    assert.match(f.run({op}), /^ERROR Use Gmail/)
  }
  assert.equal(f.subject.value, "Initial")
  assert.equal(f.attempts(), 0)
})

test("Preserve line breaks and repeated underlines as data in a reviewed draft", () => {
  const f = fixture()
  const expected = f.run({op:"preview"})
  const text = "Doppio\n<literal text>\r\nDoppio"
  const result = f.run({op:"compose", expected, subject:"Morning", underline:"Doppio",
    paragraphs:[{text,font:"Georgia",size:18},{text:"",font:"Arial",size:12}]})
  assert.equal(JSON.parse(result).underlined,2)
  assert.deepEqual(f.body.children[0].childNodes.map(n => n.nodeName),["U","BR","#text","BR","U"])
  assert.equal(f.body.children[0].childNodes[2].data,"<literal text>")
  assert.equal(f.body.children[1].children[0].nodeName,"BR")
  assert.equal(f.subject.value,"Morning")
  assert.equal(f.attempts(),0)
})

test("Changed and missing recipients stop a reviewed operation before mutation", () => {
  const f = fixture()
  const expected = f.run({op:"preview"})
  f.chip.attrs.email = "changed@example.invalid"
  assert.match(f.run({op:"send",expected}),/^ERROR Draft changed/)
  assert.match(f.run({op:"compose",expected,subject:"overwrite",paragraphs:[]}),/^ERROR Draft changed/)
  f.chip.attrs.email = ""
  assert.match(f.run({op:"preview"}),/^ERROR No resolved recipients/)
  assert.equal(f.subject.value,"Initial")
  assert.equal(f.attempts(),0)
})
