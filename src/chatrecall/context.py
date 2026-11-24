"""Memory packages: the most relevant parts of your saved chats on one topic, within a size budget.

Used by the ``recall_context`` MCP tool and by ``chatrecall context`` (the copy-and-paste fallback for
models that can't call tools). Built with the same rules as search (``chatrecall.recall``):

* original chats only: lookup chats (retellings by a model) and incognito chats are left out;
* each chat's best part first, then more from the same chats, then other chats;
* a matching message travels with its neighbor, so a question comes with its answer.

Sizes are in tokens, the units models count text in, estimated as characters ÷ 4 (no tokenizer needed).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from chatrecall.core import Archive, StoredConversation, StoredMessage
from chatrecall.export import app_name
from chatrecall.recall import rank

DEFAULT_BUDGET = 2_000
MIN_BUDGET = 300
MAX_BUDGET = 8_000
ROLE_LABELS = {"user": "User", "assistant": "Assistant", "system": "System prompt", "tool": "Tool output"}
_MIN_CUT = 80  # don't cut a message to less than this many tokens


def tokens(text: str) -> int:
    """A standard estimate: about 4 characters per token for English text."""
    return (len(text) + 3) // 4


@dataclass
class Package:
    topic: str
    budget: int
    text: str
    tokens: int = 0
    chats: list[int] = field(default_factory=list)  # chat IDs included, in order
    messages: int = 0  # messages included (whole or cut)
    left_out: list[int] = field(default_factory=list)  # matching chats that didn't fit
    lookups_left_out: int = 0
    saved: list[str] = field(default_factory=list)  # saved packages included, by name

    @property
    def empty(self) -> bool:
        return not self.chats and not self.saved


def _date(ms: int | None) -> str | None:
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d") if ms else None


def _chat_heading(conv: StoredConversation) -> str:
    when = _date(conv.updated_at or conv.created_at or conv.first_seen_at)
    where = f"{app_name(conv.source)} app, {when}" if when else f"{app_name(conv.source)} app"
    return f'## Chat {conv.id}: "{conv.title or "(untitled)"}" ({where})'


def _line(m: StoredMessage, text: str | None = None) -> str:
    return f"{ROLE_LABELS.get(m.role, m.role)}: {(m.content if text is None else text).strip()}"


def build_package(
    conn: sqlite3.Connection,
    topic: str,
    *,
    budget: int = DEFAULT_BUDGET,
    app: str | None = None,
    created_before: int | None = None,
    include_saved: bool = True,
) -> Package:
    """Assemble a package for ``topic`` that fits ``budget`` tokens (clamped to MIN..MAX_BUDGET).

    Saved packages about the topic come in too: trusted ones (the user's, or approved) first, then the
    chats, then a model's unchecked packages at the end if there's room, labeled as such.
    """
    from chatrecall import packages  # (packages imports this module)

    budget = max(MIN_BUDGET, min(int(budget), MAX_BUDGET))
    r = rank(conn, topic, limit=80, app=app, created_before=created_before, originals_only=True)
    pkg = Package(topic=topic, budget=budget, text="", lookups_left_out=len(r.collapsed))
    header = (
        f'# Memory package: "{topic}"\n'
        "Background from the user's earlier chats, saved by ChatRecall. It's what was said at the time,"
        " which may have changed since."
    )
    archive = Archive(conn)
    convs: dict[int, StoredConversation] = {}
    msgs: dict[int, list[StoredMessage]] = {}
    chosen: dict[int, dict[int, str | None]] = {}  # chat -> {message index: text (None = whole)}
    order: list[int] = []  # chats in the order they were first included
    used = tokens(header) + 40  # room for the footer
    saved = packages.for_topic(conn, topic) if include_saved else []
    trusted = [p for p in saved if p.trusted]
    unchecked = [p for p in saved if not p.trusted]
    saved_parts: list[str] = []  # trusted packages, shown before the chats
    late_parts: list[str] = []  # unchecked model packages, shown after the chats

    def saved_section(p, room: int) -> str | None:
        heading = f'## Saved package: "{p.name}" ({p.label()})'
        text = f"{heading}\n\n{p.body.strip()}"
        if tokens(text) + 2 <= room:
            return text
        if room - tokens(heading) >= _MIN_CUT:
            return f"{heading}\n\n{p.body.strip()[: max((room - tokens(heading)) * 4 - 60, 0)].rstrip()} …(cut to fit the budget)"
        return None

    for p in trusted:  # the user's own background on this topic goes first
        section = saved_section(p, budget - used)
        if section:
            saved_parts.append(section)
            pkg.saved.append(p.name)
            used += tokens(section) + 2
    matched: list[int] = []  # every chat with a match, in rank order
    skipped: list[tuple[int, list[int]]] = []  # pieces that didn't fit whole, best first

    def heading_cost(cid: int) -> int:
        return 0 if cid in chosen else tokens(_chat_heading(convs[cid])) + 2

    def take(cid: int, i: int, text: str | None = None) -> None:
        chosen.setdefault(cid, {})[i] = text
        if cid not in order:
            order.append(cid)

    for hit in r.hits:
        cid = hit.conversation_id
        if cid not in msgs:
            conv = archive.get_conversation_by_id(cid)
            if conv is None:
                continue
            convs[cid], msgs[cid] = conv, archive.messages(cid)
        if cid not in matched:
            matched.append(cid)
        chat = msgs[cid]
        idx = next((i for i, m in enumerate(chat) if m.id == hit.message_id), None)
        if idx is None:
            continue
        # The matching message and its neighbor: a question with its answer, an answer with its question.
        unit = [idx]
        if chat[idx].role == "user" and idx + 1 < len(chat) and chat[idx + 1].role != "user":
            unit.append(idx + 1)
        elif chat[idx].role != "user" and idx > 0 and chat[idx - 1].role == "user":
            unit.insert(0, idx - 1)
        new = [i for i in unit if i not in chosen.get(cid, {})]
        if not new:
            continue
        cost = heading_cost(cid) + sum(tokens(_line(chat[i])) + 1 for i in new)
        if used + cost <= budget:
            for i in new:
                take(cid, i)
            used += cost
        else:
            skipped.append((cid, new))  # try smaller pieces further down first

    # Fill what's left with the best piece that didn't fit: whole messages while they fit, then one cut.
    for cid, new in skipped:
        new = [i for i in new if i not in chosen.get(cid, {})]
        if not new or budget - used - heading_cost(cid) < _MIN_CUT:
            continue
        used += heading_cost(cid)
        for i in new:
            m = msgs[cid][i]
            cost = tokens(_line(m)) + 1
            if used + cost <= budget:
                take(cid, i)
                used += cost
                continue
            room = budget - used
            if room >= _MIN_CUT:
                take(
                    cid, i, m.content.strip()[: max(room * 4 - 60, 0)].rstrip() + " …(cut to fit the budget)"
                )
                used = budget
            break
        break

    for p in unchecked:  # a model's unchecked packages: only after the chats, and only if there's room
        section = saved_section(p, budget - used)
        if section:
            late_parts.append(section)
            pkg.saved.append(p.name)
            used += tokens(section) + 2

    pkg.left_out = [c for c in matched if c not in chosen]
    if not order and not pkg.saved:
        pkg.text = f'No saved chats match "{topic}". Try other keywords or fewer words.'
        if pkg.lookups_left_out:
            pkg.text += " (Only earlier lookups matched, and packages leave those out.)"
        pkg.tokens = tokens(pkg.text)
        return pkg

    parts = [header, *saved_parts]
    for cid in order:
        chat = msgs[cid]
        lines = [_chat_heading(convs[cid])]
        last = None
        for i in sorted(chosen[cid]):
            if last is not None and i > last + 1:
                lines.append("…")
            lines.append(_line(chat[i], chosen[cid][i]))
            last = i
        parts.append("\n\n".join(lines))
        pkg.messages += len(chosen[cid])
    parts += late_parts
    notes = []
    if pkg.left_out:
        ids = ", ".join(map(str, pkg.left_out[:8])) + (", …" if len(pkg.left_out) > 8 else "")
        n = len(pkg.left_out)
        notes.append(
            f"Not included, to stay within {budget} tokens: {n} more matching chat{'s' if n != 1 else ''} (chat {ids})."
        )
    if pkg.lookups_left_out:
        n = pkg.lookups_left_out
        notes.append(
            f"Left out {n} earlier lookup chat{'s' if n != 1 else ''}, which only repeat other chats."
        )
    if notes and tokens("\n\n".join([*parts, "---\n" + "\n".join(notes)])) <= budget:
        parts.append("---\n" + "\n".join(notes))
    pkg.text = "\n\n".join(parts) + "\n"
    pkg.tokens = tokens(pkg.text)
    pkg.chats = order
    return pkg
