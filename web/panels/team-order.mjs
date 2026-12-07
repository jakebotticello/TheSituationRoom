// The dashboard Roster's order (oc room:134483, note room:134073). Pinned seats float to the top as their own group;
// arrows and drag move a seat within its group through move(); a seat with no saved place sorts by its best role.
// The saved value is {order: [row keys], pins: [row keys]}; the caller stores it.

const RANK = {OC: 0, REV: 1, DESK: 2, QC: 3, QCA: 3, VAL: 4};   // QCA is oc#185's name for QC

export const rowKey = (r) => `${encodeURIComponent(r.arc || "")}:${encodeURIComponent(r.instance || r.chair || "")}`;
export const rolesOf = (r) => (Array.isArray(r.seat_roles) && r.seat_roles.length ? r.seat_roles : [r.role || r.seat])
  .filter(Boolean).map((x) => String(x).toUpperCase());
export const rank = (r) => Math.min(5, ...rolesOf(r).map((x) => RANK[x] ?? 5));
const byDefault = (a, b) => rank(a) - rank(b)
  || String(a.chair || a.instance || "").localeCompare(String(b.chair || b.instance || ""));

// Saved seats keep their saved order; a seat the order doesn't know goes after them, by default rank.
export function arrange(rows, saved = {order: [], pins: []}) {
  const at = new Map(saved.order.map((key, i) => [key, i])), pins = new Set(saved.pins);
  const sorted = [...rows].sort((a, b) => {
    const ai = at.get(rowKey(a)), bi = at.get(rowKey(b));
    return ai == null && bi == null ? byDefault(a, b) : ai == null ? 1 : bi == null ? -1 : ai - bi;
  });
  return [...sorted.filter((r) => pins.has(rowKey(r))), ...sorted.filter((r) => !pins.has(rowKey(r)))];
}

// The keys of `key`'s group (pinned or not), in displayed order.
export function groupOf(rows, saved, key) {
  const pinned = saved.pins.includes(key);
  return arrange(rows, saved).map(rowKey).filter((k) => saved.pins.includes(k) === pinned);
}

// The one move: `key` to position `to` of its own group. Returns the new saved value, or null when the move is
// refused (outside the group, or no change). The saved order becomes the whole displayed order.
export function move(rows, saved, key, to) {
  const group = groupOf(rows, saved, key), from = group.indexOf(key);
  if (from < 0 || to < 0 || to >= group.length || to === from) return null;
  group.splice(from, 1); group.splice(to, 0, key);
  const shown = arrange(rows, saved).map(rowKey), pinned = saved.pins.includes(key);
  const others = shown.filter((k) => saved.pins.includes(k) !== pinned);
  return {order: pinned ? [...group, ...others] : [...others, ...group], pins: [...saved.pins]};
}

// An arrow: one step up (-1) or down (+1) within the group.
export const step = (rows, saved, key, delta) => move(rows, saved, key, groupOf(rows, saved, key).indexOf(key) + delta);

// A drop on `target`: the same move, refused across groups.
export function dropOn(rows, saved, key, target) {
  if (saved.pins.includes(key) !== saved.pins.includes(target)) return null;
  return move(rows, saved, key, groupOf(rows, saved, key).indexOf(target));
}

// Pin puts the seat at the end of the pinned group; unpin puts it at the top of the rest.
export function togglePin(rows, saved, key) {
  const pins = saved.pins.includes(key) ? saved.pins.filter((k) => k !== key) : [...saved.pins, key];
  return {order: arrange(rows, saved).map(rowKey), pins};
}
