"""Replay bounded, explicit user-defined state changes, name mappings and list operations."""
from collections import Counter
import json
import re
import unicodedata


_WORD = r"[^\W\d_][\w-]{0,27}"
_ITEM = rf"({_WORD})"
_LIST = r"([^.!?;]{1,220})"
_NUMBERS = {w: i for digits in ("zero one two three four five six seven eight nine ten",
                                 "không một hai ba bốn năm sáu bảy tám chín mười")
            for i, w in enumerate(digits.split())}
_COUNT = r"([0-9]{1,2}|" + "|".join(_NUMBERS) + ")"
_ARRAY = (r"(?:(?:give|return|output) (?:only )?(?:a )?json array(?: only)?|"
          r"chỉ (?:trả(?: về)?|ghi) (?:một )?mảng json)")
_NAME_ONLY = r"(?:(?:just |only )?(?:the )?name(?: only)?|chỉ (?:ghi|trả lời) tên)"
_PRONOUNS = {"i", "me", "you", "he", "him", "she", "her", "it", "we", "us", "they", "them"}
_NUMBER_ONLY = r"(?:number only|digits only|integer only|chỉ ghi số|only the number)"
_BINARY = {frozenset(pair.split()) for pair in ("on off", "open closed", "true false", "yes no",
                                                "sáng tắt", "bật tắt", "mở đóng", "khóa mở")}


def _match(pattern, text):
    return re.fullmatch(pattern, text, re.I)


def _require(condition):
    if not condition:
        raise ValueError


def _n(word):
    return int(word) if word.isdigit() else _NUMBERS[word.casefold()]


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def _items(raw, *, names=False):
    items = re.split(r", *(?:(?:and|và) )?| (?:and|và) ", raw, flags=re.I)
    _require(1 <= len(items) <= 36 and all(_match(_WORD, x) for x in items))
    if names:
        _require(all(x[0].isupper() for x in items) and len({x.casefold() for x in items}) == len(items))
    return items


def _unique(items):
    # Do not decide whether differently capitalized tokens identify the same person.
    _require(len(set(items)) == len({x.casefold() for x in items}))


def _mapping(lines, pattern, reverse=False):
    pairs = {}
    for line in lines:
        m = _match(pattern, line)
        _require(m)
        key, value = reversed(m.groups()) if reverse else m.groups()
        _require(key != value and key not in pairs and key[0].isupper() and value[0].isupper())
        pairs[key] = value
    _unique([*pairs, *pairs.values()])
    return pairs


def _path(edges, first):
    path = [first]
    while path[-1] in edges:
        target = edges[path[-1]]
        _require(target not in path)
        path.append(target)
    return path


def _records(lines):
    """Replay explicit changes independently for each single-word field."""
    ask = _match(rf"(?:return|give|output) only (?:the )?(?:current|latest) {_ITEM}|"
                 rf"chỉ (?:ghi|trả lời) {_ITEM} (?:hiện tại|mới nhất)", lines[-1])
    if not ask:
        return
    values = {}
    for instruction in lines[:-1]:
        for line in instruction.split(", "):
            if m := _match(rf"(?:the )?{_ITEM}(?: is | là | ?= ?){_ITEM}", line):
                field = m[1].casefold()
                _require(field not in values)
                values[field] = [m[2]]
            elif m := _match(rf"(?:(?:correction|đính chính): )?(?:update|change|switch|đổi|sửa) "
                             rf"(?:the )?{_ITEM} (?:to|sang|thành) {_ITEM}", line):
                values[m[1].casefold()].append(m[2])
            elif m := _match(rf"(?:undo (?:the )?last change to|hoàn tác thay đổi cuối của) {_ITEM}", line):
                field = m[1].casefold()
                _require(len(values[field]) > 1)
                values[field].pop()
            else:
                return
    field = (ask[1] or ask[2]).casefold()
    if field in values and len(lines) >= 3:
        return values[field][-1]


