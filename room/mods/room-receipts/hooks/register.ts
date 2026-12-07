// room-receipts: the room's usage observer for one Claude chair (mods pilot, oc g182), and, when the chair's environment
// says ROOM_NATIVE=1, its mail pull (P18-13 S3, below), which submits the room's mail as a prompt.
//
// Every hook awaits or yields `next` and hands back exactly what it got: no hook rewrites a request, a prompt or a tool
// call. The receipt spool observes only; only the native pull below ever calls `$.prompt.submit`. A hook that throws is
// skipped by the engine, so each body is guarded and a failed receipt costs a receipt, never a turn.
//
// Delivery is BEST-EFFORT, said plainly, and LOCAL: a batch is a file in <chair dir>/receipt_spool, and the room reads
// and deletes it (room/spool.py). No hook touches the network, so a stalled room can't hold a turn (outage fix, oc g191).
// Rows queue in a ring of RING; past it the oldest is dropped and counted. A receipt lost to a failed write or a reload
// (the ring is this module's own variable) is a known gap when a marker reports it, and unknown when none could be written.
import type { EngineInterface as Engine, Register } from 'claude-code'

const VERSION = 1
const RING = 200
const QUIET_MS = 10 * 60 * 1000
const SPOOL_DIR = 'receipt_spool'
const CAP_FILES = 100 // the room reader's CAP_FILES (room/spool.py)
const CAP_BYTES = 8 * 1024 * 1024 // every spool file together, batch and marker, counting the file about to be written
const MARKER_RESERVE = 32 * 1024 // of those bytes, kept for markers: a batch may not eat into it (20 markers are under 10 KiB)
const CAP_MARKERS = 20 // likewise (room/spool.py)
const BATCH_FILE = /^[0-9a-f]{32}-\d{8}\.json$/
const MARKER_FILE = /^[0-9a-f]{32}-overflow-\d{8}\.json$/

type Usage = {
  input_tokens: number
  output_tokens: number
  cache_read_input_tokens: number
  cache_creation_input_tokens: number
}
type Row = { kind: 'step' | 'turn' | 'compact' | 'measure' | 'session'; key: string; ts: number } & Record<string, unknown>

// Each row is queued with the session id it was stamped under, so a batch can be cut per session: a file never carries
// rows of two sessions under one session_id (a /clear starts a new one, and rows queued through a failed flush stay old).
let ring: { sid: string; row: Row }[] = []
let sent = 0 // rows written to the spool
let dropped = 0
let warnedAt = 0
const nonce = crypto.randomUUID().replace(/-/g, '') // one per load: a file name is never reused
let seq = 0
let rev = 0
let markedDropped = 0

function tokens(u?: Usage | null) {
  return u
    ? {
        input_tokens: u.input_tokens,
        output_tokens: u.output_tokens,
        cache_read_input_tokens: u.cache_read_input_tokens,
        cache_creation_input_tokens: u.cache_creation_input_tokens,
      }
    : undefined
}

// The session id keys every row; /clear starts a new one, so it is read per row, not cached.
async function stamp($: Engine, kind: Row['kind'], tail: string, fields: Record<string, unknown>) {
  const [sid, ts] = await Promise.all([$.session.id(), $.clock.now()])
  if (ring.length >= RING) {
    ring.shift()
    dropped++
  }
  ring.push({ sid, row: { kind, key: `${sid}:${tail}`, ts, ...fields } })
}

// UTF-8 bytes of a string: the caps are on bytes, and a character is up to four of them.
function utf8(s: string) {
  let n = 0
  for (const ch of s) {
    const c = ch.codePointAt(0)!
    n += c < 0x80 ? 1 : c < 0x800 ? 2 : c < 0x10000 ? 3 : 4
  }
  return n
}

async function warn($: Engine, why: string) {
  const now = await $.clock.now()
  if (now - warnedAt < QUIET_MS) return
  warnedAt = now
  $.ui.status(`room-receipts: ${why}; ${ring.length} queued (best-effort)`)
}

// Flushes run one at a time, in order, so two turn ends can never choose the same seq. A flush that fails costs itself.
let chain: Promise<unknown> = Promise.resolve()
function flush($: Engine) {
  chain = chain.then(() => spool($)).catch(() => {})
  return chain
}

