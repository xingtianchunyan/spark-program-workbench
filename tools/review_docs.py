"""Offline review handbook: verify sources and links; regenerate only derived views."""
import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
ENTRY = Path("docs/Spark-Review-Lifecycle.md")
ACCEPT = Path("docs/acceptance")
ARCHIVE = Path("docs/archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md")
MATRIX = ACCEPT / "review-matrix.md"
CATALOG = ACCEPT / "review-status.json"
REPO = "https://github.com/xingtianchunyan/spark-program-workbench"
BASE = "4e4ccb3f02a3d3bf2b68a26157c248087552657f"
ARCHIVE_SHA = "5f906f221614cff6e2d30fece15a24d6e154e9c93826df19f4f43f7dcb011075"
INITIAL_SHA = "11b6d9329b060956450d80fa30da971d65b7db48c1ade4a0eb1cbd23fc26bd15"
SEED = {f"T{i:02}" for i in range(1, 53)} | {f"D-{i:02}" for i in range(1, 8)}
LABELS = dict(recorded="历史有据", verified="限定通过", partial="部分覆盖",
              blocked="已复现缺陷", unknown="待验证")
GROUPS = {1: "评审与多端", 14: "资料、资金与待办", 29: "阅读器联调",
          35: "迁移与增量", 45: "接口与跨周"}
SIGNOFF = {"T44", "T47", "T48"}
ANCHOR = re.compile(r'<a (?:name|id)="([^"]+)"></a>')
LINK = re.compile(r'\]\(([^)\s]+)\)')
BEGIN = "<!-- review-summary:start -->"
END = "<!-- review-summary:end -->"


def require(condition, context):
    if not condition:
        raise ValueError(context)


def distinct(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"重复 JSON 键 {key}")
        result[key] = value
    return result


def read(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=distinct)


def text(value):
    return isinstance(value, str) and value.strip() and "\n" not in value and "|" not in value


def fields(obj, keys, where):
    require(isinstance(obj, dict) and set(obj) == set(keys),
            f"{where} 仅应包含 {', '.join(sorted(keys))}")


def validate_run(run, ids, targets, where):
    fields(run, {"target", "commit", "items"}, where)
    require(run["target"] in targets and re.fullmatch("[a-f0-9]{40}", run["commit"]),
            f"{where} 需要分支和完整提交号")
    require(isinstance(run["items"], dict) and run["items"], f"{where} 缺少验收结果")
    for key, row in run["items"].items():
        name = f"{where} {key}"
        require(key in ids, f"{name} 未登记")
        state = row.get("status")
        require(state in LABELS and state != "recorded", f"{name} 状态无效")
        keys = {"status", "result", "positive", "negative", "storage", "ui"}
        if state != "verified":
            keys.add("next")
        elif key in SIGNOFF:
            keys.add("signoff")
            require(re.fullmatch(re.escape(REPO) + r"/(?:pull|issues)/[1-9]\d*#(?:issuecomment-|discussion_r)[1-9]\d*",
                                 row.get("signoff", "")), f"{name} 缺少具体签认记录")
        fields(row, keys, name)
        for k in keys:
            require(text(row[k]), f"{name} 缺少 {k} 或包含竖线、换行")
        require(row["positive"].strip() != row["negative"].strip(), f"{name} 正反例相同")
        if state == "verified":
            require(not re.search(r"待验证|待签认|未通过|尚未修复|预期失败|expectedFailure",
                                  row["result"]), f"{name} 结论与状态矛盾")


def fingerprint(path):
    payload = json.dumps(read(path), sort_keys=True).encode()
    return hashlib.sha256(payload).hexdigest()


