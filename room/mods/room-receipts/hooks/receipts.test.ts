import { expect, mock, test } from 'claude-code/testing'

const DIR = 'C:/rooms/chairs/eng_x/g1'
const ENV = { ROOM_CHAIR_DIR: DIR }
const USAGE = { input_tokens: 3, output_tokens: 40, cache_read_input_tokens: 9000, cache_creation_input_tokens: 0, model: 'm' }
const done = (turnId: string) => ({
  answer: 'a secret answer', durationMs: 1200, isAborted: false, turnId, reason: 'answer' as const, usage: USAGE,
})
const NAME = /^[0-9a-f]{32}-\d{8}\.json$/

// A spool recorder: every write is kept; `failing` makes the next writes throw; `listed` is what the directory shows.
// `landsThenThrows(n)`: the nth write is recorded, then throws (it reached the disk, the caller was told it failed).
// `listFails`: the directory exists but cannot be listed; `missing`: it does not exist yet.
function spool(
  $: any, on: any,
  opts: { failing?: () => boolean; listed?: () => any[]; landsThenThrows?: (n: number) => boolean; listFails?: () => boolean; missing?: boolean; sid?: () => string } = {},
) {
  const files: { path: string; body: any; attempts?: string[] }[] = []
  const attempts: string[] = [] // every write path tried, landed or not: a name is reserved per attempt
  Object.assign(files, { attempts })
  let writes = 0
  on('turn.complete', () => ({ text: 'a secret answer' }))
  on('session.id', () => ({ value: opts.sid?.() ?? 's1' }) as never)
  on('http.fetch', () => {
    throw new Error('the mod must not touch the network')
  })
  on('ui.status', () => ({ value: undefined }))
  on('fs.exists', () => ({ value: !opts.missing }))
  on('fs.list', () => {
    if (opts.listFails?.()) throw new Error('EIO')
    return { value: opts.listed?.() ?? [] }
  })
  on('fs.write', (_$: any, e: any) => {
    attempts.push(e.path)
    if (opts.failing?.()) throw new Error('disk full')
    files.push({ path: e.path, body: JSON.parse(e.text) })
    if (opts.landsThenThrows?.(++writes)) throw new Error('timeout after the bytes landed')
    return { value: undefined }
  })
  return files
}

test('a finished turn writes one spool file and never touches the network', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  const files = spool($, on)
  await $.turn.complete(done('t1'))
  await $.turn.complete(done('t2'))
  expect(files.length).toBe(2)
  const [a, b] = files
  // the failure prints the path as the engine passed it: the shape, with the nonce and seq folded to F
  expect(a.path.replace(/\\/g, '/').replace(/[0-9a-f]{32}-\d{8}\.json$/, 'F')).toBe(`${DIR}/receipt_spool/F`)
  expect(a.body.generation).toBe(1) // from the g1 directory spawn bound to this chair
  expect(a.body.batch.v).toBe(1)
  expect(a.body.batch.rows[0].key).toBe('s1:main:t1:end')
  expect(a.body.batch.rows[0].usage).toEqual({ input_tokens: 3, output_tokens: 40, cache_read_input_tokens: 9000, cache_creation_input_tokens: 0 })
  expect(JSON.stringify(a.body)).not.toContain('secret')
  // the ring was cleared by the first write; the second file holds only the second turn, under the same nonce, next seq
  expect(b.body.batch.rows.map((r: any) => r.key)).toEqual(['s1:main:t2:end'])
  expect([a.body.seq, b.body.seq]).toEqual([1, 2])
  expect(b.body.nonce).toBe(a.body.nonce)
  expect(b.path).not.toBe(a.path)
  expect(b.body.batch.counts).toEqual({ sent: 1, queued: 1, dropped: 0 })
})

test('a failed write keeps the rows and costs a receipt, never the turn', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  let fail = true
  const files = spool($, on, { failing: () => fail })
  const first = await $.turn.complete(done('t1'))
  expect(first.text).toBe('a secret answer')
  fail = false
  await $.turn.complete(done('t2'))
  expect(files.length).toBe(1)
  // a seq is reserved per attempt, so the file that landed carries the attempt count (here 2: the failed one, then this)
  const tried = (files as any).attempts.filter((p: string) => NAME.test(p.split(/[\\/]/).pop()!))
  expect(tried.length).toBe(2)
  expect(files[0].body.seq).toBe(tried.length)
  expect(files[0].body.batch.rows.map((r: any) => r.key)).toEqual(['s1:main:t1:end', 's1:main:t2:end'])
})