// One file per batch, written with $.fs.write: a local write, no network. $.fs is the engine's own and is not mediated
// by the room's rules; that is a stated capability, the spool is private to this chair and nobody calls it public. $.fs
// has no rename or remove, so a torn write is read by the room as unparsable and kept, and the room deletes a file only
// after it has recorded it. The ring is cleared only after its file was written.
async function spool($: Engine) {
  const dir = await $.env.get('ROOM_CHAIR_DIR')
  if (!dir) return warn($, 'no ROOM_CHAIR_DIR in the chair environment')
  const base = dir.replace(/[\\/]+$/, '')
  const root = `${base}/${SPOOL_DIR}`
  // The generation is the one spawn bound to this chair's directory (<chair>/g<N>); each file carries it and the room
  // checks it against the directory the file is in. A directory with no g<N> has none: null.
  const generation = /(?:^|[\\/])g(\d+)$/.exec(base)?.[1]
  const gen = generation === undefined ? null : Number(generation)
  const sid = await $.session.id()
  if (!ring.length && dropped === markedDropped) return
  // A directory that is not there is empty. One that is there and cannot be listed is UNKNOWN: nothing is written and
  // the rows stay in the ring, so a failed listing can never read as room to write.
  let entries: { name: string; size: number }[]
  try {
    entries = (await $.fs.exists(root)) ? await $.fs.list(root) : []
  } catch {
    return warn($, 'the spool directory could not be listed')
  }
  let held = entries.filter(e => BATCH_FILE.test(e.name)).length
  let used = entries.filter(e => BATCH_FILE.test(e.name) || MARKER_FILE.test(e.name)).reduce((n, e) => n + e.size, 0)
  // One file per session in the queue, oldest session first, so a file never mixes sessions under one session_id. A name
  // is reserved BEFORE its write: a write that lands and then throws is never retried under the same pathname, so no
  // file is ever rewritten. The retry takes the next seq with the same rows, and the room's row keys dedupe them.
  const sessions = [...new Set(ring.map(e => e.sid))]
  for (const owner of sessions) {
    const batch = ring.filter(e => e.sid === owner).map(e => e.row)
    const n = ++seq
    const text = JSON.stringify({ nonce, seq: n, generation: gen, batch: { v: VERSION, session_id: owner, counts: { sent, queued: batch.length, dropped }, rows: batch } })
    const bytes = utf8(text)
    if (held >= CAP_FILES || used + bytes > CAP_BYTES - MARKER_RESERVE) {
      await warn($, `the spool holds ${held} files the room has not taken`)
      break
    }
    try {
      await $.fs.write(`${root}/${nonce}-${String(n).padStart(8, '0')}.json`, text)
    } catch {
      await warn($, 'the spool write failed')
      continue
    }
    const gone = new Set(batch.map(r => r.key))
    ring = ring.filter(e => !gone.has(e.row.key))
    sent += batch.length
    held++
    used += bytes
    $.ui.status(undefined)
  }
  // What this load knows it lost rides a marker. Each revision is its OWN file, never rewritten (the rev is reserved
  // before the write too), so the room can never delete a revision it did not read. The marker count and the reserve of
  // bytes beside the batch cap bound the whole directory at CAP_FILES + CAP_MARKERS files and CAP_BYTES; past it a loss
  // is UNKNOWN here and the room's at_cap / receipts_silent says so. A marker write that fails or is held is retried on
  // the next flush.
  if (dropped > markedDropped) {
    const r = ++rev
    const text = JSON.stringify({ nonce, rev: r, generation: gen, batch: { v: VERSION, session_id: sid, counts: { dropped }, rows: [] } })
    if (entries.filter(e => MARKER_FILE.test(e.name)).length >= CAP_MARKERS || used + utf8(text) > CAP_BYTES) {
      return warn($, `the spool holds ${CAP_MARKERS} overflow markers, or no bytes are left, and the room has not taken them`)
    }
    try {
      await $.fs.write(`${root}/${nonce}-overflow-${String(r).padStart(8, '0')}.json`, text)
      markedDropped = dropped
    } catch {
      await warn($, 'the spool marker write failed')
    }
  }
}