def sources(root):
    data = read(root / CATALOG)
    fields(data, {"builds", "checks"}, CATALOG)
    checks, builds = data["checks"], data["builds"]
    require(SEED <= checks.keys(), "缺失原有验收编号")
    frozen = [builds, {k: checks[k]["initial"] for k in SEED}]
    digest = hashlib.sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest()
    require(digest == INITIAL_SHA, "初始证据被改写，请在 runs 中追加本批次")
    # Newer evidence supersedes only the same (check, target). An unrelated
    # release never silently promotes an earlier observation to its own SHA.
    latest = {}
    for key, info in checks.items():
        fields(info, {"title", "paths", "initial"}, key)
        require(re.fullmatch(r"(?:T|D-)\d{2,}", key) and text(info["title"]), key)
        require(isinstance(info["paths"], list) and info["paths"], f"{key} 缺复验路径")
        for path in info["paths"]:
            require(path.startswith(("tests/", "tools/", "spark_web/")) and ".." not in Path(path).parts
                    and (root / path).is_file(), f"{key} 路径失效 {path}")
        require(key in SEED or not info["initial"], f"{key} 新项从 runs 开始")
        for target, row in info["initial"].items():
            latest[key, target] = (row, None, None)
    heads = builds.copy()
    runs = sorted((root / ACCEPT / "runs").glob("*.json"))
    # A batch can disappear from the latest view after a rollback. Keep all
    # batch links in the generated history, not just the most recent ones.
    if (root / MATRIX).exists():
        previous = (root / MATRIX).read_text(encoding="utf-8")
        for name, digest in re.findall(r"<!-- receipt ([0-9-]+\.json) ([a-f0-9]{64}) -->", previous):
            receipt = root / ACCEPT / "runs" / name
            require(receipt.is_file(), f"批次丢失 {name}")
            require(fingerprint(receipt) == digest, f"批次被改写 {name}，请恢复原件并追加更正")
    for path in runs:
        require(re.fullmatch(r"\d{4}-\d\d-\d\d-\d\d\.json", path.name), f"批次命名错误 {path}")
        date.fromisoformat(path.name[:10])
        run = read(path)
        validate_run(run, checks, builds, path.name)
        target = run["target"]
        heads[target] = run["commit"]
        for key, row in run["items"].items():
            latest[key, target] = (row, path.name, heads[target])
    require(set(checks) == {k for k, _ in latest}, "新项须附首批证据")
    return checks, heads, latest, runs


def commit(sha):
    return f"[{sha[:7]}]({REPO}/commit/{sha})"


def matrix(checks, latest, runs):
    lines = [
        "# 评审验收记录", "",
        "[回到入口](../Spark-Review-Lifecycle.md) · [如何更新](../Spark-Review-Lifecycle.md#maintenance)"
        " · [基线复核](../verification/review-verification-log.md)", "",
        "本页自动生成。每项按分支读取最近一次记录。**历史有据**只指原批次留有相应记录，"
        "核对范围见链接。**限定通过**只覆盖所列正反例。部分覆盖、已复现缺陷和待验证均列出下一步。"
        "历史批次不随分支头自动升级。技术结果不授予上线、付款、计票变更或替换历史的权限。", "",
        "复验文件指向现行代码，历史样本及原命令请从对应批次读取。", "",
        '<a name="named-specials"></a>', "## 草稿、表态与个人待办", "",
    ]
    for key in sorted(checks, key=lambda k: (k[0], int(k.lstrip("TD-")))):
        info = checks[key]
        if key.startswith("T") and int(key[1:]) in GROUPS:
            lines += [f'<a name="tests-{key[1:]}"></a>', f"## {GROUPS[int(key[1:])]}", ""]
        lines += [f'<a name="c-{key.lower()}"></a>', f"### {key}　{info['title']}", ""]
        for (cid, target), (row, name, sha) in sorted(latest.items()):
            if cid != key:
                continue
            ref = (f"[{name[:-5]}](runs/{name}) · {commit(sha)}" if name else
                   f"[原批记录](../archive/{ARCHIVE.name}#{row['source']})")
            lines.append(f"- **{target} · {LABELS[row['status']]}**　{row['result']}　{ref}")
            if name:
                lines += [f"  - 正例　{row['positive']}", f"  - 反例　{row['negative']}",
                          f"  - 写入与读回　{row['storage']}", f"  - 界面　{row['ui']}"]
            if "next" in row:
                lines.append(f"  - 还需验证　{row['next']}")
            if "signoff" in row:
                lines.append(f"  - [核对签认原文]({row['signoff']})")
        if key == "D-02":
            lines += ["", "[核对候选、再生成与重试的隔离结果](../verification/review-verification-log.md#candidate)"]
        lines += ["", "复验　" + " · ".join(f"[{Path(p).stem}](../../{p})" for p in info["paths"]), ""]
    if runs:
        lines += ["## 历次复验", "", " · ".join(
            f"[{p.stem}](runs/{p.name})" for p in reversed(runs)), ""]
        lines += [f"<!-- receipt {p.name} {fingerprint(p)} -->" for p in runs] + [""]
    return "\n".join(lines)