def _references(lines):
    """Follow links in the requested direction. Do not resolve ambiguous identities by recency."""
    facts, ask = lines[:-1], lines[-1]
    if m := _match(rf"(?:name|give|return) only the (manager of (?:the )?)?manager of {_ITEM}('s (?:direct )?manager)?",
                   ask):
        subject = m[2]
        if facts and _match(rf"{_WORD}'s", facts[-1]):
            _require(facts[-1] == subject + "'s")
            facts = facts[:-1]
        edges = _mapping(facts, rf"{_ITEM} reports to {_ITEM}")
        _require(all(name.casefold() not in _PRONOUNS for name in (*edges, *edges.values())))
        for person in edges:
            _path(edges, person)
        return _path(edges, subject)[1 + bool(m[1]) + bool(m[3])]
    if m := _match(rf"(?:give|return) only (?:the )?current ({_WORD}) name", ask):
        reference = _match(rf"(?:my |the )?(?:old )?(?:ticket|map|label|sign) (?:says|shows|reads) {_ITEM}", facts[-1])
        first = _match(rf"(?:the )?{re.escape(m[1])} (?:once |formerly )?called {_ITEM} (?:became|was renamed) {_ITEM}",
                       facts[0])
        _require(reference and first)
        names = list(first.groups())
        for fact in facts[1:-1]:
            change = _match(rf"{_ITEM} (?:has (?:since )?been renamed|was renamed|became) (?:to )?{_ITEM}", fact)
            _require(change and change[1] == names[-1])
            names.append(change[2])
        _require(len(set(x.casefold() for x in names)) == len(names) and reference[1] in names)
        return names[-1]
    if m := _match(r"json only with real names under (writer|artist) and (writer|artist)", ask):
        credits = _match(rf"(?:written by|author:) {_ITEM}, (?:illustrated by|artist:) {_ITEM}", facts[-1])
        aliases = _mapping(facts[:-1], rf"{_ITEM} is {_ITEM}'s (?:pen name|alias|pseudonym)")
        _require(credits and m[1].casefold() != m[2].casefold() and not set(aliases).intersection(aliases.values()))
        roles = {"writer": aliases[credits[1]], "artist": aliases[credits[2]]}
        return _json({key: roles[key.casefold()] for key in m.groups()})
    if _match(r"chỉ ghi số người khác nhau(?: đã ký)?", ask):
        signed = _match(rf"(?:có )?{_COUNT} (?:dòng|tên) {_LIST}", facts[-1])
        distinct = _match(rf"{_ITEM} và {_ITEM} là hai người khác nhau", facts[-2])
        _require(signed and distinct)
        aliases = _mapping(facts[:-2], rf"{_ITEM} là (?:biệt danh|tên gọi khác) của {_ITEM}")
        people = _items(signed[2])
        _require(len(people) == _n(signed[1]) and distinct[1].casefold() != distinct[2].casefold() and aliases
                 and set(aliases.values()) <= set(distinct.groups()) and not set(aliases).intersection(distinct.groups()))
        identities = {aliases.get(person, person) for person in people}
        _require(identities <= set(distinct.groups()))
        return str(len(identities))
    if _match(r"(?:return|give) only (?:the )?actors?' names as a json array in entrance order", ask):
        cast = _mapping(facts[:-1], rf"{_ITEM} (?:plays|portrays) {_ITEM}", reverse=True)
        enter = _match(rf"{_ITEM} enters first, followed by {_LIST}", facts[-1])
        _require(enter)
        roles = [enter[1], *_items(enter[2], names=True)]
        _require(len(set(roles)) == len(roles))
        return _json([cast[x] for x in roles])
    if m := _match(rf"who (?:holds|has) the {_ITEM} now\? {_NAME_ONLY}", ask):
        item = re.escape(m[1])
        first = _match(rf"{_ITEM} (?:holds|has) the {item}", facts[0])
        _require(first and first[1].casefold() not in _PRONOUNS)
        holder = first[1]
        for line in facts[1:]:
            move = _match(rf"{_ITEM} (?:passed|gave|handed) (?:it|the {item}) to {_ITEM}", line)
            _require(move and move[1] == holder and move[2].casefold() != holder.casefold())
            _require(move[2].casefold() not in _PRONOUNS)
            holder = move[2]
        return holder