// ---------- native mail (P18-13 S3, plan r9) ----------
// The mod pulls the room's mail, submits it as a prompt and reports what it saw. It makes NO network call: every exchange
// with the room is a file (room/native_ctl.py). `$.http.fetch` has no timeout and no signal, and a room that accepted and
// never answered stalled the host's next turn (eng_cc2 184132); a local write and a local read can't hang on a room.
//
//   request   <ROOM_CHAIR_DIR>/native_ctl/req-<nonce>-<seq8>.json    {nonce, seq, generation, op, body}
//   response  <ROOM_CHAIR_DIR>/native_ctl/resp-<nonce>-<seq8>.json   {ok: true, result} | {ok: false, error}
//
//  · ONE request in flight. A request with no response in WAIT_MS reads UNKNOWN: nothing is inferred from the silence, a
//    claim is never resent, and the next `status` shows the room's own view.
//  · A claim before a submit. The room returns the text to submit (its last line `[room claim <id>]`); the claim binds to
//    the first turn.start whose text carries THAT line, and to no other.
//  · The submit is never awaited in the tick: it may resolve at the turn's end, and the tick has bound/settled to send.
//  · Nothing is replayed. A submit that throws is reported `ambiguous`; the room decides, never this mod.
//  · Idle only. After any (re)load the chair is BUSY until a turn.complete, or until the room has said idle for IDLE_MS.
//  · Off unless the chair's environment says ROOM_NATIVE=1; on a chair the room has not cut over, `status` says
//    transport != native and nothing is pulled.
// State is this module's own variables, as the receipt ring is; `$` is passed only to the top-level functions below.
const NATIVE_TICK_MS = 2000
const NATIVE_WAIT_MS = 10_000
const NATIVE_POLL_MS = 200
const NATIVE_IDLE_MS = 10_000
const NATIVE_BACKOFF_MAX_MS = 60_000
const CTL_DIR = 'native_ctl'
const CLAIM_LINE = /^\[room claim (\S+)\]$/gm

// The LAST claim line in a turn's text: the room appends its own after the mail, so a body that quotes one (forwarded
// mail, or a sender's own) never wins.
function claimIdOf(text: string): string | undefined {
  let id: string | undefined
  for (const m of text.matchAll(CLAIM_LINE)) id = m[1]
  return id
}

type Reply = { ok: true; result: Record<string, any> } | { ok: false; error: string; unknown?: boolean }
// `stamp` is the session and epoch the claim was made under: an item reports on THAT claim, so it never takes the identity of a later tick.
type Stamp = { session_id: string; epoch: number }
type Item = { op: 'receipt' | 'bound' | 'settled'; body: Record<string, unknown>; stamp: Stamp }

let nseq = 0
let ticking = false
let timer: { cancel: () => void } | null = null
let failures = 0
let nextAt = 0
let helloFor: string | null = null
let epoch = 0
let busy = true // after any (re)load, until a turn.complete or the room's idle has stood for NATIVE_IDLE_MS
let idleSince: number | null = null
let turnsOpen = 0
let claim: { id: string; stamp: Stamp; turnId?: string } | null = null
const outbox: Item[] = []

// One request, one response, local files only. Rejects nothing: a failure is a Reply.
async function call($: Engine, op: string, body: Record<string, unknown>): Promise<Reply> {
  try {
    const dir = (await $.env.get('ROOM_CHAIR_DIR'))?.replace(/[\\/]+$/, '')
    // A local failure (no directory, a failed write or read, an unreadable reply) is UNKNOWN, never the room's refusal: the
    // room may not have seen the request, so an outbox item is held and sent again, not dropped as final.
    if (!dir) return { ok: false, error: 'no ROOM_CHAIR_DIR in the chair environment', unknown: true }
    const n = ++nseq
    const name = `${nonce}-${String(n).padStart(8, '0')}`
    const root = `${dir}/${CTL_DIR}`
    const g = /(?:^|[\\/])g(\d+)$/.exec(dir)?.[1]
    await $.fs.write(`${root}/req-${name}.json`, JSON.stringify({ nonce, seq: n, generation: g === undefined ? null : Number(g), op, body }))
    const until = (await $.clock.now()) + NATIVE_WAIT_MS
    for (;;) {
      await $.clock.sleep(NATIVE_POLL_MS)
      const path = `${root}/resp-${name}.json`
      if (await $.fs.exists(path)) {
        const doc = JSON.parse(await $.fs.read(path))
        return doc && doc.ok === true && doc.result && typeof doc.result === 'object' ? { ok: true, result: doc.result } : { ok: false, error: String(doc?.error ?? 'refused') }
      }
      if ((await $.clock.now()) > until) return { ok: false, error: `no answer to ${op} in ${NATIVE_WAIT_MS} ms`, unknown: true }
    }
  } catch (e) {
    return { ok: false, error: String(e), unknown: true }
  }
}