def summary(heads, latest):
    lines = [BEGIN, "", "　·　".join(f"{t} {commit(sha)}" for t, sha in heads.items()), "",
             "| 需优先核对的事项 | 适用分支 | 最近记录 |", "| --- | --- | --- |"]
    for (key, target), (row, _, _) in sorted(latest.items()):
        if (row["status"] == "blocked" or
                (target == "main" and row["status"] != "verified" and key in {"D-02", "D-04", "D-07", "T44"})):
            link = f"[{key}](acceptance/review-matrix.md#c-{key.lower()})"
            lines.append(f"| {link} | {target} | {row['result']} |")
    if len(lines) == 6:
        lines.append("| — | — | 其余项目及范围请逐项查验收记录。 |")
    return "\n".join(lines + ["", END])


def outputs(root):
    checks, heads, latest, runs = sources(root)
    entry = (root / ENTRY).read_text(encoding="utf-8")
    require(entry.count(BEGIN) == entry.count(END) == 1 and entry.index(BEGIN) < entry.index(END),
            "首页自动区标记错误")
    before, rest = entry.split(BEGIN)
    return {MATRIX: matrix(checks, latest, runs), ENTRY: before + summary(heads, latest) + rest.split(END)[1]}


def validate_links(root, files):
    anchors = {}
    for path, body in files.items():
        names = ANCHOR.findall(body)
        require(len(set(names)) == len(names), f"{path} 锚点重复")
        anchors[path] = set(names)
    lost = anchors[ARCHIVE] - anchors[ENTRY]
    require(not lost, f"原入口锚点丢失 {sorted(lost)}")
    for path, body in files.items():
        for url in LINK.findall(re.sub(r"```.*?```", "", body, flags=re.S)):
            if url.startswith(("https://", "http://")):
                if url.startswith(f"{REPO}/blob/{BASE}/docs/Spark-Review-Lifecycle.md#"):
                    require(url.split("#")[1] in anchors[ARCHIVE], f"{path} 旧锚点无效 {url}")
                continue
            name, _, anchor = unquote(url).partition("#")
            dest = ((root / path).parent / name).resolve().relative_to(root) if name else path
            require(dest in files or (root / dest).is_file(), f"{path} 链接失效 {url}")
            if anchor:
                require(anchor in anchors.get(dest, set()), f"{path} 未找到锚点 {url}")


# Limit this lint to unreferenced implementation claims. It cannot assess
# arbitrary prose or replace a comparison with the actual interface.
CLIENT = re.compile(r"^(?:当前|旧|新|两端|开发版?|生产版?)?"
                    r"(?:网页|客户端|页面|扩展|侧栏|首页|阅读器|会议详情|对应分支|工作台|T[0-9]+|D-[0-9]+)"
                    r"[^。？]{0,32}?(?:已经|已支持|没有|无法|仍|尚未|从未|未请求|不支持|仅支持|现已|不再)")
STATE = re.compile(r"尚未修复|仍未修复|已经上线|已通过验收|未修复前")


def check_prose(root, path, body):
    body = re.sub(re.escape(BEGIN) + ".*?" + re.escape(END), "", body, flags=re.S)
    for line in re.sub(r"```.*?```", "", body, flags=re.S).splitlines():
        if not LINK.search(line):
            require(not CLIENT.search(line.lstrip(" -*")) and not STATE.search(line),
                    f"{path} 实现现状请引用具体验收项 {line[:48]}")
        for file in re.findall(r"(?<![\w/])test_[a-z0-9_]+\.py", line):
            require((root / "tests" / file).is_file(), f"{path} 失效的测试名 {file}")


def check(root=ROOT, write=False):
    root = root.resolve()
    pages = [ARCHIVE, ENTRY, Path("AGENTS.md"), Path("docs/spec/review-api.md"),
             Path("docs/spec/review-rules.md"), Path("docs/runbooks/draft-review.md"),
             Path("docs/verification/review-verification-log.md")]
    files = {p: (root / p).read_text(encoding="utf-8") for p in pages}
    require(hashlib.sha256(files[ARCHIVE].encode()).hexdigest() == ARCHIVE_SHA,
            "历史归档变动，请保留原批次并追加更正")
    for path in [ENTRY, *[p for p in pages if p.parent.name in {"spec", "runbooks"}]]:
        check_prose(root, path, files[path])
    views = outputs(root)
    files.update(views)
    validate_links(root, files)
    for path, body in views.items():
        if write:
            (root / path).write_text(body, encoding="utf-8")
        else:
            require((root / path).is_file() and (root / path).read_text(encoding="utf-8") == body,
                    f"{path} 与验收记录不一致，运行 python tools/review_docs.py --write")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="rebuild the summary and matrix")
    try:
        check(write=parser.parse_args().write)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        parser.error(str(error))
    print("Review handbook OK")
