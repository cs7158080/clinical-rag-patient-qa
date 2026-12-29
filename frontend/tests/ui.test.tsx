import { cleanup, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeAll, expect, test, vi } from "vitest"

import App from "../src/App"
import { Answer } from "../src/features/answer"

// Runs before the imports above: the page reads its token once, when it loads.
vi.hoisted(() => {
  location.hash = "#secret"
})

const PATIENTS = [
  { id: "a", name: "אברהם לוי" },
  { id: "b", name: "רבקה כהן" },
]
const NO_LOAD = { at: null, progress: null }

const json = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status }))

/** Answers each request by "METHOD path"; unlisted ones get the defaults. */
function serve(routes: Record<string, () => Promise<Response>> = {}) {
  const fetchMock = vi.fn((path: string, init?: RequestInit) => {
    const route = `${init?.method ?? "GET"} ${path}`
    if (routes[route]) return routes[route]()
    return json(route === "GET /api/patients" ? PATIENTS : NO_LOAD)
  })
  vi.stubGlobal("fetch", fetchMock)
  return fetchMock
}

async function ask(question: string) {
  await userEvent.type(screen.getByLabelText("מה תרצי לדעת?"), question)
  await userEvent.click(screen.getByRole("button", { name: "שלח" }))
}

async function choosePatient(current: string, next: string) {
  await userEvent.click(screen.getByRole("button", { name: RegExp(current) }))
  await userEvent.click(await screen.findByRole("option", { name: next }))
}

beforeAll(() => {
  // Used by the patient list; jsdom has neither.
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  )
  Element.prototype.scrollIntoView = () => {}
})

afterEach(cleanup)

test("every request carries the token, and the address no longer does", async () => {
  const fetchMock = serve({
    "POST /api/questions": () => json({ ok: true, answer: "בן שבע" }),
  })
  render(<App />)
  await screen.findByText("אברהם לוי")
  await ask("מה הגיל?")
  await screen.findByText("בן שבע")
  expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(3)
  for (const [, init] of fetchMock.mock.calls)
    expect(new Headers(init?.headers).get("X-App-Token")).toBe("secret")
  expect(location.href).not.toContain("secret")
})

test("a window without a valid token says to reopen the app", async () => {
  serve({ "GET /api/patients": () => json({}, 403) })
  render(<App />)
  expect(await screen.findByText(/בלי הרשאת גישה/)).toBeTruthy()
})

test("an answer never shows links, images or scripts", () => {
  const { container } = render(
    <Answer
      text={
        "**חשוב** [קישור](http://evil.example/a) ![x](http://evil.example/b.png)\n\n" +
        '<img src="http://evil.example/c"><a href="http://evil.example/d">טקסט</a>' +
        '<script>alert(1)</script><form action="http://evil.example/e"></form>'
      }
    />
  )
  expect(container.querySelector("a, img, script, form, iframe")).toBeNull()
  expect(container.innerHTML).not.toContain("evil.example")
  expect(container.querySelector("strong")?.textContent).toBe("חשוב")
  expect(container.textContent).toContain("קישור")
})

test("an answer that arrives after switching patient stays with the first one", async () => {
  let reply: (response: Response) => void = () => {}
  serve({
    "POST /api/questions": () => new Promise((resolve) => (reply = resolve)),
  })
  render(<App />)
  await screen.findByText("אברהם לוי")
  await ask("מה הגיל?")
  await choosePatient("אברהם לוי", "רבקה כהן")
  reply(await json({ ok: true, answer: "בן שבע" }))

  await waitFor(() =>
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "שלח" }).disabled
    ).toBe(false)
  )
  expect(screen.queryByText("בן שבע")).toBeNull()
  await choosePatient("רבקה כהן", "אברהם לוי")
  expect(await screen.findByText("בן שבע")).toBeTruthy()
})

test("a failed question can be asked again without retyping", async () => {
  const replies = [
    () => Promise.reject(new TypeError("network")),
    () => json({ ok: true, answer: "בן שבע" }),
  ]
  const fetchMock = serve({ "POST /api/questions": () => replies.shift()!() })
  render(<App />)
  await screen.findByText("אברהם לוי")
  await ask("מה הגיל?")
  await screen.findByText(/המערכת אינה מגיבה/)
  await userEvent.click(screen.getByRole("button", { name: "שאלי שוב" }))
  expect(await screen.findByText("בן שבע")).toBeTruthy()

  const questions = fetchMock.mock.calls
    .filter(([path]) => path === "/api/questions")
    .map(([, init]) => JSON.parse(init!.body as string).question)
  expect(questions).toEqual(["מה הגיל?", "מה הגיל?"])
})

test("a server error is not reported as a closed system", async () => {
  serve({ "GET /api/patients": () => json({}, 500) })
  render(<App />)
  const alert = await screen.findByText(/נרשמו ביומן/)
  expect(alert.textContent).not.toContain("פתחי מחדש")
})

test("a load shows the current file, and a blocked file can be retried", async () => {
  const item = {
    name: "תוכנית טיפול.docx",
    status: "error",
    message: "נחסם בטעינה קודמת",
    warnings: [],
    can_retry: true,
  }
  const report = { ok: true, summary: "סיום טעינה", items: [item], notice: "" }
  let finish: (response: Response) => void = () => {}
  const fetchMock = serve({
    "GET /api/load": () =>
      json({
        at: null,
        progress: { current: 12, total: 34, name: "אבחון.docx" },
      }),
    "POST /api/load": () => new Promise((resolve) => (finish = resolve)),
  })
  render(<App />)
  await userEvent.click(screen.getByRole("tab", { name: "טעינת קבצים" }))
  await userEvent.click(screen.getByRole("button", { name: "הפעל טעינה" }))
  await screen.findByText("אבחון.docx", {}, { timeout: 3000 })
  expect(screen.getByText("קובץ 12 מתוך 34")).toBeTruthy()

  finish(await json(report))
  await userEvent.click(await screen.findByRole("button", { name: "נסי שוב" }))
  const bodies = fetchMock.mock.calls
    .filter(([path, init]) => path === "/api/load" && init?.method === "POST")
    .map(([, init]) => JSON.parse(init!.body as string))
  expect(bodies).toEqual([{ retry_blocked: false }, { retry_blocked: true }])
  finish(await json({ ...report, items: [] }))
  await screen.findByText("סיום טעינה")
})
