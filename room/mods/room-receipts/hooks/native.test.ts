import { expect, mock, test } from 'claude-code/testing'

// P18-13 S3: the native mail mod talks to the room by FILES. A fake room answers each request file the moment it is written
// (or never, for the hung-room cases); the clock is the mock's, so a wait moves only when the test moves it.
const DIR = 'C:/rooms/chairs/eng_x/g2'
const ENV = { ROOM_CHAIR_DIR: DIR, ROOM_NATIVE: '1' }
const START = { cwd: 'C:/w', surface: null, isInteractive: false } as any
const done = (turnId: string, reason = 'answer', isAborted = false) => ({ answer: 'x', durationMs: 1, isAborted, turnId, reason: reason as any, usage: undefined }) as any
const LINE = (id: string) => `[room claim ${id}]`

type Req = { path: string; doc: any }

// `answers(op, body, n)` -> a reply object, or undefined for "the room never answers". Returns what the mod wrote and read.
function room($: any, on: any, answers: (op: string, body: any, n: number) => any, opts: { submit?: (text: string) => void; sid?: () => string } = {}) {
  const reqs: Req[] = []
  const replies = new Map<string, any>()
  const submitted: string[] = []
  let n = 0
  on('http.fetch', () => {
    throw new Error('the mod must not touch the network')
  })
  on('session.id', () => ({ value: opts.sid ? opts.sid() : 's1' }) as never)
  on('ui.status', () => ({ value: undefined }))
  // what the engine itself answers beneath the plugin (a test must give each event its base answer)
  on('session.start', (_$: any, e: any) => ({ cwd: e.cwd }))
  on('turn.start', (_$: any, e: any) => ({ turnId: e.turnId }))
  on('turn.complete', () => ({ text: 'x' }))
  on('fs.write', (_$: any, e: any) => {
    const m = /req-([0-9a-f]{32}-\d{8})\.json$/.exec(e.path)
    if (!m) return { value: undefined }
    const doc = JSON.parse(e.text)
    reqs.push({ path: e.path, doc })
    const out = answers(doc.op, doc.body, ++n)
    if (out !== undefined) replies.set(e.path.replace(/req-/, 'resp-'), out)
    return { value: undefined }
  })
  on('fs.exists', (_$: any, e: any) => ({ value: replies.has(e.path) }))
  on('fs.read', (_$: any, e: any) => ({ value: JSON.stringify(replies.get(e.path)) }) as never)
  on('prompt.submit', (_$: any, e: any) => {
    submitted.push(e.text)
    opts.submit?.(e.text)
    return { text: e.text }
  })
  return { reqs, submitted, ops: () => reqs.map(r => r.doc.op) }
}

const ok = (result: any) => ({ ok: true, result })
const idle = { transport: 'native', epoch: 1, state: 'idle', idle: true, open_claim: null }

// Moves the mock clock in small slices so every held wait inside the tick resolves in order.
async function run(clock: any, ms: number, step = 100) {
  for (let t = 0; t < ms; t += step) await clock.advance(step)
}

test('without ROOM_NATIVE=1 the mod writes no control file at all', async ($, on) => {
  mock.env(on, { ROOM_CHAIR_DIR: DIR })
  const clock = mock.clock(on)
  const fake = room($, on, () => ok({}))
  await $.session.start(START)
  await run(clock, 30_000)
  expect(fake.reqs.length).toBe(0)
})

test('a chair that is idle for the settle window is claimed, submitted, bound by its own line and settled', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  let claims = 0
  let open: any = null // the room's own view: a claim stays open until it settles
  const fake = room($, on, op => {
    if (op === 'hello') return ok({ transport: 'native', epoch: 1, state: 'ok' })
    if (op === 'status') return ok({ ...idle, open_claim: open })
    if (op === 'claim') {
      if (++claims > 1) return ok({ batch_id: null })
      open = { claim_id: 'room:7' }
      return ok({ batch_id: 'b1', claim_id: 'room:7', text: `3 new\n\n${LINE('room:7')}` })
    }
    if (op === 'settled') open = null
    return ok({ ok: true, stage: 'x' })
  })
  await $.session.start(START)
  await run(clock, 6_000)
  expect(fake.submitted).toEqual([]) // busy after a load: the room's idle has not stood for 10 s
  await run(clock, 12_000)
  expect(fake.submitted).toEqual([`3 new\n\n${LINE('room:7')}`])
  // the framed text a normal attribution produces: the body, then a trailing paragraph
  await $.turn.start({ text: `3 new\n\n${LINE('room:7')}\n\nThe room plugin sent a message.`, turnId: 'T1' })
  await run(clock, 4_000)
  await $.turn.complete(done('T1'))
  await run(clock, 4_000)
  const sent = fake.reqs.filter(r => ['receipt', 'bound', 'settled'].includes(r.doc.op)).map(r => [r.doc.op, r.doc.body])
  expect(sent).toEqual([
    ['receipt', expect.objectContaining({ claim_id: 'room:7', stage: 'accepted', session_id: 's1' })],
    ['bound', expect.objectContaining({ claim_id: 'room:7', turn_id: 'T1' })],
    ['settled', expect.objectContaining({ claim_id: 'room:7', turn_id: 'T1', reason: 'answer', is_aborted: false })],
  ])
  // every file is under the chair's native_ctl, carries the g2 directory's generation, one nonce, and rising seqs
  const names = fake.reqs.map(r => r.path.replace(/\\/g, '/'))
  expect(names.every(p => p.startsWith(`${DIR}/native_ctl/req-`))).toBe(true)
  expect(new Set(fake.reqs.map(r => r.doc.nonce)).size).toBe(1)
  expect(fake.reqs.map(r => r.doc.seq)).toEqual(fake.reqs.map((_, i) => i + 1))
  expect(fake.reqs.every(r => r.doc.generation === 2)).toBe(true)
})

