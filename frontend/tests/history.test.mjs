import assert from "node:assert/strict"
import test from "node:test"

import { addEntry, answerEntry, HISTORY_LIMIT } from "../src/lib/history.ts"

const entry = (id) => ({
  id,
  question: `q${id}`,
  askedAt: new Date(),
  answer: null,
  ok: true,
})

test("keeps the newest entries per patient, newest first", () => {
  let history = addEntry({}, "other", entry(0))
  for (let id = 1; id <= HISTORY_LIMIT + 1; id++)
    history = addEntry(history, "p", entry(id))
  assert.equal(HISTORY_LIMIT, 20)
  assert.equal(history.p.length, 20)
  assert.equal(history.p[0].id, 21)
  assert.equal(history.p.at(-1).id, 2)
  assert.equal(history.other.length, 1)
})

test("an answer goes to the entry and patient it was asked for", () => {
  let history = addEntry(addEntry({}, "a", entry(1)), "b", entry(2))
  history = answerEntry(history, "a", 1, { ok: false, answer: "x" })
  assert.deepEqual(
    [history.a[0].answer, history.a[0].ok, history.b[0].answer],
    ["x", false, null]
  )
})
