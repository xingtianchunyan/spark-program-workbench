"""Order RPC attempts only. Proofs and eligibility always come from the current snapshot."""
from collections import OrderedDict


_LIMIT = 4
# Forum refreshes are serialized. Keep only opaque candidate IDs in memory:
# changing retry counters in project rows would invalidate human review versions.
# Restarting the worker resets order, never the verified receipts.
_recent = OrderedDict()


def batch(topic, stage, candidates, *, resume):
    """Try new candidates first, then the least recently attempted unresolved ones."""
    key = (str(topic), stage)
    last = _recent.pop(key, ())
    if not candidates:
        return []
    queued = dict.fromkeys(item for item in last if item in candidates) if resume else {}
    fresh = [item for item in candidates if item not in queued]
    # Even if a report keeps adding four or more hashes, advance at least
    # one old candidate. Preserve the place of those not yet attempted.
    selected = fresh[:_LIMIT - int(bool(queued))]
    selected.extend(list(queued)[:_LIMIT - len(selected)])
    queued.update(dict.fromkeys(fresh))
    for item in selected:
        queued.pop(item)
        queued[item] = None
    _recent[key] = tuple(queued)
    if len(_recent) > 512:
        _recent.popitem(last=False)
    return [candidates[item] for item in selected]