def _queue(lines):
    initial = _match(rf"(?:the (?:line|queue|waiting list) is|(?:hàng đợi|danh sách chờ)(?: lần lượt)? là) {_LIST}",
                     lines[0])
    if not initial:
        return
    queue = _items(initial[1], names=True)
    rotating = False
    for event in lines[1:-1]:
        if _match(r"after (?:a|each) turn each person rejoins at the end", event):
            _require(not rotating)
            rotating = True
        elif m := _match(rf"{_COUNT} (?:complete )?turns?", event):
            _require(rotating and queue)
            n = _n(m[1]) % len(queue)
            queue = queue[n:] + queue[:n]
        elif m := _match(rf"(?:xe đón|đã đón) {_COUNT} người đầu|(?:serve|remove) the first {_COUNT}", event):
            n = _n(m[1] or m[2])
            # In a rotating queue service may be a turn, not a departure.
            _require(not rotating or event.casefold().startswith("remove "))
            _require(n <= len(queue))
            del queue[:n]
        elif m := _match(rf"{_ITEM} (?:đến xếp cuối|xếp cuối|joins at the end|joins the queue)", event):
            _require(m[1][0].isupper() and m[1].casefold() not in {x.casefold() for x in queue})
            queue.append(m[1])
        elif m := _match(rf"(?:có một chỗ trống nên )?{_ITEM} (?:được nhận|was served)", event):
            _require(not rotating and queue.pop(0) == m[1])
        elif m := _match(rf"{_ITEM} (?:rút|bỏ hàng|withdraws|left the queue)", event):
            queue.remove(m[1])
        else:
            return
    if _match(r"(?:who is (?:at the front|next)(?: now)?|(?:nếu thêm một chỗ nữa thì )?ai được nhận tiếp)\? "
              + _NAME_ONLY, lines[-1]):
        return queue[0]
    if _match(_ARRAY + r" (?:of names (?:in queue order|from the front)|tên (?:những người )?còn đợi, từ đầu hàng)",
              lines[-1]):
        return _json(queue)


def _edits(lines):
    """Keep the redo branch only until another edit. A checkpoint outlives unsaved changes."""
    change = _match(rf"(?:i )?changed (?:the |my )?({_WORD}(?: {_WORD})?) from {_ITEM} to {_ITEM}", lines[0])
    start = _match(rf"(?:the |my )?{_WORD} (?:started|was initially) {_ITEM}|"
                   rf"ban đầu {_WORD} ở trạng thái {_ITEM}", lines[0])
    if change:
        versions = [change[2], change[3]]
    elif start:
        versions = [start[1] or start[2]]
    else:
        return
    redo = []
    checkpoint = None
    saves_finished = False
    for line in lines[1:-1]:
        if _match(r"no further saves", line) and checkpoint:
            saves_finished = True
            continue
        for event in re.split(r",? then | and (?=saved )| rồi ", line, flags=re.I):
            if _match(r"undo(?: just)?(?: (?:my |the )?(?:last|most recent) (?:edit|change))?|"
                      r"hoàn tác(?: (?:lần )?thay đổi cuối)?", event):
                _require(len(versions) > 1)
                redo.append(versions.pop())
            elif _match(r"redo(?: (?:the )?last (?:edit|change))?|làm lại", event):
                versions.append(redo.pop())
            elif _match(r"(?:i )?saved? (?:a |the )?checkpoint|lưu trạng thái", event):
                _require(not saves_finished)
                checkpoint = versions[-1]
            elif _match(r"restore (?:the )?(?:saved )?checkpoint|khôi phục trạng thái đã lưu", event):
                _require(checkpoint)
                versions, redo = [checkpoint], []
            else:
                if m := _match(rf"(?:i )?(?:tried|set (?:it|the state) to|changed it to|"
                               rf"đổi (?:sang|thành)|chuyển sang) {_ITEM}(?: after that)?", event):
                    if "tried " in event.casefold():
                        _require(change and lines[-2].lower().startswith("undo"))
                    value = m[1]
                elif m := _match(r"(?:i )?(closed it|reopened it|put it on hold)", event):
                    _require(versions[-1].casefold() in {"open", "closed", "hold"})
                    value = {"closed it": "closed", "reopened it": "open", "put it on hold": "hold"}[m[1].lower()]
                else:
                    return
                versions.append(value)
                redo.clear()
    if change and _match(r"which colou?r is active\? one lowercase word", lines[-1]):
        _require(_match(rf"(?:{_WORD} )?(?:background|foreground|colou?r)", change[1]))
        return versions[-1].lower()
    return _state_output(versions[-1], lines[-1])


