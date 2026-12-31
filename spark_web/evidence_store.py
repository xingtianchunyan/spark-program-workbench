"""Stable source identity only, shared with main. No parallel store in the pilot."""
import re

from . import forum_intake as intake
from .forum import TALK_ORIGIN
from .storage import checksum

def _require(ok, message):
    if not ok:
        raise intake.IntakeError(message)


def source_key(kind, *parts):
    """Stable object identity, independent of its revision, position or display label."""
    _require(isinstance(kind, str) and len(parts) == {
        "talk": 2, "chain": 4, "attachment": 2, "legacy": 3
    }.get(kind) and all(isinstance(x, str) and 0 < len(x) <= 1024 and x == x.strip()
                        and x.isprintable() for x in parts), "来源类型、字段或范围无效")
    if kind == "talk":
        _require(all(str(intake._number(x)) == x for x in parts), "论坛来源编号必须规范")
        parts = (TALK_ORIGIN, *parts)
    elif kind == "chain":
        network, tx, index, asset = parts
        _require(asset in {"ckb": ("CKB", "USDI"), "eth": ("USDT",)}.get(network, ())
                 and re.fullmatch(r"0x[0-9a-f]{64}", tx) and int(tx, 16)
                 and re.fullmatch(r"0|[1-9][0-9]{0,9}", index) and int(index) < 2**32,
                 "链上来源必须指定网络、完整交易、输出或日志位置与资产")
    return checksum(["spark.source.v1", kind, *parts])