function backoff(now: number) {
  failures++
  nextAt = now + Math.min(NATIVE_TICK_MS * 2 ** failures, NATIVE_BACKOFF_MAX_MS)
}

async function nativeTick($: Engine) {
  if (ticking) return
  ticking = true
  try {
    const now = await $.clock.now()
    if (now < nextAt) return
    const sid = await $.session.id()
    // What a hook saw goes first, one item a tick, in order: a bound before its settled.
    if (outbox.length) {
      const r = await call($, outbox[0].op, { ...outbox[0].stamp, ...outbox[0].body })
      if (r.ok || !r.unknown) outbox.shift() // an unknown is held and sent again; a refusal is the room's word and is final
      if (r.ok) failures = 0
      else backoff(now)
      return
    }
    // The validator refuses `$.prompt.submit` read as a value, so there is no feature probe here: an engine without it makes
    // the submit below throw, which is reported `ambiguous` and never sent again.
    const capable = true
    if (helloFor !== sid) {
      const r = await call($, 'hello', { session_id: sid, capable, v: VERSION })
      if (!r.ok) return backoff(now)
      helloFor = sid
      epoch = Number(r.result.epoch ?? epoch)
    }
    const st = await call($, 'status', { session_id: sid, v: VERSION })
    if (!st.ok) return backoff(now)
    failures = 0
    epoch = Number(st.result.epoch ?? epoch)
    if (st.result.idle === true) {
      idleSince ??= now
      if (now - idleSince >= NATIVE_IDLE_MS) {
        busy = false
        turnsOpen = 0 // the room has said idle for a while: a start whose complete was never seen no longer holds the door
      }
    } else idleSince = null
    if (claim && !st.result.open_claim) claim = null // the room closed it: nothing left to match
    if (claim || st.result.open_claim || !capable || busy || turnsOpen > 0 || st.result.idle !== true) return
    if (st.result.transport !== 'native') return
    const c = await call($, 'claim', { session_id: sid, epoch })
    if (!c.ok) return c.unknown ? backoff(now) : undefined
    if (!c.result.batch_id || typeof c.result.text !== 'string' || !c.result.claim_id) return
    const id = String(c.result.claim_id)
    const stamp = { session_id: sid, epoch }
    claim = { id, stamp }
    // Detached on purpose: whether this resolves at acceptance or at the turn's end is not observed, and the tick must
    // stay free to send bound and settled meanwhile.
    const ambiguous = () => outbox.push({ op: 'receipt', body: { claim_id: id, stage: 'ambiguous' }, stamp })
    try {
      $.prompt.submit({ text: c.result.text }).then(() => outbox.push({ op: 'receipt', body: { claim_id: id, stage: 'accepted' }, stamp }), ambiguous)
    } catch {
      ambiguous() // a submit that threw before it started is still reported, never sent again here
    }
  } catch {
    nextAt = 0 // never throws out of a timer
  } finally {
    ticking = false
  }
}

// The timer starts on the first hook that fires and is the plugin's own; a hot reload cancels it with the old environment.
async function nativeEnsure($: Engine) {
  if (timer || (await $.env.get('ROOM_NATIVE')) !== '1') return
  timer = $.clock.every(NATIVE_TICK_MS, () => nativeTick($))
}

// A turn of the chair itself, not a subagent's. The one predicate for both ends of a turn: a start counted here with its
// complete filtered (or the reverse) would leave turnsOpen wrong.
const isMain = (e: Record<string, any>) => !e.agentId || e.agentId === 'main'