def _state_output(current, request):
    if _match(r"(?:give|return|output) only the (?:current|final) state(?: in lowercase)?|"
              r"chỉ ghi trạng thái (?:cuối|hiện tại)", request):
        return current.lower() if request.casefold().endswith("lowercase") else current
    if m := _match(r"(?:give (?:the )?state only,|(?:give|output) only|chỉ ghi trạng thái cuối,) (.+)", request):
        choices = re.split(r",? (?:or|hoặc) |, ", m[1], flags=re.I)
        found = [s for s in choices if s.casefold() == current.casefold()]
        _require(len(found) == 1 and all(_match(_WORD, s) for s in choices))
        return found[0]


def _machine(lines):
    # The rule names both the required state and the result. An invalid transition
    # is a no-op only when the user has explicitly made it one.
    start = _match(rf"(?:the |an? |our )?{_WORD} starts {_ITEM}|ban đầu {_WORD} ở trạng thái {_ITEM}", lines[0])
    if not start or len(lines) < 4:
        return
    current = start[1] or start[2]
    rules = {}
    ignored = set()
    others = False
    for rule in lines[1:-2]:
        if _match(r"other (?:actions|commands) are ignored|thao tác khác bị bỏ qua", rule):
            others = True
            continue
        m = _match(rf"(?:button |nút )?{_ITEM} (?:changes|takes|(?:chỉ )?đưa) {_ITEM} (?:to|sang) {_ITEM}"
                   r"( and is ignored otherwise|, nếu không thì bỏ qua)?", rule)
        _require(m)
        key = m[1].casefold(), m[2].casefold()
        _require(key not in rules)
        rules[key] = m[3]
        if m[4]:
            ignored.add(key[0])
    actions = _match(r"(?:i press|press|bấm|tôi bấm) (.+)", lines[-2])
    _require(actions and rules)
    for command in re.split(r", (?:then )?| then | rồi ", actions[1], flags=re.I):
        _require(_match(_WORD, command))
        command = command.casefold()
        key = command, current.casefold()
        if key in rules:
            current = rules[key]
        else:
            _require(command in ignored or (others and any(button == command for button, _ in rules)))
    return _state_output(current, lines[-1])


