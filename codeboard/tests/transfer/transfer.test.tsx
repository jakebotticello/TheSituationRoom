// Packages and publications from the workspace's side: what is sent, and what the person is told.
import {act, type ReactNode} from "react";
import {createRoot, type Root} from "react-dom/client";
import {afterEach, describe, expect, it, vi} from "vitest";
import type {HostBridge} from "../../src/contracts/bridge.ts";
import type {Share, VersionRecord} from "../../src/contracts/types.ts";
import {SharePanel} from "../../src/transfer/SharePanel.tsx";
import {ExportPackage, ImportPackage} from "../../src/transfer/TransferPanel.tsx";
import fixture from "../fixtures/board_v1.json";

(globalThis as {IS_REACT_ACT_ENVIRONMENT?: boolean}).IS_REACT_ACT_ENVIRONMENT = true;

const record = {boardId: "board-v1", version: 2, document: fixture} as unknown as VersionRecord;

let root: Root | undefined;
afterEach(() => {
  act(() => root?.unmount());
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function show(view: (bridge: HostBridge) => ReactNode, answers: Record<string, (args: any) => unknown>) {
  const sent: {call: string; args: any}[] = [];
  const bridge = {
    arc: "HARNESS_demo", theme: () => "light" as const, subscribe: () => () => {},
    call: async (call: string, args: any) => (sent.push({call, args}), answers[call](args)),
  } as unknown as HostBridge;
  const place = document.body.appendChild(document.createElement("div"));
  root = createRoot(place);
  await act(async () => root!.render(view(bridge)));
  const press = async (name: string) => act(async () => [...place.querySelectorAll("button")].find((held) => held.textContent === name)!.click());
  return {place, press, sent};
}

describe("packages", () => {
  it("downloads the open version and names what is missing", async () => {
    vi.stubGlobal("URL", Object.assign(URL, {createObjectURL: () => "blob:one", revokeObjectURL: () => {}}));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const {press, sent, place} = await show((bridge) => <ExportPackage bridge={bridge} record={record} />, {
      "transfer.export": () => ({package: {name: "a.codeboard.zip", mediaType: "application/zip", base64: btoa("zip")}, missing: ["image in 'img1'"]}),
    });
    await press("Download v2 as a package");
    expect(sent).toEqual([{call: "transfer.export", args: {boardId: "board-v1", version: 2}}]);
    expect(click).toHaveBeenCalledOnce();
    expect(place.textContent).toContain("image in 'img1'");
  });

  it("imports the chosen file's bytes", async () => {
    const {place, sent} = await show((bridge) => <ImportPackage bridge={bridge} />, {"transfer.import": () => ({receipt: {}, missing: []})});
    const input = place.querySelector("input")!;
    Object.defineProperty(input, "files", {value: [new Blob(["zip"])]});
    await act(async () => void input.dispatchEvent(new Event("change", {bubbles: true})));
    await vi.waitFor(async () => {
      await act(async () => {});
      expect(place.textContent).toContain("Nothing is missing.");
    });
    expect(sent[0].args.base64).toBe(btoa("zip"));
  });
});

describe("shares", () => {
  it("says what will be published, shows the link once and revokes", async () => {
    const shares: Share[] = [];
    const {press, place, sent} = await show((bridge) => <SharePanel bridge={bridge} record={record} />, {
      "share.list": () => ({shares: [...shares]}),
      "share.publish": () => {
        const share = {id: "s1", boardId: "board-v1", version: 2, at: "2026-12-04T09:00:00Z", revoked: false};
        shares.push(share);
        return {share: {...share, url: "/share/abc"}};
      },
      "share.revoke": () => (shares[0] = {...shares[0], revoked: true}, {share: shares[0]}),
    });
    expect(place.textContent).toMatch(/Publishing freezes v2: the board, \d+ source excerpts from \d+ files, and \d+ images/);
    await press("Publish v2");
    expect(place.querySelector<HTMLInputElement>("input")!.value).toBe(`${window.location.origin}/share/abc`);
    await press("Revoke");
    expect(sent.find((held) => held.call === "share.revoke")!.args.shareId).toBe("s1");
    expect(place.textContent).toContain("revoked");
    expect(place.querySelector("input")).toBeNull();
  });
});