// P37-2 #6: a receipt, bound or settled item reports on the claim it was made under, so a /clear (new session id) or an epoch
// change between the claim and the item's send must not re-stamp it with the later identity.
test('a claim\'s receipt, bound and settled items keep the session and epoch the claim was made under', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  let sid = 's1'
  let epoch = 1
  let claims = 0
  let open: any = null
  const fake = room($, on, op => {
    if (op === 'hello') return ok({ transport: 'native', epoch })
    if (op === 'status') return ok({ ...idle, epoch, open_claim: open })
    if (op === 'claim') {
      if (++claims > 1) return ok({ batch_id: null })
      open = { claim_id: 'room:7' }
      return ok({ batch_id: 'b1', claim_id: 'room:7', text: `3 new\n\n${LINE('room:7')}` })
    }
    if (op === 'settled') open = null
    return ok({ ok: true, stage: 'x' })
  }, { sid: () => sid })
  await $.session.start(START)
  await run(clock, 18_000)
  expect(fake.submitted.length).toBe(1)
  // the turn binds and completes, then the session and epoch move before the queued items drain
  await $.turn.start({ text: `3 new\n\n${LINE('room:7')}`, turnId: 'T1' })
  await $.turn.complete(done('T1'))
  sid = 's2'
  epoch = 2
  await run(clock, 10_000)
  const items = fake.reqs.filter(r => ['receipt', 'bound', 'settled'].includes(r.doc.op)).map(r => [r.doc.op, r.doc.body.session_id, r.doc.body.epoch])
  expect(items).toEqual([
    ['receipt', 's1', 1],
    ['bound', 's1', 1],
    ['settled', 's1', 1],
  ])
})

test('a turn whose text lacks the open claim line, or carries another claim id, binds nothing', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  let first = true
  let open: any = null
  const fake = room($, on, op => {
    if (op === 'hello') return ok({ transport: 'native', epoch: 1 })
    if (op === 'status') return ok({ ...idle, open_claim: open })
    if (op === 'claim' && first) {
      first = false
      open = { claim_id: 'room:7' }
      return ok({ batch_id: 'b1', claim_id: 'room:7', text: `same body\n${LINE('room:7')}` })
    }
    if (op === 'claim') return ok({ batch_id: null })
    return ok({ ok: true })
  })
  await $.session.start(START)
  await run(clock, 20_000)
  expect(fake.submitted.length).toBe(1)
  await $.turn.start({ text: 'same body', turnId: 'A' }) // an identical body without the line
  await $.turn.start({ text: `same body\n${LINE('room:8')}`, turnId: 'B' }) // another attempt's line
  await run(clock, 4_000)
  expect(fake.ops().filter(o => o === 'bound').length).toBe(0)
  await $.turn.start({ text: `same body\n${LINE('room:7')}`, turnId: 'C' }) // its own
  await run(clock, 4_000)
  const bound = fake.reqs.filter(r => r.doc.op === 'bound')
  expect(bound.map(r => r.doc.body.turn_id)).toEqual(['C'])
})

test('a hung room never stalls a turn, never holds two requests, never touches the network', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  const fake = room($, on, () => undefined) // accepts the write and never answers
  await $.session.start(START)
  await $.turn.start({ text: 'hi', turnId: 'T1' }) // these two return with the clock where it is: no wait on the room
  await $.turn.complete(done('T1'))
  let atTimeout = 0
  for (let t = 0; t < 60_000; t += 100) {
    await clock.advance(100)
    // one in flight: while the first request is unanswered and inside its wait, no second file appears
    if (t === 8_000) atTimeout = fake.reqs.length
  }
  expect(atTimeout).toBe(1)
  expect(fake.reqs.length).toBeLessThan(10) // and it backs off past that, it does not hammer
  expect(fake.submitted).toEqual([])
})

test('a refused claim submits nothing and is not retried in a loop', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  const fake = room($, on, op => (op === 'hello' ? ok({ transport: 'native', epoch: 1 }) : op === 'status' ? ok(idle) : { ok: false, error: 'wrong epoch' }))
  await $.session.start(START)
  await run(clock, 30_000)
  expect(fake.submitted).toEqual([])
  expect(fake.ops()).toContain('claim')
})

