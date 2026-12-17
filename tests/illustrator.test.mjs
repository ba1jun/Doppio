import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import vm from "node:vm"

// Execute only the fixed resource, with in-memory document objects and no Adobe IPC.
const script = readFileSync(new URL("../mac/Resources/clock.jsx", import.meta.url), "utf8")
const owner = "04CF3619-A008-46A7-B4E9-E67CD712076F"

function collection(make) {
  const items = []
  items.add = () => {
    const item = make()
    item.remove = () => items.splice(items.indexOf(item), 1)
    items.push(item)
    return item
  }
  items.getByName = name => {
    const match = items.find(item => item.name === name)
    if (!match) throw new Error("Missing test item")
    return match
  }
  return items
}

function fixture() {
  let time = 0
  const faults = {}
  function group() {
    const paths = collection(() => ({
      pathPoints: [],
      setEntirePath(points) {
        const updating = this.pathPoints.length === 2
        this.pathPoints = Array.from(points, pair => ({anchor: [...pair]}))
        if (faults.hand && updating && this.name === "Minute") {
          this.pathPoints[0].anchor[0] = NaN
        }
      }
    }))
    paths.ellipse = (top, left, width, height) => Object.assign(paths.add(), {
      top, left, width, height, pathPoints: [{}, {}, {}, {}]
    })
    const texts = collection(() => ({width: 30, height: 50, textRange: {characterAttributes: {}}}))
    return {
      pathItems: paths, textFrames: texts,
      get pageItems() { return [...paths, ...texts] }
    }
  }
  const layers = collection(() => ({visible: true, groupItems: collection(group)}))
  const doc = {layers, artboards: [{artboardRect: [0, 800, 800, 0]}]}
  const unused = layers.add()
  unused.name = "Unrelated layer"
  const marker = unused.groupItems.add().textFrames.add()
  marker.contents = "D7-keep"
  const app = {activeDocument: doc, documents: {add: () => doc}, redraw() {}}
  const clock = class extends Date {
    constructor() { super(2026, 1, 1, 0, 0, time) }
  }
  function run(mode, rail = false, id = owner) {
    const body = script.replace("__MODE__", mode).replace("__RAIL__", String(rail))
      .replace("__ID__", id).replace("__SIZE__", "800")
    return vm.runInNewContext(body, {
      app, RGBColor: class {}, DocumentColorSpace: {RGB: 1}, Date: clock,
    }, {timeout: 500})
  }
  assert.match(run("create"), /^Verified hands/)
  return {
    run, layers, groups: layers[1].groupItems, marker, faults,
    advance(seconds) { time += seconds }
  }
}

test("Style update preserves other artwork and ticks use absolute time after a delay", () => {
  const f = fixture()
  const original = f.groups[0]
  assert.equal(original.textFrames.length, 12)
  assert.equal(original.pathItems.length, 64)
  const sibling = f.groups.add()
  sibling.name = "Another group"
  assert.match(f.run("style", true), /^Verified hands/)
  assert.equal(f.marker.contents, "D7-keep")
  assert.deepEqual(f.groups.slice(0, 1), [sibling])
  const face = f.groups[1]
  assert.equal(face.pageItems.length, 65)
  assert.equal(face.textFrames.length, 0)
  f.advance(75)
  assert.match(f.run("tick"), /^Verified hands at 0:1:15/)
  assert.deepEqual(face.pathItems.getByName("Second").pathPoints[1].anchor, [713.2, 400])
  const paddle = face.pathItems.getByName("Paddle")
  assert.ok(Math.abs(paddle.left + paddle.width / 2 - 677.2) < 0.01)
})

test("Missing, ambiguous and edited artwork cannot be replaced or ticked", () => {
  for (const change of [
    f => { f.layers.add().name = f.layers[1].name },
    f => { f.groups.add().name = f.groups[0].name },
    f => { f.layers[1].visible = false },
    f => { f.groups[0].locked = true },
    f => { f.groups[0].pathItems.add().name = "Hand-added path" },
    f => { f.groups[0].textFrames[0].contents = "Revised by hand" },
    f => { f.groups[0].pathItems[1].name = "Hour" },
    f => { f.groups[0].pathItems.getByName("Minute").pathPoints.pop() }
  ]) {
    const f = fixture()
    const original = f.groups[0]
    const endpoint = original.pathItems.getByName("Second").pathPoints[1].anchor
    change(f)
    const before = f.groups.length
    f.advance(20)
    assert.match(f.run("tick"), /^ERROR/)
    assert.match(f.run("style", true), /^ERROR/)
    assert.equal(f.groups.length, before)
    assert.equal(f.groups[0], original)
    assert.equal(original.pathItems.getByName("Second").pathPoints[1].anchor, endpoint)
  }
  assert.match(fixture().run("style", false, "different-owner"), /^ERROR/)
})

test("Failed hand readback discards only the unfinished replacement", () => {
  const f = fixture()
  const original = f.groups[0]
  f.faults.hand = true
  assert.match(f.run("style", true), /^ERROR/)
  assert.equal(f.groups.length, 1)
  assert.equal(f.groups[0], original)
  assert.equal(original.textFrames.length, 12)
  assert.equal(f.marker.contents, "D7-keep")
})
