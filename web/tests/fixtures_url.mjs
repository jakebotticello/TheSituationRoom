// fixtures_url.mjs — the ONE test-side predicate for "this URL is the fixtures page", the literal contract room.js reads
// (`PARAMS.get("fixtures") === "1"`, web/room.js:18). A test's own `/[?&]fixtures=1\b/` also passes "fixtures=1.5" and
// "fixtures=1%20", which the page does not treat as fixtures, so a run could POST to the live daemon (cc1#18).
export const isFixturesUrl = (url) => {
  try { return new URL(url).searchParams.get("fixtures") === "1"; } catch { return false; }
};
