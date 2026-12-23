"""Score benchmark replies using only the frozen labels and observable output."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
from statistics import mean

SCENES = Path(__file__).with_name("scenes.json")
MARKDOWN = re.compile(r"(?m)^ {0,3}(?:#{1,6}(?:[ \t]|$)|(?:[-+*]|\d{1,9}[.)])[ \t]+\S)|^\S.*\n {0,3}(?:=+|-+)\s*$")


def summarize(results, wants):
    groups = defaultdict(list)
    for row in results:
        if wants[row["scene"]] != "any":
            groups[row["system"]].append(row)

    def rate(rows, predicate):
        return sum(predicate(row) for row in rows) / len(rows) if rows else None

    summary = {}
    for system, all_rows in groups.items():
        valid = [row for row in all_rows if not row["error"]]
        openings = [[reply["text"] for reply in row["replies"]] for row in valid if row["replies"]]
        summary[system] = dict(
            reply=rate([row for row in valid if wants[row["scene"]] == "reply"], lambda r: bool(r["replies"])),
            silent=rate([row for row in valid if wants[row["scene"]] == "silent"], lambda r: not r["replies"]),
            split=rate([row for row in valid if row["scene"] == "split"], lambda r: len(r["replies"]) == 1),
            chars=mean(sum(len(re.sub(r"\s", "", text)) for text in opening)
                       for opening in openings) if openings else None,
            messages=mean(map(len, openings)) if openings else None,
            markdown=sum(bool(MARKDOWN.search(text)) for opening in openings for text in opening),
            calls=mean(row["calls"] for row in valid) if valid else None,
            errors=len(all_rows) - len(valid),
        )
    return summary


def markdown(summary):
    lines = [
        "| 系统 | 该回时回了 | 该静时没回 | split 恰好一条 | 字数/开口场景 | 条数/开口场景 | 含 Markdown 的消息 | 模型调用/场景 | 失败场景 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    fields = ("reply", "silent", "split", "chars", "messages", "markdown", "calls", "errors")
    formats = (".1%", ".1%", ".1%", ".2f", ".2f", "d", ".2f", "d")
    for system, row in summary.items():
        values = [
            format(row[key], spec) if row[key] is not None else "—"
            for key, spec in zip(fields, formats)
        ]
        lines.append("| " + " | ".join([system, *values]) + " |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    wants = {scene["id"]: scene["want"] for scene in json.loads(SCENES.read_text())["scenes"]}
    print(markdown(summarize(json.loads(args.results.read_text()), wants)))


if __name__ == "__main__":
    main()
