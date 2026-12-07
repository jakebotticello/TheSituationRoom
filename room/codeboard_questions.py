"""P52-10: a person's question to a chair about a board. The question is a real room message to that chair, logged in
the same transaction as the discussion kept beside the board; the chair answers with an ordinary say to jake that cites
it.

    questions = codeboard_questions.Questions(boards, quote, chairs)
    questions.handlers()                         # ask.send, ask.list

quote(ctx, sources) is the Boards quote seam (P52-3). chairs(arc) -> the ids of the chairs that can be asked."""
import secrets

from . import codeboard_model as model, config, conversation, db
from .codeboard_activity import blocks_of
from .store import utc_now

QUOTE_WIDTH = 200
REPLY_PAGE, REPLY_PAGES = 200, 10


def _refuse(code, detail):
    raise model.CodeboardError(code, detail)


def _pins(blocks, ident, inherited):
    """The pins in force inside block `ident`: the board's, overridden by each section down to it. None: no such block."""
    for block in blocks:
        held = {**inherited, **block.get("pins", {})}
        if block["id"] == ident:
            return held
        found = _pins(block.get("children", []), ident, held)
        if found is not None:
            return found
    return None


def _pin(document, context):
    """The revision the asked-about reference means: the one the document resolves this very reference to, refused where
    it resolves it to more than one; else what it names itself, else what is in force in the block asked about."""
    ref, block_id = context["ref"], context.get("blockId")
    pins = [found["pin"] for found in model.source_refs(document)
            if found["ref"] == ref and block_id in (None, found["owner"])]
    if pins:
        if any(pin != pins[0] for pin in pins):
            _refuse("invalid", f"'{ref['path']}' lines {ref['startLine']}-{ref['endLine']} are referenced there at"
                               " differing revisions")
        return pins[0]
    inherited = _pins(document["blocks"], block_id, document["pins"]) if block_id else document["pins"]
    pin = ref.get("pin") or inherited.get(ref["side"])
    return pin or _refuse("invalid", f"nothing pins the {ref['side']} side of '{ref['path']}'")


def _named(rev):
    return f"{rev['repo']} " + (f"commit {rev['commit']}" if "commit" in rev else f"snapshot {rev['snapshot']}")


def _clipped(line):
    return line if len(line) <= QUOTE_WIDTH else line[:QUOTE_WIDTH] + "…"


def _quoted(line):
    return "> " + _clipped(line)


def _message(document, version, context, text):
    title = _clipped(" ".join(document["title"].split()))      # a chair may have written it, and the say is the owner's
    lines = [f"Code Map question on board '{title}' ({document['id']} v{version})"]
    if "blockId" in context:
        kind = blocks_of(document["blocks"])[context["blockId"]]["kind"]
        lines.append(f"block {context['blockId']} ({kind})")
    if "ref" in context:
        ref = context["ref"]
        lines.append(f"source {ref['path']} lines {ref['startLine']}-{ref['endLine']}, {ref['side']}: {_named(ref['pin'])}")
        ends = [ref["quote"]["first"], ref["quote"]["last"]]
        lines += [_quoted(line) for line in (ends if ref["endLine"] > ref["startLine"] else ends[:1])]
    if "comparison" in context:
        pair = context["comparison"]
        lines.append(f"comparing {_named(pair['base'])} with {_named(pair['head'])}")
    lines += ["", text, "", "Answer with a say to jake that cites this message's id in refs."]
    return "\n".join(lines)


class Questions:
    def __init__(self, boards, quote, chairs):
        self.boards, self.quote, self.chairs = boards, quote, chairs

    def handlers(self):
        return {"ask.send": self.send, "ask.list": self.listing}

    def send(self, ctx, args):
        """The asker is the caller the room identified, and only a person: a chair asks with the room's say."""
        if ctx.actor["kind"] != "human":
            _refuse("forbidden", "only a person asks a question through a board; a chair asks with the room's say")
        board_id, version, to, text = args["boardId"], args["version"], args["to"], args["text"]
        said = []

        def prepare():
            if to not in self.chairs(ctx.arc):
                _refuse("not_found", f"no chair '{to}' to ask in {ctx.arc}")
            if len(text.encode("utf-8")) > config.JAKE_BODY_CAP:
                _refuse("invalid", f"the question is over {config.JAKE_BODY_CAP} bytes")
            document = self.boards.record(ctx, board_id, version)["document"]
            context = self._context(ctx, document, args["context"])
            body = _message(document, version, context, text)

            def work(tx, event):
                ident, at = secrets.token_hex(16), utc_now()
                message = tx.event(frm=ctx.actor["id"], to=[to], kind="say", arc=ctx.arc, body=body,
                                   meta={"codeboard_ask": {"discussion": ident, "boardId": board_id,
                                                           "version": version}})
                discussion = {"id": ident, "boardId": board_id, "version": version, "context": context, "to": to,
                              "event": message["id"], "text": text, "at": at}
                self.boards.save_discussion(tx, ctx, discussion)
                said.append(message)
                return {"requestId": args["requestId"], "event": event["id"], "replayed": False, "destination": to,
                        "discussion": dict(discussion, replies=[])}
            return work

        result = self.boards.write(ctx, "ask.send", args, prepare, about=(board_id, None))
        if said and not result["replayed"]:
            db._jake_mail(self.boards.stream, {"frm": said[0]["from"]})      # as any message of the owner's wakes the room
            db.publish(self.boards.log, self.boards.stream, said[0])
        return result

    def _context(self, ctx, document, context):
        """What was asked about, checked against that board version, its source reference pinned and quoted by the room
        so the discussion reopens on the same lines."""
        context = dict(context)
        block_id = context.get("blockId")
        if block_id is not None and block_id not in blocks_of(document["blocks"]):
            _refuse("not_found", f"board '{document['id']}' has no block '{block_id}' at that version")
        if "ref" in context:
            pin = _pin(document, context)
            source = {"owner": block_id or document["id"], "ref": context["ref"], "pin": pin, "repinned": False}
            read = self.quote(ctx, [source])[0]
            context["ref"] = dict(context["ref"], pin=pin, quote={"first": read["first"], "last": read["last"]})
        return context

    def listing(self, ctx, args):
        """A board's discussions, oldest first, each with the destination's says to jake that cite its question."""
        discussions = self.boards.discussions(ctx, args["boardId"])
        asked = {}
        for found in discussions:
            asked.setdefault(found["to"], found["event"])               # the first, so the oldest, asked of each chair
        heard = {chair: self._said(ctx.arc, chair, int(first.removeprefix("room:"))) for chair, first in asked.items()}
        for found in discussions:
            found["replies"] = [{"event": ev["id"], "from": ev["from"], "text": ev["body"], "at": ev["ts"]}
                                for ev in heard[found["to"]] if found["event"] in ev["refs"]]
        return {"discussions": discussions}

    def _said(self, arc, chair, since):
        """The chair's messages to jake after event `since`, oldest first, from its Conversation's index; at most
        REPLY_PAGES pages back."""
        out, before = [], None
        for _ in range(REPLY_PAGES):
            events, before, more = conversation.page(self.boards.log, arc, chair, REPLY_PAGE, before)
            out[:0] = [ev for ev in events if ev["from"] == chair and ev["source"]["rowid"] > since]
            if not more or events[0]["source"]["rowid"] <= since:
                break
        return out