test('a full spool holds the rows in the ring instead of writing', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  let full = true
  const entry = (n: number) => ({ name: `${'a'.repeat(32)}-${String(n).padStart(8, '0')}.json`, kind: 'file', size: 10, mtimeMs: 0, isLink: false })
  const files = spool($, on, { listed: () => (full ? Array.from({ length: 100 }, (_, i) => entry(i + 1)) : []) })
  await $.turn.complete(done('t1'))
  expect(files.length).toBe(0)
  full = false
  await $.turn.complete(done('t2'))
  expect(files[0].body.batch.rows.map((r: any) => r.key)).toEqual(['s1:main:t1:end', 's1:main:t2:end'])
})

test('a directory that exists but cannot be listed is UNKNOWN: nothing is written and the rows stay', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  let broken = true
  const files = spool($, on, { listFails: () => broken })
  await $.turn.complete(done('t1'))
  expect(files.length).toBe(0)
  broken = false
  await $.turn.complete(done('t2'))
  expect(files[0].body.batch.rows.map((r: any) => r.key)).toEqual(['s1:main:t1:end', 's1:main:t2:end'])
})

test('a chair directory with no g<N> writes generation null, a g12 directory writes 12', async ($, on) => {
  mock.env(on, { ROOM_CHAIR_DIR: 'C:/rooms/chairs/eng_x/' })
  mock.clock(on)
  const files = spool($, on)
  await $.turn.complete(done('t1'))
  expect(files[0].body.generation).toBe(null)
  expect(files[0].path.replace(/\\/g, '/').startsWith('C:/rooms/chairs/eng_x/receipt_spool/')).toBe(true)
})

test('a g12 directory writes generation 12', async ($, on) => {
  mock.env(on, { ROOM_CHAIR_DIR: 'C:\\rooms\\chairs\\eng_x\\g12' })
  mock.clock(on)
  const files = spool($, on)
  await $.turn.complete(done('t1'))
  expect(files[0].body.generation).toBe(12)
})

test('rows queued under an old session stay under it: one file per session, never two sessions in one file', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  let sid = 's1'
  let fail = true
  const files = spool($, on, { sid: () => sid, failing: () => fail })
  await $.turn.complete(done('t1')) // queued under s1 through a failed flush
  sid = 's2' // a /clear: a new session
  fail = false
  await $.turn.complete(done('t2'))
  expect(files.map(f => f.body.batch.session_id)).toEqual(['s1', 's2'])
  expect(files[0].body.batch.rows.map((r: any) => r.key)).toEqual(['s1:main:t1:end'])
  expect(files[1].body.batch.rows.map((r: any) => r.key)).toEqual(['s2:main:t2:end'])
  expect(files.map(f => f.body.seq)).toEqual([2, 3]) // seq 1 was the failed attempt at t1; each session's file reserved its own
})

test('the byte cap counts UTF-8 bytes: a file that fits by characters but not by bytes is held', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  const CAP = 8 * 1024 * 1024
  const RESERVE = 32 * 1024
  const wide = '€'.repeat(10) // 10 characters, 30 bytes, and it appears twice in a file (the session id and the row key)
  let used = 0
  const files = spool($, on, { sid: () => wide, listed: () => (used ? [{ name: `${'a'.repeat(32)}-00000001.json`, kind: 'file', size: used, mtimeMs: 0, isLink: false }] : []) })
  await $.turn.complete(done('t1'))
  expect(files.length).toBe(1)
  const text = JSON.stringify(files[0].body)
  const bytes = [...text].reduce((n, ch) => n + (ch.codePointAt(0)! < 0x80 ? 1 : ch.codePointAt(0)! < 0x800 ? 2 : ch.codePointAt(0)! < 0x10000 ? 3 : 4), 0)
  expect(bytes).toBeGreaterThan(text.length + 30) // the characters undercount: that is the case under test
  // leave room for the next file by CHARACTERS (with 5 to spare) but not by BYTES
  used = CAP - RESERVE - text.length - 5
  await $.turn.complete(done('t2'))
  expect(files.length).toBe(1) // held: the byte count, not the character count, decided it
})

test('a directory that is not there yet is empty, and the first write creates it', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  const files = spool($, on, { missing: true })
  await $.turn.complete(done('t1'))
  expect(files.length).toBe(1)
})