def _toggles(lines):
    if len(lines) == 3:
        declared = _match(rf"each (tap|press|click) flips (?:the|my) {_WORD}, and after {_COUNT} \1(?:es|s)? it shows {_ITEM}",
                          lines[0])
        output = _match(rf"(?:no, )?the state before any of those {_COUNT} (taps?|press(?:es)?|clicks?)\. "
                        rf"return {_ITEM} or {_ITEM} only", ". ".join(lines[1:]))
        if declared and output:
            _require(_n(declared[2]) == _n(output[1]) and output[2].lower().startswith(declared[1].lower()))
            choices = [output[3], output[4]]
            _require(frozenset(x.casefold() for x in choices) in _BINARY)
            return choices[(choices.index(declared[3]) + _n(declared[2])) % 2]
    if len(lines) != 3:
        return
    start = _match(rf"{_ITEM} đang {_ITEM}, mỗi lần bấm nút thì đổi trạng thái", lines[0])
    if start:
        presses = _match(rf"(.+?)(?:, cùng điều khiển {_ITEM} đó)?", lines[1])
        result = _match(rf"chỉ ghi {_ITEM} (?:hoặc|hay) {_ITEM}", lines[2])
        _require(result and (not presses[2] or presses[2].casefold() == start[1].casefold()))
        counts = [_match(rf"{_COUNT} lần(?: ở {_WORD})?", p) for p in presses[1].split(", ")]
        _require(all(counts) and (len(counts) == 1 or presses[2]))
        options = list(result.groups())
        _require(frozenset(x.casefold() for x in options) in _BINARY)
        return options[(options.index(start[2]) + sum(_n(m[1]) for m in counts)) % 2]
    reset = _match(rf"nút ({_WORD}(?: {_WORD})?) luôn {_ITEM} {_ITEM}, nút {_ITEM} đảo trạng thái \3", lines[0])
    output = _match(rf"chỉ ghi trạng thái sau cùng, {_ITEM} (?:hay|hoặc) {_ITEM}", lines[-1])
    if reset and output:
        labels = output.groups()
        fixed, flip = reset[1].casefold(), reset[4].casefold()
        state = None
        _require(fixed != flip and frozenset(x.casefold() for x in labels) in _BINARY)
        for action in lines[1].casefold().split(", "):
            if action == fixed:
                state = labels.index(reset[2])
            elif action == flip and state is not None:
                state = 1 - state
            elif action != flip:
                return
        if state is not None:
            return labels[state]


def _sets(lines):
    # Each roster names its source. Overlap across sources is expected, duplicates
    # within a source or ambiguous capitalization make the roster unreliable.
    groups = {}
    ask = lines[-1]
    if m := _match(rf"bao nhiêu người dự đủ {_COUNT} buổi\? {_NUMBER_ONLY}", ask):
        for line in lines[:-1]:
            row = _match(rf"buổi {_COUNT} có {_LIST}", line)
            _require(row and _n(row[1]) not in groups)
            groups[_n(row[1])] = _items(row[2], names=True)
        _require(len(groups) == _n(m[1]))
        operation = "all"
    elif _match(rf"how many distinct visitors came that day\? {_NUMBER_ONLY}", ask):
        for line in lines[:-1]:
            row = _match(rf"(morning|afternoon|evening|night) visitors were {_LIST}", line)
            _require(row and row[1].lower() not in groups)
            groups[row[1].lower()] = _items(row[2], names=True)
        operation = "any"
    elif _match(_ARRAY + r" of names taking exactly one course, in alphabetical order", ask):
        for line in lines[:-1]:
            row = _match(rf"{_LIST} took {_ITEM}", line)
            _require(row and row[2].casefold() not in groups)
            groups[row[2].casefold()] = _items(row[1], names=True)
        operation = "one"
    elif _match(_ARRAY + r" tên những người chưa đăng ký môn nào", ask):
        roster = _match(rf"nhóm (?:gồm|có) {_LIST}", lines[0])
        _require(roster)
        members = _items(roster[1], names=True)
        registered = set()
        for line in lines[1:-1]:
            for part in line.split(", "):
                row = _match(rf"{_LIST} đăng ký {_ITEM}", part)
                _require(row and row[2].casefold() not in groups)
                groups[row[2].casefold()] = _items(row[1], names=True)
                registered.update(groups[row[2].casefold()])
        left = [x for x in members if x not in registered]
        _require(registered and registered <= set(members) and len(left) <= 1)
        return _json(left)
    elif len(lines) == 3 and _match(_ARRAY + rf" tên người còn nợ {_WORD} theo thứ tự mượn", ask):
        loan = _match(rf"người mượn {_ITEM} là {_LIST}", lines[0])
        returned = _match(rf"{_LIST} đã trả", lines[1])
        _require(loan and returned and _match(_ARRAY + rf" tên người còn nợ {re.escape(loan[1])} theo thứ tự mượn", ask))
        people, done = _items(loan[2], names=True), _items(returned[1], names=True)
        _require(set(done) <= set(people))
        return _json([name for name in people if name not in done])
    else:
        return
    members = Counter(x for group in groups.values() for x in group)
    _require(len(groups) >= 2)
    _unique(list(members))
    if operation == "all":
        return str(sum(count == len(groups) for count in members.values()))
    if operation == "any":
        return str(len(members))
    _require(all(name.isascii() for name in members))
    return _json(sorted((x for x, count in members.items() if count == 1), key=str.casefold))