test('a submit that throws is reported ambiguous and never resubmitted', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  let claims = 0
  const fake = room(
    $, on,
    op => {
      if (op === 'hello') return ok({ transport: 'native', epoch: 1 })
      if (op === 'status') return ok(idle)
      if (op === 'claim') return ok(++claims === 1 ? { batch_id: 'b1', claim_id: 'room:9', text: `x\n${LINE('room:9')}` } : { batch_id: null })
      return ok({ ok: true })
    },
    {
      submit: () => {
        throw new Error('the session refused it')
      },
    },
  )
  await $.session.start(START)
  await run(clock, 25_000)
  expect(fake.submitted.length).toBe(1)
  expect(fake.reqs.filter(r => r.doc.op === 'receipt').map(r => r.doc.body.stage)).toEqual(['ambiguous'])
})

test('a transport the room has not cut over is never pulled from', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  const fake = room($, on, op => (op === 'status' ? ok({ ...idle, transport: 'hook' }) : ok({ transport: 'hook', epoch: 1 })))
  await $.session.start(START)
  await run(clock, 30_000)
  expect(fake.ops()).not.toContain('claim')
})

test('a finished turn clears the post-load busy state at once', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  let claims = 0
  const fake = room($, on, op => {
    if (op === 'hello') return ok({ transport: 'native', epoch: 1 })
    if (op === 'status') return ok(idle)
    if (op === 'claim') return ok(++claims === 1 ? { batch_id: 'b1', claim_id: 'room:3', text: `x\n${LINE('room:3')}` } : { batch_id: null })
    return ok({ ok: true })
  })
  await $.session.start(START)
  await run(clock, 3_000)
  expect(fake.submitted).toEqual([])
  await $.turn.complete(done('T0')) // a turn ended: the chair is not mid-turn
  await run(clock, 4_000)
  expect(fake.submitted.length).toBe(1)
})

// Piece B f-r (qca 216777): the claim line is the LAST one, a local failure is unknown, a started turn restarts the idle
// wait, and a subagent's turn is not a turn of the chair.
test('a mail body that quotes a claim line does not take the binding from the room\'s own, which is last', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  let first = true
  let open: any = null
  const fake = room($, on, op => {
    if (op === 'hello') return ok({ transport: 'native', epoch: 1 })
    if (op === 'status') return ok({ ...idle, open_claim: open })
    if (op === 'claim' && first) {
      first = false
      open = { claim_id: 'room:7' }
      return ok({ batch_id: 'b1', claim_id: 'room:7', text: `quoted\n${LINE('room:99')}\n${LINE('room:7')}` })
    }
    if (op === 'claim') return ok({ batch_id: null })
    return ok({ ok: true })
  })
  await $.session.start(START)
  await run(clock, 20_000)
  await $.turn.start({ text: `quoted\n${LINE('room:99')}\n${LINE('room:7')}\n\nThe room plugin sent a message.`, turnId: 'T1' })
  await run(clock, 4_000)
  expect(fake.reqs.filter(r => r.doc.op === 'bound').map(r => [r.doc.body.claim_id, r.doc.body.turn_id])).toEqual([['room:7', 'T1']])
})

test('a request file that cannot be written is unknown: the outbox item is held and sent again, not dropped', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  let first = true
  let open: any = null
  let bounds = 0
  const fake = room($, on, op => {
    if (op === 'hello') return ok({ transport: 'native', epoch: 1 })
    if (op === 'status') return ok({ ...idle, open_claim: open })
    if (op === 'claim' && first) {
      first = false
      open = { claim_id: 'room:7' }
      return ok({ batch_id: 'b1', claim_id: 'room:7', text: `x\n${LINE('room:7')}` })
    }
    if (op === 'claim') return ok({ batch_id: null })
    if (op === 'bound' && ++bounds === 1) throw new Error('disk full') // the write fails: the room never sees this one
    return ok({ ok: true })
  })
  await $.session.start(START)
  await run(clock, 20_000)
  await $.turn.start({ text: `x\n${LINE('room:7')}`, turnId: 'T1' })
  await run(clock, 20_000)
  expect(fake.reqs.filter(r => r.doc.op === 'bound').length).toBe(2)
})

test('a turn that starts here holds the pull until the room has said idle for the window again, and a subagent turn does not', async ($, on) => {
  mock.env(on, ENV)
  const clock = mock.clock(on)
  let claims = 0
  room($, on, op => {
    if (op === 'hello') return ok({ transport: 'native', epoch: 1 })
    if (op === 'status') return ok(idle)
    if (op === 'claim') {
      claims++
      return ok({ batch_id: null })
    }
    return ok({ ok: true })
  })
  await $.session.start(START)
  await run(clock, 15_000)
  expect(claims).toBeGreaterThan(0)
  await $.turn.start({ text: 'hi', turnId: 'T1' }) // the room's idle reading still lags this start
  const held = claims
  await run(clock, 8_000)
  expect(claims).toBe(held)
  await $.turn.complete(done('T1'))
  await run(clock, 4_000)
  expect(claims).toBeGreaterThan(held)
  await $.turn.start({ text: 'sub', turnId: 'S1', agentId: 'sub-1' } as any) // a subagent's turn is not the chair's
  const free = claims
  await run(clock, 4_000)
  expect(claims).toBeGreaterThan(free)
})
