// P51 B4: the team chip on a roster row (display only). `team`, `team_label` and `lead` come from seats.annotate; a seat on no
// team gets no chip, and a team with no LEAD says so (zero LEAD is legal; nobody on it has team authority).
import {esc} from "../links.js";

export const TEAM_TIP = "Team members route @team_<id> mail and are managed by their LEAD. The gates (REVW, QC_A, VALI, Desk) are shared by every team in this release.";

export function teamChipText(r) {
  if (!r?.team) return "";
  return `${r.team_label || r.team} · ${r.lead ? `LEAD ${r.lead}` : "no lead"}`;
}

export function teamChip(r) {
  const text = teamChipText(r);
  return text ? `<span class="chip team-chip" title="${esc(`${text} · ${TEAM_TIP}`)}">${esc(text)}</span>` : "";
}