def _sequence(lines):
    if len(lines) not in (2, 3):
        return
    data = _match(rf"(?:read|letters arrived in order|(?:my )?(?:\w+ )?log in order is|"
                  rf"(?:kết quả|phiếu) theo thứ tự là|các thẻ theo thứ tự có màu) {_LIST}", lines[0])
    if not data:
        return
    values = _items(data[1])
    _unique(values)
    totals = Counter(values)
    if len(lines) == 3:
        reset = _match(rf"a {_ITEM} resets the streak", lines[1])
        end = _match(rf"give only the number of consecutive {_ITEM} entries ending today", lines[2])
        if reset and end:
            _require(reset[1] != end[1] and set(values) <= {reset[1], end[1]})
            return str(next((i for i, val in enumerate(reversed(values)) if val != end[1]), len(values)))
        omit = _match(rf"bỏ phiếu {_ITEM}", lines[1])
        tied = _match(rf"chỉ ghi tên người có nhiều phiếu hơn hoặc {_ITEM}", lines[2])
        if omit and tied and lines[0].casefold().startswith("phiếu "):
            totals.pop(omit[1], None)
            _require(len(totals) == 2 and tied[1] not in totals)
            first, second = totals.most_common()
            return first[0] if first[1] > second[1] else tied[1]
        return
    ask = lines[1]
    if _match(_ARRAY + r" of words occurring exactly once, in encounter order", ask):
        return _json([w for w in values if totals[w] == 1])
    if _match(r"which letter was the first to appear for a second time\? only that capital letter", ask):
        _require(all(len(w) == 1 and w.isupper() for w in values))
        return next((w for i, w in enumerate(values) if w in values[:i]), None)
    if _match(r"màu nào xuất hiện nhiều nhất\? chỉ ghi một từ chữ thường", ask) and "màu " in lines[0].casefold():
        best = [w for w, count in totals.items() if count == max(totals.values())]
        if len(best) == 1:
            return best[0].lower()
    if m := _match(rf"chuỗi {_ITEM} liên tiếp dài nhất (?:gồm mấy trận|dài bao nhiêu)\? {_NUMBER_ONLY}", ask):
        target = m[1].casefold()
        run = best = 0
        for word in values:
            run = run + 1 if word.casefold() == target else 0
            best = max(best, run)
        return str(best)


def resolve(messages):
    """Accept only complete user clauses from an alternating plain conversation."""
    if not isinstance(messages, (list, tuple)) or not 1 <= len(messages) <= 11 or not len(messages) % 2:
        return None
    lines = []
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict) or msg.get("role") != ("assistant" if i % 2 else "user") or msg.get("tool_calls"):
            return None
        value = msg.get("content")
        if not isinstance(value, str) or not value.strip() or len(value) > 480 or not value.isprintable():
            return None
        if not i % 2:
            text = " ".join(unicodedata.normalize("NFC", value).replace("’", "'").split()).removesuffix(".")
            lines.extend(text.split(". "))
    if not 2 <= len(lines) <= 20 or sum(map(len, lines)) > 1000:
        return None
    try:
        for rule in (_records, _references, _queue, _edits, _machine, _toggles, _sets, _sequence):
            result = rule(lines)
            if result is not None:
                return result
    except (ValueError, KeyError, IndexError):
        return None