test('a write that lands and then throws is never retried under the same name', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  const files = spool($, on, { landsThenThrows: n => n === 1 })
  const first = await $.turn.complete(done('t1'))
  expect(first.text).toBe('a secret answer')
  await $.turn.complete(done('t2'))
  expect(files.length).toBe(2)
  expect(files[1].path).not.toBe(files[0].path) // the retry took the next seq: no file is rewritten
  expect(files.map(f => f.body.seq)).toEqual([1, 2])
  // the retry carries the first turn's row again; the room's row keys make that count once
  expect(files[0].body.batch.rows.map((r: any) => r.key)).toEqual(['s1:main:t1:end'])
  expect(files[1].body.batch.rows.map((r: any) => r.key)).toEqual(['s1:main:t1:end', 's1:main:t2:end'])
})

test('bytes count the file about to be written, and markers have a reserve a batch may not eat', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  const CAP = 8 * 1024 * 1024
  const name = `${'a'.repeat(32)}-00000001.json`
  const fat = (left: number) => [{ name, kind: 'file', size: CAP - left, mtimeMs: 0, isLink: false }]
  // 200 bytes of room: a batch (kilobytes, and past the reserve) is held, a marker (about 120 bytes) fits
  let left = 200
  const files = spool($, on, { listed: () => fat(left) })
  for (let i = 0; i < 201; i++) await $.turn.complete(done(`t${i}`)) // every batch is held, so the ring overflows
  expect(files.some(f => NAME.test(f.path.split(/[\\/]/).pop()!))).toBe(false)
  expect(files.filter(f => /-overflow-\d{8}\.json$/.test(f.path)).length).toBeGreaterThan(0)
  // 50 bytes of room: not even a marker fits
  const before = files.length
  left = 50
  await $.turn.complete(done('late'))
  expect(files.length).toBe(before)
})

test('with no reader the spool plateaus: markers stop at their cap and batches at theirs', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  const entry = (name: string, size = 10) => ({ name, kind: 'file', size, mtimeMs: 0, isLink: false })
  const batches = Array.from({ length: 100 }, (_, i) => entry(`${'a'.repeat(32)}-${String(i + 1).padStart(8, '0')}.json`))
  const markers = () => written.map(f => entry(f.path.split(/[\\/]/).pop()!, JSON.stringify(f.body).length))
  const written = spool($, on, { listed: () => [...batches, ...markers()] })
  for (let i = 0; i < 260; i++) await $.turn.complete(done(`t${i}`)) // the batch cap holds every row: the ring overflows from row 201
  expect(written.some(f => NAME.test(f.path.split(/[\\/]/).pop()!))).toBe(false) // no batch file past the cap
  expect(written.length).toBe(20) // the marker cap, then nothing more: the directory plateaus at 100 batches + 20 markers
  expect(written.reduce((n, f) => n + JSON.stringify(f.body).length, 0)).toBeLessThan(20 * 400) // and the markers' bytes with it
})

test('rows lost past the ring ride a marker, each revision its own file', async ($, on) => {
  mock.env(on, ENV)
  mock.clock(on)
  let fail = true
  const files = spool($, on, { failing: () => fail })
  for (let i = 0; i < 201; i++) await $.turn.complete(done(`t${i}`)) // 201 rows into a ring of 200: the oldest is dropped
  fail = false
  await $.turn.complete(done('last')) // 202nd row, one more dropped
  const marker = files.filter(f => /-overflow-\d{8}\.json$/.test(f.path))
  expect(marker.length).toBe(1)
  // a rev is reserved per ATTEMPT, so the landed marker's name is the attempt count: the flush after the first loss failed
  // (one attempt) and the last turn's landed (the second); the 200 flushes before the first loss had nothing to report
  const markerTries = (files as any).attempts.filter((p: string) => /-overflow-\d{8}\.json$/.test(p))
  expect(markerTries.length).toBe(2)
  expect(marker[0].path.endsWith(`-overflow-${String(markerTries.length).padStart(8, '0')}.json`)).toBe(true)
  expect(marker[0].body.rev).toBe(markerTries.length)
  expect(marker[0].body.batch.counts).toEqual({ dropped: 2 })
  expect(marker[0].body.batch.rows).toEqual([])
  expect(files.some(f => NAME.test(f.path.split(/[\\/]/).pop()!))).toBe(true)
})