// turn.start: bind the open claim to the first turn whose text carries ITS line.
function nativeStarted(turnId: string, text: string) {
  turnsOpen++
  idleSince = null // a turn began here: the room's idle reading must stand for NATIVE_IDLE_MS again before the next pull
  const id = claimIdOf(text)
  if (claim && id === claim.id && !claim.turnId) {
    claim.turnId = turnId
    outbox.push({ op: 'bound', body: { claim_id: id, turn_id: turnId }, stamp: claim.stamp })
  }
}

// turn.complete: the bound turn's end is a progress event; the room maps the reason (answer settles, the rest is ambiguous).
function nativeCompleted(turnId: string, reason: string, aborted: boolean) {
  turnsOpen = Math.max(0, turnsOpen - 1)
  busy = false
  if (claim && claim.turnId === turnId) {
    outbox.push({ op: 'settled', body: { claim_id: claim.id, turn_id: turnId, reason, is_aborted: aborted }, stamp: claim.stamp })
    claim = null
  }
}

export const register: Register = on => {
  // An engine hook may be registered once per event, so the native calls ride the handlers below, each guarded: a failure
  // costs a pull, never a turn.
  on('turn.start', async ($, e, next) => {
    const r = await next(e)
    try {
      if (isMain(e)) nativeStarted(e.turnId, e.text)
      await nativeEnsure($)
    } catch {}
    return r
  })

  on('turn.step', async function* ($, e, next) {
    const r = yield* next(e)
    try {
      await stamp($, 'step', `${e.agentId ?? 'main'}:${e.turnId}:${e.index}`, {
        agent_id: e.agentId ?? null, turn_id: e.turnId, index: e.index, model: r.usage?.model ?? e.model,
        stop_reason: r.stopReason, tool_uses: r.toolUses.length, message_count: e.messageCount, usage: tokens(r.usage),
      })
    } catch {}
    return r
  })

  on('turn.complete', async ($, e, next) => {
    const r = await next(e)
    try {
      await stamp($, 'turn', `${e.agentId ?? 'main'}:${e.turnId}:end`, {
        agent_id: e.agentId ?? null, turn_id: e.turnId, reason: e.reason, duration_ms: e.durationMs,
        model: e.usage?.model ?? null, usage: tokens(e.usage),
      })
      await flush($)
    } catch {}
    try {
      if (isMain(e)) nativeCompleted(e.turnId, e.reason, e.isAborted === true)
      await nativeEnsure($)
    } catch {}
    return r
  })

  on('session.measure', async ($, e, next) => {
    try {
      const now = await $.clock.now()
      await stamp($, 'measure', `measure:${now}`, {
        context_tokens: e.context.tokens ?? null, context_window: e.context.window, context_percent: e.context.percent ?? null,
        cost_usd: e.cost?.usd ?? null,
        rate_limits: e.rateLimits.map(w => ({ kind: w.kind, percent_used: w.percentUsed, ...(w.resetsAt ? { resets_at: w.resetsAt } : {}) })),
      })
    } catch {}
    return next(e)
  })

  on('session.compact', async ($, e, next) => {
    const r = await next(e)
    try {
      const now = await $.clock.now()
      await stamp($, 'compact', `${e.agentId ?? 'main'}:compact:${now}`, {
        agent_id: e.agentId ?? null, trigger: e.trigger,
        ...('skip' in r && r.skip ? { reason: 'skip' } : { tokens_before: r.tokensBefore ?? null, tokens_after: r.tokensAfter ?? null }),
        usage: 'usage' in r ? tokens(r.usage) : undefined,
      })
    } catch {}
    return r
  })

  on('session.start', async ($, e, next) => {
    try {
      const now = await $.clock.now()
      await stamp($, 'session', `start:${now}`, { edge: 'start' })
    } catch {}
    try {
      await nativeEnsure($)
    } catch {}
    return next(e)
  })

  on('session.end', async ($, e, next) => {
    try {
      const now = await $.clock.now()
      await stamp($, 'session', `end:${now}`, { edge: 'end', reason: e.reason })
      await flush($)
    } catch {}
    return next(e)
  })
}
